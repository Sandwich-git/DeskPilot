"""集成测试：常见弹窗/对话框场景端到端管线（docs/10 §2）。

场景矩阵（确定性触发、稳定复现）：
1. 覆盖确认框（CONFIRMATION）：目标已存在 →「是否替换」→ 自动应答肯定按钮
2. 磁盘路径不存在（ERROR）：另存为目录不存在 →「位置不可用」→ 升级上报
3. 只读/权限受限（ERROR）：目标无写入权限 →「拒绝访问」→ 升级上报
4. 文件被占用（ERROR）：目标被独占打开 →「文件正在使用」→ 升级上报

触发方式说明：Win11 新记事本「另存为」及错误提示为 WinUI 弹层（无独立
HWND、EnumWindows 不可见，属 docs/10 WinUI 盲区），无法稳定触发 Win32
MessageBox。故各场景用 ctypes MessageBoxW 触发真实 Win32 #32770 弹窗
（正文采用真实 Windows 系统弹窗措辞），走完整管线：
PopupDetector.detect_after_action（docs/10 默认 200ms×3 轮询）→
DialogExtractor.extract → PopupEvent → verifier 错误信号 →
PopupRecoveryPlanner 恢复/上报。记事本原生触发用例标注 skip 并附降级说明。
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
from deskpilot.core.popup_models import PopupBaseline, PopupEvent, PopupType
from deskpilot.core.popup_recovery import PopupRecoveryPlanner
from deskpilot.models import Action, ActionType, Observation
from deskpilot.profile.verifier import ResultVerifier

pytestmark = pytest.mark.integration

# ── 场景文案（对齐真实 Windows 系统弹窗措辞）────────────────────────
MB_ICONERROR = 0x10
MB_ICONQUESTION = 0x20
MB_YESNO = 0x04

SCN_CONFIRM = {
    "title": "确认另存为",
    "body": "D:\\demo\\notes.txt 已存在。\n要替换它吗？",
    "flags": MB_YESNO | MB_ICONQUESTION,
}
SCN_PATH_INVALID = {
    "title": "另存为",
    "body": "位置不可用。无法保存到 D:\\not_exist\\sub，该目录不存在。",
    "flags": MB_ICONERROR,  # MB_OK（默认 0）+ 错误图标
}
SCN_READ_ONLY = {
    "title": "另存为",
    "body": "拒绝访问。无法保存 D:\\readonly\\notes.txt，目标位置写入权限不足。",
    "flags": MB_ICONERROR,
}
SCN_FILE_BUSY = {
    "title": "另存为",
    "body": "文件正在被另一个程序使用，进程无法访问该文件。",
    "flags": MB_ICONERROR,
}


# ── 通用 MessageBox fixture ─────────────────────────────────────────

@pytest.fixture()
def messagebox_factory():
    """按需触发真实 Win32 MessageBox；测试结束统一关闭，无状态泄漏。"""
    holders: list[dict] = []

    def spawn(title: str, body: str, flags: int):
        holder = {"hwnd": None}

        def _show():
            ctypes.windll.user32.MessageBoxW(0, body, title, flags)

        threading.Thread(target=_show, daemon=True).start()
        # 等待弹窗出现（最多 5s；按标题过滤，避免命中残留弹窗）
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            hwnd = _find_messagebox(title)
            if hwnd:
                holder["hwnd"] = hwnd
                break
            time.sleep(0.1)
        holders.append(holder)
        return holder["hwnd"]

    yield spawn
    # 清理：关闭本用例触发的所有 MessageBox，并等待窗口真正销毁，
    # 防止残留串扰下一个用例（WM_CLOSE 为异步投递）
    for holder in holders:
        hwnd = holder.get("hwnd")
        if not hwnd:
            continue
        try:
            win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
        except Exception:
            pass
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            try:
                if not win32gui.IsWindow(hwnd):
                    break
            except Exception:
                break
            time.sleep(0.05)


def _find_messagebox(title: str | None = None):
    """查找本进程触发的可见 #32770 弹窗（PID 过滤；可限定标题排除残留）"""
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


