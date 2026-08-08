"""VisionBlindFiller：视觉盲区补全器（docs/01 §3.4，双通道补全 A 轨执行器）。

UIA 稀疏（uia_coverage=low）时对窗口截图运行 OmniParser sidecar，产出
source="vision" 元素；与 UIA 元素的去重融合由 ElementFusion 负责（IoU 口径），
本模块不再自行裁剪盲区——融合器按几何重叠去重，全图检测语义更简单可靠。

sidecar 未部署（omni_enabled=False 或 health 失败）时返回空列表，
调用方静默降级为纯 UIA 结果（docs/16 §2.3 回退铁律）。
"""
from __future__ import annotations

import logging
from typing import Optional

from deskpilot.perception.omni_client import OmniParserClient
from deskpilot.profile.models import UIAElement

logger = logging.getLogger(__name__)


class VisionBlindFiller:
    """视觉盲区补全器（签名依据 docs/01 §3.4）"""

    def __init__(self, omni_endpoint: str = "http://127.0.0.1:8933",
                 client: Optional[OmniParserClient] = None,
                 timeout: float = 5.0):
        self.omni_endpoint = omni_endpoint
        # client 可注入（单测 mock）；缺省按 endpoint 构造
        self.omni_parser = client or OmniParserClient(endpoint=omni_endpoint,
                                                      timeout=timeout)

    async def fill_blind_spots(
        self, screenshot: bytes, uia_elements: list[UIAElement]
    ) -> list[UIAElement]:
        """对截图运行 OmniParser → 返回 Vision 元素（source=vision，置信 0.8）。

        uia_elements 参数保留（签名契约）：供未来盲区裁剪优化使用；
        当前版本全图检测，去重交由 ElementFusion。
        任何失败（sidecar 不可达/超时/解析异常）返回空列表，不抛出。
        """
        if not screenshot:
            return []
        try:
            elements = await self.omni_parser.parse(screenshot)
        except Exception as e:
            logger.warning("视觉盲区补全失败（降级为纯 UIA）: %s", e)
            return []
        if elements:
            logger.info("视觉通道检出 %d 个候选元素（A 轨 OmniParser）", len(elements))
        return elements
