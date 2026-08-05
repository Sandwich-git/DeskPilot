"""SafetyGuard：安全护栏（docs/04 §2.1）。

MVP 两级风险判定（无 LLM 层）：静态分级（快路径）+ 关键词/场景规则。
语义风险 LLM 层（semantic_risk.py）已实现为可选装配（self.semantic）。
confirm 模式（Task.mode="confirm"）装配 ApprovalWorkflow 后，
HIGH 需限时确认 / CRITICAL 需显式批准，拒绝即阻断。
"""
from __future__ import annotations

import logging
from typing import Optional

from deskpilot.models import Action, RiskLevel
from deskpilot.safety import rules
from deskpilot.safety.approval import ApprovalWorkflow
from deskpilot.safety.audit import AuditLogger

logger = logging.getLogger(__name__)


class SafetyGuard:
    """安全护栏（签名依据 docs/04 §2.1；approval/semantic 可选装配）"""

    def __init__(self, audit: AuditLogger | None = None,
                 approval: Optional[ApprovalWorkflow] = None):
        self.audit = audit or AuditLogger()
        self.approval = approval  # confirm 模式装配后启用交互审批
        self.semantic = None  # SemanticRiskAnalyzer，可选装配

    async def approve(self, action: Action) -> bool:
        """操作审批：LOW/MEDIUM 放行；HIGH/CRITICAL 视 approval 装配情况：
        已装配 → 交互确认（拒绝即阻断）；未装配 → 记录后放行（MVP 默认）。"""
        risk = await self.resolve_risk(action)
        action.risk_level = risk
        if risk in (RiskLevel.LOW, RiskLevel.MEDIUM):
            await self.audit.log(action.model_dump(), context={"risk_level": risk.value,
                                                                 "approved_by": "system"})
            return True

        # HIGH/CRITICAL：装配了审批流 → 交互确认
        if self.approval is not None:
            if risk == RiskLevel.CRITICAL:
                ok = await self.approval.request_explicit(action)
            else:
                ok = await self.approval.request(action)
            approved_by = "user_confirm" if ok else "user_rejected"
            await self.audit.log(action.model_dump(),
                                 context={"risk_level": risk.value,
                                          "approved_by": approved_by})
            if not ok:
                logger.warning("高风险操作被用户拒绝（%s）: %s", risk.value, action.target)
            return ok

        # 未装配：记录后默认放行（auto 模式兼容行为）
        logger.warning("高风险操作（%s）: %s", risk.value, action.target)
        await self.audit.log(action.model_dump(), context={"risk_level": risk.value,
                                                             "approved_by": "auto_high"})
        return True

    async def resolve_risk(self, action: Action) -> RiskLevel:
        """两级风险判定（MVP：静态分级 + 关键词/场景规则）。"""
        static_risk = rules.classify_static_risk(action.type.value if hasattr(action.type, "value") else str(action.type))
        if static_risk >= RiskLevel.HIGH:
            return static_risk

        # 层 1：关键词命中（元素文本 / 输入内容 / 任务意图）
        for text in (action.target_element_name, action.params.get("text"), action.task_summary):
            hit = rules.match_sensitive(text or "")
            if hit:
                level = rules.risk_from_keyword_category(hit[1])
                await self.audit.log_risk_judgment({"element": action.target_element_name},
                                                   level.value, f"关键词命中: {hit[0]}")
                return level

        # 层 2：敏感窗口场景
        if rules.is_sensitive_app(action.window_title):
            await self.audit.log_risk_judgment({"window": action.window_title},
                                               RiskLevel.HIGH.value, "敏感窗口场景")
            return RiskLevel.HIGH

        # 层 3（LLM 语义判定）：MVP 不启用
        if self.semantic is not None:  # pragma: no cover - Day 8+
            return await self.semantic.analyze(action, self.audit)

        return RiskLevel.LOW

    async def dry_run_check(self, action: Action) -> dict:
        """dry_run 模式：只回显参数不执行（金融场景）。"""
        risk = rules.classify_static_risk(action.type.value if hasattr(action.type, "value") else str(action.type))
        return {
            "would_execute": True,
            "action_summary": f"将执行: {action.type} → {action.target}",
            "risk_level": risk.value,
            "parameters": action.params,
        }
