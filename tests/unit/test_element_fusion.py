"""单测：perception/element_fusion.py（IoU 融合，纯逻辑）。"""
from __future__ import annotations

from deskpilot.perception.element_fusion import ElementFusion
from deskpilot.profile.models import UIAElement


def _el(name, rect, source="uia"):
    return UIAElement(name=name, control_type="Button", bounding_rect=rect, source=source)


def test_iou_identical_boxes():
    assert ElementFusion._iou((0, 0, 10, 10), (0, 0, 10, 10)) == 1.0


def test_iou_no_overlap():
    assert ElementFusion._iou((0, 0, 10, 10), (20, 20, 10, 10)) == 0.0


def test_iou_partial_overlap():
    iou = ElementFusion._iou((0, 0, 10, 10), (5, 0, 10, 10))
    assert 0 < iou < 1


def test_merge_uia_priority_dedup():
    fusion = ElementFusion(iou_threshold=0.5)
    uia = [_el("确定", (0, 0, 100, 40))]
    vision = [_el("确定按钮", (5, 2, 100, 40), source="vision")]  # 高重叠
    fused = fusion.merge(uia, vision)
    assert len(fused) == 1
    assert fused[0].source == "uia"  # UIA 优先保留


def test_merge_keeps_independent_vision():
    fusion = ElementFusion(iou_threshold=0.5)
    uia = [_el("确定", (0, 0, 100, 40))]
    vision = [_el("关闭", (300, 300, 50, 50), source="vision")]  # 无重叠
    fused = fusion.merge(uia, vision)
    assert len(fused) == 2
    assert any(e.source == "vision" for e in fused)


def test_merge_empty_uia():
    fusion = ElementFusion()
    fused = fusion.merge([], [_el("x", (0, 0, 10, 10), source="vision")])
    assert len(fused) == 1 and fused[0].source == "vision"


def test_merge_empty_vision_returns_uia():
    fusion = ElementFusion()
    uia = [_el("a", (0, 0, 10, 10))]
    assert fusion.merge(uia, []) == uia
