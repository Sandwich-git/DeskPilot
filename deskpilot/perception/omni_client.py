"""OmniParserClient：OmniParser V2 sidecar HTTP 客户端（docs/01 §3.7）。

MVP 阶段 L2 默认 bypass（omni_enabled=False），本模块为签名桩。
独立进程隔离部署（AGPL 权重不并入主代码，总纲 §7.1）。
"""
from __future__ import annotations

from deskpilot.profile.models import UIAElement


class OmniParserClient:
    """OmniParser V2 客户端（签名依据 docs/01 §3.7）"""

    def __init__(self, endpoint: str = "http://127.0.0.1:8933", timeout: float = 5.0):
        self.endpoint = endpoint.rstrip("/")
        self.timeout = timeout

    async def parse(self, image: bytes) -> list[UIAElement]:
        """解析截图中的 UI 元素（POST /parse）。"""
        raise NotImplementedError("L2 增强（Day 7+，sidecar 就绪后启用）")

    async def health(self) -> bool:
        """探测 sidecar 是否就绪。"""
        raise NotImplementedError("L2 增强")
