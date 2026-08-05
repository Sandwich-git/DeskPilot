"""PopupDetector：弹窗检测器（docs/10 §2.2）。

检测机制：执行后主动轮询（200ms 间隔，最多 3 次），比对目标进程顶层窗口基线，
识别新增可见顶层窗口作为候选弹窗。
检测范围：EnumWindows + PID 过滤（目标进程），排除基线窗口与视觉桥/IME/Tooltip。
分类：ERROR / CONFIRMATION / NOTIFICATION / FORM / UNKNOWN_MODAL。

超时防护：检测超时（默认 5s）记录 timeout 状态后继续主流程，绝不阻塞。
"""
from __future__ import annotations

import logging
import time
from typing import Callable, Optional

from deskpilot.core.popup_models import PopupBaseline, PopupType

logger = logging.getLogger(__name__)

# 排除的窗口类名特征（视觉桥/输入法/提示浮层，非真实对话框）
EXCLUDED_CLASS_TOKENS = ("SiteBridge", "PopupWindow", "Tooltip", "IME",
                         "EdgeUi", "XamlIsland", "Tooltips_Class32")

# 错误关键词（分类用，多语言）
ERROR_KEYWORDS = ("错误", "失败", "无法", "不能", "无效", "非法", "找不到",
                  "error", "fail", "cannot", "invalid", "illegal", "not found")
# 确认关键词
CONFIRM_KEYWORDS = ("是否", "确认", "替换", "覆盖", "确定要", "要继续",
                    "replace", "overwrite", "are you sure", "continue")
# 肯定按钮（用于确认框自动应答选择）
AFFIRM_BUTTONS = ("确定", "是", "重试", "替换", "继续", "保存",
                  "ok", "yes", "retry", "replace", "continue", "save")
# 否定按钮
NEGATE_BUTTONS = ("取消", "否", "放弃", "不保存",
                  "cancel", "no", "abort", "don't save")


def classify_dialog(title: str, window_class: str,
                    button_names: list[str], body: str) -> PopupType:
    """弹窗分类（纯函数，可离线单测）。

    优先级：错误关键词（标题+正文）> 确认特征 > 按钮集推断 > 未知模态。
    """
    title_l = (title or "").lower()
    body_l = (body or "").lower()
    buttons_l = [b.lower() for b in button_names]

    # ① 错误关键词命中（标题或正文）→ ERROR
    if any(kw in title_l or kw in body_l for kw in ERROR_KEYWORDS):
        return PopupType.ERROR

    # ② 确认关键词命中 → CONFIRMATION
    if any(kw in title_l or kw in body_l for kw in CONFIRM_KEYWORDS):
        return PopupType.CONFIRMATION

    # ③ 含输入控件标记（[EDIT]）→ FORM（有输入框即需填写，优先于按钮对判定）
    if "[EDIT]" in body:
        return PopupType.FORM

    # ④ 按钮集推断：有肯定+否定按钮对 → CONFIRMATION
    has_affirm = any(b in AFFIRM_BUTTONS for b in buttons_l)
    has_negate = any(b in NEGATE_BUTTONS for b in buttons_l)
    if has_affirm and has_negate:
        return PopupType.CONFIRMATION

    # ⑤ 仅有单一确定按钮的通知/提示 → NOTIFICATION
    if has_affirm and not has_negate:
        return PopupType.NOTIFICATION

    return PopupType.UNKNOWN_MODAL


