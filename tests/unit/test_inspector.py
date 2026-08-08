"""单测：agents/inspector.py 纯逻辑部分（菜单名清理/快捷键解析/title_pattern/completeness）。

真实 UIA 探查在 tests/integration 覆盖；此处仅测可离线验证的逻辑。
"""
from __future__ import annotations

from deskpilot.agents.inspector import InspectorAgent
from deskpilot.profile.models import MenuPath, UIAElement

# ── 菜单名清理 ───────────────────────────────────────────────────────

def test_clean_menu_name_strips_accelerator_suffix():
    assert InspectorAgent.clean_menu_name("保存(Ctrl+S)") == "保存"
    assert InspectorAgent.clean_menu_name("打开（Ctrl+O）") == "打开"
    assert InspectorAgent.clean_menu_name("撤销\tCtrl+Z") == "撤销"


def test_clean_menu_name_plain():
    assert InspectorAgent.clean_menu_name("文件") == "文件"
    assert InspectorAgent.clean_menu_name("") == ""
    assert InspectorAgent.clean_menu_name(None) == ""


# ── 快捷键解析 ───────────────────────────────────────────────────────

def test_parse_shortcut_basic():
    assert InspectorAgent.parse_shortcut("Ctrl+S") == "Ctrl+S"
    assert InspectorAgent.parse_shortcut("ctrl+shift+s") == "Ctrl+Shift+S"
    assert InspectorAgent.parse_shortcut("Ctrl + O") == "Ctrl+O"


def test_parse_shortcut_from_menu_name():
    assert InspectorAgent.parse_shortcut_from_name("另存为(Ctrl+Shift+S)") == "Ctrl+Shift+S"
    assert InspectorAgent.parse_shortcut_from_name("打开\tCtrl+O") == "Ctrl+O"
    assert InspectorAgent.parse_shortcut_from_name("无快捷键的菜单") is None


def test_parse_shortcut_function_keys():
    assert InspectorAgent.parse_shortcut("F5") is None  # 单 F5 非组合键
    assert InspectorAgent.parse_shortcut("Ctrl+F5") == "Ctrl+F5"


def test_normalize_shortcut_none():
    assert InspectorAgent.normalize_shortcut("") is None
    assert InspectorAgent.normalize_shortcut(None) is None


# ── title_pattern 生成（C06）────────────────────────────────────────

def test_build_title_pattern_filename_wildcard():
    assert InspectorAgent.build_title_pattern("Readme.txt - Notepad") == "* - Notepad"


def test_build_title_pattern_number_wildcard():
    p = InspectorAgent.build_title_pattern("文档 123 - 编辑器")
    assert "123" not in p and "*" in p


def test_build_title_pattern_static_kept():
    assert InspectorAgent.build_title_pattern("无标题 - 记事本") == "无标题 - 记事本"


def test_build_title_pattern_empty():
    assert InspectorAgent.build_title_pattern("") == "*"


# ── completeness 评分（C08）─────────────────────────────────────────

def test_compute_completeness_full():
    # 10 菜单 + 5 快捷键 + 30 元素 → 满分
    assert InspectorAgent.compute_completeness(10, 5, 30) == 1.0


def test_compute_completeness_zero():
    assert InspectorAgent.compute_completeness(0, 0, 0) == 0.0


def test_compute_completeness_partial():
    score = InspectorAgent.compute_completeness(5, 0, 15)
    assert 0 < score < 1.0
    # 0.4×0.5 + 0 + 0.3×0.5 = 0.35
    assert abs(score - 0.35) < 1e-6


# ── 应用名派生 ──────────────────────────────────────────────────────

def test_derive_app_name():
    assert InspectorAgent._derive_app_name("notepad.exe", "无标题 - 记事本") == "Notepad"
    assert InspectorAgent._derive_app_name("", "某窗口") == "某窗口"


# ── 快捷键提取（合并多来源 + 去重）─────────────────────────────────

def test_extract_shortcuts_merges_sources():
    inspector = InspectorAgent()
    elements = [
        UIAElement(name="保存", control_type="Button", accelerator_key="Ctrl+S"),
        UIAElement(name="无快捷键", control_type="Button"),
    ]
    menus = [
        MenuPath(path=["文件", "保存"], shortcut="Ctrl+S"),        # 与元素重复
        MenuPath(path=["文件", "另存为"], shortcut="Ctrl+Shift+S"),
        MenuPath(path=["编辑", "撤销"], shortcut=None),
    ]
    shortcuts = inspector._extract_shortcuts(elements, menus)
    keys = {s.key: s.action for s in shortcuts}
    assert keys.get("Ctrl+S") == "保存"
    assert keys.get("Ctrl+Shift+S") == "另存为"
    assert len(shortcuts) == 2  # 去重后仅 2 个


# ── P0-4：助记符采集 ────────────────────────────────────────────────

class _FakeControl:
    """模拟 UIA 控件（仅 AccessKey/Name 两个属性）"""

    def __init__(self, access_key="", name=""):
        self.AccessKey = access_key
        self.Name = name


def test_mnemonic_of_access_key_plain():
    assert InspectorAgent._mnemonic_of(_FakeControl(access_key="F")) == "F"


def test_mnemonic_of_access_key_with_alt_prefix():
    assert InspectorAgent._mnemonic_of(_FakeControl(access_key="Alt+F")) == "F"


def test_mnemonic_of_falls_back_to_ampersand_name():
    assert InspectorAgent._mnemonic_of(_FakeControl(name="&File")) == "F"
    assert InspectorAgent._mnemonic_of(_FakeControl(name="文件(&F)")) == "F"


def test_mnemonic_of_missing_returns_empty():
    # 中文菜单无拉丁助记符属正常情况 → 空串（上层置 mnemonics=None）
    assert InspectorAgent._mnemonic_of(_FakeControl(name="文件")) == ""


def test_clean_menu_name_strips_ampersand():
    assert InspectorAgent.clean_menu_name("&文件") == "文件"
    assert InspectorAgent.clean_menu_name("文件(&F)") == "文件"

