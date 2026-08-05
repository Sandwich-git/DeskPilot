"""单测：integrations/skill.py DeskPilotSkill（fake manager 注入，不触真实窗口）。"""
from __future__ import annotations

import json

from deskpilot.integrations.skill import DeskPilotSkill, SkillRequest, SkillResult
from deskpilot.models import StepRecord, TaskResult


class FakeOperator:
    profile = None
    approval = None


class FakeManager:
    def __init__(self, result: TaskResult | None = None):
        self.operator = FakeOperator()
        self.received = None
        self._result = result or TaskResult(success=True, total_steps=0, duration_ms=10)

    async def handle_task(self, user_request: str) -> TaskResult:
        self.received = user_request
        return self._result


async def test_manifest_structure():
    skill = DeskPilotSkill(manager=FakeManager())
    manifest = await skill.get_skill_manifest()
    assert manifest["name"] == "deskpilot"
    assert manifest["version"] == "1.0.0"
    caps = {c["name"] for c in manifest["capabilities"]}
    assert caps == {"desktop_automation", "software_inspection"}
    assert "dry_run" in manifest["safety_features"]


async def test_execute_dry_run_no_real_action():
    manager = FakeManager()
    skill = DeskPilotSkill(manager=manager)
    result = await skill.execute(SkillRequest(task="在记事本中输入 X", mode="dry_run"))
    assert result.success
    assert "dry_run" in (result.error or "")
    assert manager.received is None, "dry_run 不应触达 manager"


async def test_execute_delegates_to_manager():
    history = [StepRecord(step=0, action={"type": "type_text", "target": "编辑区"},
                          observation={}, success=True, error=None)]
    task_result = TaskResult(success=True, total_steps=1, duration_ms=123,
                             history=history, audit_entries=[{"k": "v"}])
    manager = FakeManager(result=task_result)
    skill = DeskPilotSkill(manager=manager)
    result = await skill.execute(SkillRequest(task="在记事本中输入 Hello"))
    assert isinstance(result, SkillResult)
    assert result.success
    assert manager.received == "在记事本中输入 Hello"
    assert len(result.steps) == 1
    assert result.steps[0]["action"]["type"] == "type_text"
    assert result.audit_log == [{"k": "v"}]
    assert result.duration_ms == 123


async def test_execute_accepts_dict_request():
    skill = DeskPilotSkill(manager=FakeManager())
    result = await skill.execute({"task": "在画图中点击 放大"})
    assert result.success


async def test_execute_failure_propagates_error():
    manager = FakeManager(result=TaskResult.failed("无法识别目标应用"))
    skill = DeskPilotSkill(manager=manager)
    result = await skill.execute(SkillRequest(task="做一件无关的事"))
    assert not result.success
    assert "无法识别" in (result.error or "")


async def test_run_cli_manifest_outputs_json(capsys):
    skill = DeskPilotSkill(manager=FakeManager())
    code = await skill.run_cli(["--manifest"])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["name"] == "deskpilot"


async def test_run_cli_task_success_exit_zero(capsys):
    skill = DeskPilotSkill(manager=FakeManager())
    code = await skill.run_cli(["--task", "在记事本中输入 X"])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["success"] is True


async def test_run_cli_task_failure_exit_one(capsys):
    manager = FakeManager(result=TaskResult.failed("失败"))
    skill = DeskPilotSkill(manager=manager)
    code = await skill.run_cli(["--task", "任意任务"])
    assert code == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["success"] is False


async def test_run_cli_no_args_returns_one():
    skill = DeskPilotSkill(manager=FakeManager())
    code = await skill.run_cli([])
    assert code == 1