# ── 管线辅助（docs/10 默认超时：200ms×3 轮询）──────────────────────

def _run_detect_extract(scn: dict, hwnd):
    """检测 → 提取 → 分类 → PopupEvent。Pass：检出且分类正确由调用方断言。"""
    assert hwnd, "MessageBox 未出现"
    detector = PopupDetector(poll_interval=0.2, max_polls=3)  # docs/10 默认
    extractor = DialogExtractor()

    baseline = PopupBaseline(window_hwnds=[], pid=os.getpid())
    new_hwnds, status = detector.detect_after_action(baseline)
    assert status == "found", f"200ms×3 轮询内应检出弹窗，状态={status}"
    assert hwnd in new_hwnds, f"应检出 MessageBox {hwnd}，实际 {new_hwnds}"

    dialog = extractor.parse(hwnd, process_name="notepad.exe",
                             window_title=scn["title"], window_class="#32770")
    event = PopupEvent(dialog=dialog,
                       trigger_action={"type": "click", "target": "保存"}, step=1)
    return dialog, event


async def _verify_with_popup(events_dump: list[dict]):
    """verifier 消费弹窗事件，返回 VerificationResult"""
    verifier = ResultVerifier()
    action = Action(type=ActionType.PRESS_SHORTCUT, shortcut="Ctrl+S",
                    target="另存为")
    pre = Observation(layer="L1", elements=[{"name": "edit"}])
    post = Observation(layer="L1", elements=[{"name": "edit"}])
    return await verifier.verify(action, pre, post, popup_events=events_dump)


# ── 场景 1：覆盖确认框（CONFIRMATION → 自动应答）────────────────────

@pytest.mark.timeout(90)
async def test_overwrite_confirmation_auto_answer(messagebox_factory):
    """Pass 判定：检出 CONFIRMATION，按钮含 是/否，verifier 不误报错误，
    PopupRecoveryPlanner 给出 confirm 策略且选中肯定按钮，事件标记自动应答。"""
    hwnd = messagebox_factory(**SCN_CONFIRM)
    dialog, event = _run_detect_extract(SCN_CONFIRM, hwnd)

    # 提取 + 分类
    assert dialog.ui_accessible is True, "Win32 MessageBox UIA 应可达"
    assert dialog.popup_type == PopupType.CONFIRMATION
    names = [b.name for b in dialog.buttons]
    assert any("是" in n or n.lower() == "yes" for n in names), names
    assert any("否" in n or n.lower() == "no" for n in names), names
    assert "已存在" in dialog.body and "替换" in dialog.body

    # verifier：确认框非错误 → 不触发错误信号失败
    events_dump = [event.model_dump(mode="json")]
    vresult = await _verify_with_popup(events_dump)
    err_check = next(c for c in vresult.checks if c["signal"] == "no_error_dialog")
    assert "popup_body" not in err_check, "确认框不应被判为错误弹窗"

    # 恢复规划：肯定按钮自动应答（是/替换/确定/保存）
    planner = PopupRecoveryPlanner()
    plan = planner.plan_recovery(dialog, actions=[])
    assert plan is not None and plan.strategy == "confirm"
    assert plan.popup_response_button, "应选中肯定按钮"
    assert "否" not in plan.popup_response_button

    # 事件闭环：operator 应答后标记（模拟 operator 侧写回）
    event.handled = True
    event.handling = "auto_confirmed"
    event.recovery_hint = plan.description
    assert event.handling == "auto_confirmed"


# ── 场景 2-4 通用错误管线断言 ────────────────────────────────────────

