"""单测：OperatorAgent 单步闭环（docs/08 §2.1；全 mock，不依赖真实窗口）。

覆盖 docs/08 §6.1 功能点 e/f/g/h 的闭环分支：
- 规则决策成功路径（decided_by=rule）
- 安全护栏拒绝
- 规则无法解析且 LLM 不可用 → host_reuse 默认上报宿主代答 / 非 host_reuse 优雅失败
- 执行失败重试耗尽 → 优雅失败
- 验证失败 → 切换备选动作 → 成功
"""
from __future__ import annotations

from deskpilot.agents.operator import OperatorAgent
from deskpilot.config import get_settings
from deskpilot.exceptions import LLMUnavailableError
from deskpilot.models import (
    Action,
    ActionResult,
    ActionType,
    Observation,
    Task,
    VerificationResult,
)


def _task(goal: str) -> Task:
    return Task(id="t", description=goal, current_goal=goal, target_window=1)


class FakePerception:
    def __init__(self, decide_error: Exception | None = None):
        self.decide_error = decide_error

    async def observe(self, hwnd, target_hint=None):
        return Observation(layer="L1", elements=[], hwnd=hwnd or 0)

    async def quick_observe(self, hwnd):
        return Observation(layer="L0", elements=[], hwnd=hwnd or 0)

    async def decide(self, observation, task, history, profile_context=""):
        if self.decide_error:
            raise self.decide_error
        return Action(type=ActionType.CLICK, target="按钮")


class FakeExecutor:
    def __init__(self, fail_times: int = 0):
        self.fail_times = fail_times
        self.calls = 0

    def execute(self, action, hwnd=0):
        self.calls += 1
        if self.calls <= self.fail_times:
            return ActionResult(success=False, error="fake 执行失败")
        return ActionResult(success=True, method_used="fake")


class FakeSafety:
    def __init__(self, allow: bool = True):
        self.allow = allow

    async def approve(self, action):
        return self.allow


class FakeVerifier:
    def __init__(self, fail_times: int = 0):
        self.fail_times = fail_times
        self.calls = 0

    async def verify(self, action, before, after, text_check=False, popup_events=None):
        self.calls += 1
        if self.calls <= self.fail_times:
            return VerificationResult(passed=False, failure_reason="fake 验证失败")
        return VerificationResult(passed=True, confidence=0.9)


class FakeRetry:
    """按序返回预定备选动作；耗尽返回 None"""

    def __init__(self, alternatives=None):
        self.alternatives = list(alternatives or [])
        self.reset_calls = 0

    def reset(self):
        self.reset_calls += 1

    async def handle_failure(self, action, path, verification, new_obs):
        if self.alternatives:
            return self.alternatives.pop(0)
        return None


def _agent(**overrides) -> OperatorAgent:
    kwargs = dict(
        perception=FakePerception(),
        executor=FakeExecutor(),
        safety=FakeSafety(),
        result_verifier=FakeVerifier(),
        retry_strategy=FakeRetry(),
    )
    kwargs.update(overrides)
    return OperatorAgent(**kwargs)


async def test_rule_type_text_success():
    agent = _agent()
    result = await agent.execute_task(_task("输入 Hello DeskPilot"))
    assert result.success is True
    first = result.history[0].action
    assert first["type"] == "type_text"
    assert first["decided_by"] == "rule"
    assert first["params"]["text"] == "Hello DeskPilot"


async def test_safety_reject_fails_task():
    agent = _agent(safety=FakeSafety(allow=False))
    result = await agent.execute_task(_task("输入 Hello"))
    assert result.success is False
    assert "安全护栏" in (result.error or "")


async def test_rule_none_and_llm_unavailable(monkeypatch):
    """默认 host_reuse：规则无解时上报 awaiting_host_decision（宿主代答）"""
    monkeypatch.delenv("DESKPILOT_LLM_API_KEY", raising=False)
    monkeypatch.delenv("DESKPILOT_LLM_MODE", raising=False)
    get_settings.cache_clear()
    agent = _agent(perception=FakePerception(
        decide_error=LLMUnavailableError("host_reuse")))
    result = await agent.execute_task(_task("完全无法理解的任务意图 xyz"))
    assert result.success is False
    assert "awaiting_host_decision" in (result.error or "")
    assert "deskpilot_observe" in (result.error or "")


async def test_rule_none_non_host_reuse_fails(monkeypatch):
    """非 host_reuse（显式 self_managed 未配 Key）：优雅失败"""
    monkeypatch.setenv("DESKPILOT_LLM_MODE", "self_managed")
    monkeypatch.delenv("DESKPILOT_LLM_API_KEY", raising=False)
    get_settings.cache_clear()
    agent = _agent(perception=FakePerception(
        decide_error=LLMUnavailableError("no key")))
    result = await agent.execute_task(_task("完全无法理解的任务意图 xyz"))
    assert result.success is False
    assert "LLM 不可用" in (result.error or "")


async def test_exec_failure_retry_exhausted():
    alt = Action(type=ActionType.CLICK, target="保存", target_element_name="保存")
    agent = _agent(executor=FakeExecutor(fail_times=5),
                   retry_strategy=FakeRetry([alt]))
    result = await agent.execute_task(_task("点击 保存"))
    assert result.success is False
    assert "执行失败" in (result.error or "")


async def test_verify_failure_switch_alt_then_pass():
    alt = Action(type=ActionType.CLICK, target="保存", target_element_name="保存")
    agent = _agent(result_verifier=FakeVerifier(fail_times=1),
                   retry_strategy=FakeRetry([alt]))
    result = await agent.execute_task(_task("点击 保存"))
    assert result.success is True
    assert len(result.history) == 1
    assert result.history[0].success is True


async def test_verify_always_fail_no_alt_graceful():
    """LLM 决策动作验证始终失败且无备选 → 优雅失败（不无限循环）"""

    class AlwaysFailVerifier(FakeVerifier):
        async def verify(self, action, before, after, text_check=False, popup_events=None):
            return VerificationResult(passed=False, failure_reason="始终失败")

    # 规则无法解析 → LLM 决策每次返回 CLICK；验证始终失败、无备选 → 单步即失败返回
    agent = _agent(result_verifier=AlwaysFailVerifier(),
                   retry_strategy=FakeRetry())
    result = await agent.execute_task(_task("无法用规则解析的意图 abc"))
    assert result.success is False
