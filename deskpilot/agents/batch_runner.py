"""BatchRunner：批量动作执行器（v1.4 提速批次，O1/O4/O7/O8）。

宿主代答通道的服务端批执行底座：一次 MCP 调用下发动作序列，
服务端逐步执行+验证，失败即停返回断点，消灭"每步一轮往返"。

步骤形态（在 Action 契约之上扩展，运行时解析为 Action）：
- {"type":"locate","strategy":"selected_row","bind_to":"ROW",...}
    像素取证步骤：服务端截图+策略定位，结果存批上下文（O3）
- {"type":"click_xy","anchor_ref":"研究页-新建文本文件",...}
    锚点引用步骤：按名解析 Profile 锚点 → xy+bbox+签名（漂移免疫）
- {"type":"click_xy","xy":"$ROW.center",...}
    变量绑定步骤：引用 locate 结果（"$NAME.center" / "$NAME.bbox"）
- 其余步骤与 Action 契约一致

O7 键盘事务合并：连续 press_shortcut / type_text(method=keyboard) 且无
expected_effect 的步骤合并为一次键盘事务（单线程调用，减少线程往返）。
O8 批内截图缓存：locate 步骤在 batch_locate_cache_ms 窗口内复用同一帧
（verify 前后帧不参与缓存，保证效果验证真实性）。
"""
from __future__ import annotations

import logging
import time
from typing import Callable, Optional

from deskpilot.models import Action, ActionType
from deskpilot.perception import locator_strategies
from deskpilot.perception.pixel_locator import load_image

logger = logging.getLogger(__name__)

# 键盘合并组内的键间稳定间隔（秒）
_KEY_GROUP_INTERVAL = 0.06


