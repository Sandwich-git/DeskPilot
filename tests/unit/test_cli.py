"""单测：CLI 命令（typer CliRunner；不执行真实桌面任务）。"""
from __future__ import annotations

from typer.testing import CliRunner

from deskpilot.cli import app

runner = CliRunner()


def test_cli_help_lists_commands():
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    for cmd in ("doctor", "run", "inspect", "list-profiles", "benchmark"):
        assert cmd in result.output


def test_cli_list_profiles_readonly():
    """list-profiles 仅读缓存目录，无 Profile 时提示且退出码 0"""
    result = runner.invoke(app, ["list-profiles"])
    assert result.exit_code == 0


def test_cli_benchmark_unknown_suite_rejected():
    """benchmark 仅支持 mini（load_tasks 抛 ValueError → 非零退出）"""
    result = runner.invoke(app, ["benchmark", "--suite", "full"])
    assert result.exit_code != 0
