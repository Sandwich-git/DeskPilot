"""DialogExtractor：弹窗内容提取器（docs/10 §2.3 DialogParser）。

从弹窗 UIA 树提取标题、正文、按钮列表，输出结构化 DialogResult。
降级方案：
- UIA 树为空 → 通过窗口标题 + 类名做粗分类（title/class coarse classify）
- UIA 完全不可达（WinUI 弹层）→ ui_accessible=False，上报 UNKNOWN_MODAL
"""
from __future__ import annotations

import logging
import re

from deskpilot.core.popup_detector import classify_dialog
from deskpilot.core.popup_models import ButtonInfo, DialogResult, PopupType

logger = logging.getLogger(__name__)

# 正文文本控件类型（归一化后，去 Control 后缀）
_TEXT_CONTROL_TYPES = ("Text", "Document", "Edit")
_MAX_DEPTH = 8
_MAX_NODES = 200

# Win32 加速键后缀："确定(&O)" / "保存（&S）"
_ACCEL_PAREN_RE = re.compile(r"\s*[（(]&?\w[)）]\s*$")


def _strip_accel_suffix(name: str) -> str:
    """去除 Win32 按钮名加速键标记后缀，与 uia_scanner 口径一致"""
    cleaned = _ACCEL_PAREN_RE.sub("", name or "")
    cleaned = cleaned.replace("&", "").strip()
    return cleaned or (name or "")


class DialogExtractor:
    """弹窗内容提取器（签名依据 docs/10 §2.3 DialogParser）"""

    def __init__(self, max_depth: int = _MAX_DEPTH, max_nodes: int = _MAX_NODES):
        self.max_depth = max_depth
        self.max_nodes = max_nodes

    def parse(self, hwnd: int, process_name: str = "",
              window_title: str = "", window_class: str = "") -> DialogResult:
        """解析弹窗：标题+正文+按钮+分类。

        降级：UIA 不可达/树为空时，用窗口标题+类名粗分类（ui_accessible 标记）。
        """
        title, body, buttons, has_edit, ui_ok = self._extract_uia(hwnd)

        # UIA 不可达或树为空 → 降级粗分类
        if not ui_ok or (not body and not buttons):
            fallback_title = title or window_title
            coarse_type = self._coarse_classify(fallback_title, window_class)
            return DialogResult(
                popup_type=coarse_type,
                title=fallback_title,
                body=body,
                buttons=buttons,
                hwnd=hwnd,
                window_class=window_class,
                process_name=process_name,
                ui_accessible=ui_ok and bool(body or buttons),
            )

        # 表单标记（存在输入控件）
        body_marker = body + (" [EDIT]" if has_edit else "")
        popup_type = classify_dialog(title, window_class,
                                     [b.name for b in buttons], body_marker)
        return DialogResult(
            popup_type=popup_type,
            title=title,
            body=body,
            buttons=buttons,
            hwnd=hwnd,
            window_class=window_class,
            process_name=process_name,
            ui_accessible=True,
        )

    # ── UIA 树提取 ───────────────────────────────────────────────────

    def _extract_uia(self, hwnd: int) -> tuple[str, str, list[ButtonInfo], bool, bool]:
        """遍历弹窗 UIA 树。

        Returns: (title, body, buttons, has_edit, ui_ok)
        """
        try:
            import uiautomation as auto
        except ImportError:  # pragma: no cover
            return "", "", [], False, False

        try:
            root = auto.ControlFromHandle(hwnd)
            if root is None:
                return "", "", [], False, False
        except Exception:
            return "", "", [], False, False

        try:
            title = root.Name or ""
        except Exception:
            title = ""

        texts: list[str] = []
        buttons: list[ButtonInfo] = []
        has_edit = [False]
        nodes = [0]

        def walk(control, depth: int) -> None:
            if depth > self.max_depth or nodes[0] >= self.max_nodes:
                return
            nodes[0] += 1
            try:
                ct = self._ct(control)
                name = control.Name or ""
            except Exception:
                return
            if name:
                if ct == "Button":
                    aid = ""
                    try:
                        aid = control.AutomationId or ""
                    except Exception:
                        pass
                    clean_name = _strip_accel_suffix(name)
                    buttons.append(ButtonInfo(name=clean_name, automation_id=aid or None))
                elif ct in _TEXT_CONTROL_TYPES:
                    texts.append(name)
                    if ct == "Edit":
                        has_edit[0] = True
            try:
                children = control.GetChildren()
            except Exception:
                return
            for child in children:
                walk(child, depth + 1)

        try:
            walk(root, 0)
        except Exception as e:
            logger.warning("弹窗 UIA 树遍历异常（降级粗分类）: %s", e)
            return title, "", [], False, False

        # 正文：排除与标题重复的文本
        body_parts = [t for t in texts if t.strip() and t != title]
        body = "\n".join(body_parts)
        ui_ok = True
        return title, body, buttons, has_edit[0], ui_ok

    # ── 降级粗分类 ───────────────────────────────────────────────────

    @staticmethod
    def _coarse_classify(title: str, window_class: str) -> PopupType:
        """UIA 不可达/树为空时，用标题+类名粗分类"""
        return classify_dialog(title, window_class, [], "")

    @staticmethod
    def _ct(control) -> str:
        """归一化控件类型名（去 'Control' 后缀，与 uia_scanner 口径一致）"""
        try:
            name = control.ControlTypeName or ""
        except Exception:
            return ""
        return name[:-7] if name.endswith("Control") else name
