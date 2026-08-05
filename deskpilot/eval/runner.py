"""BenchmarkRunner：评测执行（docs/06 §6.1 / docs/07 §5.3 通用验收规则）。

流程：加载任务集 → 逐任务 setup → 运行 N 次（默认 3，多数投票）→ AutoJudge 判定
→ 汇总报告（JSON 落盘 recordings 目录）。

inspect 类任务（instruction 以 "inspect:" 开头）走 InspectorAgent 探查链路，
验证「陌生软件零配置」黄金链路（docs/07 IT-3）。

A/B 实验（docs/06 §5）：no_profile=True 时注入 NullProfileStore，模拟零缓存
新环境——无 Profile 可用、探查不持久化、执行走纯实时感知路径，用于
「有/无 Profile」对比实验。
"""
from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Any, Optional

from deskpilot.config import get_settings
from deskpilot.eval import judge as judge_mod
from deskpilot.eval.bench_mini import load_tasks

logger = logging.getLogger(__name__)

INSPECT_PREFIX = "inspect:"


class NullProfileStore:
    """空 Profile 存储（A/B 实验 B 臂：模拟零缓存新环境）。

    get 永远未命中；save 丢弃（探查不持久化，不污染真实缓存）。
    """

    async def get_by_app_name(self, app_name: str):
        return None

    async def save(self, profile) -> None:
        logger.debug("NullProfileStore: 丢弃 %s 的 Profile（A/B 实验 B 臂）",
                     getattr(profile, "app_name", "?"))

    async def list_all(self) -> list:
        return []


class NullInspector:
    """空探查器（A/B 实验 B 臂：禁用自动探查）。

    inspect 抛异常 → manager 降级为无 Profile 执行（operator 不启用
    planner，纯实时感知 + 规则决策），隔离出 Profile 本身的增益。
    """

    async def inspect(self, hwnd: int, app_name_hint: str = ""):
        raise RuntimeError("A/B 实验 B 臂：探查已禁用（无 Profile 对照组）")


# inspect 类任务的内置拉起规格（目标应用未运行时自动拉起，同 CLI inspect 行为）
_BUILTIN_LAUNCH: dict[str, dict[str, str]] = {
    "记事本": {"command": "notepad.exe", "process_name": "notepad.exe",
                 "title_pattern": "*记事本*"},
    "画图": {"command": "mspaint.exe", "process_name": "mspaint.exe",
               "title_pattern": "*画图*"},
    "计算器": {"command": "calc.exe", "process_name": "CalculatorApp.exe",
                 "title_pattern": "*计算器*"},
}


