"""ActionMethodResolver：操作方式推理（docs/02 §3 / §6.3）。

根据 UIAElement 的 control_type / supported_patterns 推理具体操作方式，
输出 Action（含 ActionType 与参数）。

推理优先级（docs/02 §6.3 流程图）：
1. vision 元素（source=vision）→ click_xy 坐标兜底
2. Pattern 优先（最可靠）：Value > SelectionItem > Toggle > ExpandCollapse > Invoke
3. ControlType 规则：Button/MenuItem→click，Edit/ComboBox→click+type_text，
   CheckBox/RadioButton→toggle/click，Slider→click_xy
4. 不可操作类型（Text/Image/Pane/Window/Group 且无 Pattern）→ 声明不可操作

Pattern 名称兼容两种写法："Value" / "ValuePattern"（uia_scanner 归一化后为短名）。
"""
from __future__ import annotations

from deskpilot.exceptions import DeskPilotError
from deskpilot.models import Action, ActionType
from deskpilot.profile.models import UIAElement


class NotOperableError(DeskPilotError):
    """元素不可操作（无 Pattern 且控件类型不支持交互，docs/02 §3 不可操作声明）"""


# 无 Pattern 时按 ControlType 规则推理（docs/02 §3.1 推理规则）
_CONTROL_TYPE_RULES: dict[str, ActionType] = {
    "Button": ActionType.CLICK,
    "MenuItem": ActionType.CLICK,
    "Hyperlink": ActionType.CLICK,
    "SplitButton": ActionType.CLICK,
    "CheckBox": ActionType.TOGGLE,
    "RadioButton": ActionType.CLICK,       # RadioButton 语义为选中，CLICK 更稳妥
    "ComboBox": ActionType.CLICK,          # 展开下拉；输入由后续 type_text 承担
    "TabItem": ActionType.CLICK,
    "TreeItem": ActionType.CLICK,
    "ListItem": ActionType.CLICK,
    "DataItem": ActionType.CLICK,
    "Edit": ActionType.CLICK,              # 聚焦；有 text 时升级为 TYPE_TEXT
    "Document": ActionType.CLICK,          # Win11 记事本文本区为 DocumentControl
    "Slider": ActionType.CLICK_XY,         # 无 ValuePattern 的滑条按坐标
}

# 不可操作类型（仅展示/容器，无 Pattern 时声明不可操作）
_NOT_OPERABLE_TYPES = {"Text", "Image", "Pane", "Window", "Group", "Separator",
                       "StatusBar", "TitleBar", "ToolTip"}


def _has_pattern(patterns: list[str], name: str) -> bool:
    """兼容短名（Value）与全名（ValuePattern）"""
    return name in patterns or f"{name}Pattern" in patterns


def element_center(element: UIAElement) -> tuple[int, int]:
    """bounding_rect (x, y, w, h) → 中心点"""
    x, y, w, h = element.bounding_rect
    return (x + w // 2, y + h // 2)


class ActionMethodResolver:
    """操作方式推理器（签名依据 docs/02 §3）"""

    def resolve(self, element: UIAElement, intent: str = "", text: str = "") -> Action:
        """由元素推理操作方式（Pattern 优先，click_xy 兜底）。

        Args:
            element: 目标 UIA 元素
            intent: 操作意图（回填 Action.target，供安全/审计使用）
            text: 待输入文本（Edit 类控件有 text 时输出 TYPE_TEXT）

        Raises:
            NotOperableError: 元素不可操作（无 Pattern 且类型不支持交互）
        """
        target = intent or element.name or element.fallback_id
        base = {
            "target": target,
            "target_element_name": element.name,
            "target_control_type": element.control_type or None,
            "target_automation_id": element.automation_id,
            "task_summary": intent,
        }

        # ── 规则 0：vision 元素 → 坐标点击兜底 ──
        if element.source == "vision":
            cx, cy = element_center(element)
            return Action(type=ActionType.CLICK_XY, params={"xy": (cx, cy)}, **base)

        patterns = element.supported_patterns or []

        # ── 规则 1：Pattern 优先（最可靠，docs/02 §6.3）──
        if _has_pattern(patterns, "Value"):
            if text:
                return Action(type=ActionType.TYPE_TEXT, params={"text": text}, **base)
            return Action(type=ActionType.CLICK, params={"pattern": "Value"}, **base)
        if _has_pattern(patterns, "SelectionItem"):
            return Action(type=ActionType.SELECT, params={"pattern": "SelectionItem"}, **base)
        if _has_pattern(patterns, "Toggle"):
            return Action(type=ActionType.TOGGLE, params={"pattern": "Toggle"}, **base)
        if _has_pattern(patterns, "ExpandCollapse"):
            return Action(type=ActionType.EXPAND, params={"pattern": "ExpandCollapse"}, **base)
        if _has_pattern(patterns, "Invoke"):
            return Action(type=ActionType.CLICK, params={"pattern": "Invoke"}, **base)

        # ── 规则 2：ControlType 规则 ──
        ct = element.control_type
        if ct in ("Edit", "Document") and text:
            return Action(type=ActionType.TYPE_TEXT, params={"text": text}, **base)
        action_type = _CONTROL_TYPE_RULES.get(ct)
        if action_type is not None:
            if action_type == ActionType.CLICK_XY:
                cx, cy = element_center(element)
                return Action(type=ActionType.CLICK_XY, params={"xy": (cx, cy)}, **base)
            return Action(type=action_type, **base)

        # ── 规则 3：不可操作类型声明 ──
        if ct in _NOT_OPERABLE_TYPES:
            raise NotOperableError(
                f"元素类型 {ct} 不可操作（无可用 Pattern）",
                context={"control_type": ct, "name": element.name,
                         "automation_id": element.automation_id},
            )

        # 未知类型：有坐标则坐标兜底，否则声明不可操作
        if element.bounding_rect and element.bounding_rect != (0, 0, 0, 0):
            cx, cy = element_center(element)
            return Action(type=ActionType.CLICK_XY, params={"xy": (cx, cy)}, **base)
        raise NotOperableError(
            f"未知控件类型 {ct or '(空)'} 且无坐标信息，无法推理操作方式",
            context={"control_type": ct, "name": element.name},
        )

    def can_operate(self, element: UIAElement) -> bool:
        """元素是否可操作（不抛异常的预检查）"""
        try:
            self.resolve(element)
            return True
        except NotOperableError:
            return False