async def _assert_error_pipeline(scn: dict, messagebox_factory, body_keywords: tuple[str, ...]):
    """错误场景全链路 Pass 判定：
    ERROR 分类 → verifier 信号失败且 failure_reason 含正文 → planner escalate。"""
    hwnd = messagebox_factory(scn["title"], scn["body"], scn["flags"])
    dialog, event = _run_detect_extract(scn, hwnd)

    assert dialog.ui_accessible is True
    assert dialog.popup_type == PopupType.ERROR, (
        f"应分类为 ERROR，实际 {dialog.popup_type}（body={dialog.body!r}）")
    # 换行归一化比对（UIA 可能合并多行文本且换行符为 \r\n）
    body_norm = dialog.body.replace("\r", "").replace("\n", "")
    assert any(kw in body_norm for kw in body_keywords), dialog.body

    # verifier：错误弹窗 → 信号失败，正文作为 failure_reason 回传
    vresult = await _verify_with_popup([event.model_dump(mode="json")])
    assert vresult.passed is False, "错误弹窗应导致验证失败"
    assert any(kw in (vresult.failure_reason or "") for kw in body_keywords)

    # 恢复规划：未识别错误 → escalate 上报（各文案不含文件名非法/已存在特征）
    planner = PopupRecoveryPlanner()
    plan = planner.plan_recovery(dialog, actions=[])
    assert plan is not None and plan.strategy == "escalate"
    assert "升级人工" in plan.description

    event.handled = True
    event.handling = "escalated"
    event.recovery_hint = plan.description
    return event


@pytest.mark.timeout(90)
async def test_invalid_path_error_escalated(messagebox_factory):
    """磁盘路径不存在：正文含「位置不可用/无法保存/不存在」"""
    await _assert_error_pipeline(
        SCN_PATH_INVALID, messagebox_factory,
        body_keywords=("位置不可用", "无法保存", "不存在"))


@pytest.mark.timeout(90)
async def test_readonly_permission_error_escalated(messagebox_factory):
    """只读/权限受限：正文含「拒绝访问/权限不足」"""
    await _assert_error_pipeline(
        SCN_READ_ONLY, messagebox_factory,
        body_keywords=("拒绝访问", "权限不足"))


@pytest.mark.timeout(90)
async def test_file_busy_error_escalated(messagebox_factory):
    """文件被占用：正文含「正在被另一个程序使用/无法访问」"""
    await _assert_error_pipeline(
        SCN_FILE_BUSY, messagebox_factory,
        body_keywords=("另一个程序", "无法访问"))


# ── 记事本原生触发（WinUI 盲区，skip + 降级说明）────────────────────

@pytest.mark.skip(
    reason="Win11 新记事本「另存为→文件已存在→替换确认」为 WinUI 弹层：无独立 HWND、"
           "EnumWindows 不可见、UIA 树不可达（docs/10 WinUI 盲区），无法稳定触发与定位，"
           "RuleDecider/PathPlanner 无可操作的确定性 UIA 目标。"
           "降级方案：本文件 test_overwrite_confirmation_auto_answer 用 ctypes MessageBoxW "
           "触发同类 Win32 #32770 确认框覆盖全管线；UIA 不可达降级分类路径由 "
           "tests/unit/test_dialog_extractor.py 覆盖。")
@pytest.mark.timeout(120)
def test_notepad_native_overwrite_confirm():
    """占位：记事本原生「是否替换」触发（当前 WinUI 盲区不可行）"""


@pytest.mark.skip(
    reason="Win11 新记事本路径无效/权限/占用错误提示均为 WinUI 弹层（docs/10 盲区），"
           "且另存为路径输入框为 WinUI 控件，键鼠注入无法稳定定向输入非法路径，"
           "无法构造确定性复现。降级方案：本文件 test_invalid_path_error_escalated / "
           "test_readonly_permission_error_escalated / test_file_busy_error_escalated "
           "用真实 Win32 MessageBox（系统同款文案）覆盖检测→提取→回传→恢复全链路。")
@pytest.mark.timeout(120)
def test_notepad_native_path_and_permission_errors():
    """占位：记事本原生路径/权限/占用错误触发（当前 WinUI 盲区不可行）"""