class BenchmarkRunner:
    """评测执行器（签名依据 docs/06 §6.1）"""

    def __init__(self, config=None, manager=None, no_profile: bool = False):
        self.config = config
        self._manager = manager  # 注入用（测试）；缺省懒加载默认装配
        self.no_profile = no_profile  # A/B 实验 B 臂（无 Profile）

    async def run_suite(self, suite_name: str = "mini", runs: int = 3,
                        task_ids: Optional[list[str]] = None) -> dict[str, Any]:
        """运行评测集，返回报告 dict（含每任务多数投票结果）。"""
        tasks = load_tasks(suite_name)
        if task_ids:
            tasks = [t for t in tasks if t["id"] in task_ids]

        results: list[dict[str, Any]] = []
        for spec in tasks:
            results.append(await self._run_task(spec, runs))

        passed = sum(1 for r in results if r["passed"])
        report = {
            "suite": suite_name,
            "profile_mode": "off" if self.no_profile else "on",
            "runs_per_task": runs,
            "total": len(results),
            "passed": passed,
            "pass_rate": round(passed / len(results), 3) if results else 0.0,
            "results": results,
            "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        self._cleanup_apps(tasks)
        self._save_report(report, suite_name)
        return report

    # ── 单任务 ───────────────────────────────────────────────────────

    async def _run_task(self, spec: dict[str, Any], runs: int) -> dict[str, Any]:
        """单任务 N 次运行 + 多数投票（每次运行前重新执行 setup，保证可复现）"""
        votes: list[dict[str, Any]] = []
        for i in range(max(1, runs)):
            self._apply_setup(spec)
            vote = await self._single_run(spec)
            votes.append(vote)
            logger.info("[%s] run %d/%d: passed=%s (%s)",
                        spec["id"], i + 1, runs, vote["passed"],
                        vote.get("reason", "")[:60])

        majority = sum(1 for v in votes if v["passed"]) > len(votes) / 2
        return {
            "id": spec["id"],
            "tier": spec.get("tier", ""),
            "name": spec.get("name", ""),
            "passed": majority,
            "votes": [v["passed"] for v in votes],
            "last_reason": votes[-1].get("reason", ""),
            "avg_duration_ms": int(sum(v.get("duration_ms", 0) for v in votes)
                                   / len(votes)),
        }

    async def _single_run(self, spec: dict[str, Any]) -> dict[str, Any]:
        """单次运行：执行 + 判定"""
        instruction = spec["instruction"]
        start = time.monotonic()

        if instruction.startswith(INSPECT_PREFIX):
            result = await self._run_inspect(instruction[len(INSPECT_PREFIX):], spec)
        else:
            manager = self._get_manager()
            result = await manager.handle_task(instruction)

        duration_ms = int((time.monotonic() - start) * 1000)
        verdict = judge_mod.judge(spec, result)

        # 步数/耗时限制检查（docs/07 §5.3）
        limits = spec.get("limits") or {}
        max_steps = limits.get("max_steps")
        if max_steps and getattr(result, "total_steps", 0) > max_steps:
            verdict = {"passed": False, "judge_type": "limits",
                       "reason": f"步数超限: {result.total_steps} > {max_steps}"}
        verdict["duration_ms"] = duration_ms
        return verdict

    async def _run_inspect(self, app_name: str,
                           spec: Optional[dict[str, Any]] = None) -> Any:
        """inspect 类任务：定位/拉起目标应用 → 探查并保存 Profile。

        返回兼容 TaskResult 的结果；未运行且无拉起规格时优雅失败。
        """
        from deskpilot.agents.inspector import InspectorAgent
        from deskpilot.core.window_manager import WindowManager
        from deskpilot.models import TaskResult
        from deskpilot.profile.store import SoftwareProfileStore

        wm = WindowManager()
        hwnd = (wm.find_window(process_name=f"{app_name}.exe")
                or wm.find_window(process_name=app_name)
                or wm.find_window(title_pattern=f"*{app_name}*"))
        if not hwnd:
            # 自动拉起（任务 spec.launch 优先，内置应用规格回退）
            launch = (spec or {}).get("launch") or _BUILTIN_LAUNCH.get(app_name)
            if launch:
                try:
                    hwnd = wm.launch_and_wait(
                        launch["command"],
                        process_name=launch.get("process_name", ""),
                        title_pattern=launch.get("title_pattern", ""))
                except Exception as e:
                    return TaskResult.failed(f"拉起 {app_name} 失败: {e}")
        if not hwnd:
            return TaskResult.failed(f"未找到 {app_name} 窗口")
        try:
            inspector = InspectorAgent(window_manager=wm)
            profile = await inspector.inspect(hwnd, app_name_hint=app_name)
            if not self.no_profile:  # B 臂：探查可运行但不持久化
                await SoftwareProfileStore().save(profile)
            return TaskResult.completed([])
        except Exception as e:
            return TaskResult.failed(f"探查失败: {e}")

    # ── setup 与报告 ─────────────────────────────────────────────────

    @staticmethod
    def _apply_setup(spec: dict[str, Any]) -> None:
        """任务前置准备（write_file / kill_process 等）

        kill_process：评测环境隔离（docs/07 B3 测试前清理环境）——终止目标
        应用的残留实例，由 manager/inspect 链路重新拉起，保证每次运行从
        干净窗口状态开始（避免残留多窗口导致输入落错目标）。
        """
        setup = spec.get("setup")
        if not setup:
            return
        if setup.get("type") == "write_file":
            path = Path(setup["path"]).expanduser()
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(setup.get("content", ""), encoding="utf-8")
            logger.info("setup: 写入 %s", path)
        elif setup.get("type") == "kill_process":
            BenchmarkRunner._kill_process(setup.get("process_name", ""))

    @staticmethod
    def _collect_cleanup_processes(tasks: list[dict[str, Any]]) -> set[str]:
        """汇总本评测集涉及的目标应用进程名（setup kill_process +
        inspect 内置/任务拉起规格），供评测结束后的环境清理使用。"""
        procs: set[str] = set()
        for spec in tasks:
            setup = spec.get("setup") or {}
            if setup.get("type") == "kill_process" and setup.get("process_name"):
                procs.add(setup["process_name"])
            launch = spec.get("launch") or {}
            if launch.get("process_name"):
                procs.add(launch["process_name"])
            instruction = spec.get("instruction", "")
            if instruction.startswith(INSPECT_PREFIX):
                builtin = _BUILTIN_LAUNCH.get(instruction[len(INSPECT_PREFIX):])
                if builtin and builtin.get("process_name"):
                    procs.add(builtin["process_name"])
        return procs

    @staticmethod
    def _cleanup_apps(tasks: list[dict[str, Any]]) -> None:
        """评测结束后关闭本次评测拉起的目标应用（与 setup kill_process 同口径，
        避免评测完成后残留记事本/画图/计算器窗口）。"""
        procs = BenchmarkRunner._collect_cleanup_processes(tasks)
        for proc in sorted(procs):
            BenchmarkRunner._kill_process(proc)
        if procs:
            logger.info("评测结束环境清理: 已关闭 %s", ", ".join(sorted(procs)))

    @staticmethod
    def _kill_process(process_name: str) -> None:
        """终止指定名称的全部进程（评测环境隔离；异常不阻断评测）"""
        if not process_name:
            return
        try:  # pragma: no cover - 依赖真实系统
            import time as _time

            import psutil

            victims = []
            for proc in psutil.process_iter(["name"]):
                try:
                    if (proc.info.get("name") or "").lower() == process_name.lower():
                        victims.append(proc)
                except Exception:
                    continue
            for proc in victims:
                try:
                    proc.kill()
                except Exception:
                    pass
            if victims:
                psutil.wait_procs(victims, timeout=5)
                _time.sleep(0.5)  # 窗口销毁稳定等待
                logger.info("setup: 已清理 %s x%d（评测环境隔离）",
                            process_name, len(victims))
        except Exception as e:
            logger.warning("setup: 清理 %s 失败（继续评测）: %s", process_name, e)

    @staticmethod
    def _save_report(report: dict[str, Any], suite_name: str) -> Path:
        settings = get_settings()
        out_dir = Path(settings.recordings_dir).expanduser()
        out_dir.mkdir(parents=True, exist_ok=True)
        mode = "_noprofile" if report.get("profile_mode") == "off" else ""
        path = out_dir / f"bench_{suite_name}{mode}_{time.strftime('%Y%m%d_%H%M%S')}.json"
        path.write_text(json.dumps(report, indent=2, ensure_ascii=False),
                        encoding="utf-8")
        logger.info("评测报告已保存: %s", path)
        return path

    def _get_manager(self):
        if self._manager is None:
            from deskpilot.agents.manager import build_default_manager

            manager = build_default_manager()
            if self.no_profile:
                # A/B 实验 B 臂：注入空存储+空探查器 → Profile 永不命中、
                # 不触发自动探查，operator 不启用 planner
                # （纯实时感知 + 规则决策，隔离 Profile 增益）
                manager.profile_store = NullProfileStore()
                manager.inspector = NullInspector()
            self._manager = manager
        return self._manager
