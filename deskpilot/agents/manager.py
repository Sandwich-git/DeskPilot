"""ManagerAgent：全局任务调度 - MVP 线性版（docs/03 §3.1 / docs/08 G4+G8）。

MVP 线性调度：解析 target_app → WindowManager 定位/拉起窗口 →
LocalBackend 分派 OperatorAgent 执行 → VerifierAgent 任务级终验。
多任务 DAG 分解与动态重规划为后续增强。
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Optional

from deskpilot.agents.executor import ActionExecutor
from deskpilot.agents.inspector import InspectorAgent
from deskpilot.agents.operator import OperatorAgent
from deskpilot.agents.orchestration import LocalBackend, OrchestrationBackend
from deskpilot.agents.verifier_agent import VerifierAgent
from deskpilot.core.window_manager import WindowManager
from deskpilot.exceptions import DeskPilotError, FocusError, WindowNotFound
from deskpilot.models import Action, StepResult, Task, TaskDAG, TaskResult
from deskpilot.perception.engine import PerceptionEngine
from deskpilot.profile.store import SoftwareProfileStore
from deskpilot.profile.verifier import ResultVerifier
from deskpilot.safety.guard import SafetyGuard

logger = logging.getLogger(__name__)


@dataclass
class AppTarget:
    """目标应用定位信息（三键 + 拉起命令）"""
    process_name: str
    launch_command: str = ""
    title_pattern: str = ""
    window_class: str = ""


# 目标应用关键词表（内置常用应用；其余应用走 Profile 驱动发现，见 resolve_target）
APP_KEYWORDS: dict[str, AppTarget] = {
    "记事本": AppTarget(process_name="notepad.exe", launch_command="notepad.exe",
                     title_pattern="*记事本*"),
    "notepad": AppTarget(process_name="notepad.exe", launch_command="notepad.exe",
                         title_pattern="*记事本*"),
    "计算器": AppTarget(process_name="CalculatorApp.exe",
                     launch_command="start calc.exe", title_pattern="*计算器*"),
    "calc": AppTarget(process_name="CalculatorApp.exe",
                      launch_command="start calc.exe", title_pattern="*计算器*"),
    "画图": AppTarget(process_name="mspaint.exe", launch_command="mspaint.exe",
                   title_pattern="*画图*"),
    "paint": AppTarget(process_name="mspaint.exe", launch_command="mspaint.exe",
                       title_pattern="*画图*"),
    "mspaint": AppTarget(process_name="mspaint.exe", launch_command="mspaint.exe",
                         title_pattern="*画图*"),
}


class ManagerAgent:
    """全局管理者（签名依据 docs/03 §3.1；MVP 线性版）"""

    def __init__(
        self,
        window_manager: Optional[WindowManager] = None,
        operator: Optional[OperatorAgent] = None,
        profile_store: Optional[SoftwareProfileStore] = None,
        inspector: Optional[InspectorAgent] = None,
        verifier: Optional[VerifierAgent] = None,
        backend: Optional[OrchestrationBackend] = None,
    ):
        self.window_manager = window_manager or WindowManager()
        self.operator = operator or OperatorAgent()
        self.profile_store = profile_store or SoftwareProfileStore()
        self.inspector = inspector or InspectorAgent(window_manager=self.window_manager)
        self.verifier = verifier or VerifierAgent()
        # G8 编排集成：LocalBackend 单进程直调（HiClaw 不可用时的降级后端）
        self.backend: OrchestrationBackend = backend or LocalBackend()
        if isinstance(self.backend, LocalBackend):
            self.backend.register_agent("operator", self.operator)

    # ── 主入口 ───────────────────────────────────────────────────────

    async def handle_task(self, user_request: str) -> TaskResult:
        """用户任务 → 目标识别 → 窗口定位/拉起 → OperatorAgent 执行 → 汇总"""
        start = time.monotonic()
        task_id = f"task_{int(time.time())}"

        # ① 目标应用识别（功能点 a）：关键词表优先，未命中回退 Profile 驱动发现
        target_key, target = await self.resolve_target(user_request)
        if target is None:
            return TaskResult.failed(
                f"无法识别目标应用（支持: {', '.join(APP_KEYWORDS)} 或已探查 Profile）",
                **{"duration_ms": self._elapsed_ms(start)},
            )

        # ② 窗口定位，未运行则拉起
        try:
            hwnd = self.window_manager.find_window(process_name=target.process_name)
            if not hwnd and target.launch_command:
                logger.info("应用未运行，拉起: %s", target.launch_command)
                hwnd = self.window_manager.launch_and_wait(
                    target.launch_command,
                    process_name=target.process_name,
                    title_pattern=target.title_pattern,
                )
            if not hwnd:
                raise WindowNotFound(f"未找到 {target.process_name} 窗口")
            # 焦点保障（失败不阻塞：executor 点击会重新聚焦）
            try:
                self.window_manager.ensure_focus(hwnd)
            except FocusError as e:
                logger.warning("焦点切换失败（继续执行）: %s", e)
        except DeskPilotError as e:
            return TaskResult.failed(str(e), **{"duration_ms": self._elapsed_ms(start)})

        # ③ Profile 检查：有则加载，无则自动探查生成（黄金链路功能点 b/c/d）
        profile = await self.profile_store.get_by_app_name(target_key)
        if profile is None:
            try:
                logger.info("无 Profile，触发 InspectorAgent 探查: %s", target_key)
                profile = await self.inspector.inspect(hwnd, app_name_hint=target_key)
                await self.profile_store.save(profile)
            except Exception as e:
                logger.warning("自动探查失败（降级无 Profile 执行）: %s", e)
                profile = None
        if profile is not None:
            self.operator.use_profile(profile)

        # ④ 构造任务，经编排后端分派给 OperatorAgent（G8）
        task = Task(
            id=task_id,
            description=user_request,
            target_app=target_key or "",
            current_goal=user_request,
            target_window=hwnd,
        )
        before_obs = await self._safe_observe(hwnd)
        try:
            await self.backend.assign_task("operator", task)
            dispatched = await self.backend.fetch_result(task.id)
            step_result = StepResult(success=dispatched.success,
                                     history=dispatched.history,
                                     error=dispatched.error)
        except Exception as e:  # 后端异常降级直调
            logger.warning("编排后端分派失败，降级直调 OperatorAgent: %s", e)
            step_result = await self.operator.execute_task(task)

        # ⑤ 任务级终验（VerifierAgent；错误弹窗信号可推翻成功，其余仅记录）
        final_check = await self._final_verification(task, before_obs, hwnd, step_result)

        # ⑥ 经验沉淀回写（T2：仅任务成功时批量落盘，docs/12 §4；失败仅告警不阻塞）
        if step_result.success and profile is not None:
            try:
                await self.operator.learner.flush(profile, self.profile_store)
            except Exception as e:
                logger.warning("经验沉淀回写异常（不影响任务结果）: %s", e)

        return TaskResult(
            success=step_result.success,
            total_steps=len(step_result.history),
            failed_steps=0 if step_result.success else 1,
            duration_ms=self._elapsed_ms(start),
            history=step_result.history,
            error=step_result.error,
            audit_entries=final_check,
        )

    async def _final_verification(self, task: Task, before_obs, hwnd: int,
                                  step_result: StepResult) -> list[dict]:
        """任务级终验：错误弹窗信号可推翻成功；其他信号仅记录置信度。"""
        entries: list[dict] = []
        if not step_result.success or not step_result.history:
            return entries
        try:
            after_obs = await self._safe_observe(hwnd)
            if before_obs is None or after_obs is None:
                return entries  # 观测不可用 → 终验降级跳过
            last_action_dict = step_result.history[-1].action
            last_action = Action.model_validate(
                {k: v for k, v in last_action_dict.items() if k != "decided_by"})
            verification = await self.verifier.verify(task, before_obs, after_obs,
                                                      last_action)
            entries.append({"type": "final_verification",
                            "passed": verification.passed,
                            "confidence": verification.confidence})
            # 错误弹窗信号失败 → 推翻任务成功（确定性信号）
            error_dialog_failed = any(
                c.get("signal") == "no_error_dialog" and c.get("passed") is False
                for c in verification.checks)
            if error_dialog_failed:
                step_result.success = False
                step_result.error = "任务级终验检测到错误对话框"
                logger.warning("任务级终验推翻成功: 检测到错误对话框")
        except Exception as e:
            logger.warning("任务级终验异常（不影响任务结果）: %s", e)
        return entries

    async def _safe_observe(self, hwnd: int):
        """防御式快速观测（operator 未携带感知引擎/异常时返回 None）"""
        perception = getattr(self.operator, "perception", None)
        if perception is None:
            return None
        try:
            return await perception.quick_observe(hwnd)
        except Exception as e:
            logger.warning("终验观测失败（降级跳过）: %s", e)
            return None

    async def decompose_task(self, user_request: str) -> TaskDAG:
        """任务分解（MVP：单任务不分解）"""
        from deskpilot.models import TaskNode, TaskNodeType

        return TaskDAG(nodes=[TaskNode(id="t1", type=TaskNodeType.OPERATE,
                                       current_goal=user_request)])

    async def replan(self, blocked_tasks: list[Task]) -> None:
        """动态重规划（Day 8+ 增强）"""
        raise NotImplementedError("Day 8+ 增强")

    # ── 目标识别 ─────────────────────────────────────────────────────

    async def resolve_target(self, user_request: str) -> tuple[Optional[str], Optional[AppTarget]]:
        """目标应用识别（通用能力）：内置关键词表优先，未命中回退已探查 Profile 发现。

        Returns: (target_key, AppTarget)；均未命中返回 (None, None)。
        关键词表保障内置应用快路径（向后兼容）；Profile 发现使任意已 inspect
        的陌生软件无需硬编码即可进入黄金链路（兑现 launch_method 扩展承诺）。
        """
        target_key = self.extract_target_app(user_request)
        if target_key and target_key in APP_KEYWORDS:
            return target_key, APP_KEYWORDS[target_key]
        return await self._discover_from_profiles(user_request)

    async def _discover_from_profiles(
        self, user_request: str
    ) -> tuple[Optional[str], Optional[AppTarget]]:
        """遍历已存 Profile，按 app_name/进程名匹配任务文本，构造 AppTarget。"""
        try:
            profiles = await self.profile_store.list_all()
        except Exception:  # store 无 list_all 或读取失败 → 发现不可用
            return None, None
        text = user_request.lower()
        best: Optional[tuple[int, object]] = None
        for profile in profiles:
            score = self._profile_match_score(profile, text)
            if score > 0 and (best is None or score > best[0]):
                best = (score, profile)
        if best is None:
            return None, None
        profile = best[1]
        return profile.app_name, self._apptarget_from_profile(profile)

    @staticmethod
    def _profile_match_score(profile, text: str) -> int:
        """任务文本与 Profile 的匹配评分（app_name 全词 > 进程名主干）。"""
        score = 0
        name = (profile.app_name or "").lower()
        if name and name in text:
            score = max(score, 100)
        proc = (profile.process_name or "").lower()
        stem = proc[:-4] if proc.endswith(".exe") else proc
        if stem and len(stem) >= 2 and stem in text:
            score = max(score, 90)
        return score

    @staticmethod
    def _apptarget_from_profile(profile) -> AppTarget:
        """由 SoftwareProfile 的三键与 launch_method 构造 AppTarget。"""
        launch = getattr(profile, "launch_method", None)
        command = (getattr(launch, "command", None) or profile.process_name) if launch \
            else profile.process_name
        return AppTarget(
            process_name=profile.process_name,
            launch_command=command or "",
            title_pattern=profile.title_pattern or "",
            window_class=profile.window_class or "",
        )

    @staticmethod
    def extract_target_app(text: str) -> Optional[str]:
        """从任务文本提取目标应用关键词（命中 APP_KEYWORDS 的键）"""
        lowered = text.lower()
        for key in APP_KEYWORDS:
            if key.lower() in lowered:
                return key
        return None

    @staticmethod
    def _elapsed_ms(start: float) -> int:
        return int((time.monotonic() - start) * 1000)


def build_default_manager() -> ManagerAgent:
    """默认装配工厂：黄金链路全组件（cli run / 集成测试共用）"""
    perception = PerceptionEngine()
    executor = ActionExecutor()
    safety = SafetyGuard()
    verifier = ResultVerifier()
    operator = OperatorAgent(perception=perception, executor=executor,
                             safety=safety, result_verifier=verifier)
    window_manager = WindowManager()
    return ManagerAgent(
        window_manager=window_manager,
        operator=operator,
        profile_store=SoftwareProfileStore(),
        inspector=InspectorAgent(window_manager=window_manager),
    )
