"""集成测试 IT-4：跨应用焦点切换（docs/07 §5.2，P16）。

链路：记事本输入数字 → 复制（剪贴板往返断言）→ 切换到计算器 →
直输数字 → 读取结果区 → 切回记事本。
判定：切换次数 ≥2 且无焦点丢失异常；剪贴板往返成功；
计算器结果区 UIA 断言（不可达时按 B3 降级 skip，不阻断套件）。

运行方式：python -m pytest tests/integration/test_focus_switch.py -m integration -v
注意：真实窗口/键鼠为独占资源，串行执行（docs/09 §3.4）。
"""
from __future__ import annotations

import time

import pytest

from deskpilot.core.window_manager import WindowManager

pytestmark = pytest.mark.integration

CALC_PROCESS = "CalculatorApp.exe"


def _foreground() -> int:
    import win32gui

    return win32gui.GetForegroundWindow()


def _foreground_process() -> str:
    """前台窗口所属进程名（WinUI 应用 hwnd 层级可能多层，进程级断言更稳）"""
    try:
        import psutil
        import win32gui
        import win32process

        hwnd = win32gui.GetForegroundWindow()
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        return psutil.Process(pid).name()
    except Exception:
        return ""


def _focus_until(wm, hwnd: int, process_name: str, retries: int = 3) -> bool:
    """重试式聚焦：前台属于目标进程即视为成功（B3 抗干扰）"""
    from deskpilot.exceptions import FocusError

    for _ in range(retries):
        try:
            wm.ensure_focus(hwnd)
        except FocusError:
            pass
        if _foreground() == hwnd or _foreground_process().lower() == process_name.lower():
            return True
        time.sleep(0.5)
    return False


def _read_clipboard(timeout_s: float = 3.0) -> str:
    """读取剪贴板文本（重试抗锁定）"""
    import win32clipboard

    deadline = time.monotonic() + timeout_s
    last_err = ""
    while time.monotonic() < deadline:
        try:
            win32clipboard.OpenClipboard()
            try:
                data = win32clipboard.GetClipboardData(win32clipboard.CF_UNICODETEXT)
            finally:
                win32clipboard.CloseClipboard()
            return data
        except Exception as e:
            last_err = str(e)
            time.sleep(0.2)
    raise AssertionError(f"剪贴板读取失败: {last_err}")


def _read_calc_result(calc_hwnd: int, timeout_s: float = 6.0) -> str | None:
    """读取计算器结果区文本；UIA 不可达返回 None（调用方降级 skip）。

    优先 AutomationId=CalculatorResults（Win10/11 计算器标准结果区），
    兜底遍历 Text 控件取数字样名称。
    """
    import uiautomation as auto

    root = auto.ControlFromHandle(calc_hwnd)
    if root is None:
        return None
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            ctrl = root.Control(AutomationId="CalculatorResults", searchDepth=12)
            if ctrl.Exists(1, 0.2):
                name = (ctrl.Name or "").strip()
                if name:
                    return name
        except Exception:
            pass
        time.sleep(0.5)
    return None


def _focus_and_clear_notepad(np_hwnd: int) -> None:
    """聚焦记事本编辑区并清空（复用黄金链路口径，保证输入落在编辑区）"""
    import uiautomation as auto

    root = auto.ControlFromHandle(np_hwnd)
    if root is None:
        return
    for ct_name in ("Document", "Edit"):
        ct = getattr(auto.ControlType, f"{ct_name}Control", None)
        if ct is None:
            continue
        try:
            ctrl = root.Control(ControlType=ct, searchDepth=12)
            if ctrl.Exists(2, 0.2):
                ctrl.SetFocus()
                break
        except Exception:
            continue
    time.sleep(0.3)
    auto.SendKeys("{Ctrl}a")
    time.sleep(0.2)
    auto.SendKeys("{Delete}")
    time.sleep(0.3)


@pytest.mark.timeout(240)
def test_it4_cross_app_focus_switch():
    """IT-4：记事本 → 计算器 焦点切换 + 剪贴板往返"""
    import uiautomation as auto
    import win32gui

    # 环境降级（B3）：非交互会话无前台窗口，SetForegroundWindow 被系统拒绝
    # （ERROR_ACCESS_DENIED），焦点切换链路无法验证——按 B3 降级 skip，不阻断套件。
    if not win32gui.GetForegroundWindow():
        pytest.skip("无前台窗口（非交互会话，SetForegroundWindow 受限；B3 降级）")

    wm = WindowManager()
    launched: list[str] = []

    # ── 拉起/定位两个应用 ──
    np_hwnd = wm.find_window(process_name="notepad.exe")
    if not np_hwnd:
        np_hwnd = wm.launch_and_wait("notepad.exe", process_name="notepad.exe",
                                     title_pattern="*记事本*")
        launched.append("notepad")
    calc_hwnd = wm.find_window(process_name=CALC_PROCESS)
    if not calc_hwnd:
        try:
            calc_hwnd = wm.launch_and_wait("calc.exe", process_name=CALC_PROCESS,
                                           title_pattern="*计算器*")
            launched.append("calc")
        except Exception as e:
            pytest.skip(f"计算器拉起失败（环境降级 B3）: {e}")

    switches = 0
    try:
        # ── 切换 1：聚焦记事本并输入+复制（剪贴板往返断言）──
        assert _focus_until(wm, np_hwnd, "notepad.exe"), "记事本聚焦失败"
        switches += 1
        time.sleep(0.5)
        _focus_and_clear_notepad(np_hwnd)  # 保证输入落在编辑区（复用实例光标位置不确定）
        auto.SendKeys("12")
        time.sleep(0.3)
        auto.SendKeys("{Ctrl}a")
        time.sleep(0.2)
        auto.SendKeys("{Ctrl}c")
        time.sleep(0.5)
        clip = _read_clipboard()
        assert "12" in clip, f"剪贴板未含输入内容: {clip!r}"

        # ── 切换 2：聚焦计算器并直输数字（WinUI 计算器粘贴兼容性差，直输更稳）──
        assert _focus_until(wm, calc_hwnd, CALC_PROCESS), "计算器聚焦失败"
        switches += 1
        time.sleep(0.5)
        auto.SendKeys("{Esc}")  # 复位计算器状态
        time.sleep(0.3)
        auto.SendKeys("12")
        time.sleep(1.0)

        # ── 读取计算器结果（不可达 → B3 降级 skip）──
        result_text = _read_calc_result(calc_hwnd)
        if result_text is None:
            pytest.skip("计算器结果区 UIA 不可达（B3 降级：焦点/剪贴板链路已验证）")
        assert "12" in result_text.replace(",", ""), f"计算器未显示输入值: {result_text!r}"

        # ── 切换 3：切回记事本（验证往返无焦点丢失）──
        assert _focus_until(wm, np_hwnd, "notepad.exe"), "切回记事本失败"
        switches += 1
    finally:
        # 仅清理本测试拉起的应用
        import os

        for app in launched:
            proc = "notepad.exe" if app == "notepad" else CALC_PROCESS
            os.system(f"taskkill /F /IM {proc} >nul 2>&1")

    assert switches >= 2, f"切换次数不足: {switches}"