class PopupDetector:
    """弹窗检测器（签名依据 docs/10 §2.2）"""

    def __init__(self,
                 poll_interval: float = 0.2,
                 max_polls: int = 3,
                 detect_timeout: float = 5.0,
                 enumerate_fn: Optional[Callable[[], list[tuple[int, str, str, int]]]] = None):
        """
        参数：
            poll_interval: 轮询间隔（秒），默认 0.2（200ms）
            max_polls: 最大轮询次数，默认 3
            detect_timeout: 检测总超时（秒），默认 5.0
            enumerate_fn: 可注入的枚举函数（单测用），返回 [(hwnd, title, class, pid)]
        """
        self.poll_interval = poll_interval
        self.max_polls = max_polls
        self.detect_timeout = detect_timeout
        self._enumerate_fn = enumerate_fn

    # ── 基线 ─────────────────────────────────────────────────────────

    def take_baseline(self, hwnd: int,
                      checkpoint_windows: Optional[list[dict]] = None) -> PopupBaseline:
        """取基线；可复用 CheckpointState.window_list（docs/04 集成点）"""
        pid = self._pid_of_hwnd(hwnd)
        if checkpoint_windows:
            hwnds = [w.get("hwnd", 0) for w in checkpoint_windows if w.get("hwnd")]
            return PopupBaseline(window_hwnds=hwnds, pid=pid)
        windows = self._enumerate_windows()
        hwnds = [h for (h, _t, _c, p) in windows if p == pid]
        return PopupBaseline(window_hwnds=hwnds, pid=pid)

    # ── 检测 ─────────────────────────────────────────────────────────

    def detect_new_windows(self, baseline: PopupBaseline) -> list[int]:
        """枚举同进程新增可见顶层窗口（排除基线与排除项）"""
        baseline_set = set(baseline.window_hwnds)
        new_hwnds = []
        for (h, title, cls, pid) in self._enumerate_windows():
            if pid != baseline.pid:
                continue
            if h in baseline_set:
                continue
            if any(tok in cls for tok in EXCLUDED_CLASS_TOKENS):
                continue
            new_hwnds.append(h)
        return new_hwnds

    def detect_after_action(self, baseline: PopupBaseline) -> tuple[list[int], str]:
        """执行后轮询检测新增弹窗（200ms 间隔，最多 3 次）。

        Returns: (新增弹窗 hwnd 列表, 状态)  状态: "found"/"none"/"timeout"
        超时防护：累计超过 detect_timeout 记录 timeout 并返回（不阻塞主流程）。
        """
        start = time.monotonic()
        for _ in range(self.max_polls):
            if time.monotonic() - start > self.detect_timeout:
                return [], "timeout"
            new = self.detect_new_windows(baseline)
            if new:
                return new, "found"
            time.sleep(self.poll_interval)
        # 末轮后再查一次（覆盖最后一轮间隔内出现的弹窗）
        new = self.detect_new_windows(baseline)
        if new:
            return new, "found"
        if time.monotonic() - start > self.detect_timeout:
            return [], "timeout"
        return [], "none"

    # ── 枚举与进程 ───────────────────────────────────────────────────

    def _enumerate_windows(self) -> list[tuple[int, str, str, int]]:
        """枚举可见顶层窗口 [(hwnd, title, class, pid)]；可注入覆盖（单测）"""
        if self._enumerate_fn is not None:
            return self._enumerate_fn()
        return self._enumerate_windows_win32()

    @staticmethod
    def _enumerate_windows_win32() -> list[tuple[int, str, str, int]]:
        try:  # pragma: no cover - 依赖真实系统
            import win32gui
            import win32process

            results: list[tuple[int, str, str, int]] = []

            def cb(hwnd: int, _extra) -> bool:
                if win32gui.IsWindowVisible(hwnd):
                    try:
                        title = win32gui.GetWindowText(hwnd)
                        cls = win32gui.GetClassName(hwnd)
                        _, pid = win32process.GetWindowThreadProcessId(hwnd)
                        results.append((hwnd, title, cls, pid))
                    except Exception:
                        pass
                return True

            win32gui.EnumWindows(cb, None)
            return results
        except Exception:
            return []

    @staticmethod
    def _pid_of_hwnd(hwnd: int) -> int:
        try:  # pragma: no cover - 依赖真实系统
            import win32process

            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            return pid
        except Exception:
            return 0
