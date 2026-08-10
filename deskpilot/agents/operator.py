"""OperatorAgent：操作执行 Agent - MVP 单步闭环（docs/03 §3.2 / docs/08 G4）。

闭环：渐进感知 → 规则决策（LLM 兜底）→ 安全检查 → 执行 → 弹窗检测/处理 → 验证 → 记录。
MVP 语义：规则/LLM 产出的单个动作执行并验证通过即视为任务完成（多步任务 Day 8+ LangGraph）。
降级路径（docs/08 执行规范）：简单任务走 RuleDecider 直接生成 Action，不依赖 LLM；
LLM 不可用且规则无法解析时优雅失败。

弹窗处理（docs/10）：执行后主动轮询检测模态弹窗，提取错误文本，
确认框默认响应（LOW/MEDIUM 自动确认 / HIGH/CRITICAL 升级），
错误弹窗触发 PopupRecoveryPlanner 恢复（如文件名消毒重试）。
"""
from __future__ import annotations

import asyncio
import logging
import re
from typing import Optional, Union

from deskpilot.agents.executor import ActionExecutor
from deskpilot.core.dialog_extractor import DialogExtractor
from deskpilot.core.popup_detector import PopupDetector
from deskpilot.core.popup_models import DialogResult, PopupEvent, PopupType
from deskpilot.core.popup_recovery import PopupRecoveryPlanner
from deskpilot.exceptions import LLMUnavailableError
from deskpilot.models import (
    Action,
    ActionType,
    Observation,
    RiskLevel,
    StepRecord,
    StepResult,
    Task,
    TaskComplete,
    TaskFailed,
    VerificationResult,
)
from deskpilot.perception.engine import PerceptionEngine
from deskpilot.profile.learning import ExperienceLearner
from deskpilot.profile.retry import RetryStrategy
from deskpilot.profile.verifier import ResultVerifier
from deskpilot.safety import rules as safety_rules
from deskpilot.safety.approval import ApprovalWorkflow
from deskpilot.safety.checkpoint import CheckpointManager
from deskpilot.safety.guard import SafetyGuard

logger = logging.getLogger(__name__)


