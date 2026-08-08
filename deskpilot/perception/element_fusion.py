"""ElementFusion：UIA + Vision 双通道 IoU 去重融合（docs/01 §3.5）。

纯逻辑模块（无外部依赖，可完全单测）。
规则（三态 source 口径，docs/16 §2.3）：
- IoU ≥ 阈值 → 同一元素，UIA 主体保留（Pattern 元数据不丢）；
  若 UIA 无名而视觉给出了名称 → 补写 name/semantic_tag 并标 source="fused"
- IoU < 阈值 → 独立 vision 元素保留（source="vision"，置信 0.8，
  交互降级为 click_xy，接受缩放守卫与 ShortcutLearner 自维护）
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
        """融合两路元素列表（UIA 优先 + fused 名称补全）"""
        fused = list(uia_elements)
        for ve in vision_elements:
            matched = self._match_uia(ve, uia_elements)
            if matched is not None:
                # IoU 命中：UIA 无名而视觉有名 → 语义补全（自绘软件常见：
                # UIA 只有空名骨架控件，视觉恰好补上名称）
                if not matched.name and ve.name:
                    matched.name = ve.name
                    if not matched.semantic_tag:
                        matched.semantic_tag = f"vision/{ve.name}"
                    matched.source = "fused"
                continue
            ve.source = "vision"
            if ve.confidence >= 1.0:
                ve.confidence = 0.8  # 视觉锚点置信口径（docs/12 §3.3）
            if not ve.semantic_tag and ve.name:
                ve.semantic_tag = f"vision/{ve.name}"
            fused.append(ve)
        return fused

    def _match_uia(self, ve: UIAElement,
                   uia_elements: list[UIAElement]) -> UIAElement | None:
        """返回 IoU 命中的 UIA 元素（未命中 None）"""
        for ue in uia_elements:
            if self._iou(ve.bounding_rect, ue.bounding_rect) >= self.iou_threshold:
                return ue
        return None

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
