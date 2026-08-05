"""HiClawBackend：AgentTeams(HiClaw) 编排 adapter（docs/03 §2.4）。

Day 10 可选（时间盒 0.5 天，超时切 LocalBackend）。
通过 copaw channels send CLI + Matrix Room 实现任务分派。
"""
from __future__ import annotations

from deskpilot.agents.orchestration import OrchestrationBackend
from deskpilot.models import ProgressUpdate, Task, TaskResult


class HiClawBackend(OrchestrationBackend):
    """HiClaw adapter（签名依据 docs/03 §2.4）"""

    async def assign_task(self, worker: str, task: Task) -> str:
        raise NotImplementedError("Day 10 可选（copaw channels send）")

    async def report_progress(self, task_id: str, progress: ProgressUpdate) -> None:
        raise NotImplementedError("Day 10 可选")

    async def request_replan(self, task_id: str, reason: str) -> None:
        raise NotImplementedError("Day 10 可选")

    async def fetch_result(self, task_id: str) -> TaskResult:
        raise NotImplementedError("Day 10 可选")
