"""inspector v1.6 增强探查单测（PTrade 完整探查方案）。

覆盖 5 项增强：滚动探查、右键菜单探查、对话框探查、多状态探查、辅助窗口探查。
所有底层 UIA/Win32 操作通过 monkeypatch mock，纯逻辑验证。
"""
import pytest

from deskpilot.agents.inspector import InspectorAgent
from deskpilot.profile.models import (
    ContextMenuItem,
    DialogElement,
    SoftwareProfile,
    StateVariant,
    UIAElement,
)


def _el(name, ct, x, y, w=40, h=20, tag=""):
    return UIAElement(name=name, control_type=ct, bounding_rect=(x, y, w, h),
                      semantic_tag=tag)


# ── 数据模型验证 ──────────────────────────────────────────────────


def test_context_menu_item_model():
    """ContextMenuItem 模型字段完整性"""
    mi = ContextMenuItem(label="重命名", shortcut="F2",
                         path=["文件列表", "重命名"],
                         trigger_element="文件列表")
    assert mi.label == "重命名"
    assert mi.shortcut == "F2"
    assert mi.path == ["文件列表", "重命名"]
    assert mi.trigger_element == "文件列表"


def test_state_variant_model():
    """StateVariant 模型字段完整性"""
    sv = StateVariant(state_name="研究页-编辑器打开",
                      page_context="研究页",
                      new_element_names=["保存", "运行", "调试"],
                      element_count=25)
    assert sv.state_name == "研究页-编辑器打开"
    assert len(sv.new_element_names) == 3
    assert sv.element_count == 25


def test_dialog_element_model():
    """DialogElement 模型字段完整性"""
    de = DialogElement(dialog_title="导入策略",
                       element_name="确定",
                       control_type="Button",
                       bounding_rect=(100, 200, 80, 30),
                       trigger_button="导入")
    assert de.dialog_title == "导入策略"
    assert de.trigger_button == "导入"


def test_software_profile_v16_fields():
    """SoftwareProfile v1.6 新增字段默认值"""
    p = SoftwareProfile(app_name="Test", process_name="test.exe")
    assert p.context_menus == []
    assert p.state_variants == []
    assert p.dialog_elements == []
    assert p.scroll_explored is False
    assert p.context_menu_explored is False
    assert p.dialog_explored is False
    assert p.auxiliary_inspected is False


# ── 滚动探查 ────────────────────────────────────────────────────


def test_scroll_explore_disabled_by_default(monkeypatch):
    """scroll_explore 默认关闭（配置开关守护）"""
    from deskpilot.config import get_settings
    settings = get_settings()
    settings.scroll_explore_enabled = False
    insp = InspectorAgent()
    els, done = insp._scroll_explore(999999, [])
    assert els == []
    assert done is False


def test_scroll_explore_config_enabled(monkeypatch):
    """scroll_explore 配置开启后进入探查路径"""
    from deskpilot.config import get_settings
    settings = get_settings()
    settings.scroll_explore_enabled = True
    settings.scroll_explore_steps = 2
    insp = InspectorAgent()
    # mock _window_alive 返回 False → 提前退出
    monkeypatch.setattr(InspectorAgent, "_window_alive",
                        staticmethod(lambda hwnd: False))
    els, done = insp._scroll_explore(999999, [])
    assert done is False  # 窗口不存活 → 不执行


# ── 右键菜单探查 ─────────────────────────────────────────────────


def test_context_menu_explore_disabled_by_default():
    """context_menu_explore 默认关闭"""
    from deskpilot.config import get_settings
    settings = get_settings()
    settings.context_menu_explore_enabled = False
    insp = InspectorAgent()
    menus, done = insp._context_menu_explore(999999, [])
    assert menus == []
    assert done is False


def test_context_menu_explore_no_candidates():
    """context_menu_explore 无候选元素 → 跳过"""
    from deskpilot.config import get_settings
    settings = get_settings()
    settings.context_menu_explore_enabled = True
    insp = InspectorAgent()
    monkeypatch_obj = pytest.MonkeyPatch()
    monkeypatch_obj.setattr(InspectorAgent, "_window_alive",
                            staticmethod(lambda hwnd: True))
    # 空元素列表 → 无候选
    menus, done = insp._context_menu_explore(999999, [])
    assert menus == []
    assert done is False


# ── 对话框探查 ──────────────────────────────────────────────────


def test_dialog_explore_disabled_by_default():
    """dialog_explore 默认关闭"""
    from deskpilot.config import get_settings
    settings = get_settings()
    settings.dialog_explore_enabled = False
    insp = InspectorAgent()
    els, done = insp._dialog_explore(999999, [])
    assert els == []
    assert done is False


