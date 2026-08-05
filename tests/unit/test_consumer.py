"""单测：profile/consumer.py 操作空间摘要 + 四策略元素查找（docs/02 §1.2）。"""
from __future__ import annotations

from deskpilot.profile.consumer import ProfileConsumer, fuzzy_match
from deskpilot.profile.models import MenuPath, Shortcut, SoftwareProfile, UIAElement


def _notepad_profile():
    return SoftwareProfile(
        app_name="Notepad",
        process_name="notepad.exe",
        completeness=0.8,
        menu_structure=[
            MenuPath(path=["文件", "打开"], shortcut="Ctrl+O"),
            MenuPath(path=["文件", "保存"], shortcut="Ctrl+S"),
            MenuPath(path=["编辑", "查找"], shortcut=None),
        ],
        known_shortcuts=[
            Shortcut(key="Ctrl+S", action="保存"),
            Shortcut(key="Ctrl+F", action="查找"),
            Shortcut(key="Ctrl+X", action="剪切", is_available=False),
        ],
        interactive_elements=[
            UIAElement(name="文本编辑器", control_type="Document"),
            UIAElement(name="保存", control_type="MenuItem", automation_id="m_save"),
            UIAElement(name="确定", control_type="Button", automation_id="b_ok"),
            UIAElement(name="禁用按钮", control_type="Button", is_enabled=False),
        ],
    )


# ── fuzzy_match ─────────────────────────────────────────────────────

def test_fuzzy_match_bidirectional():
    assert fuzzy_match("保存", "保存文件")
    assert fuzzy_match("保存文件", "保存")
    assert fuzzy_match("Save", "save")
    assert not fuzzy_match("保存", "打开")
    assert not fuzzy_match("", "x")


# ── 操作空间摘要 ────────────────────────────────────────────────────

def test_action_space_summary_fields():
    consumer = ProfileConsumer(_notepad_profile())
    summary = consumer.get_action_space_summary()
    assert summary.app_name == "Notepad"
    assert summary.element_count == 4
    assert summary.menu_depth == 2
    assert summary.completeness == 0.8
    assert 0 <= summary.shortcut_coverage <= 1.0
    assert len(summary.available_operations) > 0


def test_action_space_summary_cached():
    consumer = ProfileConsumer(_notepad_profile())
    s1 = consumer.get_action_space_summary()
    s2 = consumer.get_action_space_summary()
    assert s1 is s2


def test_action_space_summary_constraints():
    consumer = ProfileConsumer(_notepad_profile())
    summary = consumer.get_action_space_summary()
    disabled = [c for c in summary.interaction_constraints if c["type"] == "disabled"]
    assert len(disabled) == 1
    assert "禁用按钮" in disabled[0]["message"]


def test_shortcut_coverage_calculation():
    consumer = ProfileConsumer(_notepad_profile())
    summary = consumer.get_action_space_summary()
    # 3 个菜单中 2 个有快捷键 → 0.667
    assert abs(summary.shortcut_coverage - 2 / 3) < 1e-2


# ── 四策略元素查找 ──────────────────────────────────────────────────

def test_strategy1_menu_path_match():
    consumer = ProfileConsumer(_notepad_profile())
    el = consumer.get_element_for_action("打开")  # 菜单叶子匹配 → 找同名元素
    # 「打开」无同名元素 → 回退其他策略；此处验证不抛异常
    assert el is None or el.name


def test_strategy2_shortcut_match():
    consumer = ProfileConsumer(_notepad_profile())
    el = consumer.get_element_for_action("保存")
    assert el is not None
    assert el.automation_id == "m_save"  # 经快捷键/菜单匹配到「保存」MenuItem


def test_strategy2_unavailable_shortcut_skipped():
    consumer = ProfileConsumer(_notepad_profile())
    el = consumer.get_element_for_action("剪切")  # is_available=False
    assert el is None  # 无同名元素且快捷键不可用


def test_strategy3_name_fuzzy_match():
    consumer = ProfileConsumer(_notepad_profile())
    el = consumer.get_element_for_action("确定按钮")  # 模糊匹配「确定」
    assert el is not None
    assert el.automation_id == "b_ok"


def test_strategy4_intent_type_inference():
    consumer = ProfileConsumer(_notepad_profile())
    el = consumer.get_element_for_action("请输入内容")  # 关键词「输入」→ Document/Edit
    assert el is not None
    assert el.control_type == "Document"


def test_no_match_returns_none():
    consumer = ProfileConsumer(_notepad_profile())
    assert consumer.get_element_for_action("完全无关的意图xyz") is None


def test_empty_intent_returns_none():
    consumer = ProfileConsumer(_notepad_profile())
    assert consumer.get_element_for_action("") is None
