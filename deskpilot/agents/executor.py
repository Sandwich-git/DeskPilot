"""ActionExecutor：动作执行器（docs/03 §3.2 / docs/02 §3 的输出执行端）。

执行方式优先级（docs/02 ActionMethodResolver 对应）：
1. UIA Pattern（Invoke/Value/Toggle/ExpandCollapse/SelectionItem）—— 精确、无焦点依赖
2. UIA 元素中心点击（uiautomation Click，模拟鼠标）
3. pyautogui 坐标点击（click_xy，vision 元素兜底）
4. 键盘事件（快捷键/输入）

鲁棒性设计：
- C09 可见性检查：元素 bbox 不在客户区可视范围 → ScrollIntoView → 复查 → 仍不可见则报 ElementNotVisible
- C10 stale 重定位：COM 句柄失效恰好重新定位一次（executor_relocate_max=1）
"""
from __future__ import annotations

import logging
import time
from typing import Any, Optional

from deskpilot.config import get_settings
from deskpilot.exceptions import (
    ElementNotFound,
    ElementNotVisible,
    ExecutionError,
    StaleElementError,
)
from deskpilot.models import Action, ActionResult, ActionType

logger = logging.getLogger(__name__)

# 快捷键名称 → pyautogui 键名
_KEY_MAP = {
    "ctrl": "ctrl", "control": "ctrl", "shift": "shift", "alt": "alt",
    "win": "win", "enter": "enter", "return": "enter", "esc": "esc",
    "escape": "esc", "tab": "tab", "space": "space", "backspace": "backspace",
    "delete": "delete", "del": "delete", "home": "home", "end": "end",
    "pageup": "pageup", "pagedown": "pagedown",
    "up": "up", "down": "down", "left": "left", "right": "right",
}

_PATTERN_IDS = {"Invoke": 10000, "Value": 10002, "Toggle": 10015,
                "ExpandCollapse": 10005, "SelectionItem": 10010,
                "ScrollItem": 10017}


