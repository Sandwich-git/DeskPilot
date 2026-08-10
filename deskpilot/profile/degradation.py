"""DegradationStrategy：Profile 不完整时的分层降级（docs/02，C08）。

三档阈值（docs/07 §5.1 test_degradation 验收口径）：
- completeness ≥0.8：直接使用 Profile 推理路径
- 0.5 ≤ completeness < 0.8：Profile 路径 + 实时 UIA 补充扫描（scanner 注入）
- completeness < 0.5：纯实时扫描（Profile 不可信，等价视觉/实时兜底）

check_profile_completeness 对「目标操作」而非全局：命中快捷键 1.0 /
菜单 0.9 / 元素直点 0.8 / 仅全局 completeness 可参考 0.5×全局值。
"""
from __future__ import annotations

import logging
from typing import Callable, Optional

from deskpilot.models import ActionType, Observation
from deskpilot.profile.consumer import fuzzy_match
from deskpilot.profile.planner import OperationPath, PathPlanner

logger = logging.getLogger(__name__)

# 三档阈值（C08）
TIER_DIRECT = 0.8
TIER_SUPPLEMENT = 0.5

# 实时扫描器签名：(target_intent, current_state) -> Optional[OperationPath]
ScannerFunc = Callable[[str, Observation], Optional[OperationPath]]


class DegradationStrategy:
    """分层降级策略（签名依据 docs/02）"""

    def __init__(self, profile_consumer, scanner: Optional[ScannerFunc] = None):
        """
        Args:
            profile_consumer: ProfileConsumer（可为空 Profile 消费者）
            scanner: 实时 UIA 补充扫描回调（注入解耦，便于测试与降级）
        """
        self.consumer = profile_consumer
        self.scanner = scanner
        self.planner = PathPlanner(profile_consumer)
        # v2.0 缺口 4：覆盖度评分缓存（同一任务内 intent 不变，避免重复遍历）
        self._completeness_cache: dict[str, float] = {}

    async def handle_incomplete_profile(
        self, target_intent: str, current_state: Observation
    ) -> OperationPath:
        """处理不完整 Profile，返回可执行路径。

        - ≥0.8：直接 planner 路径（可能为空路径，调用方继续兜底）
        - 0.5-0.8：planner 路径；为空则实时扫描补充
        - <0.5：跳过 Profile，直接实时扫描（纯兜底）
        """
        completeness = self.check_profile_completeness(target_intent)

        if completeness >= TIER_DIRECT:
            logger.info("降级档位: direct（completeness=%.2f）", completeness)
            return await self.planner.plan_path(target_intent, current_state)

        if completeness >= TIER_SUPPLEMENT:
            logger.info("降级档位: supplement（completeness=%.2f）", completeness)
            path = await self.planner.plan_path(target_intent, current_state)
            if path.steps:
                return path
            return self._scan_fallback(target_intent, current_state, "supplement")

        logger.info("降级档位: realtime_scan（completeness=%.2f）", completeness)
        return self._scan_fallback(target_intent, current_state, "realtime")

    def check_profile_completeness(self, target_intent: str) -> float:
        """检查 Profile 对目标操作的覆盖度（0-1）。

        v2.0 缺口 4：同一 intent 结果缓存，多步任务避免重复遍历。
        目标操作维度评分：快捷键命中 1.0 > 菜单命中 0.9 > 元素直点 0.8；
        均未命中时回退 0.5 × 全局 completeness（空 Profile → 0.0）。
        """
        profile = self.consumer.profile
        if not target_intent:
            return 0.0
        # L1 缓存快路径
        cached = self._completeness_cache.get(target_intent)
        if cached is not None:
            return cached

        for sc in profile.known_shortcuts:
            if sc.is_available and fuzzy_match(sc.action, target_intent):
                self._completeness_cache[target_intent] = 1.0
                return 1.0
        for mp in profile.menu_structure:
            if mp.path and fuzzy_match(mp.path[-1], target_intent):
                self._completeness_cache[target_intent] = 0.9
                return 0.9
        if self.consumer.get_element_for_action(target_intent) is not None:
            self._completeness_cache[target_intent] = 0.8
            return 0.8

        # 未命中任何操作入口：按全局覆盖度打折（空 Profile → 0.0）
        result = round(0.5 * profile.completeness, 3)
        self._completeness_cache[target_intent] = result
        return result

    def tier_of(self, completeness: float) -> str:
        """覆盖度 → 档位名（direct / supplement / realtime_scan）"""
        if completeness >= TIER_DIRECT:
            return "direct"
        if completeness >= TIER_SUPPLEMENT:
            return "supplement"
        return "realtime_scan"

    # ── 内部 ─────────────────────────────────────────────────────────

    def _scan_fallback(self, target_intent: str, current_state: Observation,
                       reason: str) -> OperationPath:
        """实时扫描兜底；未命中再接语义键鼠兜底链（阶段 C 最小版）。

        降级链：实时扫描（UIA 元素模糊匹配）→ planner.plan_semantic_fallback
        （快捷键 → Alt 助记符链 → 常识快捷键，均不依赖 UIA 元素可达性）→ 空路径。
        """
        if self.scanner is not None:
            path = self.scanner(target_intent, current_state)
            if path is not None and path.steps:
                path.method = path.method or "realtime_scan"
                return path
            logger.info("实时扫描未命中（intent=%s, reason=%s），尝试语义键鼠兜底链",
                        target_intent, reason)
        else:
            logger.warning("实时扫描器未注入（reason=%s），直接尝试语义键鼠兜底链", reason)

        semantic = self.planner.plan_semantic_fallback(target_intent)
        if semantic.steps:
            logger.info("语义键鼠兜底命中（intent=%s → %s）", target_intent, semantic.method)
            return semantic
        return OperationPath(steps=[], method="")


def build_realtime_scanner(window_hwnd_getter=None) -> ScannerFunc:
    """构造基于 UIAFocusScanner 的实时补充扫描器（供 operator 装配用）。

    MVP 简化：在当前 Observation 的元素中按名称模糊匹配生成 CLICK 步骤，
    避免重复拉起 UIA 全量扫描（快速补充路径）。
    """
    from deskpilot.models import Action

    def _scan(target_intent: str, current_state: Observation) -> Optional[OperationPath]:
        for el in (current_state.elements or []):
            name = el.get("name") or ""
            if name and fuzzy_match(name, target_intent):
                action = Action(
                    type=ActionType.CLICK,
                    target=target_intent,
                    target_element_name=name,
                    target_automation_id=el.get("automation_id"),
                    task_summary=target_intent,
                )
                return OperationPath(steps=[action], method="realtime_scan")
        return None

    return _scan
