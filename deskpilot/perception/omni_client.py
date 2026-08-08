"""OmniParserClient：OmniParser V2 sidecar HTTP 客户端（docs/01 §3.7）。

独立进程隔离部署（AGPL 权重不并入主代码，总纲 §7.1），DeskPilot 仅通过
HTTP 调用。sidecar 未部署/不可达时 parse 返回空列表（调用方静默降级），
health 探测供 CLI doctor 与探查前置检查使用。

协议约定（sidecar 侧实现）：
- POST {endpoint}/parse  body: {"image": <base64 PNG>}
- 响应: {"boxes": [{"box_2d": [y1, x1, y2, x2], "label": "...", "type": "..."}]}
  （OmniParser V2 / OmniParse API 常见形态，均做了容错解析）
"""
from __future__ import annotations

import base64
import json
import logging
import urllib.error
import urllib.request
from typing import Optional

from deskpilot.profile.models import UIAElement

logger = logging.getLogger(__name__)


class OmniParserClient:
    """OmniParser V2 客户端（签名依据 docs/01 §3.7）"""

    def __init__(self, endpoint: str = "http://127.0.0.1:8933", timeout: float = 5.0):
        self.endpoint = endpoint.rstrip("/")
        self.timeout = timeout

    async def parse(self, image: bytes) -> list[UIAElement]:
        """解析截图中的 UI 元素（POST /parse）；不可达/失败返回空列表"""
        import asyncio

        try:
            return await asyncio.wait_for(
                asyncio.to_thread(self._parse_sync, image), timeout=self.timeout)
        except Exception as e:
            logger.warning("OmniParser 解析失败（视觉通道降级）: %s", e)
            return []

    async def health(self) -> bool:
        """探测 sidecar 是否就绪（GET 根路径，1.5s 快探）"""
        import asyncio

        try:
            return await asyncio.wait_for(
                asyncio.to_thread(self._health_sync), timeout=1.5)
        except Exception:
            return False

    # ── 内部（阻塞 HTTP，运行于工作线程）────────────────────────────

    def _parse_sync(self, image: bytes) -> list[UIAElement]:
        payload = json.dumps({"image": base64.b64encode(image).decode("ascii")})
        req = urllib.request.Request(
            f"{self.endpoint}/parse", data=payload.encode("utf-8"),
            headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return self._to_elements(data)

    def _health_sync(self) -> bool:
        try:
            with urllib.request.urlopen(self.endpoint, timeout=1.5) as resp:
                return resp.status < 500
        except urllib.error.HTTPError:
            return True  # 有 HTTP 响应即 sidecar 存活
        except Exception:
            return False

    @staticmethod
    def _to_elements(data: dict) -> list[UIAElement]:
        """响应 → UIAElement（客户区坐标）。

        坐标口径：box_2d 按 OmniParser 惯例 [y1, x1, y2, x2]（xyxy），
        bbox 按本项目契约 [x, y, w, h]（xywh）。
        """
        elements: list[UIAElement] = []
        for item in data.get("boxes") or data.get("elements") or []:
            rect: Optional[tuple[int, int, int, int]] = None
            if item.get("box_2d") and len(item["box_2d"]) == 4:
                y1, x1, y2, x2 = item["box_2d"]
                rect = (int(x1), int(y1), int(x2 - x1), int(y2 - y1))
            elif item.get("bbox") and len(item["bbox"]) == 4:
                x, y, w, h = item["bbox"]
                rect = (int(x), int(y), int(w), int(h))
            if rect is None or rect[2] <= 0 or rect[3] <= 0:
                continue
            label = str(item.get("label") or item.get("name") or "").strip()
            elements.append(UIAElement(
                name=label or None,
                control_type=str(item.get("type") or "Button"),
                bounding_rect=rect,
                source="vision",
                confidence=0.8,
            ))
        return elements
