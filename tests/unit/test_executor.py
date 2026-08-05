"""单测：agents/executor.py 快捷键解析与动作分派（纯逻辑部分，不触真实窗口）。"""
from __future__ import annotations

import pytest

from deskpilot.agents.executor import ActionExecutor
from deskpilot.models import Action, ActionType


@pytest.fixture
def executor():
    return ActionExecutor(action_interval_ms=0)


def test_parse_shortcut_ctrl_s(executor):
    assert executor._parse_shortcut("Ctrl+S") == ["ctrl", "s"]


def test_parse_shortcut_multi_modifier(executor):
    assert executor._parse_shortcut("Ctrl+Shift+S") == ["ctrl", "shift", "s"]


def test_parse_shortcut_with_spaces(executor):
    assert executor._parse_shortcut("Ctrl + O") == ["ctrl", "o"]


def test_parse_shortcut_special_keys(executor):
    assert executor._parse_shortcut("Enter") == ["enter"]
    assert executor._parse_shortcut("Esc") == ["esc"]


def test_parse_shortcut_case_insensitive(executor):
    assert executor._parse_shortcut("CTRL+A") == ["ctrl", "a"]


def test_parse_shortcut_empty(executor):
    assert executor._parse_shortcut("") == []


def test_execute_invalid_shortcut_returns_failure(executor):
    action = Action(type=ActionType.PRESS_SHORTCUT, shortcut="")
    result = executor.execute(action)
    assert not result.success
    assert "快捷键解析失败" in (result.error or "")


def test_execute_click_xy_missing_params_returns_failure(executor):
    action = Action(type=ActionType.CLICK_XY, params={})
    result = executor.execute(action)
    assert not result.success


def test_execute_wait_action(executor):
    action = Action(type=ActionType.WAIT, params={"seconds": 0.01})
    result = executor.execute(action)
    assert result.success and result.method_used == "wait"


def test_execute_unknown_action_type(executor):
    action = Action(type=ActionType.DRAG, params={})
    result = executor.execute(action)
    assert not result.success  # DRAG 未实现，优雅失败不抛异常
