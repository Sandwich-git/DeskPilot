"""DeskPilotMCPServer：MCP Server - 对外接口层（docs/05 §2.2 / §4）。

使 Claude 等 AI 助手通过标准 MCP 协议调用 DeskPilot 能力；与 Skill/CLI/SDK
复用同一 DeskPilotSkill 装配（能力定义单一来源，docs/05 §5.3）。

传输：stdio 优先（本地 AI 助手，免网络攻击面，docs/05 B1）；sse 为占位。
依赖可选组 [mcp]（mcp>=1.27,<2.0）：未安装时模块仍可导入，run() 抛 ImportError。

Tool 清单（docs/05 §4.2 + §6.3 宿主代答通道）：
    deskpilot_execute / deskpilot_inspect / deskpilot_dry_run /
    deskpilot_export_profile / deskpilot_import_profile / deskpilot_list_profiles /
    deskpilot_observe / deskpilot_act（host_reuse 默认下宿主自行决策的闭环）

Claude Desktop 配置示例（docs/05 §4.3）：
    {"mcpServers": {"deskpilot": {"command": "python",
     "args": ["-m", "deskpilot.cli", "mcp-serve"]}}}
"""
from __future__ import annotations

import logging
from uuid import uuid4

logger = logging.getLogger(__name__)


