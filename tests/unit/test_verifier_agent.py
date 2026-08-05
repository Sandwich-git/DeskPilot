"""单测：agents/verifier_agent.py 任务级终验（docs/03 §3.4）。

覆盖：任务级预期元素注入、四信号委托、全信号缺失启发式兜底。
"""
from __future__ import annotations

from deskpilot.agents.verifier_agent import VerifierAgent
from deskpilot.models import Action, ActionType, Observation, Task


def _task(**ctx):
    return Task(id="t1", description="测试任务", context=ctx)


def _action():
    return Action(type=ActionType.CLICK, target="保存")


# ── 任务级预期元素注入 ──────────────────────────────────────────────

async def test_task_expected_element_injected():
    agent = VerifierAgent()
    before = Observation(elements=[{"name": "A", "control_type": "Button"}])
    after = Observation(elements=[
        {"name": "A", "control_type": "Button"},
        {"name": "保存成功", "control_type": "Text"},
    ])
    result = await agent.verify(
        _task(expected_element="保存成功"), before, after, _action())
    assert result.passed is True
    assert any(c.get("signal") == "expected_element" for c in result.checks)


async def test_action_expected_element_takes_precedence():
    agent = VerifierAgent()
    action = Action(type=ActionType.CLICK, target="保存",
                    expected_element="另存为对话框")
    after = Observation(elements=[{"name": "另存为对话框", "control_type": "Window"}])
    result = await agent.verify(_task(expected_element="其他"),
                                Observation(), after, action)
    # action 自带 expected_element 时不被 task 级覆盖
    assert any(c.get("target") == "另存为对话框"
               for c in result.checks if c.get("signal") == "expected_element")


# ── 四信号委托（UIA 变化）──────────────────────────────────────────

async def test_uia_change_signal_pass():
    agent = VerifierAgent()
    before = Observation(elements=[{"name": "A", "control_type": "Button"}])
    after = Observation(elements=[{"name": "B", "control_type": "Button"}])
    result = await agent.verify(_task(), before, after, _action())
    assert result.passed is True


async def test_no_change_low_confidence():
    agent = VerifierAgent()
    same = Observation(elements=[{"name": "A", "control_type": "Button"}])
    result = await agent.verify(_task(), same, same, _action())
    # 仅 UIA 信号可用且未变化 → confidence=0 → 不通过
    assert result.passed is False


# ── 全信号缺失 → 启发式兜底 ────────────────────────────────────────

async def test_all_signals_missing_heuristic_changed():
    agent = VerifierAgent()
    # elements=None 表示 UIA 信号缺失；无截图 → 像素缺失；无 expected_element
    before = Observation(elements=None)
    after = Observation(elements=None)
    result = await agent.verify(_task(), before, after, _action())
    # 两侧均无元素列表 → 启发式也为 None → 保持 passed=None
    assert result.passed is None


async def test_heuristic_detects_count_change():
    agent = VerifierAgent()
    # post.elements=None 使 UIA/错误弹窗信号均缺失 → 触发启发式兜底
    before = Observation(elements=[{"name": "A", "control_type": "Button"}])
    after = Observation(elements=None)
    result = await agent.verify(_task(), before, after, _action())
    assert result.passed is True
    assert any(c.get("signal") == "heuristic_uia_change" for c in result.checks)


async def test_heuristic_no_change():
    agent = VerifierAgent()
    before = Observation(elements=[])
    after = Observation(elements=None)
    result = await agent.verify(_task(), before, after, _action())
    # 启发式无变化（[]≈None）→ passed=False 低置信度
    assert result.passed is False
    assert result.confidence < 0.2
