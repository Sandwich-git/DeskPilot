"""单测：perception/engine.py（mock 感知依赖，不触真实窗口）。"""
from __future__ import annotations

import io

import pytest
from PIL import Image

from deskpilot.models import Action, ActionType, TaskComplete, TaskFailed
from deskpilot.perception.engine import PerceptionEngine
from deskpilot.profile.models import UIAElement


def _png(color=(255, 255, 255)) -> bytes:
    img = Image.new("RGB", (100, 100), color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class FakeScanner:
    def __init__(self, top_level=None, elements=None):
        self.top_level = top_level or []
        self.elements = elements or []

    async def scan_top_level(self, hwnd):
        return self.top_level

    async def scan(self, hwnd, target_hint=""):
        return self.elements


class FakeScreen:
    def __init__(self, png=None):
        self.png = png if png is not None else _png()

    def capture_client(self, hwnd):
        return self.png


def _el(name, control_type="Button"):
    return UIAElement(name=name, control_type=control_type, bounding_rect=(0, 0, 50, 20))


@pytest.fixture
def make_engine():
    def _make(top_level=None, elements=None, min_interactive=2):
        return PerceptionEngine(
            scanner=FakeScanner(top_level, elements),
            screen=FakeScreen(),
            min_interactive=min_interactive,
        )
    return _make


async def test_l0_hit_returns_layer_l0(make_engine):
    engine = make_engine(top_level=[_el("文件"), _el("编辑")])
    obs = await engine.observe(123, target_hint="文件")
    assert obs.layer == "L0"
    assert obs.screenshot is None
    assert len(obs.elements) == 2


async def test_l1_when_l0_miss(make_engine):
    elements = [_el("确定"), _el("取消"), _el("帮助")]
    engine = make_engine(top_level=[_el("菜单栏")], elements=elements)
    obs = await engine.observe(123, target_hint="确定")
    assert obs.layer == "L1"
    assert obs.screenshot is not None
    assert len(obs.elements) == 3
    assert obs.elements[0]["name"] == "确定"  # 序列化为 dict


async def test_l1_without_hint(make_engine):
    engine = make_engine(elements=[_el("a"), _el("b")])
    obs = await engine.observe(123, target_hint="")
    assert obs.layer == "L1"


async def test_quick_observe(make_engine):
    engine = make_engine(elements=[_el("x")])
    obs = await engine.quick_observe(123)
    assert obs.layer == "L1" and obs.screenshot is not None


def test_uia_sufficient_density_and_target(make_engine):
    engine = make_engine(min_interactive=2)
    assert engine._uia_sufficient([_el("保存"), _el("打开")], "保存")
    assert not engine._uia_sufficient([_el("保存")], "保存")          # 密度不足
    assert not engine._uia_sufficient([_el("保存"), _el("打开")], "打印")  # 目标未命中
    assert engine._uia_sufficient([], "保存") is False
    assert engine._uia_sufficient([_el("a"), _el("b")], "")           # 无 hint 只判密度


def test_parse_decision_action():
    out = PerceptionEngine.parse_decision('{"type": "press_shortcut", "shortcut": "Ctrl+S", "target": "保存"}')
    assert isinstance(out, Action)
    assert out.type == ActionType.PRESS_SHORTCUT and out.shortcut == "Ctrl+S"


def test_parse_decision_complete_and_failed():
    assert isinstance(PerceptionEngine.parse_decision('{"type": "task_complete"}'), TaskComplete)
    failed = PerceptionEngine.parse_decision('{"type": "task_failed", "reason": "找不到"}')
    assert isinstance(failed, TaskFailed) and failed.reason == "找不到"


def test_parse_decision_strips_markdown_fence():
    text = '```json\n{"type": "click", "target": "确定", "target_element_name": "确定"}\n```'
    out = PerceptionEngine.parse_decision(text)
    assert isinstance(out, Action) and out.type == ActionType.CLICK


def test_parse_decision_invalid_raises():
    from deskpilot.exceptions import LLMResponseInvalid
    with pytest.raises(LLMResponseInvalid):
        PerceptionEngine.parse_decision("没有任何 JSON 的回复")
