"""单测：safety/approval.py 审批流 + guard confirm 模式接入（docs/04 §2.1）。

不触真实终端：decision_fn 注入 + monkeypatch _read_input 模拟交互。
"""
from __future__ import annotations

from deskpilot.models import Action, ActionType, RiskLevel
from deskpilot.safety.approval import ApprovalWorkflow
from deskpilot.safety.guard import SafetyGuard


def _action(target="保存按钮"):
    return Action(type=ActionType.CLICK, target=target, task_summary="保存文件")


def _sensitive_action():
    """命中关键词黑名单的高风险动作（重置 → destructive → HIGH）"""
    return Action(type=ActionType.CLICK, target_element_name="重置所有设置",
                  task_summary="恢复出厂")


# ── 注入式决策 ──────────────────────────────────────────────────────

async def test_decision_fn_approve():
    wf = ApprovalWorkflow(decision_fn=lambda a, lvl: True)
    assert await wf.request(_action()) is True


async def test_decision_fn_reject():
    wf = ApprovalWorkflow(decision_fn=lambda a, lvl: False)
    assert await wf.request(_action()) is False
    assert await wf.request_explicit(_action()) is False


# ── 交互模拟 ────────────────────────────────────────────────────────

async def test_enter_confirms_high_risk(monkeypatch):
    monkeypatch.setattr(ApprovalWorkflow, "_read_input",
                        staticmethod(lambda prompt: ""))
    wf = ApprovalWorkflow(timeout=5)
    assert await wf.request(_action()) is True


async def test_n_rejects_high_risk(monkeypatch):
    monkeypatch.setattr(ApprovalWorkflow, "_read_input",
                        staticmethod(lambda prompt: "n"))
    wf = ApprovalWorkflow(timeout=5)
    assert await wf.request(_action()) is False


async def test_explicit_requires_yes(monkeypatch):
    monkeypatch.setattr(ApprovalWorkflow, "_read_input",
                        staticmethod(lambda prompt: ""))
    wf = ApprovalWorkflow(timeout=5)
    # 回车（空输入）对 CRITICAL 不算显式批准
    assert await wf.request_explicit(_action()) is False
    monkeypatch.setattr(ApprovalWorkflow, "_read_input",
                        staticmethod(lambda prompt: "yes"))
    assert await wf.request_explicit(_action()) is True


async def test_timeout_defaults_to_reject(monkeypatch):
    import time

    def _slow_input(prompt):
        time.sleep(2)  # 超过审批超时
        return "y"

    monkeypatch.setattr(ApprovalWorkflow, "_read_input",
                        staticmethod(_slow_input))
    wf = ApprovalWorkflow(timeout=1)
    assert await wf.request(_action()) is False  # 超时默认拒绝


# ── guard confirm 模式接入 ──────────────────────────────────────────

async def test_guard_without_approval_passes_high_risk():
    """默认（auto 模式）：高风险记录后放行（兼容行为）"""
    guard = SafetyGuard()
    assert await guard.approve(_sensitive_action()) is True


async def test_guard_with_approval_reject_blocks():
    guard = SafetyGuard(approval=ApprovalWorkflow(decision_fn=lambda a, lvl: False))
    assert await guard.approve(_sensitive_action()) is False


async def test_guard_with_approval_confirm_passes():
    levels_seen: list[RiskLevel] = []

    def _decide(action, level):
        levels_seen.append(level)
        return True

    guard = SafetyGuard(approval=ApprovalWorkflow(decision_fn=_decide))
    assert await guard.approve(_sensitive_action()) is True
    assert levels_seen and levels_seen[0] >= RiskLevel.HIGH


async def test_guard_low_risk_skips_approval():
    called = []
    guard = SafetyGuard(approval=ApprovalWorkflow(
        decision_fn=lambda a, lvl: called.append(1) or False))
    assert await guard.approve(_action()) is True
    assert called == []  # LOW 风险不触发审批流
