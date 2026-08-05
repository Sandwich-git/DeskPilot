"""共享 pytest fixture（只有 Coordinator 可修改，docs/09 §2.2）。"""
from __future__ import annotations

import pytest

from deskpilot.config import get_settings


@pytest.fixture(autouse=True)
def _reset_settings():
    """每个测试前重置配置单例，避免环境变量串扰。"""
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def fake_window_factory():
    """构造 WindowInfo 假数据（window_manager 单测用，不依赖 Win32）。"""
    from deskpilot.core.window_manager import WindowInfo

    def _make(hwnd=1, title="无标题 - 记事本", class_name="Notepad", process_name="notepad.exe"):
        return WindowInfo(hwnd=hwnd, title=title, class_name=class_name,
                          process_name=process_name, visible=True)

    return _make
