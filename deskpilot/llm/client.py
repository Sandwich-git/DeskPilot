"""LLMClient：LLM 调用统一抽象（docs/05 §6）。

双模式（docs/05 §6.1）：
- host_reuse（模式 A，默认）：DeskPilot 不配置任何 Key，LLM 推理由宿主侧
  用户自己的 Agent 提供——MCP/Skill 场景宿主经 deskpilot_observe 获取感知
  数据、自行决策后经 deskpilot_act 回调执行；CLI 独立场景降级纯规则模式
- self_managed（模式 B）：自带 Key 直调 OpenAI-compatible 端点 —— 仅在用户
  显式启用（评测/对照实验）时使用，非项目默认路径
所有模块只依赖本接口，不直接依赖 openai SDK。
"""
from __future__ import annotations

import base64
import logging
import os
from typing import Any, Optional

from deskpilot.config import get_settings
from deskpilot.exceptions import LLMResponseInvalid, LLMTimeoutError, LLMUnavailableError

logger = logging.getLogger(__name__)


class LLMClient:
    """LLM 调用统一抽象（签名依据 docs/05 §6）"""

    def __init__(self, model: Optional[str] = None, api_key: Optional[str] = None,
                 base_url: Optional[str] = None):
        settings = get_settings()
        self.model = model or settings.llm_model
        self.api_key = api_key or settings.llm_api_key or os.getenv("DESKPILOT_LLM_API_KEY", "")
        self.base_url = base_url or settings.llm_base_url or None
        self.timeout = settings.llm_timeout
        self._client = None

    # ── 模式解析 ─────────────────────────────────────────────────────

    def resolve_mode(self) -> str:
        """模式解析（docs/05 §6.2）：host_reuse 优先，self_managed 需显式启用。

        - host_reuse：解析即成功（不校验 Key）；实际调用时抛
          LLMUnavailableError 提示宿主代答通道（DeskPilot 自身不直调 LLM）
        - self_managed：需 DESKPILOT_LLM_API_KEY，未配置报错（不静默降级）
        - auto（兼容）：有 Key → 模式 B；无 Key → 模式 A
        """
        settings = get_settings()
        if settings.llm_mode == "self_managed":
            if not self.api_key:
                raise LLMUnavailableError(
                    "self_managed 模式需配置 DESKPILOT_LLM_API_KEY；"
                    "项目默认为 host_reuse（推理由宿主 Agent 提供），无需配置 Key"
                )
            return "self_managed"
        if settings.llm_mode == "host_reuse":
            return "host_reuse"
        # auto：显式 Key → 模式 B；否则模式 A（宿主提供推理）
        return "self_managed" if self.api_key else "host_reuse"

    # ── 调用 ─────────────────────────────────────────────────────────

    def _ensure_client(self):
        if self._client is not None:
            return self._client
        mode = self.resolve_mode()
        if mode == "host_reuse":
            raise LLMUnavailableError(
                "模式 A host_reuse：DeskPilot 不配置 LLM Key，推理由宿主 Agent 提供"
                "（MCP/Skill 场景：宿主经 deskpilot_observe 获取感知数据、自行决策后"
                "经 deskpilot_act 回调执行；CLI 独立场景降级纯规则模式）"
            )
        try:
            from openai import OpenAI
        except ImportError as e:  # pragma: no cover
            raise LLMUnavailableError("openai SDK 未安装", context={"hint": "pip install openai"}) from e
        self._client = OpenAI(api_key=self.api_key, base_url=self.base_url, timeout=self.timeout)
        return self._client

    def chat_text(self, prompt: str, system: str = "") -> str:
        """纯文本对话（任务分解/风险判定用）。"""
        client = self._ensure_client()
        messages = ([{"role": "system", "content": system}] if system else [])
        messages.append({"role": "user", "content": prompt})
        return self._complete(client, messages)

    def chat_vision(self, prompt: str, image_bytes: bytes, system: str = "") -> str:
        """视觉对话（L3 语义理解/验证兜底用）。"""
        client = self._ensure_client()
        b64 = base64.b64encode(image_bytes).decode("utf-8")
        messages = ([{"role": "system", "content": system}] if system else [])
        messages.append({"role": "user", "content": [
            {"type": "text", "text": prompt},
            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
        ]})
        return self._complete(client, messages)

    def _complete(self, client, messages: list[dict[str, Any]]) -> str:
        try:
            resp = client.chat.completions.create(model=self.model, messages=messages)
            content = resp.choices[0].message.content
            if not content:
                raise LLMResponseInvalid("LLM 返回空内容")
            return content
        except LLMResponseInvalid:
            raise
        except Exception as e:  # noqa: BLE001 - 统一包装为 LLM 异常
            if "timeout" in str(e).lower():
                raise LLMTimeoutError(f"LLM 调用超时: {e}") from e
            raise LLMUnavailableError(f"LLM 调用失败: {e}", context={"model": self.model}) from e
