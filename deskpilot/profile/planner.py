"""PathPlanner：操作路径推理（docs/02 §2）。

优先级：快捷键 > 经验路径重放（v1.3，docs PTrade 整改）> 已验证 vision 锚点
       （经验沉淀，docs/12）> 菜单路径 > Alt 助记符链（P0-4）> 直接点击
       > 未验证 vision 锚点 > 常识快捷键（P0-2）> 返回 None（调用方降级视觉/规则）。
匹配策略：候选收集中取「最具体匹配」（action 名最长者优先），
避免「另存为」意图被「保存」抢先匹配；同分候选按经验置信度二级排序（docs/12 §5.3）。
语义键鼠通道（P0-2/P0-4）与 vision 锚点档受 settings.semantic_channels_enabled
总开关控制，关闭时行为与改造前完全一致。
v1.3：vision 锚点 CLICK_XY 携带 anchor_signature/anchor_bbox（executor 前置
relocate 用）；page_context 过滤防跨页误点；task_paths 命中时直接重放。
"""
from __future__ import annotations

import logging
from typing import Optional

from deskpilot.models import Action, ActionType, Observation
from deskpilot.profile import app_families
from deskpilot.profile.consumer import ProfileConsumer

logger = logging.getLogger(__name__)


def match_score(name: str, intent: str) -> int:
    """意图匹配评分：精确匹配优先，避免「保存」被「全部保存」抢配。

    返回 -1 表示不匹配；分值越高越优先。
    """
    if not name or not intent:
        return -1
    if name == intent:
        return 1000
    la, li = name.lower(), intent.lower()
    if la == li:
        return 999
    if intent in name or li in la:
        # 意图是名称的子串（如 意图=保存 命中 全部保存）：名称越短越贴近意图
        return 500 - len(name)
    if name in intent or la in li:
        # 名称是意图的子串：名称越长信息量越大
        return 300 + len(name)
    return -1


class OperationPath:
    """操作路径（步骤序列 + 方法标记）"""

    def __init__(self, steps: Optional[list[Action]] = None, method: str = "",
                 shortcut: str = ""):
        self.steps = steps or []
        self.method = method  # "shortcut" | "menu" | "direct_click" | ""（降级）
        self.shortcut = shortcut


