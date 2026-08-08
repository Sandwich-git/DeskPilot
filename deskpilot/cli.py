"""DeskPilot CLI（typer，docs/07 §2.1 cli.py）。

MVP 命令：doctor（Day 0 环境自检）/ run（GI）/ inspect（G5）/ list-profiles（G6）。
"""
from __future__ import annotations

import importlib
import sys

import typer
from rich.console import Console
from rich.table import Table

from deskpilot.config import get_settings

app = typer.Typer(
    name="deskpilot",
    help="DeskPilot - Windows 桌面智能体（最小黄金链路 MVP）",
    rich_markup_mode="rich",
    no_args_is_help=True,
)
console = Console()


@app.command()
def doctor() -> None:
    """环境自检：依赖 / UIA / 截图 / OmniParser / LLM / DPI / 权限（docs/07 §6.4）"""
    table = Table(title="DeskPilot Doctor")
    table.add_column("检查项", style="cyan")
    table.add_column("状态", style="bold")
    table.add_column("说明")

    # Python 版本
    ok = sys.version_info >= (3, 11)
    table.add_row("Python >= 3.11", "[green]PASS[/green]" if ok else "[red]FAIL[/red]",
                  f"当前 {sys.version.split()[0]}")

    # 关键依赖
    deps = ["uiautomation", "win32gui", "mss", "PIL", "pyautogui", "pydantic", "openai", "typer"]
    for dep in deps:
        try:
            importlib.import_module(dep)
            table.add_row(f"import {dep}", "[green]PASS[/green]", "")
        except ImportError as e:
            table.add_row(f"import {dep}", "[red]FAIL[/red]", str(e)[:60])

    # UIA 可用性（能否读取桌面树）
    try:
        import uiautomation as auto

        root_name = auto.GetRootControl().Name
        table.add_row("UIA 桌面树读取", "[green]PASS[/green]", f"root={root_name[:20]!r}")
    except Exception as e:
        table.add_row("UIA 桌面树读取", "[red]FAIL[/red]", str(e)[:60])

    # 截图可用性
    try:
        import mss

        factory = getattr(mss, "MSS", None) or mss.mss
        with factory() as sct:
            shot = sct.grab(sct.monitors[1])
        table.add_row("截图（mss）", "[green]PASS[/green]",
                      f"{shot.width}x{shot.height}")
    except Exception as e:
        table.add_row("截图（mss）", "[red]FAIL[/red]", str(e)[:60])

    # OmniParser sidecar 连通性（可选，失败仅 WARN）
    settings = get_settings()
    if settings.omni_enabled:
        try:
            import httpx

            resp = httpx.get(f"{settings.omni_endpoint}/", timeout=2.0)
            table.add_row("OmniParser sidecar", "[green]PASS[/green]",
                          f"{settings.omni_endpoint} -> {resp.status_code}")
        except Exception as e:
            table.add_row("OmniParser sidecar", "[yellow]WARN[/yellow]",
                          f"不可达（L2 自动降级）: {str(e)[:40]}")
    else:
        table.add_row("OmniParser sidecar", "[yellow]SKIP[/yellow]",
                      "omni_enabled=false（L2 关闭）")

    # LLM 模式（项目决策：默认 host_reuse 不配 Key，推理由宿主 Agent 提供）
    has_key = bool(settings.llm_api_key)
    if has_key:
        table.add_row("LLM 模式", "[green]PASS[/green]",
                      "已配置 Key（self_managed：评测/对照显式模式）")
    else:
        table.add_row("LLM 模式", "[green]PASS[/green]",
                      "host_reuse（默认，无需 Key：推理由宿主 Agent 提供；"
                      "CLI 独立场景规则降级）")

    # DPI 感知状态
    try:
        import ctypes

        awareness = ctypes.windll.user32.GetAwarenessFromDpiAwarenessContext(
            ctypes.windll.user32.GetThreadDpiAwarenessContext())
        table.add_row("DPI 感知", "[green]PASS[/green]" if awareness >= 2 else "[yellow]WARN[/yellow]",
                      f"awareness={awareness}（2=PerMonitorV2 最佳）")
    except Exception as e:
        table.add_row("DPI 感知", "[yellow]WARN[/yellow]", str(e)[:60])

    # 管理员权限状态
    try:
        import ctypes

        is_admin = bool(ctypes.windll.shell32.IsUserAnAdmin())
        table.add_row("管理员权限", "[green]PASS[/green]" if is_admin else "[yellow]INFO[/yellow]",
                      "管理员" if is_admin else "普通用户（操作管理员进程会受 UIPI 限制）")
    except Exception as e:
        table.add_row("管理员权限", "[yellow]WARN[/yellow]", str(e)[:60])

    console.print(table)