class BatchRunner:
    """批量动作执行器（依赖注入 executor 与截图函数，可单测）"""

    def __init__(self, executor, capture: Optional[Callable[[int], bytes]] = None):
        self.executor = executor
        self._capture_fn = capture
        self._shot_cache: tuple[float, int, bytes] = (0.0, 0, b"")
        self._last_resolve_error = ""

    # ── 主入口 ───────────────────────────────────────────────────────

    def run(self, steps: list[dict], hwnd: int, profile=None,
            stop_on_fail: bool = True) -> dict:
        """执行批量步骤。返回 {ok, steps:[...], failed_step, duration_ms}"""
        t0 = time.monotonic()
        ctx: dict[str, dict] = {}
        results: list[dict] = []
        key_group: list[tuple[int, Action]] = []
        all_ok = True
        failed_step: Optional[int] = None

        def flush_keys() -> None:
            nonlocal all_ok, failed_step
            if key_group:
                entry = self._run_keyboard_group(key_group, hwnd)
                results.append(entry)
                if not entry["ok"]:
                    all_ok = False
                    failed_step = entry["step"]
                key_group.clear()

        for i, step in enumerate(steps):
            if not all_ok and stop_on_fail:
                break
            stype = step.get("type", "")
            try:
                # ── locate 取证步骤（O3）──
                if stype == "locate":
                    flush_keys()
                    entry = self._run_locate(i, step, hwnd, ctx)
                    results.append(entry)
                    if not entry["ok"]:
                        all_ok, failed_step = False, i
                    continue

                # ── 解析 anchor_ref / 变量绑定 → Action ──
                anchor_ref = step.get("anchor_ref")
                action = self._resolve_step(step, ctx, profile, anchor_ref)
                if action is None:
                    results.append({"step": i, "type": stype, "ok": False,
                                    "error": self._last_resolve_error})
                    all_ok, failed_step = False, i
                    continue

                # ── O7 键盘事务合并 ──
                if self._is_keyboard_only(action):
                    key_group.append((i, action))
                    continue

                flush_keys()
                r = self.executor.execute(action, hwnd)
                ok = bool(r.success)
                results.append({"step": i, "type": stype, "ok": ok,
                                "method_used": r.method_used,
                                "duration_ms": r.duration_ms,
                                "error": r.error})
                if not ok:
                    all_ok, failed_step = False, i
            except Exception as e:
                logger.warning("批步骤 %d 异常: %s", i, e)
                flush_keys()
                results.append({"step": i, "type": stype, "ok": False,
                                "error": str(e)})
                all_ok, failed_step = False, i

        flush_keys()
        return {"ok": all_ok, "steps": results, "failed_step": failed_step,
                "duration_ms": int((time.monotonic() - t0) * 1000)}

    # ── locate 步骤（O3 + O8 缓存）──────────────────────────────────

    def _capture(self, hwnd: int, cache_ms: int = 0) -> bytes:
        """截图（cache_ms>0 时批内短窗复用，仅 locate 使用）"""
        now = time.monotonic()
        ts, ch, png = self._shot_cache
        if cache_ms > 0 and png and ch == hwnd and (now - ts) * 1000 <= cache_ms:
            return png
        if self._capture_fn is None:
            from deskpilot.perception.screenshot import ScreenCapture

            png = ScreenCapture().capture_client(hwnd)
        else:
            png = self._capture_fn(hwnd)
        self._shot_cache = (now, hwnd, png)
        return png

    def _run_locate(self, i: int, step: dict, hwnd: int, ctx: dict) -> dict:
        from deskpilot.config import get_settings

        try:
            cache_ms = get_settings().batch_locate_cache_ms
        except Exception:
            cache_ms = 0
        png = self._capture(hwnd, cache_ms=cache_ms)
        r = locator_strategies.locate(load_image(png), step)
        bind_to = step.get("bind_to")
        if r.get("ok") and bind_to:
            ctx[str(bind_to)] = r
        return {"step": i, "type": "locate", "ok": bool(r.get("ok")),
                "bind_to": bind_to, "result": r if r.get("ok") else None,
                "error": r.get("error")}

    # ── 步骤解析：anchor_ref + 变量绑定 ─────────────────────────────

    def _resolve_step(self, step: dict, ctx: dict, profile,
                      anchor_ref: Optional[str]) -> Optional[Action]:
        """anchor_ref/绑定解析 → Action；失败返回 None（原因记 _last_resolve_error）

        v1.5 坐标换算优先级（docs/17 §3.2/§4.1）：
        anchor_ref → offset_from → ratio_xy → xy(兆底)
        """
        step = {k: v for k, v in step.items() if k != "anchor_ref"}
        params = dict(step.get("params") or {})
        # 宿主友好：步骤顶层 xy 归一化到 params（宏/宿主 JSON 两种写法均可）
        if "xy" in step and "xy" not in params:
            params["xy"] = step.pop("xy")
        else:
            step.pop("xy", None)

        # anchor_ref：按名解析 Profile 锚点（vision 优先）
        if anchor_ref:
            if profile is None:
                self._last_resolve_error = f"锚点引用需 Profile: {anchor_ref}"
                return None
            el = self._find_anchor(profile, anchor_ref)
            if el is None:
                self._last_resolve_error = f"锚点未找到: {anchor_ref}"
                return None
            x, y, w, h = el.bounding_rect
            params["xy"] = [x + w // 2, y + h // 2]
            params["anchor_bbox"] = [x, y, w, h]
            if el.anchor_signature:
                params["anchor_signature"] = el.anchor_signature
            if el.page_context:
                params.setdefault("page_context", el.page_context)
            step.setdefault("target", anchor_ref)

        # v1.5: offset_from 锚点偏移换算（docs/17 §4.1）
        offset_from = params.pop("offset_from", None) or step.pop("offset_from", None)
        if offset_from and "xy" not in params:
            xy = self._resolve_offset(offset_from, profile)
            if xy is not None:
                cx, cy = xy
                # v1.5.2: per-axis 降级——缺失轴由 ratio_xy 或原始 xy 补全
                if cx is None or cy is None:
                    fallback_x, fallback_y = None, None
                    # 尝试 ratio_xy 补全缺失轴
                    ratio_xy_for_offset = params.get("ratio_xy") or step.get("ratio_xy")
                    if ratio_xy_for_offset:
                        ratio_xy_val = self._resolve_ratio(ratio_xy_for_offset, profile)
                        if ratio_xy_val:
                            if cx is None:
                                fallback_x = ratio_xy_val[0]
                            if cy is None:
                                fallback_y = ratio_xy_val[1]
                    # 尝试原始 xy 补全缺失轴
                    orig_xy = params.get("xy") or step.get("xy")
                    if orig_xy and isinstance(orig_xy, (list, tuple)) and len(orig_xy) == 2:
                        if cx is None and fallback_x is None:
                            fallback_x = orig_xy[0]
                        if cy is None and fallback_y is None:
                            fallback_y = orig_xy[1]
                    cx = cx if cx is not None else (fallback_x if fallback_x is not None else 0)
                    cy = cy if cy is not None else (fallback_y if fallback_y is not None else 0)
                    if cx is None or cy is None:
                        pass  # 仍无法补全，不设置 xy
                    else:
                        params["xy"] = [cx, cy]
                else:
                    params["xy"] = [cx, cy]

        # v1.5: ratio_xy 归一化坐标换算（docs/17 §3.2）
        ratio_xy = params.pop("ratio_xy", None)
        if ratio_xy and "xy" not in params:
            xy = self._resolve_ratio(ratio_xy, profile)
            if xy is not None:
                params["xy"] = list(xy)

        # 变量绑定："$NAME.center" / "$NAME.bbox"
        xy = params.get("xy")
        if isinstance(xy, str) and xy.startswith("$"):
            resolved = self._resolve_binding(xy, ctx)
            if resolved is None:
                self._last_resolve_error = f"变量未绑定: {xy}"
                return None
            params["xy"] = resolved
        step["params"] = params
        try:
            return Action.model_validate(step)
        except Exception as e:
            self._last_resolve_error = f"步骤非法: {e}"
            return None

    def _resolve_offset(self, offset_from: dict, profile):
        """offset_from 解析：参照锚点 relocate + 偏移（v1.5.2 per-axis 降级）。

        支持两种格式：
        - 新格式（per-axis）: {"x": {"ref": "A", "dx": 100}, "y": {"ref": "B", "dy": 200}}
        - 旧格式（兼容）:    {"ref": "A", "dx": 100, "dy": 200}
        X/Y 轴可使用不同参照锚点（如文件面板宽度变化时，X 参照面板边界，Y 参照工具栏）。

        返回 (cx, cy) 元组，单轴失败时该轴为 None（调用方负责补全）。
        双轴均失败或 profile 不可用时返回 None。
        """
        if not profile:
            return None

        # 检测格式：新格式有 "x" 和 "y" 键
        if "x" in offset_from and "y" in offset_from:
            # ── 新格式：X/Y 轴分离 ──
            x_spec = offset_from["x"]
            y_spec = offset_from["y"]
            x_ref_name = x_spec.get("ref", "")
            y_ref_name = y_spec.get("ref", "")
            dx = x_spec.get("dx", 0)
            dy = y_spec.get("dy", 0)

            # X 轴：解析参照锚点 → 取 X 中心 + 偏移
            cx = None
            x_el = self._find_anchor(profile, x_ref_name) if x_ref_name else None
            if x_el is not None:
                rx, ry, rw, rh = x_el.bounding_rect
                cx = rx + rw // 2 + dx
            else:
                logger.warning("offset_from X 轴参照缺失: ref=%s", x_ref_name)

            # Y 轴：解析参照锚点 → 取 Y 中心 + 偏移
            cy = None
            y_el = self._find_anchor(profile, y_ref_name) if y_ref_name else None
            if y_el is not None:
                cy = y_el.bounding_rect[1] + y_el.bounding_rect[3] // 2 + dy
            else:
                logger.warning("offset_from Y 轴参照缺失: ref=%s", y_ref_name)

            if cx is None and cy is None:
                return None  # 双轴均失败
            return (cx, cy)
        else:
            # ── 旧格式：统一参照锚点 ──
            ref_name = offset_from.get("ref", "")
            dx = offset_from.get("dx", 0)
            dy = offset_from.get("dy", 0)
            el = self._find_anchor(profile, ref_name)
            if el is None:
                return None
            x, y, w, h = el.bounding_rect
            cx = x + w // 2 + dx
            cy = y + h // 2 + dy
            return (cx, cy)

    def _resolve_ratio(self, ratio_xy: list, profile) -> Optional[tuple[int, int]]:
        """ratio_xy 解析：归一化比例 → 绝对坐标（docs/17 §3.2）"""
        if not isinstance(ratio_xy, (list, tuple)) or len(ratio_xy) != 2:
            return None
        # 从 profile 获取标定窗口尺寸
        if profile and hasattr(profile, "calibration_info"):
            cal_w, cal_h = profile.calibration_info.window_size
            if cal_w > 0 and cal_h > 0:
                from deskpilot.perception.coord_mapper import from_ratio
                return from_ratio((ratio_xy[0], ratio_xy[1]), (cal_w, cal_h))
        return None

    @staticmethod
    def _find_anchor(profile, name: str):
        """按名查找锚点：vision 优先，其次任意来源"""
        fallback = None
        for el in profile.interactive_elements:
            if el.name == name:
                if el.source == "vision":
                    return el
                fallback = fallback or el
        return fallback

    @staticmethod
    def _resolve_binding(ref: str, ctx: dict):
        """'$NAME.center' → [cx, cy]；'$NAME.bbox' → [x,y,w,h]"""
        try:
            var, attr = ref[1:].split(".", 1)
        except ValueError:
            return None
        bound = ctx.get(var)
        if not bound or not bound.get("ok"):
            return None
        if attr == "center":
            return bound.get("xy")
        if attr == "bbox":
            return bound.get("bbox")
        return None

    # ── O7 键盘事务合并 ─────────────────────────────────────────────

    @staticmethod
    def _is_keyboard_only(action: Action) -> bool:
        if action.expected_effect is not None:
            return False
        if action.type == ActionType.PRESS_SHORTCUT:
            return True
        return (action.type == ActionType.TYPE_TEXT
                and action.params.get("method") == "keyboard")

    def _run_keyboard_group(self, group: list[tuple[int, Action]], hwnd: int) -> dict:
        """连续键盘动作合并为单事务：一次聚焦 + 顺序发送（O7，v2.1 焦点预检）"""
        t0 = time.monotonic()
        first_step = group[0][0]
        try:
            if not self._focus_best_effort(hwnd):
                return {"step": first_step, "type": "keyboard_group", "ok": False,
                        "error": f"焦点切换失败（hwnd={hwnd} 未成为前台窗口，" 
                                 "键盘操作将发送到错误窗口）",
                        "duration_ms": int((time.monotonic() - t0) * 1000)}
            for _i, action in group:
                if action.type == ActionType.PRESS_SHORTCUT:
                    self.executor._press_single_shortcut(
                        action.shortcut or action.params.get("shortcut", "")
                        or action.params.get("keys", ""))
                else:
                    self.executor._send_keys(str(action.params.get("text", "")))
                time.sleep(_KEY_GROUP_INTERVAL)
            return {"step": first_step,
                    "type": "keyboard_group", "ok": True,
                    "method_used": "keyboard_group",
                    "count": len(group),
                    "duration_ms": int((time.monotonic() - t0) * 1000)}
        except Exception as e:
            return {"step": first_step, "type": "keyboard_group", "ok": False,
                    "error": str(e),
                    "duration_ms": int((time.monotonic() - t0) * 1000)}

    @staticmethod
    def _focus_best_effort(hwnd: int) -> bool:
        """尽力聚焦目标窗口（Alt 键技巧 + AttachThreadInput 强路径，v2.1 加固）。

        返回是否成功将目标窗口设为前台窗口。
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
            for _attempt in range(2):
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
            return False
