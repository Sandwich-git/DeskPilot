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


def test_execute_drag_missing_params_returns_failure(executor):
    action = Action(type=ActionType.DRAG, params={"xy": (10, 20)})
    result = executor.execute(action)
    assert not result.success


def test_execute_drag_success_with_mocked_pyautogui(executor, monkeypatch):
    import pyautogui

    calls: list[str] = []
    monkeypatch.setattr(pyautogui, "moveTo", lambda *a, **kw: calls.append("moveTo"))
    monkeypatch.setattr(pyautogui, "mouseDown", lambda *a, **kw: calls.append("down"))
    monkeypatch.setattr(pyautogui, "mouseUp", lambda *a, **kw: calls.append("up"))
    action = Action(type=ActionType.DRAG,
                    params={"xy": (10, 20), "to": (100, 200), "duration": 0.05})
    result = executor.execute(action)
    assert result.success and result.method_used == "drag_xy"
    assert calls == ["moveTo", "down", "moveTo", "up"]


def test_execute_wait_action(executor):
    action = Action(type=ActionType.WAIT, params={"seconds": 0.01})
    result = executor.execute(action)
    assert result.success and result.method_used == "wait"


def test_execute_unknown_action_type(executor):
    action = Action(type=ActionType.DRAG, params={})
    result = executor.execute(action)
    assert not result.success  # DRAG 未实现，优雅失败不抛异常


# ── P0-4：助记符链 keys_seq ─────────────────────────────────────────

def test_press_shortcut_keys_seq(executor, monkeypatch):
    """keys_seq 逐段执行，段间不合并修饰键"""
    pressed = []

    def fake_single(shortcut):
        pressed.append(shortcut)

    monkeypatch.setattr(executor, "_press_single_shortcut", fake_single)
    action = Action(type=ActionType.PRESS_SHORTCUT,
                    params={"keys_seq": ["Alt+F", "O"]})
    result = executor.execute(action)
    assert result.success
    assert result.method_used == "shortcut_seq"
    assert pressed == ["Alt+F", "O"]


def test_press_shortcut_keys_seq_invalid_segment(executor, monkeypatch):
    from deskpilot.exceptions import ExecutionError

    def fake_single(shortcut):
        raise ExecutionError(f"快捷键解析失败: {shortcut}")

    monkeypatch.setattr(executor, "_press_single_shortcut", fake_single)
    action = Action(type=ActionType.PRESS_SHORTCUT, params={"keys_seq": [""]})
    result = executor.execute(action)
    assert not result.success


# ── P0-3：剪贴板通道 ────────────────────────────────────────────────

class _FakeClipboard:
    """模拟剪贴板（记录写入序列，验证备份/恢复语义）"""

    def __init__(self, initial="原始内容"):
        self.content = initial
        self.writes = []

    def get(self):
        return self.content

    def set(self, text):
        self.writes.append(text)
        self.content = text


def _patch_clipboard(executor, monkeypatch, fake):
    monkeypatch.setattr(type(executor), "_get_clipboard_text",
                        staticmethod(fake.get))
    monkeypatch.setattr(type(executor), "_set_clipboard_text",
                        staticmethod(fake.set))


def _patch_paste(monkeypatch):
    """屏蔽粘贴时的真实键鼠与窗口聚焦"""
    import pyautogui

    monkeypatch.setattr(pyautogui, "hotkey", lambda *a, **k: None)


def test_clipboard_write_paste_with_backup_restore(executor, monkeypatch):
    fake = _FakeClipboard(initial="原始内容")
    _patch_clipboard(executor, monkeypatch, fake)
    _patch_paste(monkeypatch)
    monkeypatch.setattr(type(executor), "_root_of", lambda self, hwnd: None)

    action = Action(type=ActionType.CLIPBOARD_WRITE,
                    params={"text": "新文本", "paste": True, "restore": True})
    result = executor.execute(action, hwnd=0)
    assert result.success
    assert result.method_used == "clipboard_paste"
    # 写入序列：新文本 → 恢复原内容
    assert fake.writes == ["新文本", "原始内容"]


def test_clipboard_write_set_only_no_restore(executor, monkeypatch):
    fake = _FakeClipboard(initial="原始内容")
    _patch_clipboard(executor, monkeypatch, fake)
    action = Action(type=ActionType.CLIPBOARD_WRITE,
                    params={"text": "x", "paste": False, "restore": False})
    result = executor.execute(action, hwnd=0)
    assert result.success
    assert result.method_used == "clipboard_set"
    assert fake.writes == ["x"]  # 无恢复写入


def test_clipboard_write_missing_text_fails(executor):
    action = Action(type=ActionType.CLIPBOARD_WRITE, params={})
    result = executor.execute(action)
    assert not result.success
    assert "text" in (result.error or "")


def test_clipboard_write_restore_empty_when_backup_none(executor, monkeypatch):
    """备份读取失败（None）时恢复为空串而非报错"""
    fake = _FakeClipboard(initial=None)
    _patch_clipboard(executor, monkeypatch, fake)
    action = Action(type=ActionType.CLIPBOARD_WRITE,
                    params={"text": "y", "paste": False, "restore": True})
    result = executor.execute(action)
    assert result.success
    assert fake.writes == ["y", ""]
