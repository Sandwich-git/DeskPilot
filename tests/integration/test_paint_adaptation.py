"""集成测试：非记事本陌生软件适配（Paint/mspaint.exe，真实窗口）。

验证黄金链路可复用到陌生软件（docs/07 IT-3 / E2E-4 口径）：
  inspect 画图 → Profile 生成（菜单+快捷键+completeness）→ 存储/加载 →
  PathPlanner「保存」→ Ctrl+S → Profile 驱动真实操作（点击「放大」按钮）。

Paint 为经典 Win32 应用，控件类型（Button/MenuItem/Slider/ComboBox/Thumb）
与记事本（Edit/Document）差异明显，是通用能力的有效反例验证。
"""
from __future__ import annotations

import asyncio

import pytest

from deskpilot.agents.inspector import InspectorAgent
from deskpilot.agents.manager import build_default_manager
from deskpilot.core.window_manager import WindowManager
from deskpilot.profile.consumer import ProfileConsumer
from deskpilot.profile.planner import PathPlanner
from deskpilot.profile.store import SoftwareProfileStore

pytestmark = pytest.mark.integration

PAINT_PROCESS = "mspaint.exe"
PAINT_TITLE = "*画图*"
APP_HINT = "画图"


@pytest.fixture(scope="module")
def paint_hwnd():
    """定位/拉起画图（模块级复用）；不可用则跳过整个模块"""
    wm = WindowManager()
    hwnd = wm.find_window(process_name=PAINT_PROCESS)
    launched = False
    if not hwnd:
        try:
            hwnd = wm.launch_and_wait("mspaint.exe", process_name=PAINT_PROCESS,
                                      title_pattern=PAINT_TITLE)
            launched = True
        except Exception as e:
            pytest.skip(f"画图不可用: {e}")
    assert hwnd, "画图窗口不可用"
    yield hwnd
    # 模块收尾：仅关闭本测试拉起的画图（避免误关用户已打开的实例）
    if launched:
        import time as _time

        try:
            import win32con
            import win32gui

            win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
            _time.sleep(1.0)  # WM_CLOSE 异步投递，等待窗口销毁
            if win32gui.IsWindow(hwnd):  # 未关闭（如保存提示阻塞）→ 强制终止
                import os

                os.system(f"taskkill /F /IM {PAINT_PROCESS} >nul 2>&1")
        except Exception:
            pass


@pytest.fixture(scope="module")
def paint_profile(paint_hwnd):
    """模块级：探查一次 + 入库（探查含菜单展开，耗时较长，避免重复）"""
    inspector = InspectorAgent(window_manager=WindowManager())
    profile = asyncio.run(inspector.inspect(paint_hwnd, app_name_hint=APP_HINT))
    store = SoftwareProfileStore()
    asyncio.run(store.save(profile))
    return profile


@pytest.mark.timeout(240)
def test_paint_inspect_generates_valid_profile(paint_profile):
    """IT-P1：inspect 陌生软件生成合法 Profile（菜单非空 + 快捷键 + completeness）"""
    profile = paint_profile
    assert profile.app_name
    assert profile.process_name.lower().startswith("mspaint")
    assert len(profile.interactive_elements) > 0, "应有可交互元素"
    assert len(profile.menu_structure) > 0, "菜单结构不应为空"
    keys = {s.key for s in profile.known_shortcuts}
    assert "Ctrl+S" in keys, f"快捷键应含 Ctrl+S，实际: {keys}"
    assert profile.completeness > 0.5, f"completeness 偏低: {profile.completeness}"
    # 控件类型多样性（区别于记事本单一 Edit/Document）
    ctypes = {e.control_type for e in profile.interactive_elements}
    assert "Button" in ctypes or "MenuItem" in ctypes


@pytest.mark.timeout(60)
def test_paint_profile_store_and_planner(paint_profile):
    """IT-P2：Profile 存储→加载→PathPlanner 对「保存」返回 Ctrl+S（Profile 消费复用）"""
    store = SoftwareProfileStore()
    loaded = asyncio.run(store.get_by_app_name(paint_profile.app_name))
    assert loaded is not None, "应能按 app_name 加载画图 Profile"

    planner = PathPlanner(ProfileConsumer(loaded))
    path = asyncio.run(planner.plan_path("保存"))
    assert path.method == "shortcut", f"保存应走快捷键路径，实际 {path.method}"
    assert path.shortcut == "Ctrl+S"


@pytest.mark.timeout(180)
def test_paint_golden_path_click_zoom(paint_profile):
    """IT-P3（核心）：Profile 驱动真实操作——「在画图中点击 放大」。

    验证黄金链路完整复用到非记事本软件：目标识别（画图关键词）→ 窗口定位 →
    Profile 命中加载 → RuleDecider 点击意图 → Executor 经 UIA Invoke 点击「放大」按钮。
    「放大」为 Invoke Pattern、始终可见可用，点击仅缩放画布、无副作用，可靠稳定。
    """
    manager = build_default_manager()
    result = asyncio.run(manager.handle_task("在画图中点击 放大"))
    assert result.success, f"画图操作失败: {result.error}"
    assert result.total_steps >= 1, "应至少执行一次点击"
    # 首步为对「放大」按钮的点击（规则决策或规则+Profile）
    first = result.history[0].action
    assert first["type"] == "click", f"首步应为 click，实际 {first['type']}"
    assert "放大" in (first.get("target") or first.get("target_element_name") or "")
