"""VerifierAgent：任务级最终验证（docs/03 §3.4）。

与 profile/verifier.ResultVerifier（单步验证）分工：本 Agent 做跨步骤的任务级终验。
多信号综合判定：
1. 复用 ResultVerifier 四信号（像素/UIA 变化/预期元素/错误对话框）
2. 任务级预期元素（task.context["expected_element"]）在 after 观测中命中
3. 全信号缺失时返回 passed=None（交人工/录像复核，C11 降级）
"""
from __future__ import annotations

import logging
from typing import Any, Optional

from deskpilot.models import Action, Observation, Task, VerificationResult
from deskpilot.profile.verifier import ResultVerifier

logger = logging.getLogger(__name__)


class VerifierAgent:
    """结果验证 Agent（签名依据 docs/03 §3.4）"""

    def __init__(self, result_verifier: Optional[ResultVerifier] = None):
        self.result_verifier = result_verifier or ResultVerifier()

    async def verify(
        self, task: Task, before: Observation, after: Observation, action: Action
    ) -> VerificationResult:
        """任务级多信号综合验证。

        步骤：
        ① 任务级预期元素注入（task.context.expected_element 优先于 action 级）
        ② 委托 ResultVerifier 四信号加权
        ③ passed=None（全信号缺失）时附加 UIA 变化启发式兜底判定
        """
        expected = self._task_expected_element(task)
        effective_action = action
        if expected and not action.expected_element:
            effective_action = action.model_copy(
                update={"expected_element": expected})

        result = await self.result_verifier.verify(
            effective_action, before, after)

        # 全信号缺失 → UIA 变化启发式兜底（避免全 None 阻塞链路）
        if result.passed is None:
            heuristic = self._heuristic_fallback(before, after)
            if heuristic is not None:
                logger.info("VerifierAgent 启发式兜底判定: passed=%s", heuristic)
                return VerificationResult(
                    passed=heuristic,
                    confidence=0.3 if heuristic else 0.1,
                    checks=result.checks + [{"signal": "heuristic_uia_change",
                                             "passed": heuristic}],
                    failure_reason=None if heuristic else "无可观测状态变化",
                )
        return result

    # ── 内部 ─────────────────────────────────────────────────────────

    @staticmethod
    def _task_expected_element(task: Task) -> Optional[str]:
        """从 task.context 提取任务级预期元素（兼容多种键名）"""
        ctx: dict[str, Any] = task.context or {}
        for key in ("expected_element", "expect_element", "expected"):
            value = ctx.get(key)
            if isinstance(value, str) and value:
                return value
        return None

    @staticmethod
    def _heuristic_fallback(before: Observation, after: Observation) -> Optional[bool]:
        """全信号缺失时的启发式：元素数量/指纹是否变化；两侧元素列表均为空 → None"""
        if before.elements is None and after.elements is None:
            return None
        pre = before.elements or []
        post = after.elements or []
        if len(pre) != len(post):
            return True
        pre_fp = {(e.get("name"), e.get("control_type")) for e in pre}
        post_fp = {(e.get("name"), e.get("control_type")) for e in post}
        return pre_fp != post_fp
