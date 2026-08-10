"""单测：integrations/mcp_server.py DeskPilotMCPServer（工具注册与格式化，不启动传输）。"""
from __future__ import annotations

import pytest

from deskpilot.integrations.mcp_server import DeskPilotMCPServer
from deskpilot.integrations.skill import DeskPilotSkill, SkillResult
from deskpilot.profile.models import Shortcut, SoftwareProfile

EXPECTED_TOOLS = {
    "deskpilot_execute", "deskpilot_inspect", "deskpilot_dry_run",
    "deskpilot_list_profiles", "deskpilot_export_profile", "deskpilot_import_profile",
    # 宿主代答通道（docs/05 §6.3，host_reuse 默认下宿主自行决策的闭环）
    "deskpilot_observe", "deskpilot_act",
}


@pytest.fixture()
def server():
    return DeskPilotMCPServer(skill=DeskPilotSkill(manager=None))


def test_build_mcp_registers_all_tools(server):
    mcp = server.build_mcp()
    assert mcp is not None
    assert server._mcp is mcp, "build 后应缓存实例（run 复用）"


async def test_registered_tool_names(server):
    mcp = server.build_mcp()
    tools = await mcp.list_tools()
    names = {t.name for t in tools}
    assert EXPECTED_TOOLS <= names, f"缺少工具: {EXPECTED_TOOLS - names}"


async def test_run_invalid_transport_raises(server):
    server.build_mcp()
    with pytest.raises(ValueError):
        await server.run(transport="carrier-pigeon")


async def test_run_sse_not_implemented(server):
    server.build_mcp()
    with pytest.raises(NotImplementedError):
        await server.run(transport="sse")


def test_format_result_success():
    result = SkillResult(
        success=True, duration_ms=200, profile_used="画图",
        steps=[{"success": True, "action": {"type": "click", "target": "放大"}}],
    )
    text = DeskPilotMCPServer._format_result(result)
    assert "[SUCCESS]" in text
    assert "放大" in text
    assert "画图" in text


def test_format_result_failure_includes_error():
    result = SkillResult(success=False, error="无法识别目标应用")
    text = DeskPilotMCPServer._format_result(result)
    assert "[FAIL]" in text
    assert "无法识别目标应用" in text


def test_format_profile_summary():
    profile = SoftwareProfile(
        app_name="画图", process_name="mspaint.exe", window_class="MSPaintApp",
        completeness=0.96,
        known_shortcuts=[Shortcut(key="Ctrl+S", action="保存")],
    )
    text = DeskPilotMCPServer._format_profile(profile)
    assert "画图" in text and "mspaint.exe" in text
    assert "Ctrl+S" in text
    assert "0.96" in text


# ── 宿主代答通道（deskpilot_observe / deskpilot_act）──


class _FakeSafety:
    def __init__(self, allow: bool = True):
        self.allow = allow

    async def approve(self, action):
        return self.allow


class _FakeOperator:
    def __init__(self, allow: bool = True):
        self.safety = _FakeSafety(allow)
        self.executor = None


class _FakeWindowManager:
    def find_window(self, **kwargs):
        return 0


class _FakeManager:
    def __init__(self, allow: bool = True):
        self.window_manager = _FakeWindowManager()
        self.operator = _FakeOperator(allow)


async def test_act_invalid_action_json(server):
    mcp = server.build_mcp()
    out = await mcp.call_tool("deskpilot_act", {"action_json": "{bad json"})
    assert "action_json 非法" in str(out)


async def test_act_rejected_by_safety_guard():
    server = DeskPilotMCPServer(skill=DeskPilotSkill(manager=_FakeManager(allow=False)))
    mcp = server.build_mcp()
    out = await mcp.call_tool(
        "deskpilot_act", {"action_json": '{"type":"click","target":"放大"}'})
    assert "安全护栏" in str(out)


# ── v1.9 会话级 hwnd 缓存 + 多键降级查找 ───────────────────────────


class _CacheFakeWindowManager:
    """模拟窗口管理器：可配置 find_window 返回值，跟踪调用次数"""
    def __init__(self, process_hwnd=None, title_hwnd=None):
        self._process_hwnd = process_hwnd
        self._title_hwnd = title_hwnd
        self.find_window_calls = 0

    def find_window(self, **kwargs):
        self.find_window_calls += 1
        if kwargs.get("process_name") and self._process_hwnd:
            return self._process_hwnd
        if kwargs.get("title_pattern") and self._title_hwnd:
            return self._title_hwnd
        return None


class _CacheFakeManager:
    def __init__(self, wm):
        self.window_manager = wm
        self.operator = _FakeOperator()


