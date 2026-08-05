"""ApprovalWorkflow：操作审批交互（docs/04 §2.1）。

confirm 模式（CLI run --mode confirm）必做项：
- HIGH 风险：限时确认，超时默认拒绝（settings.confirm_timeout_seconds）
- CRITICAL 风险：显式批准（必须输入 y/yes 才放行）

交互实现为终端 input()（阻塞放 asyncio.to_thread），
自动/测试场景可注入 decision_fn（(action, level) -> bool）替代交互。
"""
from __future__ import annotations

import asyncio
import logging
from typing import Callable, Optional

from deskpilot.config import get_settings
from deskpilot.models import Action, RiskLevel

logger = logging.getLogger(__name__)

# 非交互决策函数签名：(action, risk_level) -> bool
DecisionFn = Callable[[Action, RiskLevel], bool]


class ApprovalWorkflow:
    """操作审批（签名依据 docs/04 §2.1）"""

    def __init__(self, decision_fn: Optional[DecisionFn] = None,
                 timeout: Optional[int] = None):
        self.decision_fn = decision_fn
        self.timeout = timeout if timeout is not None else get_settings().confirm_timeout_seconds

    async def request(self, action: Action, timeout: Optional[int] = None) -> bool:
        """HIGH 风险确认（超时默认拒绝）。"""
        return await self._ask(action, RiskLevel.HIGH, timeout or self.timeout,
                               require_explicit=False)

    async def request_explicit(self, action: Action,
                               timeout: Optional[int] = None) -> bool:
        """CRITICAL 风险显式批准（仅 y/yes 通过）。"""
        return await self._ask(action, RiskLevel.CRITICAL, timeout or self.timeout,
                               require_explicit=True)

    # ── 内部 ─────────────────────────────────────────────────────────

    async def _ask(self, action: Action, level: RiskLevel, timeout: int,
                   require_explicit: bool) -> bool:
        # 注入式决策（自动/测试场景）
        if self.decision_fn is not None:
            approved = bool(self.decision_fn(action, level))
            logger.info("审批（注入决策）: %s → %s", action.target, approved)
            return approved

        prompt = self._build_prompt(action, level, require_explicit)
        try:
            answer = await asyncio.wait_for(
                asyncio.to_thread(self._read_input, prompt), timeout=timeout)
        except asyncio.TimeoutError:
            logger.warning("审批超时（%ss），默认拒绝: %s", timeout, action.target)
            return False

        if require_explicit:
            return answer.strip().lower() in ("y", "yes")
        # 普通确认：空输入（直接回车）视为确认，n/no 拒绝
        return answer.strip().lower() not in ("n", "no")

    @staticmethod
    def _build_prompt(action: Action, level: RiskLevel, require_explicit: bool) -> str:
        hint = "输入 y 显式批准" if require_explicit else "回车确认 / n 拒绝"
        return (f"[DeskPilot 安全审批] {level.value.upper()} 风险操作: "
                f"{action.type.value} → {action.target or '(未命名)'} "
                f"（任务: {action.task_summary[:40]}）[{hint}, 超时自动拒绝]: ")

    @staticmethod
    def _read_input(prompt: str) -> str:  # pragma: no cover - 交互终端
        try:
            return input(prompt)
        except EOFError:
            return "n"  # 无交互终端（如 CI）→ 拒绝
