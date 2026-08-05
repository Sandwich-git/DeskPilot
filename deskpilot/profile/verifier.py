"""ResultVerifier：单步结果验证 - 四信号加权版（docs/02 §4 / G7）。

信号权重（docs/02 B4）：
1. 像素变化      0.2（前后截图变化像素占比 > 阈值）
2. UIA 状态变化  0.3（元素数量/指纹差异）
3. 预期元素出现  0.4（action.expected_element 在 post 元素中命中）
4. 无错误对话框  0.1（post 元素中未检出错误对话框特征）

缺失信号归一化（C11）：仅按可用信号计算置信度（confidence = score / available_weight）；
全信号缺失返回 passed=None（待复核，交 VerifierAgent）。
"""
from __future__ import annotations

import io
import logging
from typing import Any, Optional

from deskpilot.models import Action, Observation, VerificationResult

logger = logging.getLogger(__name__)

WEIGHTS = {
    "pixel": 0.2,
    "uia": 0.3,
    "expected_element": 0.4,
    "error_dialog": 0.1,
    "text_value": 0.5,   # TYPE_TEXT 文本值检查（确定性信号，命中加权最高）
}
DEFAULT_PIXEL_THRESHOLD = 0.05  # 变化像素占比阈值（%，灰度差>8 的像素）
PIXEL_PER_PIXEL_THRESHOLD = 8   # 单像素灰度差判定阈值（0-255）
PASS_THRESHOLD = 0.5

# 错误对话框名称特征（多语言常见关键词）
_ERROR_DIALOG_KEYWORDS = (
    "错误", "失败", "异常", "警告", "无法", "error", "fail", "exception",
    "cannot", "unable", "crash", "not responding",
)