class DeskPilotMCPServer:
    """MCP Server（签名依据 docs/05 §2.2；工具委托 DeskPilotSkill）"""

    def __init__(self, skill=None):
        from deskpilot.integrations.skill import DeskPilotSkill

        self.skill = skill or DeskPilotSkill()
        self._mcp = None  # FastMCP 实例（懒构建）

    # ── 工具注册 ─────────────────────────────────────────────────────

    def build_mcp(self):
        """构建 FastMCP 实例并注册全部 Tools（懒构建，避免 import 期依赖）"""
        try:
            from mcp.server.fastmcp import FastMCP
        except ImportError as e:
            raise ImportError(
                "mcp 未安装：pip install \"deskpilot[mcp]\"（可选组，mcp>=1.27,<2.0）"
            ) from e

        mcp = FastMCP("deskpilot")
        skill = self.skill

        @mcp.tool()
        async def deskpilot_execute(task: str, target_app: str = "",
                                    mode: str = "auto", max_steps: int = 50) -> str:
            """执行桌面自动化任务。task=自然语言任务描述（如"在画图中点击 放大"）；
            target_app=目标软件（可选，自动识别）；mode=auto/dry_run/confirm。"""
            from deskpilot.integrations.skill import SkillRequest

            request = SkillRequest(task_id=f"mcp_{uuid4().hex[:8]}", task=task,
                                   context={"target_app": target_app},
                                   mode=mode, max_steps=max_steps)
            result = await skill.execute(request)
            return self._format_result(result)

        @mcp.tool()
        async def deskpilot_inspect(app_name: str) -> str:
            """探查陌生软件生成 SoftwareProfile。app_name=软件名称/进程名/标题关键词。"""
            try:
                profile = await skill.inspect_app(app_name)
            except Exception as e:
                return f"[FAIL] 探查失败: {e}"
            return self._format_profile(profile)

        @mcp.tool()
        async def deskpilot_dry_run(task: str, target_app: str = "") -> str:
            """只读预览：展示执行意图，不实际操作（高风险场景适用）。"""
            from deskpilot.integrations.skill import SkillRequest

            request = SkillRequest(task_id=f"dry_{uuid4().hex[:8]}", task=task,
                                   context={"target_app": target_app}, mode="dry_run")
            result = await skill.execute(request)
            return f"[DRY-RUN] success={result.success} 说明: {result.error or '无'}"

        @mcp.tool()
        async def deskpilot_list_profiles() -> str:
            """列出已探查的全部 SoftwareProfile。"""
            from deskpilot.profile.store import SoftwareProfileStore

            profiles = await SoftwareProfileStore().list_all()
            if not profiles:
                return "暂无 Profile（先用 deskpilot_inspect 探查）"
            lines = [f"{p.app_name} | proc={p.process_name} | 元素={len(p.interactive_elements)}"
                     f" | 菜单={len(p.menu_structure)} | 快捷键={len(p.known_shortcuts)}"
                     f" | completeness={p.completeness:.2f}" for p in profiles]
            return "\n".join(lines)

        @mcp.tool()
        async def deskpilot_export_profile(app_name: str, output_path: str = "") -> str:
            """导出 Profile 为 JSON（社区共享）。output_path 缺省导出到缓存目录。"""
            from pathlib import Path

            from deskpilot.profile.store import SoftwareProfileStore

            store = SoftwareProfileStore()
            profile = await store.get_by_app_name(app_name)
            if profile is None:
                return f"[FAIL] 无 {app_name} 的 Profile"
            out = Path(output_path).expanduser() if output_path else store._path_for(app_name)
            await store.export(profile, str(out))
            return f"[OK] 已导出: {out}"

        @mcp.tool()
        async def deskpilot_import_profile(file_path: str) -> str:
            """导入社区共享的 Profile JSON 文件。"""
            from deskpilot.profile.store import SoftwareProfileStore

            try:
                profile = await SoftwareProfileStore().import_from_file(file_path)
            except Exception as e:
                return f"[FAIL] 导入失败: {e}"
            return f"[OK] 已导入 {profile.app_name} 的 Profile"

        # ── 宿主代答通道（host_reuse 默认，docs/05 §6.3）──

        @mcp.tool()
        async def deskpilot_observe(task: str, target_app: str = "") -> str:
            """结构化感知（宿主代答通道）：定位目标窗口并返回 Observation JSON
            （元素名/类型/快捷键 + 窗口信息）。宿主 Agent 据此自行决策，再调
            deskpilot_act 执行。DeskPilot 自身不调 LLM（默认 host_reuse，无需 Key）。"""
            import json

            manager = skill._get_manager()
            text = f"{task} {target_app}".strip()
            target_key, target = await manager.resolve_target(text)
            if target is None:
                return "[FAIL] 无法识别目标应用（任务文本需含应用名，或先 deskpilot_inspect）"
            try:
                hwnd = manager.window_manager.find_window(process_name=target.process_name)
                if not hwnd and target.launch_command:
                    hwnd = manager.window_manager.launch_and_wait(
                        target.launch_command, process_name=target.process_name,
                        title_pattern=target.title_pattern)
            except Exception as e:
                return f"[FAIL] 目标应用定位失败: {e}"
            if not hwnd:
                return f"[FAIL] 未找到 {target.process_name} 窗口"
            obs = await manager.operator.perception.observe(hwnd, target_hint=task)
            payload = {
                "success": True,
                "target_app": target_key,
                "window": hwnd,
                "layer": obs.layer,
                "latency_ms": obs.latency_ms,
                "elements": [
                    {"name": e.get("name"), "control_type": e.get("control_type"),
                     "shortcut": e.get("accelerator_key"),
                     "automation_id": e.get("automation_id")}
                    for e in (obs.elements or [])[:60]],
                "hint": "宿主 Agent 基于上述元素自行决策，"
                        "再调 deskpilot_act(action_json) 执行",
            }
            return json.dumps(payload, ensure_ascii=False)

        @mcp.tool()
        async def deskpilot_act(action_json: str, target_app: str = "") -> str:
            """执行宿主 Agent 决策出的动作（宿主代答通道）。action_json=Action JSON，
            如 {"type":"click","target":"放大"} 或
            {"type":"type_text","target":"编辑区","params":{"text":"Hello"}}。
            经 SafetyGuard 安全检查后由 ActionExecutor 执行。"""
            import asyncio
            import json

            from deskpilot.models import Action

            try:
                action = Action.model_validate(json.loads(action_json))
            except Exception as e:
                return f"[FAIL] action_json 非法: {e}"
            manager = skill._get_manager()
            hwnd = 0
            if target_app:
                hwnd = (manager.window_manager.find_window(process_name=target_app)
                        or manager.window_manager.find_window(title_pattern=f"*{target_app}*")
                        or 0)
            if not await manager.operator.safety.approve(action):
                return "[FAIL] 操作被安全护栏拒绝"
            try:
                result = await asyncio.to_thread(
                    manager.operator.executor.execute, action, hwnd)
            except Exception as e:
                return f"[FAIL] 执行异常: {e}"
            if result.success:
                return f"[OK] 已执行: {action.type} -> {action.target or ''}"
            return f"[FAIL] 执行失败: {result.error}"

        self._mcp = mcp
        return mcp

    # ── 启动 ─────────────────────────────────────────────────────────

    async def run(self, transport: str = "stdio"):
        """启动 MCP Server（stdio 优先；docs/05 §4.1）"""
        mcp = self._mcp or self.build_mcp()
        if transport == "stdio":
            await mcp.run(transport="stdio")
        elif transport == "sse":
            raise NotImplementedError("SSE 传输为 Day 11+ 增强（MVP 仅 stdio）")
        else:
            raise ValueError(f"未知传输方式: {transport}（支持 stdio）")

    # ── 格式化 ───────────────────────────────────────────────────────

    @staticmethod
    def _format_result(result) -> str:
        """执行结果 → 可读文本（步骤摘要 + 审计要点）"""
        status = "SUCCESS" if result.success else "FAIL"
        lines = [f"[{status}] 耗时 {result.duration_ms}ms | 步数 {len(result.steps)}"
                 f" | Profile: {result.profile_used or '无'}"]
        for i, step in enumerate(result.steps, 1):
            action = step.get("action", {})
            mark = "OK" if step.get("success") else "FAIL"
            lines.append(f"  {mark} step{i}: {action.get('type')}"
                         f" -> {action.get('target') or action.get('params', {}).get('text', '')}")
        if result.error:
            lines.append(f"error: {result.error}")
        return "\n".join(lines)

    @staticmethod
    def _format_profile(profile) -> str:
        """SoftwareProfile → 可读摘要"""
        shortcuts = ", ".join(s.key for s in profile.known_shortcuts[:10]) or "(无)"
        return (f"[OK] Profile: {profile.app_name}\n"
                f"进程: {profile.process_name} | 类名: {profile.window_class}\n"
                f"元素: {len(profile.interactive_elements)} | 菜单: {len(profile.menu_structure)}"
                f" | completeness: {profile.completeness:.2f} | coverage: {profile.coverage}\n"
                f"快捷键: {shortcuts}")