@app.command()
def run(
    task: str = typer.Argument(..., help="自然语言任务描述"),
    app_name: str = typer.Option("", "--app", "-a", help="目标软件名称"),
    mode: str = typer.Option("auto", "--mode", "-m", help="auto/dry_run/confirm"),
    verbose: bool = typer.Option(False, "--verbose", "-v"),
) -> None:
    """执行桌面自动化任务（MVP 黄金链路：目标识别→定位→执行→验证）"""
    import asyncio
    import logging

    if verbose:
        logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

    from rich.panel import Panel

    from deskpilot.agents.manager import build_default_manager

    console.print(Panel(f"[bold]任务[/bold]: {task}\n[bold]目标[/bold]: {app_name or '自动识别'} | [bold]模式[/bold]: {mode}",
                        title="DeskPilot"))
    manager = build_default_manager()
    result = asyncio.run(manager.handle_task(task))

    # 步骤回显（GBK 控制台兼容：用 ASCII 标记，避免 Unicode 编码崩溃）
    for record in result.history:
        action = record.action
        mark = "[green]OK[/green]" if record.success else "[red]FAIL[/red]"
        console.print(f"  {mark} step {record.step}: {action.get('type')} -> "
                      f"{action.get('target') or action.get('params', {}).get('text', '')} "
                      f"[dim](decided_by={action.get('decided_by')})[/dim]")

    if result.success:
        console.print(f"[green][OK] 任务完成[/green]（{result.duration_ms}ms，{result.total_steps} 步）")
        raise typer.Exit(code=0)
    console.print(f"[red][FAIL] 任务失败[/red]: {result.error}")
    raise typer.Exit(code=1)


@app.command(name="inspect")
def inspect_cmd(
    app_name: str = typer.Argument(..., help="软件名称、进程名或窗口标题关键词"),
    output: str = typer.Option("", "--output", "-o", help="额外导出文件路径"),
) -> None:
    """探查陌生软件生成 SoftwareProfile（G5：运行时 UIA 探查，完全离线）"""
    import asyncio
    import logging

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

    from deskpilot.agents.inspector import InspectorAgent
    from deskpilot.core.window_manager import WindowManager
    from deskpilot.profile.store import SoftwareProfileStore

    wm = WindowManager()
    name = app_name.strip()
    process_candidates = [name, f"{name}.exe", name.lower(), f"{name.lower()}.exe"]

    hwnd = None
    for pc in process_candidates:
        hwnd = wm.find_window(process_name=pc)
        if hwnd:
            break
    if not hwnd:
        hwnd = wm.find_window(title_pattern=f"*{name}*")
    if not hwnd:
        # 未运行 → 尝试拉起（仅单词名称，避免误拉起）
        if " " not in name:
            console.print(f"[yellow]{name} 未运行，尝试拉起...[/yellow]")
            try:
                launch = name if name.lower().endswith(".exe") else f"{name}.exe"
                hwnd = wm.launch_and_wait(launch, process_name=f"{name.lower()}.exe",
                                          title_pattern=f"*{name}*")
            except Exception as e:
                console.print(f"[red][FAIL] 无法定位或拉起 {name}: {e}[/red]")
                raise typer.Exit(code=1)
    if not hwnd:
        console.print(f"[red][FAIL] 未找到 {name} 的窗口，请先打开该软件[/red]")
        raise typer.Exit(code=1)

    inspector = InspectorAgent(window_manager=wm)
    store = SoftwareProfileStore()

    async def _run():
        # 重探合并（探测修复批次）：保留旧 Profile 的经验/标注/标定资产
        from deskpilot.profile.merger import merge_profiles

        existing = await store.get_by_app_name(name)
        profile = await inspector.inspect(hwnd, app_name_hint=name)
        profile = merge_profiles(existing, profile)
        await store.save(profile)
        if output:
            await store.export(profile, output)
        return profile

    profile = asyncio.run(_run())

    table = Table(title=f"SoftwareProfile: {profile.app_name}")
    table.add_column("字段", style="cyan")
    table.add_column("值")
    table.add_row("进程名", profile.process_name)
    table.add_row("窗口类名", profile.window_class)
    table.add_row("标题模式", profile.title_pattern)
    table.add_row("可交互元素", str(len(profile.interactive_elements)))
    table.add_row("菜单路径", str(len(profile.menu_structure)))
    table.add_row("快捷键", ", ".join(s.key for s in profile.known_shortcuts[:10]) or "(无)")
    table.add_row("completeness", f"{profile.completeness:.3f}")
    table.add_row("coverage", profile.coverage)
    table.add_row("uia_coverage", profile.uia_coverage)
    if profile.inspection_hint:
        table.add_row("探查指引", profile.inspection_hint)
    table.add_row("存储位置", str(store._path_for(profile.app_name)))
    console.print(table)
    console.print("[green][OK] 探查完成，Profile 已保存[/green]")
    raise typer.Exit(code=0)


