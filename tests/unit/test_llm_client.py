"""单测：LLMClient 模式解析与降级（docs/05 §6；不发起真实 API 调用）。

项目决策：默认 host_reuse（不配置 Key，推理由宿主 Agent 提供）；
self_managed 仅在显式启用（评测/对照）时使用。
"""
from __future__ import annotations

import pytest

from deskpilot.config import get_settings
from deskpilot.exceptions import LLMUnavailableError
from deskpilot.llm.client import LLMClient


def test_resolve_mode_default_host_reuse_without_key(monkeypatch):
    """默认（无 Key）解析为 host_reuse，不报错、不引导配 Key"""
    monkeypatch.delenv("DESKPILOT_LLM_API_KEY", raising=False)
    monkeypatch.delenv("DESKPILOT_LLM_MODE", raising=False)
    get_settings.cache_clear()
    client = LLMClient(api_key="")
    assert client.resolve_mode() == "host_reuse"


def test_resolve_mode_auto_with_key_prefers_self_managed(monkeypatch):
    """auto 兼容模式：显式 Key → 模式 B"""
    monkeypatch.setenv("DESKPILOT_LLM_MODE", "auto")
    monkeypatch.setenv("DESKPILOT_LLM_API_KEY", "sk-test")
    get_settings.cache_clear()
    client = LLMClient()
    assert client.resolve_mode() == "self_managed"


def test_resolve_mode_explicit_self_managed_without_key_raises(monkeypatch):
    """显式 self_managed 未配 Key → 报错（不静默降级）"""
    monkeypatch.setenv("DESKPILOT_LLM_MODE", "self_managed")
    monkeypatch.delenv("DESKPILOT_LLM_API_KEY", raising=False)
    get_settings.cache_clear()
    client = LLMClient(api_key="")
    with pytest.raises(LLMUnavailableError):
        client.resolve_mode()


def test_resolve_mode_explicit_self_managed_with_key(monkeypatch):
    monkeypatch.setenv("DESKPILOT_LLM_MODE", "self_managed")
    get_settings.cache_clear()
    client = LLMClient(api_key="sk-test")
    assert client.resolve_mode() == "self_managed"


def test_chat_text_host_reuse_raises_with_host_hint(monkeypatch):
    """host_reuse 下调 LLM 抛异常，文案指向宿主代答通道而非引导配 Key"""
    monkeypatch.delenv("DESKPILOT_LLM_API_KEY", raising=False)
    monkeypatch.delenv("DESKPILOT_LLM_MODE", raising=False)
    get_settings.cache_clear()
    client = LLMClient(api_key="")
    with pytest.raises(LLMUnavailableError) as exc_info:
        client.chat_text("hello")
    assert "host_reuse" in str(exc_info.value)
    assert "deskpilot_observe" in str(exc_info.value)


def test_chat_vision_unavailable_raises(monkeypatch):
    monkeypatch.delenv("DESKPILOT_LLM_API_KEY", raising=False)
    monkeypatch.delenv("DESKPILOT_LLM_MODE", raising=False)
    get_settings.cache_clear()
    client = LLMClient(api_key="")
    with pytest.raises(LLMUnavailableError):
        client.chat_vision("describe", b"\x89PNG-fake")
