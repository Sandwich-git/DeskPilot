"""RetryStrategy：失败重试与备选路径切换（docs/02 §5 功能点 h / §6.4）。

流程（docs/02 §6.4）：
操作失败 → 重试次数 < 2 → 相同操作重试
        → 否则切换备选路径：快捷键 → 菜单路径 → 元素直点 → None（放弃）

实现要点：
- 每意图重试预算 retry_max（默认 2，含同动作重试）
- 备选路径由 PathPlanner 按「排除已失败方法」重新推理
- verification.passed=False 或 new_obs 无变化都视为需要重试的信号
"""
from __future__ import annotations

import logging
from typing import Optional

from deskpilot.models import Action, ActionType, Observation, VerificationResult
from deskpilot.profile.planner import OperationPath, PathPlanner

logger = logging.getLogger(__name__)


class RetryStrategy:
    """失败重试策略（签名依据 docs/02 §5）"""

    def __init__(self, planner: Optional[PathPlanner] = None, retry_max: int = 2):
        self.planner = planner
        self.retry_max = retry_max
        # 每意图计数：{(intent): 已重试次数}
        self._attempts: dict[str, int] = {}
        # 每意图已失败的方法集合，避免循环切换
        self._failed_methods: dict[str, set[str]] = {}

    def reset(self) -> None:
        """新任务开始前重置计数"""
        self._attempts.clear()
        self._failed_methods.clear()

    async def handle_failure(
        self,
        action: Action,
        operation_path: Optional[OperationPath],
        verification: VerificationResult,
        new_obs: Observation,
    ) -> Optional[Action]:
        """失败后返回备选 Action；无法重试返回 None。

        策略：预算内先同动作重试一次，随后排除已失败方法重新推理路径。
        """
        intent = action.target or action.task_summary
        attempts = self._attempts.get(intent, 0)
        current_method = self._method_of(action, operation_path)

        # ── 预算耗尽 → 放弃 ──
        if attempts >= self.retry_max:
            logger.info("重试预算耗尽（intent=%s, attempts=%d）", intent, attempts)
            return None
        self._attempts[intent] = attempts + 1

        # ── 第 1 次失败：同动作重试（瞬态失败最常见），方法暂不计失败 ──
        if attempts == 0:
            logger.info("同动作重试（intent=%s, action=%s）", intent, action.type)
            return action.model_copy(deep=True)

        # ── 后续失败：当前方法计入失败集，排除后重新推理 ──
        self._failed_methods.setdefault(intent, set()).add(current_method or "")
        return await self._alternative_action(intent)

    # ── 内部 ─────────────────────────────────────────────────────────

    async def _alternative_action(self, intent: str) -> Optional[Action]:
        """排除已失败方法后重新推理路径（快捷键→菜单→直点 优先级链）"""
        if self.planner is None or not intent:
            return None

        failed = self._failed_methods.get(intent, set())
        path = await self.planner.plan_path(intent, exclude=failed)
        if path.steps:
            logger.info("切换备选路径（intent=%s → %s，已排除 %s）",
                        intent, path.method, sorted(failed))
            return path.steps[0]
        logger.info("无可用备选路径（intent=%s，已排除 %s）", intent, sorted(failed))
        return None

    @staticmethod
    def _method_of(action: Action, operation_path: Optional[OperationPath]) -> str:
        """识别动作所属路径方法（params.path_method 优先：助记符链/常识兜底等新通道 P0）"""
        if operation_path is not None and operation_path.method:
            return operation_path.method
        tagged = action.params.get("path_method")
        if tagged:
            return str(tagged)
        if action.type == ActionType.PRESS_SHORTCUT:
            return "shortcut"
        if action.type == ActionType.CLICK_MENU:
            return "menu"
        if action.type in (ActionType.CLICK, ActionType.CLICK_XY,
                           ActionType.TYPE_TEXT, ActionType.TOGGLE,
                           ActionType.SELECT, ActionType.EXPAND):
            return "direct_click"
        return ""
