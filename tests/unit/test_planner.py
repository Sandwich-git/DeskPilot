"""单测：profile/planner.py 路径推理（快捷键优先 → 菜单 → 直点 → 降级）。

M2 核心验收：给定记事本 Profile +「保存」意图 → press_shortcut("Ctrl+S")。
"""
from __future__ import annotations

from deskpilot.models import ActionType
from deskpilot.profile.consumer import ProfileConsumer
from deskpilot.profile.models import MenuPath, Shortcut, SoftwareProfile, UIAElement
from deskpilot.profile.planner import PathPlanner


def _notepad_profile():
    return SoftwareProfile(
        app_name="Notepad",
        process_name="notepad.exe",
        menu_structure=[
            MenuPath(path=["文件", "保存"], shortcut="Ctrl+S"),
            MenuPath(path=["文件", "另存为"], shortcut="Ctrl+Shift+S"),
            MenuPath(path=["编辑", "替换"], shortcut=None),
        ],
        known_shortcuts=[
            Shortcut(key="Ctrl+S", action="保存"),
            Shortcut(key="Ctrl+Shift+S", action="另存为"),
        ],
        interactive_elements=[
            UIAElement(name="替换", control_type="MenuItem"),
            UIAElement(name="关于", control_type="MenuItem"),
        ],
    )


def _planner():
    return PathPlanner(ProfileConsumer(_notepad_profile()))


# ── M2 核心验收：快捷键优先 ─────────────────────────────────────────

async def test_plan_save_returns_ctrl_s():
    path = await _planner().plan_path("保存")
    assert path.method == "shortcut"
    assert path.shortcut == "Ctrl+S"
    assert path.steps[0].type == ActionType.PRESS_SHORTCUT
    assert path.steps[0].shortcut == "Ctrl+S"


async def test_plan_save_as_prefers_specific_match():
    # 「另存为」意图必须匹配 Ctrl+Shift+S 而非被「保存」抢先
    path = await _planner().plan_path("另存为")
    assert path.method == "shortcut"
    assert path.shortcut == "Ctrl+Shift+S"


async def test_plan_shortcut_sync():
    planner = _planner()
    assert planner.plan_shortcut_sync("保存") == "Ctrl+S"
    assert planner.plan_shortcut_sync("另存为") == "Ctrl+Shift+S"
    assert planner.plan_shortcut_sync("不存在的功能") is None
    assert planner.plan_shortcut_sync("") is None


# ── 菜单路径回退 ────────────────────────────────────────────────────

async def test_plan_menu_fallback():
    # 「替换」菜单无快捷键但有同名元素… 先走菜单路径
    path = await _planner().plan_path("替换")
    assert path.method == "menu"
    assert path.steps[0].type == ActionType.CLICK_MENU
    assert path.steps[0].source_path == ["编辑", "替换"]


# ── 直接点击回退 ────────────────────────────────────────────────────

async def test_plan_direct_click_fallback():
    # 「关于」无快捷键无菜单路径记录，但有同名元素 → 直接点击
    profile = _notepad_profile()
    profile.menu_structure = []  # 清除菜单避免干扰
    planner = PathPlanner(ProfileConsumer(profile))
    path = await planner.plan_path("关于")
    assert path.method == "direct_click"
    assert path.steps[0].type == ActionType.CLICK
    assert path.steps[0].target_element_name == "关于"


# ── 完全无法推理 → 空路径降级 ──────────────────────────────────────

async def test_plan_no_match_returns_empty():
    path = await _planner().plan_path("完全无关意图xyz")
    assert path.method == ""
    assert path.steps == []


async def test_plan_intent_with_context_still_matches():
    # 意图带上下文（任务描述片段）仍可模糊匹配
    path = await _planner().plan_path("保存文件")
    assert path.method == "shortcut"
    assert path.shortcut == "Ctrl+S"