@app.command(name="list-profiles")
def list_profiles() -> None:
    """列出已探查的 SoftwareProfile（G6）"""
    import asyncio

    from deskpilot.profile.store import SoftwareProfileStore

    store = SoftwareProfileStore()
    profiles = asyncio.run(store.list_all())
    if not profiles:
        console.print("[yellow]暂无 Profile，先用 deskpilot inspect <软件名> 探查[/yellow]")
        raise typer.Exit(code=0)

    table = Table(title="已探查的 SoftwareProfile")
    table.add_column("应用", style="cyan")
    table.add_column("元素数", justify="right")
    table.add_column("菜单数", justify="right")
    table.add_column("快捷键数", justify="right")
    table.add_column("completeness", justify="right")
    table.add_column("coverage")
    table.add_column("探查时间", style="dim")
    for p in profiles:
        table.add_row(
            p.app_name,
            str(len(p.interactive_elements)),
            str(len(p.menu_structure)),
            str(len(p.known_shortcuts)),
            f"{p.completeness:.3f}",
            p.coverage,
            p.inspected_at.strftime("%Y-%m-%d %H:%M"),
        )
    console.print(table)
    raise typer.Exit(code=0)


@app.command()
def publish(
    app_name: str = typer.Argument(..., help="要发布的软件名（需已探查）"),
) -> None:
    """发布本地 Profile 到社区注册表（docs/15；当前为本地目录模拟实现）"""
    import asyncio

    from deskpilot.profile.registry import LocalDirRegistry
    from deskpilot.profile.store import SoftwareProfileStore

    async def _run():
        store = SoftwareProfileStore()
        profile = await store.get_by_app_name(app_name)
        if profile is None:
            console.print(f"[red][FAIL] 无 {app_name} 的 Profile（先 deskpilot inspect）[/red]")
            raise typer.Exit(code=1)
        entry = await LocalDirRegistry().publish(profile)
        console.print(f"[green][OK] 已发布 {entry.app_name} rev={entry.profile_revision}"
                      f"（sha256={entry.sha256[:12]}... completeness={entry.completeness:.2f}）[/green]")

    asyncio.run(_run())
    raise typer.Exit(code=0)


@app.command()
def benchmark(
    suite: str = typer.Option("mini", "--suite", "-s", help="评测集（当前仅 mini）"),
    runs: int = typer.Option(3, "--runs", "-n", help="每任务运行次数（多数投票）"),
    task_id: str = typer.Option("", "--task", "-t", help="仅跑指定任务 ID（逗号分隔）"),
    no_profile: bool = typer.Option(False, "--no-profile",
                                    help="A/B 实验 B 臂：禁用 Profile（零缓存新环境）"),
) -> None:
    """运行 DeskPilot-Bench Mini 评测（G10；需真实应用窗口，含非记事本陌生软件）"""
    import asyncio
    import logging

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

    from deskpilot.eval.runner import BenchmarkRunner

    ids = [t.strip() for t in task_id.split(",") if t.strip()] or None
    runner = BenchmarkRunner(no_profile=no_profile)
    report = asyncio.run(runner.run_suite(suite, runs=runs, task_ids=ids))

    arm = "B 臂（无 Profile）" if no_profile else "A 臂（有 Profile）"
    table = Table(title=f"DeskPilot-Bench {suite} · {arm}（{runs} 次/任务，多数投票）")
    table.add_column("ID", style="cyan")
    table.add_column("任务")
    table.add_column("结果", style="bold")
    table.add_column("投票")
    table.add_column("均耗时(ms)", justify="right")
    table.add_column("原因", style="dim")
    for r in report["results"]:
        mark = "[green]PASS[/green]" if r["passed"] else "[red]FAIL[/red]"
        votes = "".join("O" if v else "X" for v in r["votes"])
        table.add_row(r["id"], r["name"], mark, votes,
                      str(r["avg_duration_ms"]), r["last_reason"][:40])
    console.print(table)
    rate = report["pass_rate"]
    color = "green" if rate >= 0.8 else ("yellow" if rate >= 0.5 else "red")
    console.print(f"[{color}]通过率: {report['passed']}/{report['total']} "
                  f"({rate:.0%})[/{color}]")
    raise typer.Exit(code=0 if rate >= 0.5 else 1)


@app.command(name="mcp-serve")
def mcp_serve(
    transport: str = typer.Option("stdio", "--transport", "-t",
                                  help="传输方式: stdio（MVP 仅支持）"),
) -> None:
    """启动 MCP Server（G9 对外接口层；供 Claude 等 AI 助手经 MCP 协议调用）"""
    import asyncio

    from deskpilot.integrations.mcp_server import DeskPilotMCPServer
    from deskpilot.integrations.skill import DeskPilotSkill

    try:
        server = DeskPilotMCPServer(skill=DeskPilotSkill())
        server.build_mcp()  # 预检查 mcp 依赖（未安装时及早报错）
    except ImportError as e:
        console.print(f"[red][FAIL] {e}[/red]")
        raise typer.Exit(code=1)
    # 注意：stdio 传输下 stdout 是 MCP 协议通道，banner 必须走 stderr，
    # 否则（尤其 Windows GBK 编码的中文）会破坏协议流导致客户端解码失败
    Console(stderr=True).print(
        f"[cyan]MCP Server 启动中 (transport={transport})...[/cyan]")
    asyncio.run(server.run(transport=transport))


if __name__ == "__main__":
    app()
