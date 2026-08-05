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
