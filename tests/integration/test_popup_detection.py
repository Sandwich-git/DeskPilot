"""集成测试：真实 Win32 错误弹窗 → 检测 → 提取 → 回传（docs/10）。

触发源说明：Win11 新记事本的「另存为」为 WinUI 弹层（EnumWindows 不可见，
属 docs/10 WinUI 盲区），无法稳定触发 Win32 MessageBox。故本集成测试用
ctypes MessageBoxW 触发真实 Win32 #32770 错误弹窗（与记事本非法文件名错误
同类），验证检测 + 提取 + 分类 + 回传全链路。WinUI 盲区降级已在
test_dialog_extractor.py 单测覆盖。
"""
from __future__ import annotations

import ctypes
import os
import threading
import time

import pytest
import win32con
import win32gui

from deskpilot.core.dialog_extractor import DialogExtractor
from deskpilot.core.popup_detector import PopupDetector
from deskpilot.core.popup_models import PopupBaseline, PopupType

pytestmark = pytest.mark.integration

ERROR_BODY = '文件名不能包含以下字符: \\ / : * ? " < > |'
DIALOG_TITLE = "另存为"


@pytest.fixture()
def error_messagebox():
    """后台线程触发真实 Win32 错误 MessageBox，测试结束自动关闭。"""
    holder = {"hwnd": None}

    def _show():
        # MB_ICONERROR=0x10，阻塞直到关闭；hwnd 记录到 holder
        holder["hwnd"] = ctypes.windll.user32.MessageBoxW(
            0, ERROR_BODY, DIALOG_TITLE, 0x10)

    t = threading.Thread(target=_show, daemon=True)
    t.start()
    # 等待 MessageBox 出现（按标题过滤，避免命中其他用例残留弹窗）
    deadline = time.monotonic() + 5
    hwnd = None
    while time.monotonic() < deadline:
        hwnd = _find_messagebox(DIALOG_TITLE)
        if hwnd:
            break
        time.sleep(0.1)
    holder["hwnd"] = hwnd
    yield hwnd
    # 清理：关闭 MessageBox，并等待窗口真正销毁（WM_CLOSE 为异步投递，
    # 防残留串扰后续用例）
    if holder.get("hwnd"):
        try:
            win32gui.PostMessage(holder["hwnd"], win32con.WM_CLOSE, 0, 0)
        except Exception:
            pass
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            try:
                if not win32gui.IsWindow(holder["hwnd"]):
                    break
            except Exception:
                break
            time.sleep(0.05)


def _find_messagebox(title: str | None = None):
    """查找本进程触发的 #32770 MessageBox（可限定标题排除残留）"""
    pid_self = os.getpid()
    found = []

    def cb(h, _):
        if win32gui.IsWindowVisible(h) and win32gui.GetClassName(h) == "#32770":
            if title is not None and win32gui.GetWindowText(h) != title:
                return True
            try:
                import win32process

                _, pid = win32process.GetWindowThreadProcessId(h)
                if pid == pid_self:
                    found.append(h)
            except Exception:
                pass
        return True

    win32gui.EnumWindows(cb, None)
    return found[0] if found else None


@pytest.mark.timeout(60)
def test_detect_real_error_messagebox(error_messagebox):
    """检测真实 Win32 错误弹窗（PID 过滤 + 基线比对）"""
    hwnd = error_messagebox
    assert hwnd, "MessageBox 未出现"

    detector = PopupDetector()
    # 基线：本进程在弹窗出现前的窗口（此处用空基线模拟"弹窗为新增"）
    baseline = PopupBaseline(window_hwnds=[], pid=os.getpid())
    new = detector.detect_new_windows(baseline)
    assert hwnd in new, f"应检出 MessageBox {hwnd}，实际 {new}"


@pytest.mark.timeout(60)
def test_extract_and_classify_real_error_messagebox(error_messagebox):
    """提取真实弹窗的标题/正文/按钮并分类为 ERROR"""
    hwnd = error_messagebox
    assert hwnd, "MessageBox 未出现"

    extractor = DialogExtractor()
    result = extractor.parse(hwnd, process_name="python",
                             window_title=DIALOG_TITLE, window_class="#32770")

    assert result.ui_accessible is True, "Win32 MessageBox UIA 应可达"
    assert result.popup_type == PopupType.ERROR
    assert result.title == DIALOG_TITLE
    # 正文含错误文本（关键验证：错误信息成功提取）
    assert "文件名不能包含" in result.body or "不能包含" in result.body
    # 按钮含 确定/OK
    button_names = [b.name for b in result.buttons]
    assert any(n in ("确定", "OK", "Ok") for n in button_names), button_names


@pytest.mark.timeout(90)
def test_full_pipeline_detect_extract_report(error_messagebox):
    """全链路：检测 → 提取 → 分类 → 结构化回传（PopupEvent 数据）"""
    hwnd = error_messagebox
    assert hwnd, "MessageBox 未出现"

    detector = PopupDetector()
    extractor = DialogExtractor()
    baseline = PopupBaseline(window_hwnds=[], pid=os.getpid())

    # 检测
    new_hwnds = detector.detect_new_windows(baseline)
    assert hwnd in new_hwnds

    # 提取 + 分类
    dialog = extractor.parse(hwnd, window_title=DIALOG_TITLE, window_class="#32770")
    assert dialog.popup_type == PopupType.ERROR

    # 结构化回传：错误正文可作为 failure_reason（供 verifier/重规划消费）
    from deskpilot.profile.verifier import ResultVerifier

    body = ResultVerifier._popup_error_body(
        [{"dialog": dialog.model_dump(mode="json")}])
    assert body is not None
    assert "文件名不能包含" in body or "不能包含" in body
