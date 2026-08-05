"""单测：profile/resolver.py 操作方式推理（docs/02 §3 / §6.3）。

覆盖：Pattern 优先映射、vision 元素降级 click_xy、ControlType 规则、
不可操作类型声明、坐标中心点计算。
"""
from __future__ import annotations

import pytest

from deskpilot.models import ActionType
from deskpilot.profile.models import UIAElement
from deskpilot.profile.resolver import (
    ActionMethodResolver,
    NotOperableError,
    element_center,
)


@pytest.fixture
def resolver():
    return ActionMethodResolver()


# ── Pattern 优先映射（docs/02 §6.3）─────────────────────────────────

async def test_invoke_pattern_button(resolver):
    el = UIAElement(name="确定", control_type="Button",
                    supported_patterns=["Invoke"])
    action = resolver.resolve(el, intent="点击确定")
    assert action.type == ActionType.CLICK
    assert action.params.get("pattern") == "Invoke"
    assert action.target == "点击确定"
    assert action.target_element_name == "确定"


async def test_value_pattern_with_text_becomes_type_text(resolver):
    el = UIAElement(name="文件名", control_type="Edit",
                    supported_patterns=["Value"])
    action = resolver.resolve(el, intent="输入文件名", text="dp_test.txt")
    assert action.type == ActionType.TYPE_TEXT
    assert action.params["text"] == "dp_test.txt"


async def test_value_pattern_without_text_becomes_click(resolver):
    el = UIAElement(name="搜索框", control_type="Edit",
                    supported_patterns=["Value"])
    action = resolver.resolve(el)
    assert action.type == ActionType.CLICK
    assert action.params.get("pattern") == "Value"


async def test_selection_item_pattern(resolver):
    el = UIAElement(name="选项A", control_type="ListItem",
                    supported_patterns=["SelectionItem"])
    action = resolver.resolve(el)
    assert action.type == ActionType.SELECT


async def test_toggle_pattern(resolver):
    el = UIAElement(name="启用自动保存", control_type="CheckBox",
                    supported_patterns=["Toggle"])
    action = resolver.resolve(el)
    assert action.type == ActionType.TOGGLE


async def test_expand_collapse_pattern(resolver):
    el = UIAElement(name="文件", control_type="MenuItem",
                    supported_patterns=["ExpandCollapse"])
    action = resolver.resolve(el)
    assert action.type == ActionType.EXPAND


async def test_pattern_full_name_compatible(resolver):
    # 兼容全名写法 "InvokePattern"
    el = UIAElement(name="保存", control_type="Button",
                    supported_patterns=["InvokePattern"])
    action = resolver.resolve(el)
    assert action.type == ActionType.CLICK
    assert action.params.get("pattern") == "Invoke"


# ── vision 元素降级 click_xy ─────────────────────────────────────────

async def test_vision_element_falls_back_to_click_xy(resolver):
    el = UIAElement(name="自绘按钮", control_type="", source="vision",
                    bounding_rect=(100, 200, 80, 30))
    action = resolver.resolve(el, intent="点击自绘按钮")
    assert action.type == ActionType.CLICK_XY
    assert action.params["xy"] == (140, 215)


# ── ControlType 规则（无 Pattern）───────────────────────────────────

async def test_button_without_pattern_click(resolver):
    el = UIAElement(name="取消", control_type="Button")
    assert resolver.resolve(el).type == ActionType.CLICK


async def test_edit_with_text_types(resolver):
    el = UIAElement(name="编辑区", control_type="Edit")
    action = resolver.resolve(el, text="Hello DeskPilot")
    assert action.type == ActionType.TYPE_TEXT
    assert action.params["text"] == "Hello DeskPilot"


async def test_document_control_with_text_types(resolver):
    # Win11 记事本文本区为 DocumentControl
    el = UIAElement(name="文本编辑器", control_type="Document")
    assert resolver.resolve(el, text="hi").type == ActionType.TYPE_TEXT


async def test_checkbox_without_pattern_toggles(resolver):
    el = UIAElement(name="只读", control_type="CheckBox")
    assert resolver.resolve(el).type == ActionType.TOGGLE


async def test_slider_without_value_pattern_click_xy(resolver):
    el = UIAElement(name="音量", control_type="Slider",
                    bounding_rect=(0, 0, 100, 20))
    action = resolver.resolve(el)
    assert action.type == ActionType.CLICK_XY
    assert action.params["xy"] == (50, 10)


# ── 不可操作类型声明 ─────────────────────────────────────────────────

async def test_not_operable_text_raises(resolver):
    el = UIAElement(name="状态说明", control_type="Text")
    with pytest.raises(NotOperableError):
        resolver.resolve(el)


async def test_not_operable_window_raises_with_context(resolver):
    el = UIAElement(name="主窗口", control_type="Window", automation_id="w1")
    with pytest.raises(NotOperableError) as exc_info:
        resolver.resolve(el)
    assert exc_info.value.context["control_type"] == "Window"


async def test_unknown_type_with_rect_falls_back_xy(resolver):
    el = UIAElement(name="自定义", control_type="CustomX",
                    bounding_rect=(10, 10, 20, 20))
    action = resolver.resolve(el)
    assert action.type == ActionType.CLICK_XY


async def test_unknown_type_no_rect_raises(resolver):
    el = UIAElement(name="自定义", control_type="CustomX")
    with pytest.raises(NotOperableError):
        resolver.resolve(el)


# ── can_operate 预检查 ───────────────────────────────────────────────

async def test_can_operate(resolver):
    assert resolver.can_operate(
        UIAElement(name="按钮", control_type="Button")) is True
    assert resolver.can_operate(
        UIAElement(name="说明", control_type="Text")) is False


async def test_element_center():
    assert element_center(UIAElement(bounding_rect=(0, 0, 10, 20))) == (5, 10)
    assert element_center(UIAElement(bounding_rect=(5, 5, 0, 0))) == (5, 5)
