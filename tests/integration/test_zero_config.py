"""集成测试 IT-3：陌生软件零配置链路（docs/07 §5.2，核心差异化验证）。

链路：隔离 Profile 缓存 → manager 检测无 Profile → 自动插入探查 →
保存 Profile → 基于 Profile 继续原任务 → 全程无人工干预。

隔离策略：monkeypatch DESKPILOT_PROFILE_CACHE_DIR 到临时目录，
不污染用户真实 Profile 缓存；记事本仅复用/拉起窗口，不清理用户数据
之外的状态（输入走编辑区追加，任务为只读型输入）。
"""
from __future__ import annotations

import asyncio

import pytest

pytestmark = pytest.mark.integration

TASK_TEXT = "ZeroConfig"


@pytest.mark.timeout(300)
def test_it3_zero_config_inspect_then_operate(tmp_path, monkeypatch):
    """IT-3：无 Profile → 自动探查生成 → 基于 Profile 操作成功"""
    from deskpilot.agents.manager import build_default_manager
    from deskpilot.config import get_settings
    from deskpilot.core.window_manager import WindowManager
    from deskpilot.profile.store import SoftwareProfileStore

    # ── 隔离 Profile 缓存（模拟陌生软件首次运行）──
    monkeypatch.setenv("DESKPILOT_PROFILE_CACHE_DIR", str(tmp_path / "profiles"))
    get_settings.cache_clear()

    wm = WindowManager()
    launched = False
    try:
        np_hwnd = wm.find_window(process_name="notepad.exe")
        if not np_hwnd:
            np_hwnd = wm.launch_and_wait("notepad.exe", process_name="notepad.exe",
                                         title_pattern="*记事本*")
            launched = True

        store = SoftwareProfileStore()
        # 前置断言：隔离缓存中确实无 Profile（零配置前提）
        assert asyncio.run(store.get_by_app_name("记事本")) is None

        # ── 执行任务（manager 应自动探查并继续）──
        manager = build_default_manager()
        result = asyncio.run(manager.handle_task(f"在记事本中输入 {TASK_TEXT}"))

        assert result.success, f"零配置任务失败: {result.error}"

        # ── 判定 1：Profile 文件已生成且 schema 合法 ──
        profile = asyncio.run(store.get_by_app_name("记事本"))
        assert profile is not None, "自动探查未生成 Profile"
        assert profile.is_schema_compatible
        assert len(profile.interactive_elements) > 0
        assert len(profile.menu_structure) >= 3, "menu_structure 应含主要菜单"

        # ── 判定 2：原任务成功（Edit 内容含目标文本）──
        import uiautomation as auto

        root = auto.ControlFromHandle(np_hwnd)
        value = ""
        for ct_name in ("Document", "Edit"):
            ct = getattr(auto.ControlType, f"{ct_name}Control", None)
            if ct is None:
                continue
            try:
                ctrl = root.Control(ControlType=ct, searchDepth=12)
                if not ctrl.Exists(2, 0.2):
                    continue
                tp = ctrl.GetPattern(auto.PatternId.TextPattern)
                if tp is not None:
                    value = tp.DocumentRange.GetText(-1) or ""
                    break
            except Exception:
                continue
        assert TASK_TEXT in value, f"编辑区未含目标文本: {value[:100]!r}"
    finally:
        get_settings.cache_clear()
        if launched:
            import os

            os.system("taskkill /F /IM notepad.exe >nul 2>&1")
