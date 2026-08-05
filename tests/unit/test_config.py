"""契约单测：config.py（环境变量注入 + 默认值）。"""
from __future__ import annotations

from deskpilot.config import Settings, get_settings


def test_defaults():
    get_settings.cache_clear()
    s = Settings()
    assert s.uia_max_depth == 5
    assert s.uia_max_elements == 300
    assert s.omni_enabled is False           # MVP L2 默认关闭
    assert s.profile_ttl_seconds == 3600
    assert s.executor_relocate_max == 1       # C10 恰好一次
    assert s.executor_scroll_probe_max == 3   # C09 滚轮试探上限


def test_env_override(monkeypatch):
    get_settings.cache_clear()
    monkeypatch.setenv("DESKPILOT_Uia_Max_Elements".upper(), "100")
    monkeypatch.setenv("DESKPILOT_LLM_API_KEY", "sk-test")
    s = Settings()
    assert s.uia_max_elements == 100
    assert s.llm_api_key == "sk-test"


def test_get_settings_singleton():
    get_settings.cache_clear()
    a = get_settings()
    b = get_settings()
    assert a is b
    get_settings.cache_clear()
    c = get_settings()
    assert c is not a