def test_session_hwnd_cache_reuse():
    """首次找到窗口后缓存 hwnd，后续调用直接命中缓存不再查找"""
    import unittest.mock
    wm = _CacheFakeWindowManager(process_hwnd=12345)
    manager = _CacheFakeManager(wm)
    server = DeskPilotMCPServer(skill=DeskPilotSkill(manager=manager))

    # mock IsWindow 始终返回 True（缓存有效）
    with unittest.mock.patch("win32gui.IsWindow", return_value=True):
        # 首次查找（无缓存）
        hwnd = server._get_or_find_hwnd(manager, "calc")
        assert hwnd == 12345
        assert wm.find_window_calls == 1

        # 第二次查找（命中缓存，不再调用 find_window）
        hwnd2 = server._get_or_find_hwnd(manager, "calc")
        assert hwnd2 == 12345
        assert wm.find_window_calls == 1, "缓存命中时不应再次调用 find_window"


def test_session_hwnd_cache_invalidation():
    """缓存的 hwnd 失效时（IsWindow 返回 False）应自动清除并重新查找"""
    wm = _CacheFakeWindowManager(process_hwnd=99999)
    manager = _CacheFakeManager(wm)
    server = DeskPilotMCPServer(skill=DeskPilotSkill(manager=manager))

    # 首次填充缓存
    hwnd = server._get_or_find_hwnd(manager, "calc")
    assert hwnd == 99999

    # 手动将缓存设为一个“失效”的 hwnd，并 mock IsWindow 返回 False
    server._session_hwnd_cache["calc"] = 88888
    import unittest.mock
    with unittest.mock.patch("win32gui.IsWindow", return_value=False):
        # 缓存失效后应重新查找
        hwnd2 = server._get_or_find_hwnd(manager, "calc")
        # 重新查找成功（wm 返回 99999）
        assert hwnd2 == 99999
        # 缓存已更新
        assert server._session_hwnd_cache["calc"] == 99999


def test_multi_key_fallback_title_pattern():
    """进程名匹配失败时应降级到标题模式匹配"""
    import unittest.mock
    wm = _CacheFakeWindowManager(process_hwnd=None, title_hwnd=55555)
    manager = _CacheFakeManager(wm)

    from dataclasses import dataclass

    @dataclass
    class FakeTarget:
        process_name: str = "CalculatorApp.exe"
        title_pattern: str = "*计算器*"
        window_class: str = ""
        launch_command: str = ""

    server = DeskPilotMCPServer(skill=DeskPilotSkill(manager=manager))
    target = FakeTarget()
    with unittest.mock.patch("win32gui.IsWindow", return_value=True):
        hwnd = server._get_or_find_hwnd(manager, "calc", target)
    assert hwnd == 55555, "进程名失败时应降级到标题模式匹配"


def test_no_duplicate_launch_on_title_match(server):
    """标题模式已匹配到运行中窗口时，不应触发 launch_and_wait"""
    import unittest.mock
    # 验证 _get_or_find_hwnd 在 title_pattern 命中时返回非零 hwnd
    wm = _CacheFakeWindowManager(process_hwnd=None, title_hwnd=77777)
    manager = _CacheFakeManager(wm)

    from dataclasses import dataclass

    @dataclass
    class FakeTarget:
        process_name: str = "CalculatorApp.exe"
        title_pattern: str = "*计算器*"
        window_class: str = ""
        launch_command: str = "start calc.exe"

    server2 = DeskPilotMCPServer(skill=DeskPilotSkill(manager=manager))
    target = FakeTarget()
    with unittest.mock.patch("win32gui.IsWindow", return_value=True):
        hwnd = server2._get_or_find_hwnd(server2.skill._manager, "calc", target)
    # 通过 title_pattern 找到了运行中的窗口
    assert hwnd == 77777
    # 调用方检查到 hwnd != 0 就不会调 launch_and_wait（此处验证查找成功）


# ── v2.0 缺口 1：observe profile_summary 补全元素名 ───────────────────


def test_enrich_action_with_profile_click():
    """缺口 2：CLICK 动作经 Profile 增强后应补全 automation_id / anchor_signature"""
    from deskpilot.models import Action, ActionType
    from deskpilot.profile.models import SoftwareProfile, UIAElement

    el = UIAElement(name="放大", control_type="Button",
                    automation_id="btnZoom",
                    bounding_rect=(100, 200, 50, 30),
                    anchor_signature=[0.1, 0.2, 0.3])
    profile = SoftwareProfile(
        app_name="Paint", process_name="mspaint.exe",
        interactive_elements=[el])

    action = Action(type=ActionType.CLICK, target="放大")
    enriched = DeskPilotMCPServer._enrich_action_with_profile(action, profile, 0)
    assert enriched.target_automation_id == "btnZoom"
    assert enriched.params.get("anchor_signature") == [0.1, 0.2, 0.3]
    assert enriched.params.get("anchor_bbox") == [100, 200, 50, 30]
    assert enriched.params.get("path_method") == "profile_enhanced"


