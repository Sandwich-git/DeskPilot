"""BatchRunner 单测（v1.4 提速批次，O1/O7）。

覆盖：anchor_ref 解析、变量绑定、locate 步骤、stop_on_fail 断点、
键盘事务合并、解析失败降级。全部用 FakeExecutor/FakeCapture 注入，
无真实窗口依赖。
"""
from PIL import Image

from deskpilot.agents import batch_runner as br_mod
from deskpilot.agents.batch_runner import BatchRunner
from deskpilot.profile.models import SoftwareProfile, UIAElement


class FakeResult:
    def __init__(self, success=True, method_used="fake", error=None):
        self.success = success
        self.method_used = method_used
        self.error = error
        self.duration_ms = 1


class FakeExecutor:
    """记录 execute 调用；_press_single_shortcut/_send_keys 供键盘组"""

    def __init__(self, fail_on=None):
        self.calls = []
        self.keys_sent = []
        self.fail_on = fail_on

    def execute(self, action, hwnd):
        self.calls.append(action)
        if self.fail_on is not None and len(self.calls) - 1 == self.fail_on:
            return FakeResult(success=False, error="注入失败")
        return FakeResult()

    def _press_single_shortcut(self, shortcut):
        self.keys_sent.append(("shortcut", shortcut))

    def _send_keys(self, text):
        self.keys_sent.append(("text", text))


def _profile_with_anchor():
    p = SoftwareProfile(app_name="T", process_name="t.exe", vision_calibrated=True)
    p.interactive_elements.append(UIAElement(
        name="研究页-新建文本文件", control_type="Button",
        bounding_rect=(712, 410, 118, 150), source="vision", confidence=0.8,
        page_context="研究页", anchor_signature=[0.1] * 11))
    return p


def _png():
    import io

    buf = io.BytesIO()
    Image.new("RGB", (200, 200), (17, 17, 17)).save(buf, format="PNG")
    return buf.getvalue()


# ── anchor_ref 解析 ────────────────────────────────────────────────


def test_anchor_ref_resolves_xy_bbox_signature():
    ex = FakeExecutor()
    runner = BatchRunner(ex, capture=lambda h: _png())
    result = runner.run(
        [{"type": "click_xy", "anchor_ref": "研究页-新建文本文件"}],
        hwnd=1, profile=_profile_with_anchor())
    assert result["ok"] is True
    action = ex.calls[0]
    assert action.params["xy"] == [712 + 59, 410 + 75]
    assert action.params["anchor_bbox"] == [712, 410, 118, 150]
    assert action.params["anchor_signature"] == [0.1] * 11
    assert action.params["page_context"] == "研究页"
    assert action.target == "研究页-新建文本文件"


def test_anchor_ref_not_found_fails_step():
    ex = FakeExecutor()
    runner = BatchRunner(ex, capture=lambda h: _png())
    result = runner.run(
        [{"type": "click_xy", "anchor_ref": "不存在的锚点"}],
        hwnd=1, profile=_profile_with_anchor())
    assert result["ok"] is False and result["failed_step"] == 0
    assert "锚点未找到" in result["steps"][0]["error"]
    assert ex.calls == []  # 解析失败不执行


def test_anchor_ref_without_profile_fails():
    ex = FakeExecutor()
    runner = BatchRunner(ex, capture=lambda h: _png())
    result = runner.run([{"type": "click_xy", "anchor_ref": "X"}], hwnd=1)
    assert result["ok"] is False


# ── locate + 变量绑定 ──────────────────────────────────────────────


def test_locate_binds_and_click_resolves(monkeypatch):
    ex = FakeExecutor()
    monkeypatch.setattr(
        br_mod.locator_strategies, "locate",
        lambda img, req: {"ok": True, "xy": [308, 651],
                          "bbox": [88, 640, 440, 24], "confidence": 0.9})
    runner = BatchRunner(ex, capture=lambda h: _png())
    result = runner.run(
        [{"type": "locate", "strategy": "selected_row", "bind_to": "ROW"},
         {"type": "click_xy", "target": "选中行", "xy": "$ROW.center"}],
        hwnd=1)
    assert result["ok"] is True
    assert len(result["steps"]) == 2
    assert ex.calls[0].params["xy"] == [308, 651]