class PathPlanner:
    """操作路径推理器（签名依据 docs/02 §2；最小版）"""

    def __init__(self, profile_consumer: ProfileConsumer):
        self.consumer = profile_consumer

    # ── 异步主接口（docs/02 §2 契约）────────────────────────────────

    async def plan_path(self, target_intent: str,
                        current_state: Optional[Observation] = None,
                        exclude: Optional[set[str]] = None,
                        current_page: Optional[str] = None) -> OperationPath:
        """基于 menu_structure / known_shortcuts 推理最优操作路径。

        exclude：需跳过的方法集合（如 {"shortcut"}，RetryStrategy
        备选路径切换用；向后兼容，缺省不排除）。
        current_page：v1.3 当前活动页（page_context 过滤用，缺省不过滤）。
        """
        excluded = exclude or set()

        # ① 快捷键优先
        if "shortcut" not in excluded:
            shortcut = self.plan_shortcut_sync(target_intent)
            if shortcut:
                return OperationPath(
                    steps=[Action(type=ActionType.PRESS_SHORTCUT, shortcut=shortcut,
                                  target=target_intent, task_summary=target_intent)],
                    method="shortcut",
                    shortcut=shortcut,
                )

        # ①.5 v1.3 经验路径重放（P-10）：成功任务序列命中时直接重放
        if "task_path" not in excluded:
            path = self._task_path_replay(target_intent, current_page)
            if path is not None:
                return path

        # ② 已验证 vision 锚点（经验沉淀层，docs/12 §6；菜单之前）
        if "vision_anchor" not in excluded:
            path = self._vision_anchor_path(target_intent, verified_only=True,
                                            current_page=current_page)
            if path is not None:
                return path

        # ③ 菜单路径
        if "menu" not in excluded:
            menu_path = self._best_menu_path(target_intent)
            if menu_path:
                return OperationPath(
                    steps=[Action(type=ActionType.CLICK_MENU, source_path=menu_path,
                                  target=target_intent, task_summary=target_intent)],
                    method="menu",
                )

        # ④ Alt 助记符链（P0-4：不依赖 UIA 元素可达性的语义键盘路径）
        if "mnemonic" not in excluded:
            chain = self._best_mnemonic_chain(target_intent)
            if chain is not None:
                return OperationPath(
                    steps=[Action(type=ActionType.PRESS_SHORTCUT, target=target_intent,
                                  task_summary=target_intent,
                                  params={"keys_seq": chain,
                                          "path_method": "mnemonic_chain"})],
                    method="mnemonic_chain",
                )

        # ⑤ 直接点击（四策略元素查找；vision 元素归 vision 档，此处跳过）
        if "direct_click" not in excluded:
            element = self.consumer.get_element_for_action(target_intent)
            if element is not None and element.source == "vision":
                element = None
            if element is not None:
                return OperationPath(
                    steps=[Action(type=ActionType.CLICK, target=target_intent,
                                  target_element_name=element.name,
                                  target_automation_id=element.automation_id,
                                  task_summary=target_intent)],
                    method="direct_click",
                )

        # ⑥ 未验证 vision 锚点（标定后尚未复用验证通过；降在直点之后，docs/12 §6）
        if "vision_anchor" not in excluded:
            path = self._vision_anchor_path(target_intent, verified_only=False,
                                            current_page=current_page)
            if path is not None:
                return path

        # ⑦ 常识快捷键（P0-2：应用族启发式，置信度最低的最末档兜底）
        if "common_shortcut" not in excluded:
            common = self._plan_common_shortcut(target_intent)
            if common:
                return OperationPath(
                    steps=[Action(type=ActionType.PRESS_SHORTCUT, shortcut=common,
                                  target=target_intent, task_summary=target_intent,
                                  params={"source": "common_knowledge",
                                          "path_method": "common_shortcut"})],
                    method="common_shortcut",
                    shortcut=common,
                )

        # ⑧ 无法推理 → 空路径（调用方降级视觉/LLM）
        return OperationPath(steps=[], method="")

    # ── 同步快捷键查询（供 RuleDecider 等同步调用方使用）─────────────

    def plan_shortcut_sync(self, target_intent: str) -> Optional[str]:
        """意图 → 快捷键（无匹配返回 None）；最具体匹配优先，同分按经验置信度"""
        if not target_intent:
            return None
        candidates: list[tuple[int, float, str]] = []
        profile = self.consumer.profile
        for sc in profile.known_shortcuts:
            if sc.is_available:
                score = match_score(sc.action, target_intent)
                if score >= 0:
                    candidates.append((score, sc.experience_confidence, sc.key))
        for mp in profile.menu_structure:
            leaf = mp.path[-1] if mp.path else ""
            if mp.shortcut and leaf:
                score = match_score(leaf, target_intent)
                if score >= 0:
                    candidates.append((score, mp.confidence, mp.shortcut))
        if not candidates:
            return None
        # 匹配分最高优先，同分按置信度（docs/12 §5.3）
        candidates.sort(key=lambda c: (c[0], c[1]), reverse=True)
        return candidates[0][2]

    # ── 内部 ─────────────────────────────────────────────

    def _vision_anchor_path(self, target_intent: str,
                            verified_only: bool,
                            current_page: Optional[str] = None) -> Optional[OperationPath]:
        """意图 → vision 锚点 CLICK_XY 路径（经验沉淀层，docs/12 §6）。

        verified_only=True 仅取 confidence≥0.6 的已验证锚点（菜单档之前）；
        False 仅取未达标锚点（直点档之后）。坐标为客户区 bbox 中心，
        executor 运行时经 _client_to_screen 换算（窗口移动/后台免疫）。
        v1.3：携带 anchor_signature/anchor_bbox（前置 relocate）；
        current_page 传入时按 page_context 过滤防跨页误点（P-13）。
        """
        from deskpilot.profile.learning import VISION_VERIFIED_THRESHOLD

        if not self._semantic_channels_enabled() or not target_intent:
            return None
        profile = self.consumer.profile
        if not getattr(profile, "vision_calibrated", False) \
                or getattr(profile, "vision_stale", False):
            return None
        candidates: list[tuple[int, float, object]] = []
        for el in profile.interactive_elements:
            if el.source != "vision":
                continue
            if current_page and el.page_context and el.page_context != current_page:
                continue  # 跨页元素隔离（同名/重叠坐标防误点）
            verified = el.confidence >= VISION_VERIFIED_THRESHOLD
            if verified_only != verified:
                continue
            score = match_score(el.name or "", target_intent)
            # 当前页元素小幅加分（同分时页内优先）
            if current_page and el.page_context == current_page:
                score = score * 10 + 1 if score >= 0 else score
            if score >= 0:
                candidates.append((score, el.confidence, el))
        if not candidates:
            return None
        candidates.sort(key=lambda c: (c[0], c[1]), reverse=True)
        el = candidates[0][2]
        x, y, w, h = el.bounding_rect
        params: dict = {"xy": (x + w // 2, y + h // 2),
                        "path_method": "vision_anchor",
                        "anchor_bbox": [x, y, w, h]}
        if el.anchor_signature:
            params["anchor_signature"] = el.anchor_signature
        # v1.8: 传递标定 DPI，供 executor DPI 感知 relocate 使用
        if profile and profile.calibration_info and profile.calibration_info.dpi:
            params["cal_dpi"] = profile.calibration_info.dpi
        if el.page_context:
            params["page_context"] = el.page_context  # operator 预检消费（P-11）
        # v1.5.1: 传递 offset_from（X/Y 轴分离参照偏移），executor 运行时优先用此重算坐标
        if el.offset_from:
            params["offset_from"] = el.offset_from
            # 同时传递参照锚点的 bbox/signature，供 executor 运行时重定位
            refs_info = self._resolve_offset_ref_info(el.offset_from, profile)
            if refs_info:
                params["offset_from_refs"] = refs_info
            # v1.5.2: 传递 ratio_xy 作为 offset_from 失败时的降级兜底
            if el.ratio_rect and len(el.ratio_rect) == 4:
                params["ratio_xy"] = [
                    el.ratio_rect[0] + el.ratio_rect[2] / 2,
                    el.ratio_rect[1] + el.ratio_rect[3] / 2,
                ]
        return OperationPath(
            steps=[Action(type=ActionType.CLICK_XY, target=target_intent,
                          task_summary=target_intent, params=params)],
            method="vision_anchor",
        )

    def _task_path_replay(self, target_intent: str,
                          current_page: Optional[str] = None) -> Optional[OperationPath]:
        """v1.3 经验路径重放（P-10）：命中已验证任务序列时直接重放。

        门槛：路径置信度≥ PATH_REPLAY_CONFIDENCE；重放步逐条转 Action，
        任一步构造失败即弃用回退正常规划。受 path_replay_enabled 开关控制。
        """
        try:
            from deskpilot.config import get_settings

            if not get_settings().path_replay_enabled:
                return None
        except Exception:
            pass
        try:
            from deskpilot.profile.learning import TaskPathRecorder
        except Exception:
            return None
        profile = self.consumer.profile
        tp = TaskPathRecorder.match(profile, target_intent)
        if tp is None or not tp.steps:
            return None
        steps: list[Action] = []
        for raw in tp.steps:
            try:
                step = dict(raw)
                params = step.get("params") or {}
                if current_page and params.get("page_context") \
                        and params["page_context"] != current_page:
                    return None  # 路径页上下文与当前不符 → 不重放
                steps.append(Action(**step))
            except Exception:
                return None
        if not steps:
            return None
        logger.info("经验路径命中重放: %s（%d 步）", tp.intent, len(steps))
        return OperationPath(steps=steps, method="task_path")

    def _semantic_channels_enabled(self) -> bool:
        """语义键鼠通道总开关（P0-2/P0-4；关闭时新路径全部跳过，行为回退改造前）"""
        try:
            from deskpilot.config import get_settings

            return bool(get_settings().semantic_channels_enabled)
        except Exception:
            return True

    def _best_mnemonic_chain(self, target_intent: str) -> Optional[list[str]]:
        """意图 → Alt 助记符按键序列（P0-4）；如 ["Alt+F", "O"]。无可用助记符返回 None"""
        if not self._semantic_channels_enabled() or not target_intent:
            return None
        candidates: list[tuple[int, list[str]]] = []
        for mp in self.consumer.profile.menu_structure:
            leaf = mp.path[-1] if mp.path else ""
            if not leaf or not mp.mnemonics:
                continue
            if len(mp.mnemonics) != len(mp.path):
                continue  # 层级不齐的助记符数据不可信，直接丢弃
            score = match_score(leaf, target_intent)
            if score >= 0:
                seq = ["Alt+" + mp.mnemonics[0]] + list(mp.mnemonics[1:])
                candidates.append((score, seq))
        if not candidates:
            return None
        candidates.sort(key=lambda c: c[0], reverse=True)
        return candidates[0][1]

    def _plan_common_shortcut(self, target_intent: str) -> Optional[str]:
        """意图 → 应用族常识快捷键（P0-2）；未知族/未命中返回 None"""
        if not self._semantic_channels_enabled() or not target_intent:
            return None
        profile = self.consumer.profile
        family = profile.app_family or app_families.detect_family(
            profile.process_name, profile.window_class)
        candidates: list[tuple[int, str]] = []
        for key, action_name in app_families.common_shortcuts_for(family):
            score = match_score(action_name, target_intent)
            if score >= 0:
                candidates.append((score, key))
        if not candidates:
            return None
        candidates.sort(key=lambda c: c[0], reverse=True)
        return candidates[0][1]

    def plan_semantic_fallback(self, target_intent: str) -> OperationPath:
        """语义键鼠兜底链（阶段 C 最小版）：快捷键 → 助记符链 → 常识快捷键。

        供 DegradationStrategy 在实时扫描未命中时调用：只使用不依赖
        UIA 元素可达性的通道，供 UIA 信息不足时降级。同步方法（纯内存推理，无 IO）。
        """
        shortcut = self.plan_shortcut_sync(target_intent)
        if shortcut:
            return OperationPath(
                steps=[Action(type=ActionType.PRESS_SHORTCUT, shortcut=shortcut,
                              target=target_intent, task_summary=target_intent)],
                method="shortcut", shortcut=shortcut)
        chain = self._best_mnemonic_chain(target_intent)
        if chain is not None:
            return OperationPath(
                steps=[Action(type=ActionType.PRESS_SHORTCUT, target=target_intent,
                              task_summary=target_intent,
                              params={"keys_seq": chain,
                                      "path_method": "mnemonic_chain"})],
                method="mnemonic_chain")
        common = self._plan_common_shortcut(target_intent)
        if common:
            return OperationPath(
                steps=[Action(type=ActionType.PRESS_SHORTCUT, shortcut=common,
                              target=target_intent, task_summary=target_intent,
                              params={"source": "common_knowledge",
                                      "path_method": "common_shortcut"})],
                method="common_shortcut", shortcut=common)
        return OperationPath(steps=[], method="")

    def _best_menu_path(self, target_intent: str) -> Optional[list[str]]:
        """意图 → 菜单路径（评分制，精确匹配优先）"""
        candidates: list[tuple[int, list[str]]] = []
        for mp in self.consumer.profile.menu_structure:
            leaf = mp.path[-1] if mp.path else ""
            if leaf:
                score = match_score(leaf, target_intent)
                if score >= 0:
                    candidates.append((score, mp.path))
        if not candidates:
            return None
        candidates.sort(key=lambda c: c[0], reverse=True)
        return candidates[0][1]

    def _resolve_offset_ref_info(self, offset_from: dict,
                                  profile) -> Optional[dict]:
        """提取 offset_from 参照锚点的 bbox/signature，供 executor 运行时重定位。

        返回格式: {"x": {"bbox": [...], "signature": [...]}, "y": {...}}
        或旧格式: {"bbox": [...], "signature": [...]}
        """
        if not profile:
            return None

        def _find(name):
            for e in profile.interactive_elements:
                if e.name == name and e.source == "vision":
                    return e
            return None

        # 新格式：X/Y 轴分离
        if "x" in offset_from and "y" in offset_from:
            result = {}
            for axis in ("x", "y"):
                spec = offset_from[axis]
                ref_name = spec.get("ref", "")
                el = _find(ref_name) if ref_name else None
                if el:
                    info = {"bbox": list(el.bounding_rect)}
                    if el.anchor_signature:
                        info["signature"] = el.anchor_signature
                    result[axis] = info
            return result if result else None

        # 旧格式：统一参照
        ref_name = offset_from.get("ref", "")
        el = _find(ref_name) if ref_name else None
        if not el:
            return None
        info = {"bbox": list(el.bounding_rect)}
        if el.anchor_signature:
            info["signature"] = el.anchor_signature
        return info
