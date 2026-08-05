"""单测：agents/orchestration.py LocalBackend + manager 编排路由/任务级终验（G8）。"""
from __future__ import annotations

import pytest

from deskpilot.agents.orchestration import LocalBackend
from deskpilot.models import Observation, StepRecord, StepResult, Task


class _FakeWorker:
    def __init__(self, success=True):
        self.success = success
        self.calls = 0

    async def execute_task(self, task: Task) -> StepResult:
        self.calls += 1
        if self.success:
            return StepResult.completed([StepRecord(step=0, action={"type": "type_text"},
                                                    success=True)])
        return StepResult.failed("worker 失败")


def _task():
    return Task(id="t1", description="测试", current_goal="测试")


# ── LocalBackend ────────────────────────────────────────────────────

async def test_local_backend_assign_and_fetch():
    backend = LocalBackend()
    worker = _FakeWorker(success=True)
    backend.register_agent("operator", worker)

    task_id = await backend.assign_task("operator", _task())
    assert task_id == "t1"
    assert worker.calls == 1

    result = await backend.fetch_result("t1")
    assert result.success is True
    assert result.total_steps == 1


async def test_local_backend_failure_recorded():
    backend = LocalBackend()
    backend.register_agent("operator", _FakeWorker(success=False))
    await backend.assign_task("operator", _task())
    result = await backend.fetch_result("t1")
    assert result.success is False
    assert result.error == "worker 失败"


async def test_local_backend_unknown_worker_raises():
    backend = LocalBackend()
    with pytest.raises(KeyError):
        await backend.assign_task("ghost", _task())


async def test_local_backend_fetch_missing_raises():
    backend = LocalBackend()
    with pytest.raises(KeyError):
        await backend.fetch_result("no_such_task")


async def test_local_backend_progress_and_replan_noop():
    from deskpilot.models import ProgressUpdate

    backend = LocalBackend()
    await backend.report_progress("t1", ProgressUpdate(task_id="t1", percent=50))
    await backend.request_replan("t1", "test")  # 不抛异常即通过


# ── manager 编排路由（fake 注入）────────────────────────────────────

class _BrokenBackend(LocalBackend):
    """分派必失败的后端，验证 manager 降级直调路径"""

    async def assign_task(self, worker: str, task: Task) -> str:
        raise RuntimeError("backend down")


class _FakeOperatorNoPerception:
    """无 perception 属性的最小 operator（终验降级路径）"""

    def __init__(self, success=True):
        self._w = _FakeWorker(success)
        self.received_mode = None

    def use_profile(self, profile):
        pass

    async def execute_task(self, task):
        self.received_mode = task.mode
        return await self._w.execute_task(task)


class _FakeWM:
    def find_window(self, **kwargs):
        return 7

    def launch_and_wait(self, command, **kwargs):
        return 7

    def ensure_focus(self, hwnd):
        return True


class _FakeStore:
    async def get_by_app_name(self, name):
        return None


class _FakeInspector:
    async def inspect(self, hwnd, app_name_hint=""):
        raise RuntimeError("skip")


async def test_manager_routes_through_backend():
    from deskpilot.agents.manager import ManagerAgent

    op = _FakeOperatorNoPerception()
    manager = ManagerAgent(window_manager=_FakeWM(), operator=op,
                           profile_store=_FakeStore(), inspector=_FakeInspector())
    result = await manager.handle_task("在记事本中输入 X")
    assert result.success
    assert op._w.calls == 1  # 经 LocalBackend 分派执行


async def test_manager_backend_failure_degrades_to_direct_call():
    from deskpilot.agents.manager import ManagerAgent

    op = _FakeOperatorNoPerception()
    manager = ManagerAgent(window_manager=_FakeWM(), operator=op,
                           profile_store=_FakeStore(), inspector=_FakeInspector(),
                           backend=_BrokenBackend())
    result = await manager.handle_task("在记事本中输入 X")
    assert result.success  # 降级直调成功
    assert op._w.calls == 1


async def test_manager_final_verification_skipped_without_perception():
    from deskpilot.agents.manager import ManagerAgent

    op = _FakeOperatorNoPerception()
    manager = ManagerAgent(window_manager=_FakeWM(), operator=op,
                           profile_store=_FakeStore(), inspector=_FakeInspector())
    result = await manager.handle_task("在记事本中输入 X")
    # 无 perception → 终验降级跳过，audit_entries 为空
    assert result.audit_entries == []


# ── manager 任务级终验（带 fake perception）────────────────────────

class _FakePerception:
    def __init__(self, error_dialog=False):
        self.error_dialog = error_dialog

    async def quick_observe(self, hwnd):
        elements = [{"name": "A", "control_type": "Button"}]
        if self.error_dialog:
            elements.append({"name": "错误：无法保存", "control_type": "Window"})
        return Observation(elements=elements)


class _FakeOperatorWithPerception:
    def __init__(self, error_dialog=False):
        self.perception = _FakePerception(error_dialog)

    def use_profile(self, profile):
        pass

    async def execute_task(self, task):
        return StepResult.completed([
            StepRecord(step=0, action={"type": "click", "target": "保存"},
                       success=True)])


async def test_manager_final_verification_records_confidence():
    from deskpilot.agents.manager import ManagerAgent

    manager = ManagerAgent(window_manager=_FakeWM(),
                           operator=_FakeOperatorWithPerception(),
                           profile_store=_FakeStore(), inspector=_FakeInspector())
    result = await manager.handle_task("在记事本中点击保存")
    assert result.success
    assert result.audit_entries and result.audit_entries[0]["type"] == "final_verification"


async def test_manager_final_verification_error_dialog_overturns():
    from deskpilot.agents.manager import ManagerAgent

    manager = ManagerAgent(window_manager=_FakeWM(),
                           operator=_FakeOperatorWithPerception(error_dialog=True),
                           profile_store=_FakeStore(), inspector=_FakeInspector())
    result = await manager.handle_task("在记事本中点击保存")
    # 终验检出错误对话框 → 推翻成功
    assert result.success is False
    assert "错误对话框" in (result.error or "")
