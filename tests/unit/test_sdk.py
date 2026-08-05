"""单测：SDK 入口（docs/05 §2.4；委托 ManagerAgent，fake 注入不依赖真实窗口）。"""
from __future__ import annotations

import pytest

from deskpilot import DeskPilot, RunConfig
from deskpilot.exceptions import WindowNotFound
from deskpilot.models import StepRecord, TaskResult


class _FakeManager:
    def __init__(self, result: TaskResult | None = None):
        self.result = result or TaskResult.completed([])
        self.calls: list[str] = []
        self.profile_store = None

    async def handle_task(self, task: str) -> TaskResult:
        self.calls.append(task)
        return self.result


async def test_sdk_run_delegates_to_manager():
    mgr = _FakeManager()
    dp = DeskPilot(manager=mgr)
    result = await dp.run("在记事本中输入 Hello")
    assert result.success is True
    assert mgr.calls == ["在记事本中输入 Hello"]


async def test_sdk_run_dry_run_skips_execution():
    mgr = _FakeManager()
    dp = DeskPilot(config=RunConfig(dry_run=True), manager=mgr)
    result = await dp.run("在记事本中输入 Hello")
    assert result.success is True
    assert mgr.calls == []
    assert "dry_run" in (result.error or "")


async def test_sdk_run_max_steps_enforced():
    history = [StepRecord(step=i, action={"type": "click"}) for i in range(5)]
    mgr = _FakeManager(TaskResult(success=True, total_steps=5, history=history))
    dp = DeskPilot(config=RunConfig(max_steps=3), manager=mgr)
    result = await dp.run("任务")
    assert result.success is False
    assert "步数超限" in (result.error or "")


async def test_sdk_inspect_window_not_found():
    dp = DeskPilot(manager=_FakeManager())
    with pytest.raises(WindowNotFound):
        await dp.inspect("zz_no_such_app_9527")
