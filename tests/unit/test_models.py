"""契约单测：models.py（docs/08 §6.1 功能点追踪 / docs/09 CP1）。"""
from __future__ import annotations

from deskpilot.models import (
    Action,
    ActionType,
    RiskLevel,
    StepResult,
    Task,
    TaskDAG,
    TaskNode,
    TaskNodeType,
    TaskResult,
    TaskStatus,
)


def test_risk_level_ordering():
    assert RiskLevel.LOW < RiskLevel.MEDIUM < RiskLevel.HIGH < RiskLevel.CRITICAL
    assert RiskLevel.CRITICAL >= RiskLevel.HIGH
    assert RiskLevel.HIGH >= RiskLevel.HIGH


def test_risk_level_serializes_to_value():
    assert RiskLevel.HIGH.value == "high"


def test_action_defaults_and_forbid_extra():
    action = Action(type=ActionType.CLICK, target="确定")
    assert action.params == {}
    assert action.risk_level == RiskLevel.LOW
    import pytest
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        Action(type=ActionType.CLICK, unknown_field="x")  # extra=forbid


def test_action_json_roundtrip():
    action = Action(type=ActionType.PRESS_SHORTCUT, shortcut="Ctrl+S", target="保存")
    data = action.model_dump()
    restored = Action.model_validate(data)
    assert restored.shortcut == "Ctrl+S"
    assert restored.type == ActionType.PRESS_SHORTCUT


def test_task_dag_insert_before_redirects_edges():
    t1 = TaskNode(id="t1", type=TaskNodeType.OPERATE, target_app="Notepad")
    t2 = TaskNode(id="t2", type=TaskNodeType.OPERATE, target_app="SAP")
    dag = TaskDAG(nodes=[t1, t2], edges=[("t0", "t1"), ("t1", "t2")])

    inspect_node = TaskNode(id="ins", type=TaskNodeType.INSPECT, target_app="SAP")
    dag.insert_before(t2, inspect_node)

    ids = [n.id for n in dag.nodes]
    assert ids == ["t1", "ins", "t2"]
    # t2 的入边（t1→t2）重定向为 t1→ins，且新增 ins→t2
    assert ("t1", "ins") in dag.edges
    assert ("ins", "t2") in dag.edges
    assert ("t1", "t2") not in dag.edges
    assert ("t0", "t1") in dag.edges


def test_task_dag_is_complete():
    t1 = TaskNode(id="t1", status=TaskStatus.COMPLETED)
    t2 = TaskNode(id="t2", status=TaskStatus.FAILED)
    assert TaskDAG(nodes=[t1, t2]).is_complete()
    t3 = TaskNode(id="t3", status=TaskStatus.PENDING)
    assert not TaskDAG(nodes=[t1, t3]).is_complete()
    assert not TaskDAG(nodes=[]).is_complete()


def test_step_result_factories():
    ok = StepResult.completed([])
    assert ok.success and ok.history == []
    bad = StepResult.failed("超时")
    assert not bad.success and bad.error == "超时"


def test_task_result_factories():
    done = TaskResult.completed([])
    assert done.success
    failed = TaskResult.failed("元素未找到")
    assert not failed.success and failed.failed_steps == 1 and failed.error == "元素未找到"


def test_task_forbid_extra():
    import pytest
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        Task(id="1", description="x", bogus=True)
