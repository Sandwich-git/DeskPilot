"""DeskPilotSkill：AgentTeams Skill 封装 - 核心能力层（docs/05 §2.1 / §5）。

三层产品架构中的核心能力层：将 DeskPilot 全部能力（目标识别→探查→Profile→
感知→决策→执行→弹窗处理→验证→审计）封装为 AgentTeams/skills.sh 技能体系
可调用的 Skill（SKILL.md 格式，见 skill/SKILL.md）。

衔接关系（能力定义单一来源，docs/05 §5.3）：
    SKILL.md 脚本入口（skill/scripts/deskpilot_skill.py）
        → DeskPilotSkill.execute / inspect_app（本模块）
            → ManagerAgent.handle_task（黄金链路）/ InspectorAgent（探查）
    MCP Server 与 CLI/SDK 复用同一 ManagerAgent 装配，避免多套实现分裂。

调用示例（AgentTeams Worker / 本地命令行等价入口）：
    python skill/scripts/deskpilot_skill.py --task "在记事本中输入 Hello"
    python skill/scripts/deskpilot_skill.py --task "在画图中点击 放大" --mode dry_run
    python skill/scripts/deskpilot_skill.py --inspect 画图
输出：JSON {success, steps, audit_log, profile_used, duration_ms, error}
"""
from __future__ import annotations

import logging
import sys
from typing import Any, Optional

from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)


class SkillRequest(BaseModel):
    """Skill 请求（docs/05 §2.1）"""
    task_id: str = ""
    task: str
    context: dict[str, Any] = Field(default_factory=dict)
    mode: str = "auto"                     # auto / dry_run / confirm
    timeout: int = 300
    max_steps: int = 50


class SkillResult(BaseModel):
    """Skill 结果（docs/05 §2.1）"""
    success: bool
    steps: list[dict[str, Any]] = Field(default_factory=list)
    audit_log: list[dict[str, Any]] = Field(default_factory=list)
    profile_used: Optional[str] = None
    duration_ms: int = 0
    error: Optional[str] = None