class RuleDecider:
    """规则决策器：简单任务的确定性动作生成（不依赖 LLM，MVP 降级主路径）。

    支持模式：
    - 「另存为/保存为 X」→ 快捷键→输文件名→点保存 的三步计划（快捷键优先查 Profile）
    - 「输入/键入/写入 X」→ TYPE_TEXT（目标 Edit 控件）
    - 「点击/单击 X」→ CLICK（按元素名）
    引号（中英文）内的内容优先作为操作对象文本。
    返回：Action | list[Action]（计划）| None（交 LLM）。
    """

    SAVE_AS_PATTERN = re.compile(r"(?:另存为|保存为|save\s+as)\s*(.+)$", re.IGNORECASE)
    TYPE_PATTERN = re.compile(r"(?:输入|键入|写入|打字|type|input)\s*[:：]?\s*(.+)$", re.IGNORECASE)
    CLICK_PATTERN = re.compile(r"(?:点击|单击|点一下|按下|click)\s*(.+?)\s*$", re.IGNORECASE)
    QUOTED_PATTERN = re.compile(r"[\"“]([^\"”]+)[\"”]")
    DEFAULT_SAVE_AS_SHORTCUT = "Ctrl+Shift+S"  # 无 Profile 时的通用约定兜底

    def decide(self, task: Task, observation: Optional[Observation] = None,
               planner=None) -> Optional[Union[Action, list[Action]]]:
        """规则匹配生成 Action 或计划；无法匹配返回 None（交 LLM）"""
        goal = task.current_goal or task.description
        # 剥离应用上下文前缀（「在记事本中输入 X」→「输入 X」）：
        # 动词前的片段为应用上下文（目标识别由 manager 负责），不参与目标名提取
        prefix = re.match(r"^.*?(?=输入|键入|写入|打字|点击|单击|点一下|按下|另存为|保存为|type|input|click)",
                          goal, re.IGNORECASE)
        stripped = goal[prefix.end():] if prefix else goal
        quoted = self.QUOTED_PATTERN.search(goal)

        # ── 另存为计划（快捷键→输文件名→点保存）──
        m = self.SAVE_AS_PATTERN.search(stripped)
        if m:
            filename = (quoted.group(1) if quoted else m.group(1).strip()).rstrip("。.!！")
            if filename:
                shortcut = None
                if planner is not None:
                    shortcut = planner.plan_shortcut_sync("另存为")
                shortcut = shortcut or self.DEFAULT_SAVE_AS_SHORTCUT
                return [
                    Action(type=ActionType.PRESS_SHORTCUT, shortcut=shortcut,
                           target="另存为", task_summary=task.description),
                    Action(type=ActionType.TYPE_TEXT, target="文件名",
                           params={"text": filename, "focus_window": "foreground",
                                   "method": "keyboard"},
                           task_summary=task.description),
                    Action(type=ActionType.CLICK, target="保存",
                           target_element_name="保存",
                           params={"focus_window": "foreground"},
                           task_summary=task.description),
                ]

        m = self.TYPE_PATTERN.search(stripped)
        if m:
            text = quoted.group(1) if quoted else m.group(1).strip()
            text = text.rstrip("。.!！")
            if text:
                return Action(
                    type=ActionType.TYPE_TEXT,
                    target="编辑区",
                    target_control_type="Edit",
                    params={"text": text},
                    task_summary=task.description,
                )

        m = self.CLICK_PATTERN.search(stripped)
        if m:
            target = quoted.group(1) if quoted else m.group(1).strip()
            if target:
                return Action(
                    type=ActionType.CLICK,
                    target=target,
                    target_element_name=target,
                    task_summary=task.description,
                )
        return None


