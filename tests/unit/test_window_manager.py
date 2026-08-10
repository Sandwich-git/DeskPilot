"""单测：core/window_manager.py 三键匹配（功能点 a，不依赖 Win32）。

用 enumerate_fn 注入假窗口列表，验证进程名/标题/类名三级匹配与优先级。
"""
from __future__ import annotations

import pytest

from deskpilot.core.window_manager import WindowManager
from deskpilot.exceptions import AppLaunchError


@pytest.fixture
def wm(fake_window_factory):
    windows = [
        fake_window_factory(hwnd=10, title="无标题 - 记事本", class_name="ApplicationFrameWindow",
                            process_name="notepad.exe"),
        fake_window_factory(hwnd=20, title="sales.xlsx - Excel", class_name="XLMAIN",
                            process_name="EXCEL.EXE"),
        fake_window_factory(hwnd=30, title="D:\\tmp - 文件资源管理器", class_name="CabinetWClass",
                            process_name="explorer.exe"),
    ]
    return WindowManager(enumerate_fn=lambda: windows)


def test_match_by_process_name(wm):
    assert wm.find_window(process_name="notepad.exe") == 10


def test_match_process_name_case_insensitive(wm):
    assert wm.find_window(process_name="NOTEPAD.EXE") == 10
    assert wm.find_window(process_name="excel.exe") == 20


def test_match_by_title_pattern_wildcard(wm):
    assert wm.find_window(title_pattern="* - 记事本") == 10
    assert wm.find_window(title_pattern="*.xlsx - Excel") == 20


def test_match_by_title_substring(wm):
    assert wm.find_window(title_pattern="记事本") == 10


def test_match_by_window_class(wm):
    assert wm.find_window(window_class="XLMAIN") == 20


def test_process_name_priority_over_title(wm, fake_window_factory):
    # 同时给进程名和标题，进程名优先
    assert wm.find_window(process_name="explorer.exe", title_pattern="*记事本*") == 30


def test_no_match_returns_none(wm):
    assert wm.find_window(process_name="nonexistent.exe") is None
    assert wm.find_window(title_pattern="不存在的窗口") is None


def test_app_name_used_as_process_key(wm):
    # app_name 作为进程名兜底（黄金链路：target_app 提取）
    assert wm.find_window(app_name="notepad.exe") == 10


def test_find_all_returns_multiple(fake_window_factory):
    windows = [
        fake_window_factory(hwnd=1, title="a - 记事本", process_name="notepad.exe"),
        fake_window_factory(hwnd=2, title="b - 记事本", process_name="notepad.exe"),
    ]
    wm = WindowManager(enumerate_fn=lambda: windows)
    assert len(wm.find_all(process_name="notepad.exe")) == 2


def test_launch_and_wait_timeout():
    # command 立即返回但窗口永不出现 → 超时抛 AppLaunchError
    wm = WindowManager(enumerate_fn=lambda: [], launch_timeout=0.6)
    with pytest.raises(AppLaunchError):
        wm.launch_and_wait("echo done", process_name="never_appears.exe")


def test_best_candidate_prefers_main_window(fake_window_factory):
    # 同进程多窗口（主窗口 + 附属教学提示窗）→ 按面积取主窗口
    main = fake_window_factory(hwnd=1, title="Readme - Notepad", process_name="notepad.exe")
    main.rect = (0, 0, 800, 600)
    tip = fake_window_factory(hwnd=2, title="PrivacyTeachingTip", process_name="notepad.exe")
    tip.rect = (10, 10, 310, 110)
    wm = WindowManager(enumerate_fn=lambda: [tip, main])  # 附属窗在前也不影响
    assert wm.find_window(process_name="notepad.exe") == 1


def test_best_candidate_title_match_beats_area(fake_window_factory):
    # 标题匹配优先于面积
    big = fake_window_factory(hwnd=1, title="无关窗口", process_name="app.exe")
    big.rect = (0, 0, 2000, 1500)
    small = fake_window_factory(hwnd=2, title="a - 记事本", process_name="app.exe")
    small.rect = (0, 0, 100, 100)
    wm = WindowManager(enumerate_fn=lambda: [big, small])
    assert wm.find_window(process_name="app.exe", title_pattern="*记事本*") == 2


# ── v1.9 .exe 后缀无关匹配（UWP 应用进程名兼容）──


def test_process_name_exe_suffix_match(fake_window_factory):
    """CalculatorApp.exe 应匹配 psutil 返回的 CalculatorApp（无后缀）"""
    win = fake_window_factory(
        hwnd=100, title="计算器", class_name="ApplicationFrameWindow",
        process_name="CalculatorApp")  # 无 .exe 后缀
    wm = WindowManager(enumerate_fn=lambda: [win])
    assert wm.find_window(process_name="CalculatorApp.exe") == 100


def test_process_name_exe_suffix_match_reverse(fake_window_factory):
    """进程名带 .exe 后缀的窗口应匹配不带后缀的查找键"""
    win = fake_window_factory(
        hwnd=200, title="计算器", class_name="ApplicationFrameWindow",
        process_name="CalculatorApp.exe")
    wm = WindowManager(enumerate_fn=lambda: [win])
    # 不带后缀的查找也应命中
    assert wm.find_window(process_name="CalculatorApp") == 200


def test_exe_suffix_no_false_positive(fake_window_factory):
    """后缀无关匹配不应误匹配不同进程"""
    win = fake_window_factory(
        hwnd=300, title="其他应用", class_name="OtherApp",
        process_name="OtherApp")
    wm = WindowManager(enumerate_fn=lambda: [win])
    assert wm.find_window(process_name="CalculatorApp.exe") is None
