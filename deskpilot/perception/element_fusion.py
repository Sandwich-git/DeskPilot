"""ElementFusion：UIA + Vision 双通道 IoU 去重融合（docs/01 §3.5）。

纯逻辑模块（无外部依赖，可完全单测）。
规则：
- IoU ≥ 0.5 → 同一元素，UIA 优先（保留 Pattern 元数据）
- IoU < 0.5 → 独立元素，都保留
- 仅 Vision 检出 → source="vision"，交互降级为 click_xy
"""
from __future__ import annotations

from deskpilot.profile.models import UIAElement


class ElementFusion:
    """元素融合器（签名依据 docs/01 §3.5）"""

    def __init__(self, iou_threshold: float = 0.5):
        self.iou_threshold = iou_threshold

    def merge(
        self, uia_elements: list[UIAElement], vision_elements: list[UIAElement]
    ) -> list[UIAElement]:
        """融合两路元素列表（UIA 优先）"""
        fused = list(uia_elements)
        for ve in vision_elements:
            matched = any(
                self._iou(ve.bounding_rect, ue.bounding_rect) >= self.iou_threshold
                for ue in uia_elements
            )
            if not matched:
                ve.source = "vision"
                fused.append(ve)
        return fused

    @staticmethod
    def _iou(
        bbox_a: tuple[int, int, int, int], bbox_b: tuple[int, int, int, int]
    ) -> float:
        """计算两个 (x, y, w, h) bbox 的 IoU"""
        ax, ay, aw, ah = bbox_a
        bx, by, bw, bh = bbox_b
        xa = max(ax, bx)
        ya = max(ay, by)
        xb = min(ax + aw, bx + bw)
        yb = min(ay + ah, by + bh)
        inter = max(0, xb - xa) * max(0, yb - ya)
        area_a = aw * ah
        area_b = bw * bh
        union = area_a + area_b - inter
        return inter / union if union > 0 else 0.0
