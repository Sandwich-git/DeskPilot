"""单测：profile/retry.py 失败重试与备选路径切换（docs/02 §6.4）。

覆盖：同动作重试、快捷键→菜单→直点 切换、预算耗尽、方法循环防护。
"""
from __future__ import annotations

from deskpilot.models import Action, ActionType, Observation, VerificationResult
from deskpilot.profile.consumer import ProfileConsumer
from deskpilot.profile.models import MenuPath, Shortcut, SoftwareProfile, UIAElement
from deskpilot.profile.planner import PathPlanner
from deskpilot.profile.retry import RetryStrategy

_FAIL = VerificationResult(passed=False, failure_reason="验证未通过")
_OBS = Observation()


def _planner():
    profile = SoftwareProfile(
        app_name="Notepad",
        menu_structure=[
            MenuPath(path=["文件", "保存"], shortcut="Ctrl+S"),
            MenuPath(path=["编辑", "替换"]),
        ],
        known_shortcuts=[Shortcut(key="Ctrl+S", action="保存")],
        interactive_elements=[UIAElement(name="替换", control_type="MenuItem")],
    )
    return PathPlanner(ProfileConsumer(profile))


def _shortcut_action(intent="保存"):
    return Action(type=ActionType.PRESS_SHORTCUT, shortcut="Ctrl+S", target=intent)


# ── 第 1 次失败：同动作重试 ─────────────────────────────────────────

async def test_first_failure_retries_same_action():
    strategy = RetryStrategy(planner=_planner())
    action = _shortcut_action()
    alt = await strategy.handle_failure(action, None, _FAIL, _OBS)
    assert alt is not None
    assert alt.type == ActionType.PRESS_SHORTCUT
    assert alt.shortcut == "Ctrl+S"


# ── 第 2 次失败：切换备选路径（shortcut → menu）────────────────────

async def test_second_failure_switches_to_menu():
    strategy = RetryStrategy(planner=_planner())
    action = _shortcut_action()
    await strategy.handle_failure(action, None, _FAIL, _OBS)   # 第 1 次：同动作
    alt = await strategy.handle_failure(action, None, _FAIL, _OBS)
    assert alt is not None
    assert alt.type == ActionType.CLICK_MENU
    assert alt.source_path == ["文件", "保存"]


# ── 菜单失败 → 直点 ─────────────────────────────────────────────────

async def test_menu_failure_switches_to_direct_click():
    strategy = RetryStrategy(planner=_planner())
    menu_action = Action(type=ActionType.CLICK_MENU, target="替换",
                         source_path=["编辑", "替换"])
    await strategy.handle_failure(menu_action, None, _FAIL, _OBS)
    alt = await strategy.handle_failure(menu_action, None, _FAIL, _OBS)
    assert alt is not None
    assert alt.type == ActionType.CLICK
    assert alt.target_element_name == "替换"


# ── 预算耗尽 → None ─────────────────────────────────────────────────

async def test_budget_exhausted_returns_none():
    strategy = RetryStrategy(planner=_planner(), retry_max=2)
    action = _shortcut_action()
    assert await strategy.handle_failure(action, None, _FAIL, _OBS) is not None
    assert await strategy.handle_failure(action, None, _FAIL, _OBS) is not None
    assert await strategy.handle_failure(action, None, _FAIL, _OBS) is None


# ── 无 planner → 只有同动作重试 ────────────────────────────────────

async def test_no_planner_only_same_action_retry():
    strategy = RetryStrategy(planner=None)
    action = _shortcut_action()
    assert await strategy.handle_failure(action, None, _FAIL, _OBS) is not None
    assert await strategy.handle_failure(action, None, _FAIL, _OBS) is None


# ── reset 清零 ──────────────────────────────────────────────────────

async def test_reset_restarts_budget():
    strategy = RetryStrategy(planner=None, retry_max=1)
    action = _shortcut_action()
    assert await strategy.handle_failure(action, None, _FAIL, _OBS) is not None
    assert await strategy.handle_failure(action, None, _FAIL, _OBS) is None
    strategy.reset()
    assert await strategy.handle_failure(action, None, _FAIL, _OBS) is not None


# ── 意图隔离：不同意图独立计数 ──────────────────────────────────────

async def test_intents_isolated():
    strategy = RetryStrategy(planner=None, retry_max=1)
    a1 = _shortcut_action("保存")
    a2 = _shortcut_action("另存为")
    assert await strategy.handle_failure(a1, None, _FAIL, _OBS) is not None
    # a2 独立预算，不受 a1 影响
    assert await strategy.handle_failure(a2, None, _FAIL, _OBS) is not None
    assert await strategy.handle_failure(a1, None, _FAIL, _OBS) is None
