"""ProfileConsumer：SoftwareProfile 消费者（docs/02 §1.2.1）。

将结构化 Profile 转化为 Agent 可理解的操作空间（语义化，不直接暴露 UIA 细节）。
get_element_for_action 四策略查找（docs/02 §1.2.1）：
1. 菜单路径匹配 → 2. 快捷键匹配 → 3. 元素名模糊匹配 → 4. 类型+位置推断
"""
from __future__ import annotations

from typing import Optional

from deskpilot.profile.models import SoftwareProfile, UIAElement

# 意图关键词 → 控件类型（策略 4 类型推断）
_INTENT_TYPE_HINTS: list[tuple[tuple[str, ...], tuple[str, ...]]] = [
    (("输入", "编辑", "文本", "edit", "input", "type"), ("Edit", "Document")),
    (("按钮", "确认", "确定", "取消", "button", "ok", "cancel"), ("Button",)),
    (("下拉", "选择", "combo", "select", "dropdown"), ("ComboBox", "List")),
    (("勾选", "复选", "check"), ("CheckBox",)),
    (("选项", "单选", "radio"), ("RadioButton",)),
    (("标签", "页签", "tab"), ("TabItem",)),
    (("菜单", "menu"), ("MenuItem",)),
]


def fuzzy_match(a: str, b: str) -> bool:
    """双向子串模糊匹配（大小写不敏感）"""
    if not a or not b:
        return False
    la, lb = a.lower(), b.lower()
    return la in lb or lb in la


class ActionSpaceSummary:
    """操作空间摘要（docs/02 §1.2.2；任务规划阶段用）"""

    def __init__(self, **kwargs):
        self.app_name: str = kwargs.get("app_name", "")
        self.available_operations: list[dict] = kwargs.get("available_operations", [])
        self.navigation_paths: list[dict] = kwargs.get("navigation_paths", [])
        self.interaction_constraints: list[dict] = kwargs.get("interaction_constraints", [])
        self.element_count: int = kwargs.get("element_count", 0)
        self.menu_depth: int = kwargs.get("menu_depth", 0)
        self.shortcut_coverage: float = kwargs.get("shortcut_coverage", 0.0)
        self.completeness: float = kwargs.get("completeness", 0.0)


class ProfileConsumer:
    """SoftwareProfile 消费者（签名依据 docs/02 §1.2.1）"""

    def __init__(self, profile: SoftwareProfile):
        self.profile = profile
        self._element_cache: dict[str, UIAElement] = {}
        self._action_space_cache: Optional[ActionSpaceSummary] = None

    # ── 操作空间摘要 ─────────────────────────────────────────────────

    def get_action_space_summary(self) -> ActionSpaceSummary:
        """获取操作空间摘要（任务规划阶段，带缓存）"""
        if self._action_space_cache is not None:
            return self._action_space_cache

        operations: list[dict] = []
        navigation_paths: list[dict] = []
        for mp in self.profile.menu_structure:
            intent = mp.path[-1] if mp.path else ""
            operations.append({
                "name": "→".join(mp.path),
                "intent": intent,
                "access_method": "shortcut" if mp.shortcut else "menu",
                "path": mp.path,
                "shortcut": mp.shortcut,
                "confidence": mp.confidence,
            })
            navigation_paths.append({
                "target_intent": intent,
                "steps": [{"action": "click_menu", "target": "→".join(mp.path)}],
            })
        for sc in self.profile.known_shortcuts:
            operations.append({
                "name": sc.action,
                "intent": sc.action,
                "access_method": "shortcut",
                "shortcut": sc.key,
                "confidence": 1.0 if sc.is_available else 0.5,
            })
        for el in self.profile.interactive_elements:
            if el.control_type in ("Button", "ToggleButton") and el.name:
                operations.append({
                    "name": el.name,
                    "intent": el.name,
                    "access_method": "direct_click",
                    "element_id": el.automation_id,
                    "confidence": 0.9 if el.is_enabled else 0.5,
                })

        constraints: list[dict] = []
        for el in self.profile.interactive_elements:
            if not el.is_enabled:
                constraints.append({
                    "element_id": el.automation_id,
                    "type": "disabled",
                    "message": f"元素 '{el.name}' 当前不可用",
                    "resolution": "需要先完成前置操作",
                })

        menu_depth = max((len(mp.path) for mp in self.profile.menu_structure), default=0)
        menus_with_shortcut = sum(1 for mp in self.profile.menu_structure if mp.shortcut)
        shortcut_coverage = (menus_with_shortcut / len(self.profile.menu_structure)
                             if self.profile.menu_structure else 0.0)

        self._action_space_cache = ActionSpaceSummary(
            app_name=self.profile.app_name,
            available_operations=operations,
            navigation_paths=navigation_paths,
            interaction_constraints=constraints,
            element_count=len(self.profile.interactive_elements),
            menu_depth=menu_depth,
            shortcut_coverage=round(shortcut_coverage, 3),
            completeness=self.profile.completeness,
        )
        return self._action_space_cache

    # ── 四策略元素查找 ───────────────────────────────────────────────

    def get_element_for_action(self, action_intent: str) -> Optional[UIAElement]:
        """根据操作意图获取目标元素（执行阶段）；未命中返回 None"""
        if not action_intent:
            return None

        # 策略 1：菜单路径匹配（叶子节点名匹配意图 → 找同名元素）
        for mp in self.profile.menu_structure:
            if mp.path and fuzzy_match(mp.path[-1], action_intent):
                el = self._find_element_by_name(mp.path[-1])
                if el is not None:
                    return el

        # 策略 2：快捷键匹配（shortcut.action 匹配意图 → 找对应元素）
        for sc in self.profile.known_shortcuts:
            if sc.is_available and fuzzy_match(sc.action, action_intent):
                if sc.uia_auto_id:
                    el = self._find_element_by_automation_id(sc.uia_auto_id)
                    if el is not None:
                        return el
                el = self._find_element_by_name(sc.action)
                if el is not None:
                    return el

        # 策略 3：元素名模糊匹配
        el = self._find_element_by_name(action_intent)
        if el is not None:
            return el

        # 策略 4：类型+位置推断（意图关键词 → 控件类型）
        return self._find_element_by_intent_type(action_intent)

    # ── 内部查找 ─────────────────────────────────────────────────────

    def _find_element_by_name(self, name: str) -> Optional[UIAElement]:
        if not name:
            return None
        cached = self._element_cache.get(name)
        if cached is not None:
            return cached
        for el in self.profile.interactive_elements:
            if el.name and fuzzy_match(el.name, name):
                self._element_cache[name] = el
                return el
        return None

    def _find_element_by_automation_id(self, automation_id: str) -> Optional[UIAElement]:
        for el in self.profile.interactive_elements:
            if el.automation_id == automation_id:
                return el
        return None

    def _find_element_by_intent_type(self, intent: str) -> Optional[UIAElement]:
        lowered = intent.lower()
        for keywords, types in _INTENT_TYPE_HINTS:
            if any(kw in lowered for kw in keywords):
                for el in self.profile.interactive_elements:
                    if el.control_type in types and el.is_enabled:
                        return el
        return None
