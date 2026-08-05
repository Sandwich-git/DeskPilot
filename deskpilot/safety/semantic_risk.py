"""SemanticRiskAnalyzer：语义风险识别 LLM 层（docs/04 §2.2，可选增强）。

三层过滤顺序（docs/07 §5.1 test_semantic_risk 验收口径）：
1. 静态快路径：静态分级 ≥ HIGH 直接返回（不消耗 LLM）
2. 关键词黑名单：命中敏感词直接按类别返回（不调用 LLM）
3. LLM 语义判定：仅歧义动作调用；超时/不可用 → 降级返回 MEDIUM 并审计记录

歧义判定条件：静态分级为 LOW 且动作文本含歧义信号词（歧义词表），
或动作类型为中等破坏性（toggle/select 等无明确语义指向）。
"""
from __future__ import annotations

import asyncio
import logging

from deskpilot.models import Action, RiskLevel
from deskpilot.safety import rules

logger = logging.getLogger(__name__)

# 歧义信号词：命中时认为需要 LLM 语义判定
_AMBIGUITY_HINTS = ("全部", "所有", "清空", "应用", "批量", "all", "apply",
                    "确认", "提交", "立即", "永久")

# LLM 判定超时（秒）
DEFAULT_LLM_TIMEOUT = 5.0


class SemanticRiskAnalyzer:
    """语义风险识别器（签名依据 docs/04 §2.2）"""

    def __init__(self, llm_client=None, llm_timeout: float = DEFAULT_LLM_TIMEOUT):
        self.llm = llm_client
        self.llm_timeout = llm_timeout

    async def analyze(self, action: Action, audit) -> RiskLevel:
        """三层过滤风险判定（仅歧义动作进入 LLM 层）。"""
        # ── 层 1：静态快路径 ──
        action_type = action.type.value if hasattr(action.type, "value") else str(action.type)
        static_risk = rules.classify_static_risk(action_type)
        if static_risk >= RiskLevel.HIGH:
            return static_risk

        # ── 层 2：关键词黑名单 ──
        for text in (action.target_element_name, action.params.get("text"),
                     action.task_summary):
            hit = rules.match_sensitive(text or "")
            if hit:
                level = rules.risk_from_keyword_category(hit[1])
                await self._log(audit, action, level, f"关键词命中: {hit[0]}")
                return level

        # ── 歧义判定：无歧义直接放行 ──
        if not self._is_ambiguous(action):
            return RiskLevel.LOW

        # ── 层 3：LLM 语义判定（超时/不可用降级）──
        if self.llm is None:
            await self._log(audit, action, RiskLevel.MEDIUM,
                            "歧义动作但 LLM 未配置，降级 MEDIUM")
            return RiskLevel.MEDIUM

        try:
            level = await asyncio.wait_for(
                self._llm_judge(action), timeout=self.llm_timeout)
        except (asyncio.TimeoutError, Exception) as e:  # noqa: BLE001 - 降级路径
            logger.warning("LLM 语义判定失败/超时，降级 MEDIUM: %s", e)
            await self._log(audit, action, RiskLevel.MEDIUM,
                            f"LLM 判定失败降级: {type(e).__name__}")
            return RiskLevel.MEDIUM

        await self._log(audit, action, level, "LLM 语义判定")
        return level

    # ── 内部 ─────────────────────────────────────────────────────────

    @staticmethod
    def _is_ambiguous(action: Action) -> bool:
        """歧义判定：动作文本含歧义信号词"""
        text = " ".join(filter(None, [
            action.target, action.target_element_name, action.task_summary,
        ])).lower()
        return any(hint in text for hint in _AMBIGUITY_HINTS)

    async def _llm_judge(self, action: Action) -> RiskLevel:
        """调用 LLM 判定风险等级；返回非法时按 MEDIUM 处理"""
        prompt = (
            "判断以下桌面自动化动作的风险等级，只回答 low/medium/high/critical：\n"
            f"动作类型: {action.type}\n目标: {action.target}\n"
            f"任务意图: {action.task_summary}\n窗口: {action.window_title}"
        )
        raw = await self.llm.complete(prompt)  # 调用方保证 async 接口
        return self._parse_level(raw)

    @staticmethod
    def _parse_level(raw) -> RiskLevel:
        """解析 LLM 输出为 RiskLevel（非法 → MEDIUM）"""
        if isinstance(raw, RiskLevel):
            return raw
        text = str(raw or "").strip().lower()
        for level in RiskLevel:
            if level.value in text:
                return level
        return RiskLevel.MEDIUM

    @staticmethod
    async def _log(audit, action: Action, level: RiskLevel, reason: str) -> None:
        """审计记录（audit 缺失时跳过）"""
        if audit is None:
            return
        try:
            await audit.log_risk_judgment(
                {"element": action.target_element_name, "target": action.target},
                level.value, reason)
        except Exception as e:  # noqa: BLE001 - 审计失败不阻塞主流程
            logger.warning("语义风险审计记录失败: %s", e)
