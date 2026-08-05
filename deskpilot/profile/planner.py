"""PathPlanner：操作路径推理（docs/02 §2）。

优先级：快捷键 > 菜单路径 > 直接点击 > 返回 None（调用方降级视觉/规则）。
匹配策略：候选收集中取「最具体匹配」（action 名最长者优先），
避免「另存为」意图被「保存」抢先匹配。
"""
from __future__ import annotations

from typing import Optional

from deskpilot.models import Action, ActionType, Observation
from deskpilot.profile.consumer import ProfileConsumer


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
                        exclude: Optional[set[str]] = None) -> OperationPath:
        """基于 menu_structure / known_shortcuts 推理最优操作路径。

        exclude：需跳过的方法集合（如 {"shortcut"}，RetryStrategy
        备选路径切换用；向后兼容，缺省不排除）。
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

        # ② 菜单路径
        if "menu" not in excluded:
            menu_path = self._best_menu_path(target_intent)
            if menu_path:
                return OperationPath(
                    steps=[Action(type=ActionType.CLICK_MENU, source_path=menu_path,
                                  target=target_intent, task_summary=target_intent)],
                    method="menu",
                )

        # ③ 直接点击（四策略元素查找）
        if "direct_click" not in excluded:
            element = self.consumer.get_element_for_action(target_intent)
            if element is not None:
                return OperationPath(
                    steps=[Action(type=ActionType.CLICK, target=target_intent,
                                  target_element_name=element.name,
                                  target_automation_id=element.automation_id,
                                  task_summary=target_intent)],
                    method="direct_click",
                )

        # ④ 无法推理 → 空路径（调用方降级视觉/LLM）
        return OperationPath(steps=[], method="")

    # ── 同步快捷键查询（供 RuleDecider 等同步调用方使用）─────────────

    def plan_shortcut_sync(self, target_intent: str) -> Optional[str]:
        """意图 → 快捷键（无匹配返回 None）；最具体匹配优先"""
        if not target_intent:
            return None
        candidates: list[tuple[int, str]] = []
        profile = self.consumer.profile
        for sc in profile.known_shortcuts:
            if sc.is_available:
                score = match_score(sc.action, target_intent)
                if score >= 0:
                    candidates.append((score, sc.key))
        for mp in profile.menu_structure:
            leaf = mp.path[-1] if mp.path else ""
            if mp.shortcut and leaf:
                score = match_score(leaf, target_intent)
                if score >= 0:
                    candidates.append((score, mp.shortcut))
        if not candidates:
            return None
        # 分值最高优先（精确匹配 > 子串匹配）
        candidates.sort(key=lambda c: c[0], reverse=True)
        return candidates[0][1]

    # ── 内部 ─────────────────────────────────────────────────────────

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
