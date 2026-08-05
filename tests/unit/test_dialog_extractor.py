"""单测：DialogExtractor 提取与降级（docs/10 §2.3）。

UIA 不可达/树为空 → 窗口标题+类名粗分类降级（ui_accessible=False）。
使用无效 hwnd 触发降级路径，无需真实窗口。
"""
from __future__ import annotations

from deskpilot.core.dialog_extractor import DialogExtractor, _strip_accel_suffix
from deskpilot.core.popup_models import PopupType

INVALID_HWND = 999999999  # 无效句柄 → ControlFromHandle 返回 None → 降级


def test_ui_unreachable_error_coarse_classify():
    # UIA 不可达 + 标题含错误关键词 → 粗分类 ERROR，ui_accessible=False
    ext = DialogExtractor()
    result = ext.parse(INVALID_HWND, process_name="notepad.exe",
                       window_title="错误", window_class="#32770")
    assert result.popup_type == PopupType.ERROR
    assert result.title == "错误"
    assert result.ui_accessible is False


def test_ui_unreachable_confirmation_coarse_classify():
    ext = DialogExtractor()
    result = ext.parse(INVALID_HWND, window_title="确认替换", window_class="#32770")
    assert result.popup_type == PopupType.CONFIRMATION
    assert result.ui_accessible is False


def test_ui_unreachable_unknown():
    ext = DialogExtractor()
    result = ext.parse(INVALID_HWND, window_title="", window_class="SomeClass")
    assert result.popup_type == PopupType.UNKNOWN_MODAL
    assert result.ui_accessible is False


def test_result_fields_populated():
    ext = DialogExtractor()
    result = ext.parse(INVALID_HWND, process_name="notepad.exe",
                       window_title="错误", window_class="#32770")
    assert result.hwnd == INVALID_HWND
    assert result.window_class == "#32770"
    assert result.process_name == "notepad.exe"


def test_strip_accel_suffix_variants():
    # Win32 加速键后缀剔除（含全角括号与裸 &）
    assert _strip_accel_suffix("确定(&O)") == "确定"
    assert _strip_accel_suffix("保存（&S）") == "保存"
    assert _strip_accel_suffix("否(&N)") == "否"
    assert _strip_accel_suffix("确定") == "确定"
    assert _strip_accel_suffix("") == ""
