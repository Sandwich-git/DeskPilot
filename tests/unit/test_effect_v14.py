"""expected_effect v1.4 扩展单测（O5）：新判据 + best_effort 歧义放行。"""
import io

import pytest
from PIL import Image, ImageDraw

from deskpilot.agents.executor import ActionExecutor
from deskpilot.models import Action, ActionType


def _png(img) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _frame_with_rows(n_rows, w=400, h=300) -> bytes:
    """合成 n 条文字行的帧"""
    img = Image.new("RGB", (w, h), (17, 17, 17))
    d = ImageDraw.Draw(img)
    for i in range(n_rows):
        y = 40 + i * 40
        d.rectangle([50, y, 300, y + 10], fill=(200, 200, 200))
    return _png(img)


@pytest.fixture
def executor(monkeypatch):
    ex = ActionExecutor(action_interval_ms=0)
    monkeypatch.setattr(ex, "_client_to_screen", lambda hwnd, x, y: (x, y))
    import pyautogui

    monkeypatch.setattr(pyautogui, "click", lambda x, y: None)
    return ex


# ── list_rows_changed ──────────────────────────────────────────────


def test_list_rows_changed_passes_when_row_added(executor, monkeypatch):
    effect = {"type": "list_rows_changed", "bbox": [0, 0, 400, 300]}
    pre = executor._count_text_rows(_frame_with_rows(2), (0, 0, 400, 300))
    assert pre == 2

    class _Cap:
        def capture_client(self, hwnd):
            return _frame_with_rows(3)  # 新增一行

    monkeypatch.setattr("deskpilot.perception.screenshot.ScreenCapture",
                        lambda: _Cap())
    assert executor._effect_check(1, effect, pre) is True


def test_list_rows_changed_fails_when_unchanged(executor, monkeypatch):
    effect = {"type": "list_rows_changed", "bbox": [0, 0, 400, 300]}
    pre = executor._count_text_rows(_frame_with_rows(2), (0, 0, 400, 300))

    class _Cap:
        def capture_client(self, hwnd):
            return _frame_with_rows(2)  # 未变化

    monkeypatch.setattr("deskpilot.perception.screenshot.ScreenCapture",
                        lambda: _Cap())
    assert executor._effect_check(1, effect, pre) is False


# ── tab_count_changed ─────────────────────────────────────────────


def test_tab_count_changed(executor):
    effect = {"type": "tab_count_changed"}
    executor._count_tabs = lambda hwnd: 5  # 实例属性遮蔽类方法
    assert executor._effect_check(1, effect, 4) is True
    assert executor._effect_check(1, effect, 5) is False
    # 信号不可得（None）不阻断
    assert executor._effect_check(1, effect, None) is True


# ── best_effort 歧义放行 ──────────────────────────────────────────


def test_best_effort_passes_on_ambiguous_verification(executor, monkeypatch):
    """验证失败但 mode=best_effort → 放行（方法名带 _best_effort），不重试"""
    monkeypatch.setattr(ActionExecutor, "_effect_check",
                        lambda self, hwnd, effect, pre: False)
    monkeypatch.setattr(ActionExecutor, "_effect_pre_state",
                        lambda self, hwnd, effect: None)
    action = Action(type=ActionType.CLICK_XY, target="文件面板新建按钮",
                    params={"xy": [136, 118]},
                    expected_effect={"type": "region_changed",
                                     "bbox": [600, 300, 600, 400],
                                     "mode": "best_effort"})
    result = executor.execute(action, hwnd=1)
    assert result.success is True
    assert result.method_used.endswith("_best_effort")


def test_strict_mode_still_fails_on_verification(executor, monkeypatch):
    """无 best_effort 标记 → 重试到上限后失败（strict 行为不变）"""
    monkeypatch.setattr(ActionExecutor, "_effect_check",
                        lambda self, hwnd, effect, pre: False)
    monkeypatch.setattr(ActionExecutor, "_effect_pre_state",
                        lambda self, hwnd, effect: None)
    action = Action(type=ActionType.CLICK_XY, target="X",
                    params={"xy": [1, 1]},
                    expected_effect={"type": "region_changed",
                                     "bbox": [0, 0, 50, 50]})
    result = executor.execute(action, hwnd=1)
    assert result.success is False
    assert "效果验证" in (result.error or "")


def test_pre_state_dispatch_new_types(executor, monkeypatch):
    effect_rows = {"type": "list_rows_changed", "bbox": [0, 0, 400, 300]}

    class _Cap:
        def capture_client(self, hwnd):
            return _frame_with_rows(4)

    monkeypatch.setattr("deskpilot.perception.screenshot.ScreenCapture",
                        lambda: _Cap())
    # v1.5: _effect_pre_state 返回 dict（含 row_count + dhash）
    pre = executor._effect_pre_state(1, effect_rows)
    assert isinstance(pre, dict)
    assert pre.get("row_count") == 4
    executor._count_tabs = lambda hwnd: 3
    pre_tabs = executor._effect_pre_state(1, {"type": "tab_count_changed"})
    assert isinstance(pre_tabs, dict)
    assert pre_tabs.get("tab_count") == 3