class ResultVerifier:
    """单步结果验证器（签名依据 docs/02 §4；四信号加权版）"""

    def __init__(self, pixel_threshold: float = DEFAULT_PIXEL_THRESHOLD,
                 weights: Optional[dict[str, float]] = None):
        self.pixel_threshold = pixel_threshold
        self.weights = weights or dict(WEIGHTS)

    async def verify(
        self, action: Action, pre_state: Observation, post_state: Observation,
        popup_events: Optional[list[dict]] = None,
        text_check: bool = False,
    ) -> VerificationResult:
        """四信号加权验证（缺失信号自动归一化，C11）。

        popup_events：PopupDetector/DialogExtractor 检测到的弹窗事件（docs/10）。
        提供时，信号 4（错误对话框）优先消费真实弹窗检测结果，
        弹窗正文作为 failure_reason 回传；否则回退主窗口元素启发式。

        text_check：TYPE_TEXT 场景显式开启文本值检查（信号 5，确定性信号）；
        默认关闭避免非执行场景（单测/离线分析）触发真实 UIA 读取。
        """
        checks: list[dict[str, Any]] = []
        score = 0.0
        available_weight = 0.0

        # ── 信号 1：像素变化（前后截图齐全才可用）──
        if pre_state.screenshot and post_state.screenshot:
            diff = self._pixel_diff(pre_state.screenshot, post_state.screenshot)
            if diff is not None:
                passed = diff > self.pixel_threshold
                self._accumulate(checks, "pixel_changed", passed, diff,
                                 WEIGHTS["pixel"])
                available_weight += WEIGHTS["pixel"]
                score += WEIGHTS["pixel"] if passed else 0.0

        # ── 信号 2：UIA 状态变化（前后元素列表齐全才可用）──
        if pre_state.elements is not None and post_state.elements is not None:
            changed = self._uia_changed(pre_state.elements, post_state.elements)
            checks.append({"signal": "uia_changed", "passed": changed})
            available_weight += WEIGHTS["uia"]
            score += WEIGHTS["uia"] if changed else 0.0

        # ── 信号 3：预期元素出现（仅 action 声明 expected_element 时可用）──
        if action.expected_element and post_state.elements is not None:
            found = self._element_exists(post_state.elements, action.expected_element)
            checks.append({"signal": "expected_element", "passed": found,
                           "target": action.expected_element})
            available_weight += WEIGHTS["expected_element"]
            score += WEIGHTS["expected_element"] if found else 0.0

        # ── 信号 4：无错误对话框（优先消费真实弹窗检测结果，docs/10）──
        error_popup_body = self._popup_error_body(popup_events)
        if error_popup_body is not None:
            # 检测到真实错误弹窗 → 信号失败，正文作为失败原因回传
            checks.append({"signal": "no_error_dialog", "passed": False,
                           "popup_body": error_popup_body})
            available_weight += WEIGHTS["error_dialog"]
            # score 不加分（失败）
        elif post_state.elements is not None:
            has_error = self._has_error_dialog(post_state.elements)
            passed = not has_error
            checks.append({"signal": "no_error_dialog", "passed": passed})
            available_weight += WEIGHTS["error_dialog"]
            score += WEIGHTS["error_dialog"] if passed else 0.0

        # ── 信号 5：TYPE_TEXT 文本值检查（确定性信号；读取失败计缺失）──
        if (text_check and action.type.value == "type_text"
                and action.params.get("text")):
            text_ok = self._text_value_contains(action.params["text"])
            if text_ok is not None:
                checks.append({"signal": "text_value", "passed": text_ok})
                available_weight += WEIGHTS["text_value"]
                score += WEIGHTS["text_value"] if text_ok else 0.0

        # ── 归一化与判定 ──
        if available_weight == 0:
            return VerificationResult(
                passed=None, confidence=0.0, checks=checks,
                failure_reason="全信号缺失，交 VerifierAgent 复核（C11 降级）",
            )

        confidence = score / available_weight
        passed = confidence >= PASS_THRESHOLD
        # 错误弹窗正文优先作为失败原因回传（支撑重规划）
        if not passed:
            reason = error_popup_body if error_popup_body else "验证信号未达阈值"
        else:
            reason = None
        return VerificationResult(
            passed=passed,
            confidence=round(confidence, 3),
            checks=checks,
            failure_reason=reason,
        )

    # ── 信号实现 ─────────────────────────────────────────────────────

    @staticmethod
    def _pixel_diff(png_a: bytes, png_b: bytes) -> Optional[float]:
        """前后截图变化像素占比（%，灰度差>8 计为变化）；解析失败返回 None。

        用占比而非均值：少量文本输入在均值口径下信号极弱（实测仅 ~0.46），
        占比口径对局部变化敏感且对整体渲染噪声鲁棒。
        """
        try:
            from PIL import Image, ImageChops

            size = (320, 180)  # 降采样加速
            ia = Image.open(io.BytesIO(png_a)).convert("L").resize(size)
            ib = Image.open(io.BytesIO(png_b)).convert("L").resize(size)
            diff = ImageChops.difference(ia, ib)
            hist = diff.histogram()
            total = sum(hist)
            changed = sum(hist[PIXEL_PER_PIXEL_THRESHOLD + 1:])
            return changed / total * 100 if total else 0.0
        except Exception as e:
            logger.warning("像素对比失败（按信号缺失处理）: %s", e)
            return None

    @staticmethod
    def _uia_changed(pre_elements: list[dict], post_elements: list[dict]) -> bool:
        """UIA 状态变化：元素数量或（名称+类型+位置）集合差异"""
        if len(pre_elements) != len(post_elements):
            return True

        def _fingerprint(elements: list[dict]) -> set:
            return {
                (e.get("name"), e.get("control_type"), tuple(e.get("bounding_rect") or ()))
                for e in elements
            }

        return _fingerprint(pre_elements) != _fingerprint(post_elements)

    @staticmethod
    def _element_exists(elements: list[dict], expected_name: str) -> bool:
        """预期元素检测：名称双向子串匹配"""
        lowered = expected_name.lower()
        for el in elements:
            name = (el.get("name") or "")
            if name and (lowered in name.lower() or name.lower() in lowered):
                return True
        return False

    @staticmethod
    def _popup_error_body(popup_events: Optional[list[dict]]) -> Optional[str]:
        """从弹窗事件中提取首个错误弹窗正文；无错误弹窗返回 None。

        popup_events 结构：[{"dialog": {"popup_type": "error", "body": ...}, ...}]
        """
        if not popup_events:
            return None
        for ev in popup_events:
            dialog = ev.get("dialog") or {}
            if dialog.get("popup_type") == "error":
                return dialog.get("body") or dialog.get("title") or "检测到错误弹窗"
        return None

    @staticmethod
    def _has_error_dialog(elements: list[dict]) -> bool:
        """错误对话框检测：Window/Dialog 类控件且名称含错误关键词"""
        for el in elements:
            ct = el.get("control_type") or ""
            if ct not in ("Window", "Dialog", "Pane"):
                continue
            name = (el.get("name") or "").lower()
            if any(kw in name for kw in _ERROR_DIALOG_KEYWORDS):
                return True
        return False

    @staticmethod
    def _accumulate(checks: list[dict], signal: str, passed: bool,
                    value: float, weight: float) -> None:
        checks.append({"signal": signal, "passed": passed,
                       "value": round(value, 4), "weight": weight})

    @staticmethod
    def _text_value_contains(expected: str) -> Optional[bool]:
        """读取目标窗口文本区（Document/Edit）判断是否含目标文本。

        目标窗口：前台窗口优先；无前台（非交互会话）时回退扫描顶层窗口
        找第一个含 Document/Edit 控件的窗口。返回 True/False；
        UIA 不可达或未找到文本控件返回 None（计信号缺失）。
        仅用于 TYPE_TEXT 验证，异常不阻塞主流程。
        """
        try:  # pragma: no cover - 依赖真实系统
            import uiautomation as auto

            win = auto.GetForegroundControl()
            if win is None:
                win = ResultVerifier._find_text_window(auto)
            if win is None:
                return None
            for ct_name in ("Document", "Edit"):
                ct = getattr(auto.ControlType, f"{ct_name}Control", None)
                if ct is None:
                    continue
                try:
                    ctrl = win.Control(ControlType=ct, searchDepth=12)
                    if not ctrl.Exists(2, 0.2):
                        continue
                except Exception:
                    continue
                value = ""
                try:
                    tp = ctrl.GetPattern(auto.PatternId.TextPattern)
                    if tp is not None:
                        value = tp.DocumentRange.GetText(-1) or ""
                except Exception:
                    pass
                if not value:
                    try:
                        vp = ctrl.GetPattern(auto.PatternId.ValuePattern)
                        if vp is not None:
                            value = vp.GetValue() or ""
                    except Exception:
                        pass
                return expected in value
            return None
        except Exception as e:
            logger.warning("文本值检查不可用（按信号缺失处理）: %s", e)
            return None

    @staticmethod
    def _find_text_window(auto):
        """无前台窗口时的回退：顶层窗口中找第一个含 Document/Edit 的窗口。"""
        try:  # pragma: no cover - 依赖真实系统
            root = auto.GetRootControl()
            for win in root.GetChildren():
                try:
                    if not win.Name:
                        continue
                    for ct_name in ("Document", "Edit"):
                        ct = getattr(auto.ControlType, f"{ct_name}Control", None)
                        if ct is None:
                            continue
                        ctrl = win.Control(ControlType=ct, searchDepth=8)
                        if ctrl.Exists(0.5, 0.1):
                            return win
                except Exception:
                    continue
            return None
        except Exception:
            return None
