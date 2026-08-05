"""单测：PopupDetector 检测逻辑（注入枚举函数，docs/10 §2.2）。

覆盖：新增窗口检测、PID 过滤、排除项过滤、基线复用、轮询超时机制。
"""
from __future__ import annotations

import time

from deskpilot.core.popup_detector import PopupDetector
from deskpilot.core.popup_models import PopupBaseline

NOTEPAD_PID = 1234
OTHER_PID = 9999


def _win(hwnd, title, cls, pid):
    return (hwnd, title, cls, pid)


def test_detect_new_window_same_pid():
    # 基线只有主窗口；新增一个同进程 #32770 → 检出
    baseline_windows = [_win(100, "无标题 - 记事本", "Notepad", NOTEPAD_PID)]
    current = baseline_windows + [_win(200, "错误", "#32770", NOTEPAD_PID)]
    detector = PopupDetector(enumerate_fn=lambda: current)
    baseline = detector.take_baseline(100, checkpoint_windows=None)
    # 手动构造基线（注入枚举返回 current，但基线只应含 pid 匹配的主窗口）
    baseline = PopupBaseline(window_hwnds=[100], pid=NOTEPAD_PID)
    new = detector.detect_new_windows(baseline)
    assert new == [200]


def test_filter_other_pid():
    # 新增窗口属于其他进程 → 不检出
    baseline = PopupBaseline(window_hwnds=[100], pid=NOTEPAD_PID)
    current = [_win(100, "记事本", "Notepad", NOTEPAD_PID),
               _win(300, "其他应用弹窗", "#32770", OTHER_PID)]
    detector = PopupDetector(enumerate_fn=lambda: current)
    assert detector.detect_new_windows(baseline) == []


def test_filter_excluded_class_tokens():
    # SiteBridge/Tooltip 等视觉桥/浮层被排除
    baseline = PopupBaseline(window_hwnds=[100], pid=NOTEPAD_PID)
    current = [_win(100, "记事本", "Notepad", NOTEPAD_PID),
               _win(400, "", "Windows.UI.Content.PopupWindowSiteBridge", NOTEPAD_PID),
               _win(401, "", "Tooltips_Class32", NOTEPAD_PID)]
    detector = PopupDetector(enumerate_fn=lambda: current)
    assert detector.detect_new_windows(baseline) == []


def test_baseline_from_checkpoint_windows():
    # 复用 CheckpointState.window_list 作基线
    checkpoint_windows = [{"hwnd": 100}, {"hwnd": 101}]
    detector = PopupDetector(enumerate_fn=lambda: [])
    baseline = detector.take_baseline(100, checkpoint_windows=checkpoint_windows)
    assert set(baseline.window_hwnds) == {100, 101}


def test_detect_after_action_found_immediately():
    # 首次轮询即发现弹窗 → 立即返回 found
    baseline = PopupBaseline(window_hwnds=[100], pid=NOTEPAD_PID)
    current = [_win(100, "记事本", "Notepad", NOTEPAD_PID),
               _win(500, "错误", "#32770", NOTEPAD_PID)]
    detector = PopupDetector(poll_interval=0.01, max_polls=3,
                             enumerate_fn=lambda: current)
    t0 = time.monotonic()
    hwnds, status = detector.detect_after_action(baseline)
    elapsed = time.monotonic() - t0
    assert status == "found" and hwnds == [500]
    assert elapsed < 0.5  # 首轮即命中，不应等待全部轮询


def test_detect_after_action_none_after_polls():
    # 始终无弹窗 → 轮询 max_polls 后返回 none
    baseline = PopupBaseline(window_hwnds=[100], pid=NOTEPAD_PID)
    current = [_win(100, "记事本", "Notepad", NOTEPAD_PID)]
    detector = PopupDetector(poll_interval=0.01, max_polls=3,
                             enumerate_fn=lambda: current)
    hwnds, status = detector.detect_after_action(baseline)
    assert status == "none" and hwnds == []


def test_detect_after_action_appears_on_second_poll():
    # 第一轮无弹窗，第二轮出现 → found（模拟弹窗延迟出现）
    baseline = PopupBaseline(window_hwnds=[100], pid=NOTEPAD_PID)
    calls = {"n": 0}

    def enum():
        calls["n"] += 1
        wins = [_win(100, "记事本", "Notepad", NOTEPAD_PID)]
        if calls["n"] >= 2:
            wins.append(_win(600, "错误", "#32770", NOTEPAD_PID))
        return wins

    detector = PopupDetector(poll_interval=0.02, max_polls=3, enumerate_fn=enum)
    hwnds, status = detector.detect_after_action(baseline)
    assert status == "found" and hwnds == [600]


def test_detect_timeout_returns_timeout_status():
    # detect_timeout 极小 → 记录 timeout 状态且不阻塞
    baseline = PopupBaseline(window_hwnds=[100], pid=NOTEPAD_PID)
    current = [_win(100, "记事本", "Notepad", NOTEPAD_PID)]
    detector = PopupDetector(poll_interval=0.05, max_polls=100,
                             detect_timeout=0.01, enumerate_fn=lambda: current)
    t0 = time.monotonic()
    hwnds, status = detector.detect_after_action(baseline)
    elapsed = time.monotonic() - t0
    assert status == "timeout"
    assert elapsed < 1.0  # 超时防护生效，不无限阻塞
