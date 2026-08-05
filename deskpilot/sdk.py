"""DeskPilot Python SDK（docs/05 §2.4）。委托 ManagerAgent 黄金链路实现。"""
from __future__ import annotations

from typing import Optional


class RunConfig:
    """运行配置（docs/05 §2.4）"""

    def __init__(self, dry_run: bool = False, confirm_mode: str = "none",
                 max_steps: int = 50, timeout: int = 300):
        self.dry_run = dry_run
        self.confirm_mode = confirm_mode
        self.max_steps = max_steps
        self.timeout = timeout


class DeskPilot:
    """SDK 入口（签名依据 docs/05 §2.4）；委托 build_default_manager 黄金链路"""

    def __init__(self, config: RunConfig | None = None, manager=None):
        self.config = config or RunConfig()
        self._manager = manager  # 注入用（测试）；缺省懒加载默认装配

    def _get_manager(self):
        if self._manager is None:
            from deskpilot.agents.manager import build_default_manager

            self._manager = build_default_manager()
        return self._manager

    async def run(self, task: str, target_app: str = "", **kwargs):
        """执行任务（委托 ManagerAgent.handle_task；目标识别由任务文本驱动）。"""
        from deskpilot.models import TaskResult

        if self.config.dry_run:
            return TaskResult(success=True, error="dry_run：未执行真实操作")
        result = await self._get_manager().handle_task(task)
        # 步数限制兼容：超出配置上限视为失败（与 bench limits 同口径）
        if result.success and result.total_steps > self.config.max_steps:
            result.success = False
            result.error = f"步数超限: {result.total_steps} > {self.config.max_steps}"
        return result

    async def inspect(self, app_name: str) -> Optional[object]:
        """探查陌生软件生成并保存 SoftwareProfile（同 CLI inspect 链路）。"""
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

        manager = self._get_manager()
        inspector = InspectorAgent(window_manager=wm)
        profile = await inspector.inspect(hwnd, app_name_hint=name)
        store = manager.profile_store or SoftwareProfileStore()
        await store.save(profile)
        return profile