class ActionExecutor:
    """动作执行器（签名依据 docs/07 §2.1 agents/executor.py）"""

    def __init__(self, action_interval_ms: Optional[int] = None):
        settings = get_settings()
        self.action_interval_ms = action_interval_ms if action_interval_ms is not None else settings.action_interval_ms
        self.relocate_max = settings.executor_relocate_max
        self.scroll_probe_max = settings.executor_scroll_probe_max
        self._configure_pyautogui_failsafe(settings.executor_pyautogui_failsafe)

    @staticmethod
    def _configure_pyautogui_failsafe(enabled: bool) -> None:
        """pyautogui 保险丝开关（默认开启：鼠标在屏幕角落时拒绝执行，人工急停通道）"""
        try:
            import pyautogui

            pyautogui.FAILSAFE = bool(enabled)
        except Exception:  # pragma: no cover
            pass

    # ── 主入口 ───────────────────────────────────────────────────────

    def execute(self, action: Action, hwnd: int = 0) -> ActionResult:
        """执行动作（同步阻塞；调用方负责放工作线程）"""
        start = time.monotonic()
        try:
            method = self._dispatch(action, hwnd)
            self._post_action_wait()
            return ActionResult(success=True, method_used=method,
                                duration_ms=int((time.monotonic() - start) * 1000))
        except ElementNotVisible as e:
            return ActionResult(success=False, error=f"元素不可见: {e}",
                                duration_ms=int((time.monotonic() - start) * 1000))
        except Exception as e:
            logger.warning("执行失败: %s（action=%s）", e, action.type)
            return ActionResult(success=False, error=str(e),
                                duration_ms=int((time.monotonic() - start) * 1000))

    # ── 分派 ─────────────────────────────────────────────────────────

    def _dispatch(self, action: Action, hwnd: int) -> str:
        self._configure_uia_timeout()  # UIA 搜索短超时，候选路径快速兜底
        # 前台窗口重定向（对话框等场景：params.focus_window == "foreground"）
        if action.params.get("focus_window") == "foreground":
            fg = self._foreground_hwnd()
            if fg:
                hwnd = fg
        t = action.type
        if t == ActionType.PRESS_SHORTCUT:
            return self._press_shortcut(action)
        if t == ActionType.TYPE_TEXT:
            return self._type_text(action, hwnd)
        if t == ActionType.CLICK_MENU:
            return self._click_menu(action, hwnd)
        if t == ActionType.CLICK_XY:
            return self._click_xy(action, hwnd)
        if t in (ActionType.CLICK, ActionType.DOUBLE_CLICK, ActionType.RIGHT_CLICK,
                 ActionType.TOGGLE, ActionType.EXPAND, ActionType.SELECT):
            return self._click_element(action, hwnd)
        if t == ActionType.WAIT:
            time.sleep(float(action.params.get("seconds", 1.0)))
            return "wait"
        raise ExecutionError(f"未实现的动作类型: {t}", context={"action": action.model_dump()})

    @staticmethod
    def _send_keys(text: str) -> None:
        """uiautomation SendKeys 直输（转义 {{ }} 保留字）"""
        try:
            import uiautomation as auto

            escaped = text.replace("{", "{{").replace("}", "}}")
            auto.SendKeys(escaped)
        except ImportError as e:  # pragma: no cover
            raise ExecutionError("uiautomation 未安装，无法键盘输入") from e

    @staticmethod
    def _foreground_hwnd() -> int:
        """获取当前前台窗口句柄（对话框重定向用）"""
        try:  # pragma: no cover - 依赖真实系统
            import win32gui

            return win32gui.GetForegroundWindow()
        except Exception:
            return 0

    # ── 快捷键 ───────────────────────────────────────────────────────

    def _press_shortcut(self, action: Action) -> str:
        shortcut = action.shortcut or action.params.get("keys", "")
        keys = self._parse_shortcut(shortcut)
        if not keys:
            raise ExecutionError(f"快捷键解析失败: {shortcut}")
        import pyautogui

        if len(keys) == 1:
            pyautogui.press(keys[0])
        else:
            pyautogui.hotkey(*keys)
        return "shortcut"

    @staticmethod
    def _parse_shortcut(shortcut: str) -> list[str]:
        """'Ctrl+Shift+S' → ['ctrl','shift','s']"""
        keys: list[str] = []
        for part in shortcut.replace(" ", "").split("+"):
            if not part:
                continue
            mapped = _KEY_MAP.get(part.lower())
            keys.append(mapped if mapped else part.lower())
        return keys

    # ── 文本输入 ─────────────────────────────────────────────────────

    # 文本输入候选控件类型（Win11 记事本等 UWP/WinAppSDK 应用的文本区是 Document 而非 Edit）
    TEXT_INPUT_CONTROL_TYPES = ("Edit", "Document")

    def _type_text(self, action: Action, hwnd: int) -> str:
        text = str(action.params.get("text", ""))
        # 键盘直输模式（对话框场景：文件名框自动聚焦，无需定位控件）
        if action.params.get("method") == "keyboard":
            self._send_keys(text)
            return "keyboard_sendkeys"

        # 1) 显式定位信息（automation_id / name）优先
        if action.target_automation_id or action.target_element_name:
            control = self._locate_element(action, hwnd)
            if control is not None:
                return self._input_to_control(control, text, action, hwnd)

        # 2) 候选控件类型搜索输入区（短超时快速兜底）
        root = self._root_of(hwnd)
        if root is not None:
            self._configure_uia_timeout()
            for ct_name in self.TEXT_INPUT_CONTROL_TYPES:
                control = self._find_by_control_type(root, ct_name)
                if control is not None:
                    return self._input_to_control(control, text, action, hwnd, ct_name)

        # 3) 兜底：聚焦窗口后直接键盘输入
        try:
            import uiautomation as auto

            root_ctrl = auto.ControlFromHandle(hwnd)
            if root_ctrl is not None:
                root_ctrl.SetFocus()
                time.sleep(0.2)
                auto.SendKeys(text)
                return "focus_sendkeys_fallback"
        except Exception as e:
            raise ElementNotFound("TYPE_TEXT 未找到输入区",
                                  context={"target": action.target, "error": str(e)}) from e
        raise ElementNotFound("TYPE_TEXT 未找到输入区", context={"target": action.target})

    def _input_to_control(self, control, text: str, action: Action, hwnd: int,
                          ct_name: str = "") -> str:
        """对定位到的控件执行输入：ValuePattern 优先，点击+SendKeys 兜底"""
        suffix = f"({ct_name})" if ct_name else ""
        # 优先 ValuePattern.SetValue（无焦点依赖，Edit 控件适用）
        try:
            pattern = control.GetPattern(_PATTERN_IDS["Value"])
            if pattern is not None:
                pattern.SetValue(text)
                return f"uia_value_pattern{suffix}"
        except Exception as e:
            logger.debug("ValuePattern 失败，回退点击+键入: %s", e)
        # 回退：点击聚焦后 SendKeys（Document 控件适用）
        try:
            self._ensure_visible(control, hwnd)
            control.Click()
            time.sleep(0.15)
            control.SendKeys(text)
            return f"uia_click_sendkeys{suffix}"
        except Exception as e:
            raise StaleElementError(f"输入失败: {e}",
                                    context={"element": action.target}) from e

    def _root_of(self, hwnd: int):
        try:
            import uiautomation as auto

            return auto.ControlFromHandle(hwnd)
        except Exception:  # pragma: no cover
            return None

    def _find_by_control_type(self, root, ct_name: str, wait_seconds: float = 2.0):
        """按控件类型搜索；uiautomation 为惰性搜索，必须 Exists 验证后才可用"""
        ct = self._control_type_id(ct_name)
        if ct is None:
            return None
        try:
            control = root.Control(ControlType=ct, searchDepth=12)
            if control.Exists(wait_seconds, 0.2):
                return control
        except Exception:
            pass
        return None

    def _configure_uia_timeout(self) -> None:
        """UIA 全局搜索短超时（候选控件快速兜底，避免逐个 10s 阻塞）"""
        if getattr(self, "_uia_timeout_set", False):
            return
        try:
            import uiautomation as auto

            auto.SetGlobalSearchTimeout(3)
            self._uia_timeout_set = True
        except Exception:  # pragma: no cover
            pass

    # ── 菜单路径 ─────────────────────────────────────────────────────

    def _click_menu(self, action: Action, hwnd: int) -> str:
        path = action.source_path or action.params.get("path", [])
        if not path:
            raise ExecutionError("CLICK_MENU 缺少 path")
        try:
            import uiautomation as auto
        except ImportError as e:  # pragma: no cover
            raise ExecutionError("uiautomation 未安装") from e

        root = auto.ControlFromHandle(hwnd)
        if root is None:
            raise ElementNotFound("菜单操作：窗口根节点不可用", context={"hwnd": hwnd})
        scope = root
        for i, item_name in enumerate(path):
            try:
                item = scope.Control(Name=item_name, searchDepth=8)
                if not item.Exists(2, 0.2):
                    item = None
            except Exception:
                item = None
            if item is None:
                raise ElementNotFound(f"菜单项未找到: {item_name}",
                                      context={"path": path, "step": i})
            item.Click()
            time.sleep(0.15)  # 菜单展开稳定等待（C01 同源时序）
            scope = item
        return "menu_path"

    # ── 坐标点击（vision 兜底）─────────────────────────────────────

    def _click_xy(self, action: Action, hwnd: int) -> str:
        x, y = action.params.get("xy", (None, None))
        if x is None or y is None:
            raise ExecutionError("CLICK_XY 缺少 xy 参数")
        sx, sy = self._client_to_screen(hwnd, int(x), int(y))
        import pyautogui

        pyautogui.click(sx, sy)
        return "click_xy"

    # ── 元素点击（含 C09/C10）──────────────────────────────────────

    def _click_element(self, action: Action, hwnd: int) -> str:
        attempt = 0
        while True:
            control = self._locate_element(action, hwnd)
            if control is None:
                raise ElementNotFound("目标元素未找到",
                                      context={"target": action.target,
                                               "automation_id": action.target_automation_id})
            try:
                self._ensure_visible(control, hwnd)          # C09
                return self._invoke_control(control, action)
            except StaleElementError:
                if attempt >= self.relocate_max:             # C10：恰好重定位一次
                    raise
                attempt += 1
                logger.info("stale 元素重定位（第 %d 次，C10）: %s", attempt, action.target)
                continue

    def _invoke_control(self, control: Any, action: Action) -> str:
        """按动作类型调用 Pattern 或模拟点击"""
        t = action.type
        try:
            if t == ActionType.TOGGLE:
                pattern = control.GetPattern(_PATTERN_IDS["Toggle"])
                if pattern is not None:
                    pattern.Toggle()
                    return "uia_toggle_pattern"
            elif t == ActionType.EXPAND:
                pattern = control.GetPattern(_PATTERN_IDS["ExpandCollapse"])
                if pattern is not None:
                    pattern.Expand()
                    return "uia_expand_pattern"
            elif t == ActionType.SELECT:
                pattern = control.GetPattern(_PATTERN_IDS["SelectionItem"])
                if pattern is not None:
                    pattern.Select()
                    return "uia_select_pattern"
            elif t == ActionType.CLICK:
                pattern = control.GetPattern(_PATTERN_IDS["Invoke"])
                if pattern is not None:
                    pattern.Invoke()
                    return "uia_invoke_pattern"
        except Exception as e:
            # Pattern 调用失败（含 COM 失效）→ 上抛由 C10 循环处理或回退点击
            raise StaleElementError(f"Pattern 调用失败: {e}",
                                    context={"action": str(t)}) from e

        # Pattern 不可用 → 模拟鼠标点击元素中心
        try:
            if t == ActionType.DOUBLE_CLICK:
                control.DoubleClick()
                return "uia_double_click"
            if t == ActionType.RIGHT_CLICK:
                control.RightClick()
                return "uia_right_click"
            control.Click()
            return "uia_click"
        except Exception as e:
            raise StaleElementError(f"元素点击失败: {e}", context={"action": str(t)}) from e

    # ── 定位与可见性 ─────────────────────────────────────────────────

    def _locate_element(self, action: Action, hwnd: int) -> Optional[Any]:
        """按 control_type → automation_id → name 顺序定位 UIA 元素"""
        try:
            import uiautomation as auto
        except ImportError:  # pragma: no cover
            return None
        root = auto.ControlFromHandle(hwnd)
        if root is None:
            return None
        try:
            if action.target_control_type:
                ct = self._control_type_id(action.target_control_type)
                if ct is not None:
                    control = root.Control(ControlType=ct, searchDepth=12)
                    if control.Exists(2, 0.2):
                        return control
            if action.target_automation_id:
                control = root.Control(AutomationId=action.target_automation_id, searchDepth=10)
                if control.Exists(2, 0.2):
                    return control
            if action.target_element_name:
                control = root.Control(Name=action.target_element_name, searchDepth=10)
                if control.Exists(2, 0.2):
                    return control
                # 部分名称回退（SubName）：按钮名带后缀如 "保存(S)"
                control = root.Control(SubName=action.target_element_name, searchDepth=10)
                if control.Exists(2, 0.2):
                    return control
            if action.target:
                control = root.Control(Name=action.target, searchDepth=10)
                if control.Exists(2, 0.2):
                    return control
                control = root.Control(SubName=action.target, searchDepth=10)
                if control.Exists(2, 0.2):
                    return control
                return None
        except Exception as e:
            logger.debug("元素定位异常: %s", e)
        return None

    @staticmethod
    def _control_type_id(name: str) -> Optional[int]:
        """控件类型名 → UIA ControlType 常量（'Edit' → EditControl）"""
        try:
            import uiautomation as auto

            ct = getattr(auto.ControlType, f"{name}Control", None)
            return ct if isinstance(ct, int) else None
        except Exception:  # pragma: no cover
            return None

    def _ensure_visible(self, control: Any, hwnd: int) -> None:
        """C09 可见性检查：bbox 在客户区内 → 通过；否则尝试滚动 → 复查"""
        try:
            import win32gui

            client = win32gui.GetClientRect(hwnd)             # (0, 0, w, h)
            origin = win32gui.ClientToScreen(hwnd, (0, 0))
            view = (origin[0], origin[1], origin[0] + client[2], origin[1] + client[3])
        except Exception:
            return  # 无法获取客户区时不做检查（降级不阻塞）

        for probe in range(self.scroll_probe_max + 1):
            rect = control.BoundingRectangle
            if rect.left >= view[0] and rect.top >= view[1] and rect.right <= view[2] and rect.bottom <= view[3]:
                return
            if probe >= self.scroll_probe_max:
                break
            # 尝试 ScrollItemPattern.ScrollIntoView
            try:
                pattern = control.GetPattern(_PATTERN_IDS["ScrollItem"])
                if pattern is not None:
                    pattern.ScrollIntoView()
                    time.sleep(0.2)
                    continue
            except Exception:
                pass
            break
        raise ElementNotVisible("元素不在可视区且滚动无效",
                                context={"element": getattr(control, "Name", "")})

    # ── 工具 ─────────────────────────────────────────────────────────

    @staticmethod
    def _client_to_screen(hwnd: int, x: int, y: int) -> tuple[int, int]:
        try:
            import win32gui

            return win32gui.ClientToScreen(hwnd, (x, y))
        except Exception:
            return (x, y)

    def _post_action_wait(self) -> None:
        if self.action_interval_ms > 0:
            time.sleep(self.action_interval_ms / 1000.0)