def test_unbound_variable_fails():
    ex = FakeExecutor()
    runner = BatchRunner(ex, capture=lambda h: _png())
    result = runner.run(
        [{"type": "click_xy", "target": "X", "xy": "$ROW.center"}], hwnd=1)
    assert result["ok"] is False
    assert "变量未绑定" in result["steps"][0]["error"]


def test_locate_failure_stops_batch(monkeypatch):
    ex = FakeExecutor()
    monkeypatch.setattr(
        br_mod.locator_strategies, "locate",
        lambda img, req: {"ok": False, "error": "未找到"})
    runner = BatchRunner(ex, capture=lambda h: _png())
    result = runner.run(
        [{"type": "locate", "strategy": "selected_row", "bind_to": "ROW"},
         {"type": "click_xy", "xy": "$ROW.center"}], hwnd=1)
    assert result["ok"] is False and result["failed_step"] == 0
    assert len(result["steps"]) == 1  # stop_on_fail：后续步骤不再执行


# ── stop_on_fail 断点 ──────────────────────────────────────────────


def test_stop_on_fail_returns_breakpoint():
    ex = FakeExecutor(fail_on=0)  # 键盘组不走 execute；click 是第 1 次 execute 调用
    runner = BatchRunner(ex, capture=lambda h: _png())
    steps = [{"type": "press_shortcut", "shortcut": "F2"},
             {"type": "click_xy", "target": "X", "params": {"xy": [1, 1]}},
             {"type": "press_shortcut", "shortcut": "Enter"}]
    # F2 键盘组先执行，click 失败即停，Enter 不再执行
    result = runner.run(steps, hwnd=1)
    assert result["ok"] is False
    assert result["failed_step"] == 1
    assert ex.keys_sent == [("shortcut", "F2")]  # Enter 未执行


def test_continue_on_fail_when_disabled():
    ex = FakeExecutor(fail_on=0)
    runner = BatchRunner(ex, capture=lambda h: _png())
    steps = [{"type": "click_xy", "target": "A", "params": {"xy": [1, 1]}},
             {"type": "click_xy", "target": "B", "params": {"xy": [2, 2]}}]
    result = runner.run(steps, hwnd=1, stop_on_fail=False)
    assert result["ok"] is False
    assert len(result["steps"]) == 2  # 失败后仍继续


# ── O7 键盘事务合并 ────────────────────────────────────────────────


def test_keyboard_group_merges_consecutive_steps():
    ex = FakeExecutor()
    runner = BatchRunner(ex, capture=lambda h: _png())
    steps = [{"type": "press_shortcut", "shortcut": "F2"},
             {"type": "type_text", "target": "输入框",
              "params": {"text": "MMM", "method": "keyboard"}},
             {"type": "press_shortcut", "shortcut": "Enter"}]
    result = runner.run(steps, hwnd=1)
    assert result["ok"] is True
    assert len(result["steps"]) == 1  # 3 步合并为 1 个键盘事务
    assert result["steps"][0]["type"] == "keyboard_group"
    assert result["steps"][0]["count"] == 3
    assert ex.keys_sent == [("shortcut", "F2"), ("text", "MMM"),
                            ("shortcut", "Enter")]
    assert ex.calls == []  # 未经 execute 逐条路径


def test_keyboard_group_broken_by_effect_step():
    ex = FakeExecutor()
    runner = BatchRunner(ex, capture=lambda h: _png())
    steps = [{"type": "press_shortcut", "shortcut": "F2"},
             {"type": "click_xy", "target": "X", "params": {"xy": [1, 1]}},
             {"type": "press_shortcut", "shortcut": "Enter"}]
    result = runner.run(steps, hwnd=1)
    assert result["ok"] is True
    types = [s["type"] for s in result["steps"]]
    assert types == ["keyboard_group", "click_xy", "keyboard_group"]


def test_top_level_xy_normalized_to_params():
    ex = FakeExecutor()
    runner = BatchRunner(ex, capture=lambda h: _png())
    result = runner.run(
        [{"type": "click_xy", "target": "X", "xy": [10, 20]}], hwnd=1)
    assert result["ok"] is True
    assert ex.calls[0].params["xy"] == [10, 20]