def test_dialog_explore_no_dialog_buttons():
    """dialog_explore 无对话框触发按钮 → 跳过"""
    from deskpilot.config import get_settings
    settings = get_settings()
    settings.dialog_explore_enabled = True
    insp = InspectorAgent()
    pytest.MonkeyPatch().setattr(
        InspectorAgent, "_window_alive",
        staticmethod(lambda hwnd: True))
    # 元素名不含对话框关键词 → 无候选
    elements = [_el("工具栏按钮", "Button", 100, 50)]
    els, done = insp._dialog_explore(999999, elements)
    assert els == []
    assert done is False


def test_dialog_explore_with_dialog_keywords():
    """dialog_explore 识别含对话框关键词的按钮"""
    from deskpilot.config import get_settings
    settings = get_settings()
    settings.dialog_explore_enabled = True
    insp = InspectorAgent()
    mp = pytest.MonkeyPatch()
    mp.setattr(InspectorAgent, "_window_alive",
               staticmethod(lambda hwnd: True))
    # 含"设置"关键词的按钮应被选为候选
    elements = [_el("系统设置", "Button", 100, 50)]
    # pid=0 → _process_window_set 返回空集 → 无新窗口 → 无对话框元素
    mp.setattr(InspectorAgent, "_process_id_of",
               staticmethod(lambda hwnd: 0))
    els, done = insp._dialog_explore(999999, elements)
    # 有候选按钮 → done=True，但 pid=0 无法检测弹窗 → 元素为空
    assert done is True
    assert els == []


# ── 多状态探查 ──────────────────────────────────────────────────


def test_multi_state_inspect_disabled_by_default():
    """multi_state_inspect 默认关闭"""
    from deskpilot.config import get_settings
    settings = get_settings()
    settings.multi_state_inspect_enabled = False
    insp = InspectorAgent()
    variants = insp._multi_state_inspect(999999, [])
    assert variants == []


# ── 辅助窗口探查 ────────────────────────────────────────────────


def test_auxiliary_window_inspect_disabled_by_default():
    """auxiliary_window_inspect 默认关闭"""
    from deskpilot.config import get_settings
    settings = get_settings()
    settings.auxiliary_window_inspect_enabled = False
    insp = InspectorAgent()
    els, done = insp._auxiliary_window_inspect(999999, [])
    assert els == []
    assert done is False


def test_auxiliary_window_inspect_empty_aux():
    """auxiliary_window_inspect 无辅助窗口 → 跳过"""
    from deskpilot.config import get_settings
    settings = get_settings()
    settings.auxiliary_window_inspect_enabled = True
    insp = InspectorAgent()
    els, done = insp._auxiliary_window_inspect(999999, [])
    assert els == []
    assert done is False


# ── _run_enhanced_inspections 编排 ──────────────────────────────


async def test_run_enhanced_all_disabled():
    """所有增强关闭时 _run_enhanced_inspections 不修改 profile"""
    from deskpilot.config import get_settings
    settings = get_settings()
    settings.scroll_explore_enabled = False
    settings.context_menu_explore_enabled = False
    settings.dialog_explore_enabled = False
    settings.multi_state_inspect_enabled = False
    settings.auxiliary_window_inspect_enabled = False

    insp = InspectorAgent()
    p = SoftwareProfile(app_name="T", process_name="t.exe")
    base_els = [_el("btn1", "Button", 10, 10)]
    await insp._run_enhanced_inspections(999999, p, base_els, [], False)
    assert p.scroll_explored is False
    assert p.context_menu_explored is False
    assert p.dialog_explored is False
    assert p.auxiliary_inspected is False
    assert len(p.context_menus) == 0
    assert len(p.state_variants) == 0
    assert len(p.dialog_elements) == 0


# ── 向后兼容 ──────────────────────────────────────────────────


def test_legacy_profile_load_without_v16_fields():
    """旧 Profile（无 v1.6 字段）加载不报错，取默认值"""
    data = {
        "app_name": "Old",
        "process_name": "old.exe",
        "schema_version": "1.3",
        # 无 context_menus / state_variants / dialog_elements 等字段
    }
    p = SoftwareProfile.model_validate(data)
    assert p.context_menus == []
    assert p.state_variants == []
    assert p.dialog_elements == []
    assert p.scroll_explored is False
    assert p.context_menu_explored is False
    assert p.dialog_explored is False
    assert p.auxiliary_inspected is False
