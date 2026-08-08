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


# ── P0-4：Alt 助记符链 ───────────────────────────────────────────────

def _mnemonic_profile():
    return SoftwareProfile(
        app_name="Legacy",
        process_name="legacy.exe",   # 未知族，排除常识兜底干扰
        menu_structure=[
            MenuPath(path=["工具", "导入配置"], shortcut=None, mnemonics=["T", "I"]),
            MenuPath(path=["工具", "导出"], shortcut=None, mnemonics=["T"]),  # 层级不齐
        ],
    )


async def test_plan_mnemonic_chain_after_menu():
    # 菜单路径失败被排除后（retry 场景），助记符链接管：Alt+T → I
    planner = PathPlanner(ProfileConsumer(_mnemonic_profile()))
    path = await planner.plan_path("导入配置", exclude={"menu"})
    assert path.method == "mnemonic_chain"
    assert len(path.steps) == 1
    assert path.steps[0].type == ActionType.PRESS_SHORTCUT
    assert path.steps[0].params["keys_seq"] == ["Alt+T", "I"]


async def test_plan_menu_beats_mnemonic():
    # 菜单名可匹配时，菜单路径优先级高于助记符链（同源数据，UIA 路径更精确）
    planner = PathPlanner(ProfileConsumer(_mnemonic_profile()))
    path = await planner.plan_path("导入配置")
    assert path.method == "menu"


async def test_plan_mnemonic_skips_inconsistent_levels():
    # 助记符层级不齐的条目不参与推理 → 排除菜单后回到空路径
    profile = _mnemonic_profile()
    profile.menu_structure = [profile.menu_structure[1]]
    planner = PathPlanner(ProfileConsumer(profile))
    path = await planner.plan_path("导出", exclude={"menu"})
    assert path.method == ""


async def test_plan_shortcut_beats_mnemonic():
    # 快捷键优先级高于助记符链
    profile = _mnemonic_profile()
    profile.known_shortcuts = [Shortcut(key="Ctrl+I", action="导入配置")]
    planner = PathPlanner(ProfileConsumer(profile))
    path = await planner.plan_path("导入配置")
    assert path.method == "shortcut"
    assert path.shortcut == "Ctrl+I"


async def test_plan_exclude_mnemonic():
    planner = PathPlanner(ProfileConsumer(_mnemonic_profile()))
    path = await planner.plan_path("导入配置", exclude={"menu", "mnemonic"})
    assert path.method == ""


# ── P0-2：常识快捷键兜底 ───────────────────────────────────────────

async def test_plan_common_shortcut_last_resort():
    # 空 Profile + 已知族（notepad → editor）→ 常识兜底 Ctrl+S
    profile = SoftwareProfile(app_name="Notepad", process_name="notepad.exe")
    planner = PathPlanner(ProfileConsumer(profile))
    path = await planner.plan_path("保存")
    assert path.method == "common_shortcut"
    assert path.shortcut == "Ctrl+S"
    assert path.steps[0].params["source"] == "common_knowledge"


async def test_plan_common_shortcut_uses_profile_family_field():
    # app_family 字段优先于进程名推断
    profile = SoftwareProfile(app_name="X", process_name="weird.exe",
                              app_family="browser")
    planner = PathPlanner(ProfileConsumer(profile))
    path = await planner.plan_path("刷新")
    assert path.method == "common_shortcut"
    assert path.shortcut in ("F5", "Ctrl+R")


async def test_plan_common_shortcut_unknown_family_empty():
    profile = SoftwareProfile(app_name="X", process_name="weird.exe")
    planner = PathPlanner(ProfileConsumer(profile))
    path = await planner.plan_path("保存")
    assert path.method == ""


# ── plan_semantic_fallback（阶段 C 语义键鼠兜底链）─────────────────

def test_plan_semantic_fallback_prefers_profile_shortcut():
    path = _planner().plan_semantic_fallback("保存")
    assert path.method == "shortcut"
    assert path.shortcut == "Ctrl+S"


def test_plan_semantic_fallback_to_common():
    profile = SoftwareProfile(app_name="Notepad", process_name="notepad.exe")
    planner = PathPlanner(ProfileConsumer(profile))
    path = planner.plan_semantic_fallback("撤销")
    assert path.method == "common_shortcut"
    assert path.shortcut == "Ctrl+Z"


def test_plan_semantic_fallback_empty_for_unknown():
    profile = SoftwareProfile(app_name="X", process_name="weird.exe")
    planner = PathPlanner(ProfileConsumer(profile))
    path = planner.plan_semantic_fallback("完全无关xyz")
    assert path.steps == []


# ── 开关回退：关闭语义通道后行为与改造前一致 ─────────────────────

async def test_semantic_channels_disabled_falls_back(monkeypatch):
    from deskpilot.profile import planner as planner_mod

    monkeypatch.setattr(planner_mod.PathPlanner, "_semantic_channels_enabled",
                        lambda self: False)
    profile = SoftwareProfile(app_name="Notepad", process_name="notepad.exe")
    planner = PathPlanner(ProfileConsumer(profile))
    path = await planner.plan_path("保存")
    assert path.method == ""  # 常识兜底被关闭，回到改造前的空路径行为
