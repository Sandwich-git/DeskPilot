"""VisionBlindFiller：视觉盲区补全器（docs/01 §3.4）。

MVP 阶段 L2 默认 bypass（config.omni_enabled=False），本模块为签名桩。
仅对 UIA 未覆盖的盲区运行 OmniParser，处理像素量减少 60-80%。
"""
from __future__ import annotations

from deskpilot.profile.models import UIAElement


class VisionBlindFiller:
    """视觉盲区补全器（签名依据 docs/01 §3.4）"""

    def __init__(self, omni_endpoint: str = "http://127.0.0.1:8933"):
        self.omni_endpoint = omni_endpoint
        self.omni_parser = None  # OmniParserClient，G3+ 装配

    async def fill_blind_spots(
        self, screenshot: bytes, uia_elements: list[UIAElement]
    ) -> list[UIAElement]:
        """计算盲区 → 仅对盲区运行 OmniParser → 返回 Vision 元素（source=vision）。"""
        raise NotImplementedError("L2 增强（Day 7+，omni_enabled=True 时启用）")

    def _compute_blind_regions(
        self, screenshot_size: tuple[int, int], uia_elements: list[UIAElement]
    ) -> list[tuple[int, int, int, int]]:
        """计算 UIA 未覆盖的区域（全图 - 已覆盖 bbox 并集）。"""
        raise NotImplementedError("L2 增强")
