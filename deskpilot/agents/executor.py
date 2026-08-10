"""ActionExecutor：动作执行器（docs/03 §3.2 / docs/02 §3 的输出执行端）。

执行方式优先级（docs/02 ActionMethodResolver 对应）：
1. UIA Pattern（Invoke/Value/Toggle/ExpandCollapse/SelectionItem）—— 精确、无焦点依赖
2. UIA 元素中心点击（uiautomation Click，模拟鼠标）
3. pyautogui 坐标点击（click_xy，vision 元素兜底）
4. 键盘事件（快捷键/输入）

鲁棒性设计：
- C09 可见性检查：元素 bbox 不在客户区可视范围 → ScrollIntoView → 复查 → 仍不可见则报 ElementNotVisible
- C10 stale 重定位：COM 句柄失效恰好重新定位一次（executor_relocate_max=1）

v1.5 扩展（docs/17）：
- EffectSignalChain：多信号融合效果判定框架
- dHash 感知哈希快筛：无变化场景 ~2ms 短路
- _VerifyCache：verify 截图帧缓存
- 基线指纹匹配：已知稳定状态短路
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


# ── v1.5 多信号融合效果判定框架（docs/17 §3.3）──────────────────────


class EffectSignalChain:
    """效果判定信号链：按优先级依次尝试信号源，首个可判定信号即为结果。

    通用性：全应用（信号源按 render_tier 选择性注册）。
    降级路径：UIA 树差异 → dHash → 签名比较 → 返回 True（不阻断）。
    """

    def __init__(self):
        self._signals: list[tuple[str, int, Any]] = []  # [(name, priority, callable)]

    def register(self, name: str, checker: Any, priority: int = 100) -> None:
        """注册信号源：name + 判定函数 + 优先级（小=先尝试）"""
        self._signals.append((name, priority, checker))
        self._signals.sort(key=lambda x: x[1])

    def evaluate(self, hwnd: int, effect: dict, pre_state: dict,
                 post_png: Optional[bytes] = None) -> Optional[bool]:
        """依次调用信号源；返回 True/False 或 None（无法判定，继续下一个）"""
        for name, _prio, checker in self._signals:
            try:
                result = checker(hwnd, effect, pre_state, post_png)
                if result is not None:
                    return result
            except Exception as e:
                logger.debug("信号源 %s 异常: %s", name, e)
        return None  # 全部无法判定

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
            # v2.0 焦点保障：键盘动作完全依赖前台窗口，执行前确保目标窗口聚焦
            # （覆盖所有调用路径：operator/batch_runner/MCP，防止操作发到 Chrome 等无关窗口）
            if hwnd and action.type in (ActionType.PRESS_SHORTCUT, ActionType.TYPE_TEXT,
                                        ActionType.CLIPBOARD_WRITE):
                self._ensure_focus(hwnd)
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
            return self._press_shortcut(action, hwnd)
        if t == ActionType.TYPE_TEXT:
            return self._type_text(action, hwnd)
        if t == ActionType.CLICK_MENU:
            return self._click_menu(action, hwnd)
        if t == ActionType.CLIPBOARD_WRITE:
            return self._clipboard_write(action, hwnd)
        if t == ActionType.CLICK_XY:
            return self._click_xy(action, hwnd)
        if t == ActionType.DRAG:
            return self._drag(action, hwnd)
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

    @staticmethod
    def _ensure_focus(hwnd: int) -> bool:
        """确保目标窗口在前台（键盘动作前置条件，v2.1 加固）。

        Alt 键技巧绕过 Windows 前台锁定策略；失败时重试并尝试 AttachThreadInput
        强路径。返回是否成功聚焦（调用方可据此决定是否阻断执行）。
        """
        if not hwnd:
            return False
        try:  # pragma: no cover - 依赖真实系统
            import ctypes

            import win32gui

            if win32gui.GetForegroundWindow() == hwnd:
                return True
            user32 = ctypes.windll.user32
            VK_MENU = 0x12
            # 重试 2 次：首次 Alt 技巧，失败后 AttachThreadInput 强路径
            for attempt in range(2):
                user32.keybd_event(VK_MENU, 0, 0, 0)
                user32.keybd_event(VK_MENU, 0, 2, 0)
                win32gui.SetForegroundWindow(hwnd)
                time.sleep(0.3)
                if win32gui.GetForegroundWindow() == hwnd:
                    return True
                # 强路径：挂接前台线程取得前台权限
                fg_hwnd = win32gui.GetForegroundWindow()
                fg_tid = user32.GetWindowThreadProcessId(fg_hwnd, None)
                our_tid = user32.GetWindowThreadProcessId(hwnd, None)
                if fg_tid and our_tid and fg_tid != our_tid:
                    attached = bool(user32.AttachThreadInput(our_tid, fg_tid, True))
                    try:
                        win32gui.BringWindowToTop(hwnd)
                        win32gui.SetForegroundWindow(hwnd)
                    finally:
                        if attached:
                            user32.AttachThreadInput(our_tid, fg_tid, False)
                    time.sleep(0.3)
                    if win32gui.GetForegroundWindow() == hwnd:
                        return True
            return False
        except Exception:
            return False  # 调用方（MCP）已有硬失败兜底；operator 路径 degrade 到规则重试

    # ── 快捷键 ───────────────────────────────────────────────────────

    def _press_shortcut(self, action: Action, hwnd: int = 0) -> str:
        # 助记符链（P0-4）：params.keys_seq 为按键序列，如 ["Alt+F", "O"]，逐段执行
        keys_seq = action.params.get("keys_seq")
        if keys_seq:
            for i, seg in enumerate(keys_seq):
                self._press_single_shortcut(str(seg))
                if i < len(keys_seq) - 1:
                    time.sleep(0.2)  # 菜单展开稳定等待（C01 同源时序）
            return "shortcut_seq"
        shortcut = action.shortcut or action.params.get("keys", "")
        self._press_single_shortcut(shortcut)
        return "shortcut"

    def _press_single_shortcut(self, shortcut: str) -> None:
        keys = self._parse_shortcut(shortcut)
        if not keys:
            raise ExecutionError(f"快捷键解析失败: {shortcut}")
        import pyautogui

        if len(keys) == 1:
            pyautogui.press(keys[0])
        else:
            pyautogui.hotkey(*keys)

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

    # ── 剪贴板通道（P0-3：免元素定位的内容写入）───────────────────

    def _clipboard_write(self, action: Action, hwnd: int) -> str:
        """写剪贴板 + 可选粘贴（Ctrl+V），带备份/恢复（全局资源副作用护栏）。

        params：text（必填）、paste（默认 True）、restore（默认取 settings.clipboard_restore）
        """
        from deskpilot.config import get_settings

        text = str(action.params.get("text", ""))
        if not text:
            raise ExecutionError("CLIPBOARD_WRITE 缺少 text 参数")
        paste = bool(action.params.get("paste", True))
        restore = bool(action.params.get("restore", get_settings().clipboard_restore))

        backup = self._get_clipboard_text() if restore else None
        try:
            self._set_clipboard_text(text)
        except Exception as e:
            raise ExecutionError(f"剪贴板写入失败: {e}") from e

        method = "clipboard_set"
        if paste:
            # 聚焦目标窗口后粘贴（失败不阻断：前台粘贴仍有价值）
            try:
                import uiautomation as auto

                root_ctrl = auto.ControlFromHandle(hwnd) if hwnd else None
                if root_ctrl is not None:
                    root_ctrl.SetFocus()
                    time.sleep(0.2)
            except Exception:
                pass
            import pyautogui

            pyautogui.hotkey("ctrl", "v")
            time.sleep(0.2)  # 粘贴落地等待，避免提前恢复剪贴板
            method = "clipboard_paste"

        if restore:
            try:
                self._set_clipboard_text(backup if backup is not None else "")
            except Exception as e:
                logger.warning("剪贴板恢复失败（不影响主操作）: %s", e)
        return method

    @staticmethod
    def _get_clipboard_text() -> Optional[str]:
        """读取剪贴板文本（不可用/非文本返回 None）；独立方法便于单测 mock"""
        try:  # pragma: no cover - 依赖真实系统
            import win32clipboard

            win32clipboard.OpenClipboard()
            try:
                return win32clipboard.GetClipboardData(win32clipboard.CF_UNICODETEXT)
            except Exception:
                return None
            finally:
                win32clipboard.CloseClipboard()
        except Exception:
            return None

    @staticmethod
    def _set_clipboard_text(text: str) -> None:
        """写入剪贴板文本；失败抛异常由调用方包装；独立方法便于单测 mock"""
        try:  # pragma: no cover - 依赖真实系统
            import win32clipboard

            win32clipboard.OpenClipboard()
            try:
                win32clipboard.EmptyClipboard()
                win32clipboard.SetClipboardData(win32clipboard.CF_UNICODETEXT, text)
            finally:
                win32clipboard.CloseClipboard()
        except Exception as e:
            raise ExecutionError(f"剪贴板不可用: {e}") from e

    # ── 坐标点击（vision 兜底）─────────────────────────────────────

    def _click_xy(self, action: Action, hwnd: int) -> str:
        x, y = action.params.get("xy", (None, None))
        if x is None or y is None:
            raise ExecutionError("CLICK_XY 缺少 xy 参数")
        cx, cy = int(x), int(y)
        settings = get_settings()
        method = "click_xy"

        # v1.5.1 X/Y 轴分离 offset_from：优先用参照锚点偏移重算坐标
        offset_from = action.params.get("offset_from")
        offset_refs = action.params.get("offset_from_refs")
        if offset_from and offset_refs and settings.relocator_enabled:
            recomputed = self._resolve_offset_from_at_runtime(
                hwnd, offset_from, offset_refs)
            if recomputed is not None:
                cx, cy = recomputed
                method = "click_xy_offset_from"
            else:
                # v1.5.2: offset_from 双轴均失败 → 尝试 ratio_xy 降级
                ratio_xy = action.params.get("ratio_xy")
                if ratio_xy and isinstance(ratio_xy, (list, tuple)) and len(ratio_xy) == 2:
                    try:
                        import win32gui
                        client = win32gui.GetClientRect(hwnd)
                        cal_size = (client[2], client[3])
                        if cal_size[0] > 0 and cal_size[1] > 0:
                            from deskpilot.perception.coord_mapper import from_ratio
                            cx, cy = from_ratio((ratio_xy[0], ratio_xy[1]), cal_size)
                            method = "click_xy_ratio_fallback"
                            logger.warning("offset_from 全失败，降级 ratio_xy: (%d, %d)",
                                           cx, cy)
                    except Exception as e:
                        logger.debug("ratio_xy 降级失败（沿用原坐标）: %s", e)

        # v1.3 锚点前置校验（P-07）：签名失配时 relocate 修正坐标，
        # 替代"点空后宿主手工像素取证"；校验失败静默沿用原坐标
        # 注意：如果已通过 offset_from 重算坐标，跳过目标锚点 relocate
        if method == "click_xy":
            signature = action.params.get("anchor_signature")
            anchor_bbox = action.params.get("anchor_bbox")
            if signature and anchor_bbox and settings.relocator_enabled:
                cal_dpi = action.params.get("cal_dpi", 0)
                shifted = self._relocate_anchor_xy(hwnd, cx, cy,
                                                   tuple(anchor_bbox), list(signature),
                                                   cal_dpi=cal_dpi)
                if shifted is not None:
                    cx, cy = shifted
                    method = "click_xy_relocated"
        # v1.3 效果验证与重试（P-08）：仅当声明 expected_effect 且开关开启
        effect = action.expected_effect
        verify = bool(effect and settings.executor_click_verify)
        retries = settings.executor_click_retry_max if verify else 0
        for attempt in range(retries + 1):
            pre_state = self._effect_pre_state(hwnd, effect) if verify else None
            sx, sy = self._client_to_screen(hwnd, cx, cy)
            import pyautogui

            pyautogui.click(sx, sy)
            if not verify:
                return method
            time.sleep(0.25)  # 效果稳定窗口（短）
            if self._effect_check(hwnd, effect, pre_state):
                return method if attempt == 0 else f"{method}_retry{attempt}"
            # v1.4（O5）：best_effort 模式——信号歧义时放行只记录，不重试
            # （消灭启动页类"前后视觉全同"误报的 3 倍开销）
            if effect.get("mode") == "best_effort":
                logger.info("效果验证 best_effort：歧义放行（target=%s）",
                            action.target)
                return f"{method}_best_effort"
            logger.warning("CLICK_XY 效果验证未通过（attempt=%d/%d, target=%s）",
                           attempt + 1, retries + 1, action.target)
        raise ExecutionError(
            f"CLICK_XY 效果验证 {retries + 1} 次均未通过: {action.target}")

    def _relocate_anchor_xy(self, hwnd: int, cx: int, cy: int,
                            bbox: tuple, signature: list,
                            cal_dpi: int = 0
                            ) -> Optional[tuple[int, int]]:
        """锚点漂移重定位：返回修正后点击中心；无漂移/失败返回 None

        v1.8：支持 DPI 感知 relocate（cal_dpi > 0 时启用）
        """
        try:
            from deskpilot.perception.relocator import relocate_anchor_dpi_aware
            from deskpilot.perception.screenshot import ScreenCapture

            png = ScreenCapture().capture_client(hwnd)
            # 获取运行时 DPI
            current_dpi = 96
            try:
                from deskpilot.perception.coord_mapper import get_system_dpi
                current_dpi = get_system_dpi()
            except Exception:
                pass
            # cal_dpi 为 0 时退化为标准 relocate（DPI 视为相同）
            effective_cal_dpi = cal_dpi if cal_dpi > 0 else current_dpi
            new_bbox = relocate_anchor_dpi_aware(
                png, bbox, signature,
                cal_dpi=effective_cal_dpi,
                current_dpi=current_dpi)
            if new_bbox is None:
                return None
            nx, ny, nw, nh = new_bbox
            logger.info("锚点漂移修正: (%d,%d)→(%d,%d) [cal_dpi=%d cur_dpi=%d]",
                        cx, cy, nx + nw // 2, ny + nh // 2,
                        effective_cal_dpi, current_dpi)
            return (nx + nw // 2, ny + nh // 2)
        except Exception as e:
            logger.debug("锚点前置校验异常（沿用原坐标）: %s", e)
            return None

    def _resolve_offset_from_at_runtime(self, hwnd: int,
                                         offset_from: dict,
                                         offset_refs: dict
                                         ) -> Optional[tuple[int, int]]:
        """v1.5.2 X/Y 轴分离 offset_from 运行时解析（per-axis 降级）。

        对每个轴的参照锚点独立执行 relocate，单轴失败时使用参照 bbox 原始中心 + 偏移
        作为降级坐标（优于绝对坐标，因为参照锚点即使签名失配，位置通常变化不大）。
        双轴均失败时返回 None，交由调用方进一步降级到 ratio_xy。

        新格式: offset_from = {"x": {"ref": "A", "dx": 100}, "y": {"ref": "B", "dy": 200}}
                offset_refs = {"x": {"bbox": [...], "signature": [...]}, "y": {...}}
        旧格式: offset_from = {"ref": "A", "dx": 100, "dy": 200}
                offset_refs = {"bbox": [...], "signature": [...]}
        """
        try:
            from deskpilot.perception.relocator import relocate_anchor
            from deskpilot.perception.screenshot import ScreenCapture

            png = ScreenCapture().capture_client(hwnd)

            # 新格式：X/Y 轴分离
            if "x" in offset_from and "y" in offset_from:
                x_spec = offset_from["x"]
                y_spec = offset_from["y"]
                dx = x_spec.get("dx", 0)
                dy = y_spec.get("dy", 0)

                # X 轴：relocate 参照锚点 → 取 X 中心 + dx
                x_ref = offset_refs.get("x", {})
                x_bbox = tuple(x_ref.get("bbox", []))
                x_sig = x_ref.get("signature")
                if not x_bbox or len(x_bbox) != 4:
                    return None
                # 降级值：参照 bbox 原始中心 + dx（即使 relocate 失败也可用）
                x_fallback = x_bbox[0] + x_bbox[2] // 2 + dx
                x_new = relocate_anchor(png, x_bbox, x_sig) if x_sig else None
                if x_new is not None:
                    cx = x_new[0] + x_new[2] // 2 + dx
                    x_ok = True
                else:
                    cx = x_fallback
                    x_ok = False

                # Y 轴：relocate 参照锚点 → 取 Y 中心 + dy
                y_ref = offset_refs.get("y", {})
                y_bbox = tuple(y_ref.get("bbox", []))
                y_sig = y_ref.get("signature")
                if not y_bbox or len(y_bbox) != 4:
                    return None
                y_fallback = y_bbox[1] + y_bbox[3] // 2 + dy
                y_new = relocate_anchor(png, y_bbox, y_sig) if y_sig else None
                if y_new is not None:
                    cy = y_new[1] + y_new[3] // 2 + dy
                    y_ok = True
                else:
                    cy = y_fallback
                    y_ok = False

                if x_ok and y_ok:
                    logger.info("offset_from(X/Y分离) 重算: (%d, %d) [dx=%d, dy=%d]",
                                cx, cy, dx, dy)
                elif x_ok or y_ok:
                    logger.warning("offset_from 部分降级: x_ok=%s y_ok=%s, "
                                   "fallback=(%d, %d)", x_ok, y_ok, cx, cy)
                else:
                    return None  # 双轴均失败，交由调用方降级到 ratio_xy
                return (cx, cy)

            # 旧格式：统一参照锚点
            ref_bbox = tuple(offset_refs.get("bbox", []))
            ref_sig = offset_refs.get("signature")
            if not ref_bbox or len(ref_bbox) != 4:
                return None
            dx = offset_from.get("dx", 0)
            dy = offset_from.get("dy", 0)
            ref_new = relocate_anchor(png, ref_bbox, ref_sig) if ref_sig else None
            if ref_new is None:
                return None
            cx = ref_new[0] + ref_new[2] // 2 + dx
            cy = ref_new[1] + ref_new[3] // 2 + dy
            logger.info("offset_from(统一) 重算: (%d, %d) [dx=%d, dy=%d]",
                        cx, cy, dx, dy)
            return (cx, cy)
        except Exception as e:
            logger.debug("offset_from 运行时解析异常（沿用原坐标）: %s", e)
            return None

    # ── v1.3 动作效果验证（P-08，区域裁剪轻量口径）────────────────

    def _effect_pre_state(self, hwnd: int, effect: Optional[dict]):
        """点击前效果基线（v1.5 扩展）：
        - region_changed：区域签名 + dHash
        - tab_count_changed：TabItem 计数（UIA 快查）
        - list_rows_changed：区域文字行数（行投影）+ dHash
        - content_present：dHash
        异常静默返回 None（后续判定时不阻断）。
        """
        if not effect:
            return None
        etype = effect.get("type")
        settings = get_settings()
        result: dict[str, Any] = {}

        if etype == "region_changed":
            bbox = effect.get("bbox")
            if not bbox:
                return None
            try:
                from deskpilot.perception.pixel_locator import compute_dhash, compute_signature
                from deskpilot.perception.screenshot import ScreenCapture

                png = ScreenCapture().capture_client(hwnd)
                result["signature"] = compute_signature(png, tuple(bbox))
                if settings.dhash_enabled:
                    result["dhash"] = compute_dhash(png)
                return result
            except Exception:
                return None
        if etype == "tab_count_changed":
            result["tab_count"] = self._count_tabs(hwnd)
            return result
        if etype == "list_rows_changed":
            bbox = effect.get("bbox")
            if not bbox:
                return None
            try:
                from deskpilot.perception.pixel_locator import compute_dhash
                from deskpilot.perception.screenshot import ScreenCapture

                png = ScreenCapture().capture_client(hwnd)
                result["row_count"] = self._count_text_rows(png, tuple(bbox))
                if settings.dhash_enabled:
                    result["dhash"] = compute_dhash(png)
                return result
            except Exception:
                return None
        if etype == "content_present":
            if settings.dhash_enabled:
                try:
                    from deskpilot.perception.pixel_locator import compute_dhash
                    from deskpilot.perception.screenshot import ScreenCapture

                    png = ScreenCapture().capture_client(hwnd)
                    result["dhash"] = compute_dhash(png)
                except Exception:
                    pass
            return result
        return result if result else None

    @staticmethod
    def _count_tabs(hwnd: int) -> Optional[int]:
        """UIA 快查 TabItem 数量（tab_count_changed 判据；异常返回 None）"""
        try:  # pragma: no cover - 依赖真实系统
            import uiautomation as auto

            root = auto.ControlFromHandle(hwnd)
            tab = root.Control(ControlType=auto.ControlType.TabControl,
                               searchDepth=6)
            if not tab.Exists(0.5, 0.1):
                return 0
            return sum(1 for c in tab.GetChildren()
                       if c.ControlTypeName == "TabItemControl")
        except Exception:
            return None

    @staticmethod
    def _count_text_rows(png: bytes, bbox: tuple) -> Optional[int]:
        """区域文字行数（list_rows_changed 判据；异常返回 None）"""
        try:
            from deskpilot.perception.pixel_locator import (
                find_bright_bands,
                load_image,
            )

            img = load_image(png)
            x, y, w, h = bbox
            bands = find_bright_bands(img, roi=(x, y, w, h), lum_min=110,
                                      row_thresh=8, min_band_rows=2)
            return len(bands)
        except Exception:
            return None

    def _effect_check(self, hwnd: int, effect: dict, pre_state) -> bool:
        """点击后效果判定（v1.5 多信号融合）：无法采集信号时不阻断（返回 True）

        信号链优先级：
        1. tab_count_changed → UIA 快查（~50ms）
        2. dHash 快筛（~30ms，无变化时短路）
        3. 签名比较（~20ms）
        4. 行数比较（~30ms）
        5. content_present 检查（~20ms）
        """
        etype = effect.get("type", "")
        settings = get_settings()

        # 1. UIA-only 判据先行（免截图开销）
        if etype == "tab_count_changed":
            post = self._count_tabs(hwnd)
            # 向后兼容：pre_state 可能是纯值（v1.3）或 dict（v1.5）
            pre_count = pre_state.get("tab_count") if isinstance(pre_state, dict) else pre_state
            if pre_count is None or post is None:
                return True
            return post != pre_count

        # 2. 截图
        try:
            from deskpilot.perception import pixel_locator
            from deskpilot.perception.screenshot import ScreenCapture

            png = ScreenCapture().capture_client(hwnd)
        except Exception as e:
            logger.debug("效果验证截图失败（不阻断）: %s", e)
            return True

        # 3. dHash 快筛（v1.5 docs/17 §3.1）
        if settings.dhash_enabled and isinstance(pre_state, dict) and pre_state.get("dhash") is not None:
            from deskpilot.perception.pixel_locator import (
                DHASH_CHANGED,
                DHASH_NO_CHANGE,
                compute_dhash,
                dhash_distance,
            )
            post_dhash = compute_dhash(png)
            dist = dhash_distance(pre_state["dhash"], post_dhash)
            if dist <= DHASH_NO_CHANGE:
                return False  # 无变化 → 验证不通过
            if dist >= DHASH_CHANGED:
                return True   # 明显变化 → 验证通过
            # 中间地带 → 继续详细签名比较

        # 4. 区域签名比较
        if etype == "region_changed":
            bbox = effect.get("bbox")
            if not bbox:
                return True
            # 向后兼容：pre_state 可能是纯值（v1.3）或 dict（v1.5）
            pre_sig = pre_state.get("signature") if isinstance(pre_state, dict) else pre_state
            post = pixel_locator.compute_signature(png, tuple(bbox))
            if pre_sig is None or post is None:
                return True
            sim = pixel_locator.signature_similarity(pre_sig, post)
            return sim < 0.97

        # 5. 内容存在性检查
        if etype == "content_present":
            bbox = effect.get("bbox")
            if not bbox:
                return True
            return pixel_locator.region_has_content(png, tuple(bbox))

        # 6. 行数比较
        if etype == "list_rows_changed":
            bbox = effect.get("bbox")
            if not bbox:
                return True
            # 向后兼容：pre_state 可能是纯值（v1.3）或 dict（v1.5）
            pre_rows = pre_state.get("row_count") if isinstance(pre_state, dict) else pre_state
            post = self._count_text_rows(png, tuple(bbox))
            if pre_rows is None or post is None:
                return True
            return post != pre_rows

        return True  # 未知类型不阻断

    def _match_baseline(self, profile: Any, post_dhash: int) -> Optional[str]:
        """基线指纹匹配：当前帧 dHash vs 已知基线；命中返回状态名，未命中返回 None。

        v1.5 docs/17 §5.1：已知稳定状态预存指纹，运行时命中即短路。
        """
        if not profile or not hasattr(profile, "state_fingerprints"):
            return None
        from deskpilot.perception.pixel_locator import DHASH_NO_CHANGE, dhash_distance
        for name, fp in profile.state_fingerprints.items():
            if "dhash" in fp and dhash_distance(post_dhash, fp["dhash"]) <= DHASH_NO_CHANGE:
                return name
        return None

    # ── 坐标拖拽（自由绘制/滑块等场景）───────────────────────────

    def _drag(self, action: Action, hwnd: int) -> str:
        """从 params.xy 拖拽到 params.to（窗口客户区坐标 → 屏幕坐标）。

        duration 控制拖拽时长（秒），过快的拖拽在自绘画布上可能丢点。
        """
        x, y = action.params.get("xy", (None, None))
        tx, ty = action.params.get("to", (None, None))
        if x is None or y is None or tx is None or ty is None:
            raise ExecutionError("DRAG 缺少 xy/to 参数")
        duration = float(action.params.get("duration", 0.3))
        sx, sy = self._client_to_screen(hwnd, int(x), int(y))
        ex, ey = self._client_to_screen(hwnd, int(tx), int(ty))
        import pyautogui

        pyautogui.moveTo(sx, sy)
        pyautogui.mouseDown()
        try:
            pyautogui.moveTo(ex, ey, duration=max(duration, 0.05))
        finally:
            pyautogui.mouseUp()
        return "drag_xy"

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
