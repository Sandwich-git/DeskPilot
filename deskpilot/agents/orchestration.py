"""OrchestrationBackend：编排后端抽象（docs/03 §2.4）。

解耦 DeskPilot 核心与 HiClaw 运行时：MVP 用 LocalBackend（单进程直调），
HiClawBackend 为 Day 9+ 可选（integrations/hiclaw_backend.py）。
"""
from __future__ import annotations

from abc import ABC, abstractmethod

from deskpilot.models import ProgressUpdate, Task, TaskResult


class OrchestrationBackend(ABC):
    """编排后端抽象接口（签名依据 docs/03 §2.4）"""

    @abstractmethod
    async def assign_task(self, worker: str, task: Task) -> str:
        """分派任务，返回 task_id。"""

    @abstractmethod
    async def report_progress(self, task_id: str, progress: ProgressUpdate) -> None:
        """上报进度。"""

    @abstractmethod
    async def request_replan(self, task_id: str, reason: str) -> None:
        """请求重规划。"""

    @abstractmethod
    async def fetch_result(self, task_id: str) -> TaskResult:
        """获取任务结果。"""


class LocalBackend(OrchestrationBackend):
    """自研 adapter：单进程 asyncio 直调（本地开发/评测/框架不可用降级）。"""

    def __init__(self):
        self._agents: dict[str, object] = {}    # worker 名 → Agent 实例
        self._tasks: dict[str, Task] = {}
        self._results: dict[str, TaskResult] = {}

    def register_agent(self, worker: str, agent: object) -> None:
        self._agents[worker] = agent

    async def assign_task(self, worker: str, task: Task) -> str:
        self._tasks[task.id] = task
        agent = self._agents.get(worker)
        if agent is None:
            raise KeyError(f"未注册的 worker: {worker}")
        result = await agent.execute_task(task)  # type: ignore[attr-defined]
        self._results[task.id] = TaskResult(
            success=result.success, history=result.history, error=result.error,
            total_steps=len(result.history),
            failed_steps=0 if result.success else 1,
        )
        return task.id

    async def report_progress(self, task_id: str, progress: ProgressUpdate) -> None:
        pass  # 单进程无需跨进程上报

    async def request_replan(self, task_id: str, reason: str) -> None:
        pass  # MVP 不重规划

    async def fetch_result(self, task_id: str) -> TaskResult:
        if task_id not in self._results:
            raise KeyError(f"任务无结果: {task_id}")
        return self._results[task_id]