class DeskPilotSkill:
    """AgentTeams Skill 封装（签名依据 docs/05 §2.1；委托 ManagerAgent 黄金链路）"""

    # Skill 元数据（AgentTeams 注册用）
    SKILL_NAME = "deskpilot"
    SKILL_VERSION = "1.0.0"
    SKILL_DESCRIPTION = "Windows 桌面智能体技能：感知-决策-执行-验证全闭环"

    def __init__(self, config: Optional[Any] = None, manager=None):
        """config 预留（SkillConfig，Day 11+ 增强）；manager 注入用（测试）"""
        self.config = config
        self._manager = manager

    def _get_manager(self):
        if self._manager is None:
            from deskpilot.agents.manager import build_default_manager

            self._manager = build_default_manager()
        return self._manager

    # ── Skill 主入口 ─────────────────────────────────────────────────

    async def execute(self, request) -> SkillResult:
        """Skill 主入口 - AgentTeams 框架调用（接受 SkillRequest 或 dict）。

        dry_run：不执行真实操作，返回预览语义（MVP 口径同 SDK）；
        confirm：装配 ApprovalWorkflow（operator 按 task.mode 处理）。
        """
        if isinstance(request, dict):
            request = SkillRequest(**request)

        if request.mode == "dry_run":
            return SkillResult(success=True, error="dry_run：未执行真实操作")

        manager = self._get_manager()
        if request.mode == "confirm":
            from deskpilot.safety.approval import ApprovalWorkflow

            manager.operator.approval = manager.operator.approval or ApprovalWorkflow()

        result = await manager.handle_task(request.task)
        profile = getattr(manager.operator, "profile", None)
        return SkillResult(
            success=result.success,
            steps=[r.model_dump(mode="json") for r in result.history],
            audit_log=result.audit_entries,
            profile_used=(profile.app_name if profile else result.profile_used),
            duration_ms=result.duration_ms,
            error=result.error,
        )

    # ── 探查能力 ─────────────────────────────────────────────────────

    async def inspect_app(self, app_name: str, deep: bool = False):
        """探查陌生软件生成并保存 SoftwareProfile（同 CLI inspect 链路）。

        定位策略：进程名候选 → 标题模式；未找到抛 WindowNotFound。
        deep：v1.3 受控多页探查（需配置 deep_inspect_enabled，默认关）。
        """
        from deskpilot.agents.inspector import InspectorAgent
        from deskpilot.core.window_manager import WindowManager
        from deskpilot.exceptions import WindowNotFound
        from deskpilot.profile.store import SoftwareProfileStore

        wm = WindowManager()
        name = app_name.strip()
        hwnd = None
        for pc in (name, f"{name}.exe", name.lower(), f"{name.lower()}.exe"):
            hwnd = wm.find_window(process_name=pc)
            if hwnd:
                break
        if not hwnd:
            hwnd = wm.find_window(title_pattern=f"*{name}*")
        if not hwnd:
            raise WindowNotFound(f"未找到 {name} 的窗口，请先打开该软件")

        # v2.0 焦点保障：探查阶段键盘操作（Esc/PageDown/Ctrl+Home）依赖前台窗口
        try:
            wm.ensure_focus(hwnd)
        except Exception as e:
            logger.warning("探查焦点切换失败（继续执行）: %s", e)

        inspector = InspectorAgent(window_manager=wm)
        store = SoftwareProfileStore()
        # 重探合并（探测修复批次）：保留旧 Profile 的经验/标注/标定资产
        from deskpilot.profile.merger import merge_profiles

        existing = await store.get_by_app_name(name)
        profile = await inspector.inspect(hwnd, app_name_hint=name, deep=deep)
        # v1.3 防降级守卫（PTrade 事故整改）：新扫描元素量断崖式下降（>70%）
        # 时判为窗口未渲染/命中残留小窗口 → 拒绝覆盖，保留既有标定资产
        if (existing is not None
                and len(existing.interactive_elements) >= 15
                and len(profile.interactive_elements)
                < len(existing.interactive_elements) * 0.3):
            logger.warning("探查结果疑似降级（新 %d 元素 ≪ 旧 %d 元素），"
                           "拒绝覆盖既有 Profile（窗口可能未渲染/命中残留窗口）",
                           len(profile.interactive_elements),
                           len(existing.interactive_elements))
            return existing
        profile = merge_profiles(existing, profile)
        await store.save(profile)
        return profile

    # ── 能力清单（AgentTeams 自动发现）──────────────────────────────

    async def get_skill_manifest(self) -> dict[str, Any]:
        """返回 Skill 能力清单（docs/05 §2.1，AgentTeams 注册规范）"""
        return {
            "name": self.SKILL_NAME,
            "version": self.SKILL_VERSION,
            "description": self.SKILL_DESCRIPTION,
            "capabilities": [
                {
                    "name": "desktop_automation",
                    "description": "自动操作 Windows 桌面软件",
                    "parameters": {
                        "task": "自然语言任务描述",
                        "target_app": "目标软件名称（可选）",
                        "mode": "执行模式: auto/dry_run/confirm",
                    },
                },
                {
                    "name": "software_inspection",
                    "description": "探查陌生软件，生成结构化 SoftwareProfile",
                    "parameters": {"app_name": "软件名称或窗口标题关键词"},
                },
            ],
            "safety_features": ["dry_run", "confirm_mode", "audit_log", "rate_limit"],
        }

    # ── 脚本入口（SKILL.md scripts/deskpilot_skill.py 委托）─────────

    async def run_cli(self, argv: Optional[list[str]] = None) -> int:
        """命令行等价入口：--task/--inspect/--manifest，JSON 输出（stdout）。

        Returns: 进程退出码（0 成功 / 1 失败）
        """
        import argparse
        import json

        parser = argparse.ArgumentParser(prog="deskpilot_skill",
                                         description="DeskPilot AgentTeams Skill 入口")
        parser.add_argument("--task", help="自然语言任务描述")
        parser.add_argument("--app", default="", help="目标软件名称（可选）")
        parser.add_argument("--mode", default="auto", choices=["auto", "dry_run", "confirm"])
        parser.add_argument("--inspect", dest="inspect_name", help="探查指定软件生成 Profile")
        parser.add_argument("--manifest", action="store_true", help="输出 Skill 能力清单")
        args = parser.parse_args(argv)

        def _emit(payload: dict[str, Any]) -> None:
            print(json.dumps(payload, ensure_ascii=False))

        try:
            if args.manifest:
                _emit(await self.get_skill_manifest())
                return 0
            if args.inspect_name:
                profile = await self.inspect_app(args.inspect_name)
                _emit({"success": True, "app_name": profile.app_name,
                       "process_name": profile.process_name,
                       "elements": len(profile.interactive_elements),
                       "menus": len(profile.menu_structure),
                       "shortcuts": len(profile.known_shortcuts),
                       "completeness": profile.completeness})
                return 0
            if args.task:
                request = SkillRequest(task=args.task,
                                       context={"target_app": args.app},
                                       mode=args.mode)
                result = await self.execute(request)
                _emit(result.model_dump(mode="json"))
                return 0 if result.success else 1
            parser.print_help(sys.stderr)
            return 1
        except Exception as e:
            _emit({"success": False, "error": f"{type(e).__name__}: {e}"})
            return 1


def main() -> None:
    """SKILL.md 脚本入口（python scripts/deskpilot_skill.py ...）"""
    import asyncio

    raise SystemExit(asyncio.run(DeskPilotSkill().run_cli()))


if __name__ == "__main__":
    main()
