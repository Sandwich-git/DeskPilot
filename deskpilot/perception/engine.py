"""PerceptionEngine：渐进式并行感知引擎（docs/01 §3.1 / §4.1）。

MVP 实现范围（G3）：
- L0 窗口快照（一级子元素 + 模糊匹配，≤30ms）
- L1 UIA 聚焦扫描 + 截图并行（≤150ms 简单软件）
- L2 OmniParser 盲区补全：omni_enabled=False 时跳过（桩保留）
- L3 LLM 单次决策：decide() 接入 LLMClient；默认 host_reuse（不配 Key）时
  抛 LLMUnavailableError，operator 上报宿主代答或降级纯规则（docs/05 §6.3）

退出判据（docs/01 §4.2 _uia_sufficient）：目标命中 + 可交互密度达标（双条件）。
L2 禁用且 L1 不足时：仍返回 L1 结果（不因缺 L2 阻塞主流程）。
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from typing import Optional

from deskpilot.config import get_settings
from deskpilot.llm.client import LLMClient
from deskpilot.llm.prompts import DECIDE_PROMPT
from deskpilot.models import (
    Action,
    ActionType,
    DecisionOutput,
    Observation,
    StepRecord,
    Task,
    TaskComplete,
    TaskFailed,
)
from deskpilot.perception.element_fusion import ElementFusion
from deskpilot.perception.screenshot import ScreenCapture
from deskpilot.perception.uia_scanner import UIAFocusScanner
from deskpilot.profile.models import UIAElement

logger = logging.getLogger(__name__)


class PerceptionEngine:
    """渐进式并行感知引擎（签名依据 docs/01 §3.1）"""

    def __init__(
        self,
        config=None,
        scanner: Optional[UIAFocusScanner] = None,
        screen: Optional[ScreenCapture] = None,
        fusion: Optional[ElementFusion] = None,
        llm: Optional[LLMClient] = None,
        min_interactive: int = 10,
    ):
        settings = get_settings()
        self.config = config
        self.scanner = scanner or UIAFocusScanner(
            max_depth=settings.uia_max_depth, max_elements=settings.uia_max_elements
        )
        self.screen = screen or ScreenCapture(
            use_print_window=settings.screenshot_use_print_window,
            client_area_only=settings.screenshot_client_area_only,
        )
        self.fusion = fusion or ElementFusion()
        self.llm = llm  # 延迟创建：host_reuse（默认）时 decide() 才抛 LLMUnavailableError
        self.min_interactive = min_interactive

    # ── 渐进感知主入口 ───────────────────────────────────────────────

    async def observe(self, hwnd: int, target_hint: str = "") -> Observation:
        """渐进感知：L0 → L1（→L2 桩）。返回融合元素列表 + 截图。"""
        start = time.monotonic()

        # ── L0：窗口快照（一级子元素）──
        top_level = await self.scanner.scan_top_level(hwnd)
        if target_hint and self._can_resolve_l0(top_level, target_hint):
            return Observation(
                layer="L0",
                elements=[e.model_dump() for e in top_level],
                latency_ms=self._elapsed_ms(start),
                hwnd=hwnd,
                window_title=self._window_title(hwnd),
            )

        # ── L1：UIA 聚焦扫描 + 截图并行 ──
        uia_elements, screenshot = await asyncio.gather(
            self.scanner.scan(hwnd, target_hint),
            asyncio.to_thread(self._safe_capture, hwnd),
        )

        elements = self.fusion.merge(uia_elements, [])  # MVP 无 vision 输入
        sufficient = self._uia_sufficient(elements, target_hint)

        # ── L2：OmniParser 盲区补全（MVP 默认关闭，桩保留）──
        if not sufficient and get_settings().omni_enabled:
            elements = await self._fill_blind_spots(screenshot, elements)

        return Observation(
            layer="L1",
            elements=[e.model_dump() for e in elements],
            screenshot=screenshot,
            latency_ms=self._elapsed_ms(start),
            hwnd=hwnd,
            window_title=self._window_title(hwnd),
        )

    async def quick_observe(self, hwnd: int) -> Observation:
        """快速感知（仅 L1，用于操作后验证）"""
        start = time.monotonic()
        uia_elements, screenshot = await asyncio.gather(
            self.scanner.scan(hwnd, ""),
            asyncio.to_thread(self._safe_capture, hwnd),
        )
        return Observation(
            layer="L1",
            elements=[e.model_dump() for e in uia_elements],
            screenshot=screenshot,
            latency_ms=self._elapsed_ms(start),
            hwnd=hwnd,
        )

    # ── L3 决策 ─────────────────────────────────────────────────────

    async def decide(
        self, observation: Observation, task: Task, history: list[StepRecord],
        profile_context: str = "",
    ) -> DecisionOutput:
        """L3 LLM 单次决策（docs/01 §3.1 decide；host_reuse 模式抛 LLMUnavailableError）

        v2.0 缺口 5：新增 profile_context 参数，有 Profile 时注入快捷键/经验路径信息。
        """
        client = self.llm or LLMClient()
        self.llm = client

        elements_desc = json.dumps(
            [{"name": e.get("name"), "control_type": e.get("control_type"),
              "shortcut": e.get("accelerator_key")}
             for e in (observation.elements or [])[:30]],
            ensure_ascii=False,
        )
        history_desc = json.dumps(
            [{"step": h.step, "action": h.action.get("type"), "success": h.success}
             for h in history[-5:]],
            ensure_ascii=False,
        )
        prompt = DECIDE_PROMPT.format(
            goal=task.current_goal or task.description,
            history=history_desc,
            elements=elements_desc,
            profile_context=profile_context,
        )

        if observation.screenshot:
            text = await asyncio.to_thread(client.chat_vision, prompt, observation.screenshot)
        else:
            text = await asyncio.to_thread(client.chat_text, prompt)
        return self.parse_decision(text)

    @staticmethod
    def parse_decision(text: str) -> DecisionOutput:
        """解析 LLM 输出为 Action / TaskComplete / TaskFailed（容错：剥离 markdown 围栏）"""
        match = re.search(r"\{.*\}", text, re.DOTALL)
        if not match:
            from deskpilot.exceptions import LLMResponseInvalid
            raise LLMResponseInvalid(f"LLM 输出无 JSON: {text[:200]}")
        data = json.loads(match.group(0))

        action_type = str(data.get("type", "")).lower()
        if action_type == "task_complete":
            return TaskComplete(reason=data.get("reason", ""))
        if action_type == "task_failed":
            return TaskFailed(reason=data.get("reason", "LLM 判定失败"))
        try:
            return Action.model_validate(data)
        except Exception:
            # 兜底：仅取核心字段构造
            return Action(
                type=ActionType(action_type) if action_type in ActionType._value2member_map_ else ActionType.CLICK,
                target=str(data.get("target", "")),
                params=data.get("params", {}) if isinstance(data.get("params"), dict) else {},
                shortcut=data.get("shortcut"),
            )

    # ── 内部：退出判据与工具 ─────────────────────────────────────────

    def _can_resolve_l0(self, top_level: list[UIAElement], hint: str) -> bool:
        """L0 退出判据：目标在一级子元素中命中（docs/01 _can_resolve_l0）"""
        return any(UIAFocusScanner.fuzzy_match(e.name, hint) for e in top_level)

    def _uia_sufficient(
        self, elements: list[UIAElement], target_hint: str
    ) -> bool:
        """L1 退出判据（docs/01 §4.2 双条件）：目标命中 + 可交互密度达标"""
        if not elements:
            return False
        target_hit = (
            not target_hint
            or any(UIAFocusScanner.fuzzy_match(e.name, target_hint) for e in elements)
        )
        density_ok = len(elements) >= self.min_interactive
        return target_hit and density_ok

    async def _fill_blind_spots(
        self, screenshot: Optional[bytes], elements: list[UIAElement]
    ) -> list[UIAElement]:
        """L2 盲区补全桩（omni_enabled=True 时由 VisionBlindFiller 实现，Day 7+）"""
        logger.info("L2 盲区补全未启用（MVP），跳过")
        return elements

    def _safe_capture(self, hwnd: int) -> Optional[bytes]:
        """截图失败不阻塞感知（返回 None，验证层按信号缺失处理）"""
        try:
            return self.screen.capture_client(hwnd)
        except Exception as e:
            logger.warning("截图失败: %s", e)
            return None

    @staticmethod
    def _window_title(hwnd: int) -> str:
        try:
            import win32gui

            return win32gui.GetWindowText(hwnd)
        except Exception:
            return ""

    @staticmethod
    def _elapsed_ms(start: float) -> int:
        return int((time.monotonic() - start) * 1000)