def test_enrich_action_no_profile_passes_through():
    """缺口 2：无 Profile 时 action 原样传递不变"""
    from deskpilot.models import Action, ActionType

    action = Action(type=ActionType.CLICK, target="放大")
    enriched = DeskPilotMCPServer._enrich_action_with_profile(action, None, 0)
    assert enriched is action  # 同一对象，未修改


def test_enrich_action_non_click_passes_through():
    """缺口 2：非 CLICK 类型不增强"""
    from deskpilot.models import Action, ActionType
    from deskpilot.profile.models import SoftwareProfile, UIAElement

    el = UIAElement(name="编辑区", control_type="Edit", automation_id="edit1")
    profile = SoftwareProfile(
        app_name="Notepad", process_name="notepad.exe",
        interactive_elements=[el])

    action = Action(type=ActionType.TYPE_TEXT, target="编辑区",
                    params={"text": "hello"})
    enriched = DeskPilotMCPServer._enrich_action_with_profile(action, profile, 0)
    assert enriched.target_automation_id is None  # 未增强


def test_enrich_action_does_not_override_existing():
    """缺口 2：宿主已设置的参数不被覆盖（setdefault 语义）"""
    from deskpilot.models import Action, ActionType
    from deskpilot.profile.models import SoftwareProfile, UIAElement

    el = UIAElement(name="放大", control_type="Button",
                    bounding_rect=(100, 200, 50, 30),
                    anchor_signature=[0.1, 0.2])
    profile = SoftwareProfile(
        app_name="Paint", process_name="mspaint.exe",
        interactive_elements=[el])

    action = Action(type=ActionType.CLICK_XY, target="放大",
                    params={"xy": [500, 300], "anchor_signature": "host_value"})
    enriched = DeskPilotMCPServer._enrich_action_with_profile(action, profile, 0)
    # 宿主已设 anchor_signature，不应被覆盖
    assert enriched.params["anchor_signature"] == "host_value"
    # 宿主已设 xy，不应被覆盖
    assert enriched.params["xy"] == [500, 300]


# ── v2.0 缺口 5+6：宿主/LLM 前置信息补全 ────────────────────────────


def test_host_decision_hint_with_profile():
    """缺口 6：_host_decision_hint 有 Profile 时应包含快捷键和 completeness"""
    from deskpilot.models import Observation, Task
    from deskpilot.profile.models import Shortcut, SoftwareProfile

    obs = Observation(elements=[])
    task = Task(id="t1", description="测试任务", current_goal="保存文件",
                target_app="notepad")
    profile = SoftwareProfile(
        app_name="Notepad", process_name="notepad.exe",
        completeness=0.85,
        known_shortcuts=[Shortcut(key="Ctrl+S", action="保存")])

    from deskpilot.agents.operator import OperatorAgent
    hint = OperatorAgent._host_decision_hint(obs, task, profile)
    assert "Ctrl+S=保存" in hint
    assert "completeness=0.85" in hint


def test_host_decision_hint_without_profile():
    """缺口 6：无 Profile 时 _host_decision_hint 不崩溃"""
    from deskpilot.models import Observation, Task

    obs = Observation(elements=[])
    task = Task(id="t1", description="测试", current_goal="测试",
                target_app="calc")

    from deskpilot.agents.operator import OperatorAgent
    hint = OperatorAgent._host_decision_hint(obs, task, None)
    assert "规则无法解析" in hint


def test_build_profile_context_with_shortcuts():
    """缺口 5：_build_profile_context 应包含快捷键信息"""
    from deskpilot.agents.operator import OperatorAgent
    from deskpilot.profile.models import Shortcut, SoftwareProfile

    op = OperatorAgent()
    profile = SoftwareProfile(
        app_name="Notepad", process_name="notepad.exe",
        known_shortcuts=[Shortcut(key="Ctrl+S", action="保存")])
    op.use_profile(profile)

    ctx = op._build_profile_context()
    assert "Ctrl+S=保存" in ctx


def test_build_profile_context_no_profile():
    """缺口 5：无 Profile 时返回空字符串"""
    from deskpilot.agents.operator import OperatorAgent

    op = OperatorAgent()
    assert op._build_profile_context() == ""