class OperatorAgent:
    """操作执行 Agent（签名依据 docs/03 §3.2；MVP 单步闭环）"""

    def __init__(
        self,
        perception: Optional[PerceptionEngine] = None,
        executor: Optional[ActionExecutor] = None,
        safety: Optional[SafetyGuard] = None,
        result_verifier: Optional[ResultVerifier] = None,
        rule_decider: Optional[RuleDecider] = None,
        popup_detector: Optional[PopupDetector] = None,
        dialog_extractor: Optional[DialogExtractor] = None,
        popup_recovery: Optional[PopupRecoveryPlanner] = None,
        checkpoint: Optional[CheckpointManager] = None,
        retry_strategy: Optional[RetryStrategy] = None,
        approval: Optional[ApprovalWorkflow] = None,
        learner: Optional[ExperienceLearner] = None,
    ):
        self.perception = perception or PerceptionEngine()
        self.executor = executor or ActionExecutor()
        self.safety = safety or SafetyGuard()
        self.result_verifier = result_verifier or ResultVerifier()
        self.rule_decider = rule_decider or RuleDecider()
        self.popup_detector = popup_detector or PopupDetector()
        self.dialog_extractor = dialog_extractor or DialogExtractor()
        self.popup_recovery = popup_recovery or PopupRecoveryPlanner()
        self.checkpoint = checkpoint or CheckpointManager()
        self.retry_strategy = retry_strategy or RetryStrategy()
        self.approval = approval  # confirm 模式审批流（Task.mode=="confirm" 时装配到 guard）
        self.learner = learner or ExperienceLearner()  # 经验沉淀层（docs/12）
        self.history: list[StepRecord] = []
        self.profile = None     # SoftwareProfile（use_profile 注入）
        self.planner = None     # PathPlanner（Profile 驱动路径推理）

    def use_profile(self, profile) -> None:
        """注入 SoftwareProfile，启用 Profile 驱动的路径推理（G6）"""
        from deskpilot.profile.consumer import ProfileConsumer
        from deskpilot.profile.planner import PathPlanner

        self.profile = profile
        self.planner = PathPlanner(ProfileConsumer(profile))
        # 重试策略接入 planner：失败后可切换 快捷键→菜单→直点 备选路径（G6）
        self.retry_strategy.planner = self.planner

    async def execute_task(self, task: Task) -> StepResult:
        """执行任务的最小闭环（单动作或规则计划）"""
        max_steps = task.max_steps or 50
        self.history = []
        self.retry_strategy.reset()
        self.learner.reset()  # 新任务清空经验缓冲（失败任务不落脏数据，docs/12 T2）
        self.learner.path_begin()  # v1.3 经验路径录制开启（P-10）
        # confirm 模式：为 guard 装配审批流（auto/dry_run 保持默认放行行为）
        if task.mode == "confirm":
            self.safety.approval = self.approval or ApprovalWorkflow()

        for step_count in range(max_steps):
            # ── 渐进感知 ──
            observation = await self.perception.observe(
                task.target_window or 0, target_hint=task.current_goal
            )

            # ── 决策：规则优先（携带 planner 查 Profile 快捷键），LLM 兜底 ──
            decision = self.rule_decider.decide(task, observation, planner=self.planner)
            decided_by = "rule+profile" if (self.planner and decision is not None) else "rule"
            if decision is None:
                try:
                    # v2.0 缺口 5：构造 Profile 上下文注入 LLM prompt
                    profile_ctx = self._build_profile_context()
                    decision = await self.perception.decide(
                        observation, task, self.history,
                        profile_context=profile_ctx)
                except LLMUnavailableError:
                    # host_reuse（默认）：规则无解时不报错终止，而是上报结构化
                    # 感知摘要，交由宿主 Agent 代答（docs/05 §6.3 宿主代答通道）
                    if self._host_reuse_mode():
                        return StepResult.failed(
                            "awaiting_host_decision: "
                            + self._host_decision_hint(observation, task, self.profile))
                    return StepResult.failed("规则无法解析且 LLM 不可用（非 host_reuse 模式）")
                decided_by = "llm"
                if isinstance(decision, TaskComplete):
                    return StepResult.completed(self.history)
                if isinstance(decision, TaskFailed):
                    return StepResult.failed(decision.reason or "LLM 判定任务失败")

            # ── 计划执行（list[Action]）：逐步执行，末步验证 ──
            if isinstance(decision, list):
                return await self._execute_plan(decision, task, observation,
                                                step_count, decided_by)
            action = decision

            # ── 安全检查 ──
            if not await self.safety.approve(action):
                logger.warning("操作被安全护栏拒绝: %s", action.type)
                return StepResult.failed("操作被安全护栏拒绝")

            # ── 执行 + 验证（失败走 RetryStrategy：同动作重试→备选路径切换）──
            final_action = action
            verification = None
            switched = False  # 是否发生过备选路径切换（T1 经验沉淀触发标记）
            while True:
                exec_result = await asyncio.to_thread(
                    self.executor.execute, final_action, task.target_window or 0
                )
                if not exec_result.success:
                    self._record(step_count, final_action, observation, False,
                                 f"执行失败: {exec_result.error}", decided_by)
                    self._learn_failure(final_action)
                    alt = await self.retry_strategy.handle_failure(
                        final_action, None,
                        VerificationResult(passed=False,
                                           failure_reason=exec_result.error),
                        observation)
                    if alt is None:
                        return StepResult.failed(f"执行失败: {exec_result.error}")
                    final_action = alt
                    switched = switched or alt is not action
                    logger.info("执行失败，切换备选动作: %s", alt.type)
                    continue

                post_obs = await self.perception.quick_observe(task.target_window or 0)
                verification = await self.result_verifier.verify(
                    final_action, observation, post_obs,
                    text_check=final_action.type == ActionType.TYPE_TEXT)
                if verification.passed is not False:
                    self._learn_anchor_success(final_action)  # v1.3 锚点自维护
                    break
                self._learn_failure(final_action)
                alt = await self.retry_strategy.handle_failure(
                    final_action, None, verification, post_obs)
                if alt is None:
                    self._record(step_count, final_action, observation, False,
                                 verification.failure_reason or "重试后仍失败",
                                 decided_by)
                    return StepResult.failed(
                        verification.failure_reason or "重试后仍失败")
                final_action = alt
                switched = switched or alt is not action
                logger.info("验证未通过，切换备选动作: %s（reason=%s）",
                            alt.type, verification.failure_reason)

            # ── T1 经验沉淀：备选快捷键切换后验证通过 → 记 learned（docs/12 §4）──
            if switched and final_action.type == ActionType.PRESS_SHORTCUT:
                self.learner.record_success(
                    final_action.target or task.current_goal or "",
                    final_action.shortcut or "",
                    method=final_action.params.get("path_method", "shortcut") or "shortcut",
                    risk_level=final_action.risk_level.value)

            # ── 记录并结束（MVP 单动作语义；passed=None 视为待确认但放行）──
            self._record(step_count, final_action, observation, True, None, decided_by)
            # v1.3 经验路径录制：成功步入库，任务末批量提交（P-10）
            self.learner.path_record(final_action.model_dump(mode="json"))
            self.learner.path_finish(task.current_goal or task.description, True)
            logger.info("任务完成（step=%d, decided_by=%s, confidence=%.2f）",
                        step_count, decided_by, verification.confidence)
            return StepResult.completed(self.history)

        return StepResult.failed(f"超过最大步数 {max_steps}")

    async def _execute_plan(self, actions: list[Action], task: Task,
                            observation: Observation, step_count: int,
                            decided_by: str) -> StepResult:
        """顺序执行动作计划：逐步安全检查+执行+弹窗检测，错误弹窗触发恢复重试。

        恢复预算：popup_recovery.max_recoveries 次，防无限循环（docs/10 §5.2）。
        v1.3：每步执行前做页上下文预检（P-11），状态不符时先插导航步。
        """
        self.popup_recovery.reset()
        current_actions = actions
        recoveries_used = 0
        all_popup_events: list[dict] = []

        while True:
            result, popup_events = await self._run_action_sequence(
                current_actions, task, observation, step_count, decided_by)
            all_popup_events.extend(popup_events)
            if result.success:
                return result

            # ── 错误弹窗恢复（文件名消毒等）──
            error_events = [e for e in popup_events
                            if (e.get("dialog") or {}).get("popup_type") == "error"]
            if error_events and recoveries_used < self.popup_recovery.max_recoveries:
                err_dialog = DialogResult.model_validate(error_events[0]["dialog"])
                plan = self.popup_recovery.plan_recovery(err_dialog, current_actions)
                if plan and plan.strategy == "sanitize_filename" and plan.corrected_actions:
                    recoveries_used += 1
                    current_actions = [Action.model_validate(a)
                                       for a in plan.corrected_actions]
                    logger.info("弹窗恢复重试（%d/%d）: %s",
                                recoveries_used, self.popup_recovery.max_recoveries,
                                plan.description)
                    continue

            popup_summary = self._popup_summary(all_popup_events)
            base_err = result.error or "执行失败"
            return StepResult(success=False, error=f"{base_err}{popup_summary}",
                              history=self.history)

    async def _run_action_sequence(self, actions: list[Action], task: Task,
                                   observation: Observation, step_count: int,
                                   decided_by: str) -> tuple[StepResult, list[dict]]:
        """执行动作序列，每步执行后检测/处理弹窗。返回 (结果, 弹窗事件列表)。"""
        popup_events: list[dict] = []
        for i, action in enumerate(actions):
            # ── v1.3 状态预检（P-11）：页上下文不符时先执行导航步，
            #    消灭"基于记忆状态点击导致的落空"
            nav = await self._precheck_page(action, task)
            if nav is not None:
                await asyncio.to_thread(
                    self.executor.execute, nav, task.target_window or 0)
                await asyncio.sleep(0.4)  # 懒加载页渲染稳定
            if not await self.safety.approve(action):
                logger.warning("计划步骤被安全护栏拒绝（%d/%d）: %s",
                               i + 1, len(actions), action.type)
                self._record(step_count + i, action, observation, False,
                             "被安全护栏拒绝", decided_by)
                return StepResult(success=False,
                                  error=f"计划步骤 {i + 1} 被安全护栏拒绝",
                                  history=self.history), popup_events

            # ── 检查点快照（兼作弹窗检测基线，docs/10 §4）──
            checkpoint_state = await self.checkpoint.save(
                step_count + i, observation, action)
            baseline = self.popup_detector.take_baseline(
                task.target_window or 0,
                checkpoint_windows=checkpoint_state.get("window_list"))

            # ── 执行 ──
            exec_result = await asyncio.to_thread(
                self.executor.execute, action, task.target_window or 0)
            self._record(step_count + i, action, observation, exec_result.success,
                         None if exec_result.success else f"执行失败: {exec_result.error}",
                         decided_by)
            if not exec_result.success:
                self._learn_failure(action)  # v1.3 锚点自维护：计划步失败上报
                return StepResult(success=False,
                                  error=f"计划步骤 {i + 1} 执行失败: {exec_result.error}",
                                  history=self.history), popup_events
            self._learn_anchor_success(action)
            self.learner.path_record(action.model_dump(mode="json"))  # v1.3 路径录制
            await asyncio.sleep(0.5)  # 步骤间 UI 稳定等待（对话框渲染/动画）

            # ── 弹窗检测 + 处理（执行后主动轮询，docs/10）──
            events, abort = await self._detect_and_handle_popups(
                baseline, action, step_count + i, observation)
            popup_events.extend(events)
            if abort:
                return StepResult(success=False,
                                  error=f"计划步骤 {i + 1} 后触发阻断弹窗",
                                  history=self.history), popup_events

        # 末步验证（计划前 vs 计划后，消费弹窗事件作为错误信号）
        post_obs = await self.perception.quick_observe(task.target_window or 0)
        verification = await self.result_verifier.verify(
            actions[-1], observation, post_obs, popup_events=popup_events,
            text_check=actions[-1].type == ActionType.TYPE_TEXT)
        if verification.passed is False:
            return StepResult(success=False,
                              error=verification.failure_reason or "计划执行后验证未通过",
                              history=self.history), popup_events
        logger.info("计划执行完成（%d 步, decided_by=%s, confidence=%.2f）",
                    len(actions), decided_by, verification.confidence)
        self.learner.path_finish(task.current_goal or task.description, True)  # v1.3
        return StepResult.completed(self.history), popup_events

    # ── v1.3 状态预检（P-11）────────────────────────────

    async def _precheck_page(self, action: Action, task: Task) -> Optional[Action]:
        """页上下文预检：动作声明的 page_context 与当前活动页不符时，
        返回导航动作（点击目标页锚点）；无法判定时返回 None（不阻断）。

        判定链：无 profile/无 page_context → 跳过；UIA 查不到选中 TabItem
        或选中名为匿名类名 → 跳过（不可知不阻断）；选中项是已知的
        其他页锚点 → 插入目标页导航。
        """
        page = action.params.get("page_context") if action.params else None
        if not page or self.profile is None:
            return None
        try:
            active = await asyncio.to_thread(
                self._active_tab_name, task.target_window or 0, self.profile)
        except Exception:
            return None
        if not active:
            return None
        # 期望页锚点："研究页" → "研究标签页"（标定命名约定）
        expect_tab = page[:-1] + "标签页" if page.endswith("页") else page + "标签页"
        active_is_known_page = any(
            el.source == "vision" and el.control_type == "TabItem"
            and el.name == active for el in self.profile.interactive_elements)
        if not active_is_known_page:
            return None  # 匿名/未知选中态：不可知不阻断
        if active == expect_tab:
            return None  # 已在目标页
        target_el = next((el for el in self.profile.interactive_elements
                          if el.source == "vision" and el.name == expect_tab), None)
        if target_el is None:
            return None
        x, y, w, h = target_el.bounding_rect
        params: dict = {"xy": (x + w // 2, y + h // 2),
                        "path_method": "precheck_nav",
                        "anchor_bbox": [x, y, w, h]}
        if target_el.anchor_signature:
            params["anchor_signature"] = target_el.anchor_signature
        logger.info("预检发现页不符（当前=%s，目标=%s），插入导航步", active, expect_tab)
        return Action(type=ActionType.CLICK_XY, target=expect_tab,
                      params=params, task_summary=action.task_summary)

    def _active_tab_name(self, hwnd: int, profile=None) -> str:
        """UIA 快查当前选中的 TabItem 名称（查不到/匿名返回空）。

        v1.4（O6）：选中名为匿名（空/含点类名）时，用其 bbox 与 Profile
        中 vision TabItem 锚点做 IoU 匹配（≥0.5）返回语义页名——
        PTrade 类匿名标签页应用的预检/observe active_tab 信号由此可用。
        """
        try:  # pragma: no cover - 依赖真实系统
            import uiautomation as auto

            root = auto.ControlFromHandle(hwnd)
            tab = root.Control(ControlType=auto.ControlType.TabControl, searchDepth=6)
            if not tab.Exists(0.5, 0.1):
                return ""
            selected = None
            for child in tab.GetChildren():
                try:
                    sel = child.GetPattern(auto.PatternId.SelectionItemPattern)
                    if sel is not None and sel.CurrentIsSelected:
                        selected = child
                        break
                except Exception:
                    continue
            if selected is None:
                return ""
            name = selected.Name or ""
            if name and "." not in name:
                return name  # 具名页直接返回
            if profile is None:
                return ""
            return self._map_tab_to_page(selected, hwnd, profile)
        except Exception:
            return ""

    @staticmethod
    def _map_tab_to_page(control, hwnd: int, profile) -> str:
        """匿名 TabItem bbox → 页语义锚点名（客户区坐标换算 + IoU≥0.5）"""
        try:  # pragma: no cover - 依赖真实系统
            import win32gui

            from deskpilot.perception.pixel_locator import iou

            rect = control.BoundingRectangle
            left, top = win32gui.ClientToScreen(hwnd, (0, 0))
            client_rect = (rect.left - left, rect.top - top,
                           rect.right - rect.left, rect.bottom - rect.top)
            best_name, best_score = "", 0.5
            for el in profile.interactive_elements:
                if el.source == "vision" and el.control_type == "TabItem":
                    score = iou(client_rect, tuple(el.bounding_rect))
                    if score > best_score:
                        best_name, best_score = el.name or "", score
            return best_name
        except Exception:
            return ""

    # ── 弹窗检测与处理（docs/10）─────────────────────────────────

    async def _detect_and_handle_popups(self, baseline, action: Action,
                                        step: int, observation: Observation
                                        ) -> tuple[list[dict], bool]:
        """执行后检测新增弹窗并处理。返回 (弹窗事件列表, 是否中止计划)。"""
        hwnds, status = await asyncio.to_thread(
            self.popup_detector.detect_after_action, baseline)
        if status == "timeout":
            logger.warning("弹窗检测超时（%ss），记录 timeout 状态继续主流程",
                           self.popup_detector.detect_timeout)

        events: list[dict] = []
        abort = False
        for popup_hwnd in hwnds:
            dialog = await asyncio.to_thread(self._parse_dialog, popup_hwnd)
            # 处理前保存检查点快照（docs/10 要求 3）
            await self.checkpoint.save(step, observation, action)
            handling, do_abort = await self._handle_dialog(dialog)
            event = PopupEvent(
                dialog=dialog,
                trigger_action=action.model_dump(mode="json"),
                step=step, handled=True, handling=handling)
            events.append(event.model_dump(mode="json"))
            if do_abort:
                abort = True

        # 弹窗事件注入最后一条 StepRecord（契约兼容：observation 为 dict 可扩展）
        if events and self.history:
            last = self.history[-1]
            obs = dict(last.observation or {})
            obs["popup_events"] = events
            last.observation = obs
        return events, abort

    async def _handle_dialog(self, dialog: DialogResult) -> tuple[str, bool]:
        """处理单个弹窗。返回 (处置方式, 是否中止计划)。"""
        if dialog.popup_type == PopupType.ERROR:
            await self._dismiss_dialog(dialog, affirm=True)
            return "auto_dismissed", True  # 中止计划，外层触发恢复

        if dialog.popup_type == PopupType.CONFIRMATION:
            # 确认框默认响应：LOW/MEDIUM 自动确认，HIGH/CRITICAL 升级（docs/10 要求 3）
            risk = await self._assess_popup_risk(dialog)
            if risk in (RiskLevel.LOW, RiskLevel.MEDIUM):
                await self._dismiss_dialog(dialog, affirm=True)
                return "auto_confirmed", False  # 继续计划
            await self._dismiss_dialog(dialog, affirm=False)
            return "escalated", True

        if dialog.popup_type == PopupType.NOTIFICATION:
            return "ignored", False

        # FORM / UNKNOWN：UIA 不可达或需填表 → 上报人工
        if not dialog.ui_accessible:
            return "escalated_ui_unreachable", True
        return "escalated", True

    async def _assess_popup_risk(self, dialog: DialogResult) -> RiskLevel:
        """弹窗风险评估（复用安全规则）"""
        text = f"{dialog.title} {dialog.body}"
        hit = safety_rules.match_sensitive(text)
        if hit:
            return safety_rules.risk_from_keyword_category(hit[1])
        if safety_rules.is_sensitive_app(dialog.title):
            return RiskLevel.HIGH
        return RiskLevel.LOW

    async def _dismiss_dialog(self, dialog: DialogResult, affirm: bool) -> None:
        """关闭/应答弹窗：优先键盘 Enter/Esc（Win32 MessageBox 最可靠）。

        限制：默认 Enter=肯定/Esc=否定；对 Enter 非默认肯定的自定义对话框
        可能误应答（docs/10 已知限制）。
        """
        key = "{Enter}" if affirm else "{Esc}"
        try:
            await asyncio.to_thread(self._send_key_foreground, key)
        except Exception as e:
            logger.warning("弹窗应答失败（%s）: %s", dialog.title, e)

    @staticmethod
    def _send_key_foreground(key: str) -> None:
        try:
            import uiautomation as auto

            auto.SendKeys(key)
        except ImportError:  # pragma: no cover
            pass

    def _parse_dialog(self, popup_hwnd: int) -> DialogResult:
        title, cls, proc = self._window_meta(popup_hwnd)
        return self.dialog_extractor.parse(
            popup_hwnd, process_name=proc, window_title=title, window_class=cls)

    @staticmethod
    def _window_meta(hwnd: int) -> tuple[str, str, str]:
        """返回 (title, class, process_name)"""
        try:  # pragma: no cover - 依赖真实系统
            import win32gui
            import win32process

            title = win32gui.GetWindowText(hwnd)
            cls = win32gui.GetClassName(hwnd)
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            proc = ""
            try:
                import psutil

                proc = psutil.Process(pid).name()
            except Exception:
                pass
            return title, cls, proc
        except Exception:
            return "", "", ""

    @staticmethod
    def _popup_summary(popup_events: list[dict]) -> str:
        """弹窗信息摘要（拼入失败原因，支撑上层重规划）"""
        if not popup_events:
            return ""
        parts = []
        for ev in popup_events:
            d = ev.get("dialog") or {}
            body = d.get("body") or d.get("title") or ""
            parts.append(f"[{d.get('popup_type')}] {body[:80]}")
        return " | 弹窗: " + " ; ".join(parts)

    def _learn_failure(self, action: Action) -> None:
        """复用失败记录（经验沉淀层，docs/12 §5.2）：快捷键与 vision 锚点上报，
        learner 合并时只对 learned/candidate/manual 条目生效（探查条目不降级）"""
        if action.type == ActionType.PRESS_SHORTCUT and action.shortcut:
            self.learner.record_failure(action.target or "", action.shortcut)
        elif (action.type == ActionType.CLICK_XY
              and action.params.get("path_method") == "vision_anchor"):
            # v1.3 锚点自维护（P2-9）：复用失败 → 置信衰减
            self.learner.record_anchor_failure(action.target or "")

    def _learn_anchor_success(self, action: Action) -> None:
        """v1.3 vision 锚点复用验证通过 → 置信回升（P2-9）"""
        if (action.type == ActionType.CLICK_XY
                and action.params.get("path_method") == "vision_anchor"):
            self.learner.record_anchor_success(action.target or "")

    def _record(self, step: int, action: Action, observation: Observation,
                success: bool, error: Optional[str], decided_by: str) -> None:
        self.history.append(StepRecord(
            step=step,
            action={**action.model_dump(mode="json"), "decided_by": decided_by},
            observation={"layer": observation.layer,
                         "element_count": len(observation.elements or []),
                         "latency_ms": observation.latency_ms},
            success=success,
            error=error,
        ))

    # ── 宿主代答（host_reuse，docs/05 §6.3）─────────────────────

    def _build_profile_context(self) -> str:
        """构造 Profile 上下文（供 LLM prompt 注入，v2.0 缺口 5）"""
        if self.profile is None:
            return ""
        parts = []
        shortcuts = ", ".join(
            f"{s.key}={s.action}"
            for s in (self.profile.known_shortcuts or [])[:5]
        )
        if shortcuts:
            parts.append(f"已知快捷键: {shortcuts}")
        task_paths = getattr(self.profile, "task_paths", []) or []
        if task_paths:
            paths = ", ".join(p.intent for p in task_paths[:3])
            parts.append(f"经验路径: {paths}")
        return "; ".join(parts) if parts else ""

    @staticmethod
    def _host_reuse_mode() -> bool:
        """当前 LLM 模式是否为 host_reuse（项目默认，不配置 Key）"""
        try:
            from deskpilot.llm.client import LLMClient

            return LLMClient().resolve_mode() == "host_reuse"
        except Exception:
            return False

    @staticmethod
    def _host_decision_hint(observation: Observation, task: Task,
                            profile=None) -> str:
        """宿主代答引导：结构化感知摘要 + 回调通道说明（随失败结果回传宿主）

        v2.0 缺口 6：新增 profile 参数，有 Profile 时附带快捷键/完整性信息。
        """
        elems = [f"{e.get('name', '')}({e.get('control_type', '')})"
                 for e in (observation.elements or [])[:15] if e.get("name")]
        hint = ("规则无法解析该任务，推理需由宿主 Agent 提供。"
                f"任务: {task.current_goal or task.description}; "
                f"感知元素: {', '.join(elems) or '(无)'}; "
                "宿主可经 deskpilot_observe 获取完整感知数据、"
                "自行决策后经 deskpilot_act 回调执行")
        # v2.0 缺口 6：Profile 摘要补全
        if profile is not None:
            shortcuts = ", ".join(
                f"{s.key}={s.action}"
                for s in (profile.known_shortcuts or [])[:5]
            )
            if shortcuts:
                hint += f"; 已知快捷键: {shortcuts}"
            hint += f"; Profile completeness={profile.completeness:.2f}"
        return hint
