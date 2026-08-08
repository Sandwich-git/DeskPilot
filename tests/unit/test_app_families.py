"""单测：profile/app_families.py 软件族识别 + 常识快捷键库（P0-2）。"""
from __future__ import annotations

from deskpilot.profile import app_families as af

# ── detect_family ───────────────────────────────────────────────────

def test_detect_family_notepad_is_editor():
    assert af.detect_family("notepad.exe") == af.EDITOR


def test_detect_family_browser_by_process():
    assert af.detect_family("msedge.exe") == af.BROWSER
    assert af.detect_family("chrome.exe") == af.BROWSER


def test_detect_family_chat_by_process():
    assert af.detect_family("WeChat.exe") == af.CHAT


def test_detect_family_office():
    assert af.detect_family("WINWORD.EXE") == af.OFFICE
    assert af.detect_family("EXCEL.EXE") == af.OFFICE


def test_detect_family_image_editor():
    assert af.detect_family("mspaint.exe") == af.IMAGE_EDITOR


def test_detect_family_by_window_class_or_title():
    # 进程名无命中时，窗口类/标题也可作为线索
    assert af.detect_family("", "Chrome_WidgetWin_1", "") == af.BROWSER
    assert af.detect_family("", "", "Mozilla Firefox") == af.BROWSER


def test_detect_family_unknown():
    assert af.detect_family("some_custom_app.exe") == af.UNKNOWN
    assert af.detect_family("", "", "") == af.UNKNOWN


# ── common_shortcuts_for ────────────────────────────────────────────

def test_common_shortcuts_editor_contains_save():
    keys = {k for k, _ in af.common_shortcuts_for(af.EDITOR)}
    assert "Ctrl+S" in keys
    assert "Ctrl+Shift+S" in keys


def test_common_shortcuts_unknown_family_empty():
    assert af.common_shortcuts_for(af.UNKNOWN) == []


def test_common_shortcuts_returns_copy():
    # 返回值是副本，外部修改不污染库
    lst = af.common_shortcuts_for(af.EDITOR)
    lst.clear()
    assert af.common_shortcuts_for(af.EDITOR)
