"""单测：弹窗分类 classify_dialog（纯函数，docs/10 §2.2）。"""
from __future__ import annotations

from deskpilot.core.popup_detector import classify_dialog
from deskpilot.core.popup_models import PopupType


def test_error_by_body_keyword():
    t = classify_dialog("另存为", "#32770", ["确定"],
                        "文件名不能包含以下字符: \\ / : * ? \" < > |")
    assert t == PopupType.ERROR


def test_error_by_title_keyword():
    assert classify_dialog("错误", "#32770", ["确定"], "") == PopupType.ERROR
    assert classify_dialog("Error", "#32770", ["OK"], "") == PopupType.ERROR


def test_confirmation_by_keyword():
    t = classify_dialog("确认另存为", "#32770", ["是", "否"], "文件已存在，是否替换？")
    assert t == PopupType.CONFIRMATION


def test_confirmation_by_button_pair():
    # 无关键词但肯定+否定按钮对 → CONFIRMATION
    t = classify_dialog("提示", "#32770", ["确定", "取消"], "继续操作")
    # body 含"继续"命中 CONFIRM_KEYWORDS，仍为 CONFIRMATION
    assert t == PopupType.CONFIRMATION


def test_notification_single_affirm():
    t = classify_dialog("提示", "#32770", ["确定"], "操作已完成")
    # "完成"非错误/确认关键词，仅单一确定按钮 → NOTIFICATION
    assert t == PopupType.NOTIFICATION


def test_form_marker():
    t = classify_dialog("输入", "#32770", ["确定", "取消"], "请输入名称 [EDIT]")
    assert t == PopupType.FORM


def test_unknown_modal():
    t = classify_dialog("", "SomeClass", [], "")
    assert t == PopupType.UNKNOWN_MODAL


def test_error_priority_over_confirmation():
    # 同时含错误与确认关键词，错误优先
    t = classify_dialog("错误", "#32770", ["是", "否"], "是否要删除？操作失败")
    assert t == PopupType.ERROR
