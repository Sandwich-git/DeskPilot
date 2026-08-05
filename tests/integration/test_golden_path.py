"""集成测试：M1 黄金链路（真实记事本；docs/08 Day 5 验收）。

运行方式：python -m pytest tests/integration -m integration -v
注意：真实窗口/键鼠为独占资源，串行执行（docs/09 §3.4）。
"""
from __future__ import annotations

import asyncio

import pytest

from deskpilot.agents.manager import build_default_manager
from deskpilot.core.window_manager import WindowManager

pytestmark = pytest.mark.integration

TASK_TEXT = "Hello DeskPilot"


def _read_text_value(hwnd: int) -> str:
    """读取记事本文本区内容（兼容 Win11 Document 控件与传统 Edit 控件）"""
    import uiautomation as auto

    root = auto.ControlFromHandle(hwnd)
    if root is None:
        return ""

    # Win11 记事本：文本区是 Document 控件，用 TextPattern 读取
    for ct_name in ("Document", "Edit"):
        ct = getattr(auto.ControlType, f"{ct_name}Control", None)
        if ct is None:
            continue
        try:
            ctrl = root.Control(ControlType=ct, searchDepth=12)
            if not ctrl.Exists(2, 0.2):  # 惰性搜索必须 Exists 验证
                continue
        except Exception:
            continue
        # 首选 TextPattern（Document）
        try:
            tp = ctrl.GetPattern(auto.PatternId.TextPattern)
            if tp is not None:
                return tp.DocumentRange.GetText(-1) or ""
        except Exception:
            pass
        # 次选 ValuePattern（Edit）
        try:
            vp = ctrl.GetPattern(auto.PatternId.ValuePattern)
            if vp is not None:
                return vp.GetValue() or ""
        except Exception:
            pass
        # 兜底 LegacyIAccessible
        try:
            la = ctrl.GetPattern(auto.PatternId.LegacyIAccessiblePattern)
            if la is not None:
                return la.GetValue() or ""
        except Exception:
            pass
    return ""


def _clear_document(hwnd: int) -> None:
    """清空当前文档（Ctrl+A 全选 + Delete），保证输入产生可靠像素变化。

    说明：共享记事本会被多次测试填充，追加输入可能落在视口外导致像素无变化；
    清空后输入可保证变化可见、验证可靠。仅影响当前活动标签页。
    """
    import time

    import uiautomation as auto

    try:
        import win32gui

        win32gui.SetForegroundWindow(hwnd)
    except Exception:
        pass
    root = auto.ControlFromHandle(hwnd)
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


@pytest.mark.timeout(180)
def test_m1_notepad_type_hello():
    """M1：`deskpilot run "在记事本中输入 Hello DeskPilot"` 等价链路"""
    wm = WindowManager()
    pre_hwnd = wm.find_window(process_name="notepad.exe")
    launched_pid = None

    hwnd = pre_hwnd
    if not hwnd:
        hwnd = wm.launch_and_wait("notepad.exe", process_name="notepad.exe",
                                  title_pattern="*记事本*")
        # 仅当测试拉起了记事本才在结束时清理（避免误关用户已打开的实例）
        try:
            import win32process

            _, launched_pid = win32process.GetWindowThreadProcessId(hwnd)
        except Exception:
            pass

    try:
        _clear_document(hwnd)  # 清空文档，保证输入变化可见、验证可靠
        manager = build_default_manager()
        result = asyncio.run(manager.handle_task(f"在记事本中输入 {TASK_TEXT}"))

        assert result.success, f"任务失败: {result.error}"
        assert result.total_steps >= 1
        # 决策路径应为规则（Profile 存在时为 rule+profile，无 Profile 时为 rule）
        first_action = result.history[0].action
        assert "rule" in first_action.get("decided_by", "")
        assert first_action.get("type") == "type_text"

        # 机器判定：文本区内容包含目标文本（兼容 Document/Edit）
        hwnd_now = wm.find_window(process_name="notepad.exe")
        value = _read_text_value(hwnd_now)
        assert TASK_TEXT in value, f"文本区内容不含目标文本: {value!r}"
    finally:
        if launched_pid is not None:
            import os

            os.system(f"taskkill /F /PID {launched_pid} >nul 2>&1")
