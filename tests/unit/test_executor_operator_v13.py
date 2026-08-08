"""executor/operator v1.3 单测（PTrade 整改批次：P-07/P-08/P-11）。

覆盖：click_xy 效果验证与重试（region_changed/content_present）、
锚点前置 relocate 接线、operator 页上下文预检（导航步插入/不阻断降级）。
截图与键鼠全部 mock，纯确定性验证。
"""
import io

import pytest
from PIL import Image, ImageDraw

from deskpilot.agents.executor import ActionExecutor
from deskpilot.agents.operator import OperatorAgent
from deskpilot.models import Action, ActionType
from deskpilot.profile.models import SoftwareProfile, UIAElement


def _png(img) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _canvas(draw_icon_at=None, fill_block=None) -> bytes:
    img = Image.new("RGB", (800, 600), (17, 17, 17))
    d = ImageDraw.Draw(img)
    if draw_icon_at:
        x, y = draw_icon_at
        d.rectangle([x, y, x + 40, y + 40], outline=(230, 230, 230), width=3)
        d.line([x + 20, y + 4, x + 20, y + 36], fill=(230, 230, 230), width=3)
    if fill_block:
        x, y = fill_block
        d.rectangle([x, y, x + 50, y + 40], fill=(60, 140, 210))
    return _png(img)


class _FakeCapture:
    """可编排的截图 mock：按调用次序返回不同画面"""

    def __init__(self, shots):
        self._shots = list(shots)
        self._i = 0

    def capture_client(self, hwnd):
        shot = self._shots[min(self._i, len(self._shots) - 1)]
        self._i += 1
        return shot


@pytest.fixture
def executor(monkeypatch):
    ex = ActionExecutor(action_interval_ms=0)
    monkeypatch.setattr(ex, "_client_to_screen", lambda hwnd, x, y: (x, y))
    clicks = []
    import pyautogui

    monkeypatch.setattr(pyautogui, "click", lambda x, y: clicks.append((x, y)))
    monkeypatch.setattr(pyautogui, "FAILSAFE", False, raising=False)
    ex._test_clicks = clicks
    return ex


# ── P-08 效果验证与重试 ─────────────────────────────────────────────


def test_click_xy_without_effect_unchanged_behavior(executor, monkeypatch):
    """无 expected_effect：行为与改造前一致（单次点击，无验证）"""
    cap = _FakeCapture([_canvas()])
    monkeypatch.setattr("deskpilot.perception.screenshot.ScreenCapture",
                        lambda: cap)
    action = Action(type=ActionType.CLICK_XY, target="X", params={"xy": [100, 100]})
    result = executor.execute(action, hwnd=1)
    assert result.success and result.method_used == "click_xy"
    assert executor._test_clicks == [(100, 100)]


def test_click_xy_effect_region_changed_pass(executor, monkeypatch):
    """点击后区域变化 → 验证通过（含点击前基线截图共 3 帧）"""
    before = _canvas()
    after = _canvas(fill_block=(300, 300))
    cap = _FakeCapture([before, after])
    monkeypatch.setattr("deskpilot.perception.screenshot.ScreenCapture",
                        lambda: cap)
    action = Action(type=ActionType.CLICK_XY, target="X",
                    params={"xy": [100, 100]},
                    expected_effect={"type": "region_changed",
                                     "bbox": [290, 290, 70, 60]})
    result = executor.execute(action, hwnd=1)
    assert result.success


def test_click_xy_effect_unchanged_retries_then_fails(executor, monkeypatch):
    """点击后区域无变化 → 重试到上限后失败（P-08 消灭静默落空）"""
    shot = _canvas()
    cap = _FakeCapture([shot] * 12)
    monkeypatch.setattr("deskpilot.perception.screenshot.ScreenCapture",
                        lambda: cap)
    action = Action(type=ActionType.CLICK_XY, target="X",
                    params={"xy": [100, 100]},
                    expected_effect={"type": "region_changed",
                                     "bbox": [290, 290, 70, 60]})
    result = executor.execute(action, hwnd=1)
    assert result.success is False
    assert "效果验证" in (result.error or "")
    assert len(executor._test_clicks) == 3  # 1 次 + 2 次重试


def test_click_xy_effect_content_present(executor, monkeypatch):
    before = _canvas()
    after = _canvas(draw_icon_at=(300, 300))
    cap = _FakeCapture([before, after])
    monkeypatch.setattr("deskpilot.perception.screenshot.ScreenCapture",
                        lambda: cap)
    action = Action(type=ActionType.CLICK_XY, target="X",
                    params={"xy": [100, 100]},
                    expected_effect={"type": "content_present",
                                     "bbox": [290, 290, 60, 60]})
    assert executor.execute(action, hwnd=1).success


# ── P-07 锚点前置 relocate 接线 ─────────────────────────────────────


def test_click_xy_relocates_drifted_anchor(executor, monkeypatch):
    """锚点漂移 + 携带签名 → 点击坐标自动修正（方法名标记 relocated）"""
    from deskpilot.perception.pixel_locator import compute_signature

    ref_img = Image.new("RGB", (800, 600), (17, 17, 17))
    d = ImageDraw.Draw(ref_img)
    d.rectangle([300, 300, 348, 348], outline=(230, 230, 230), width=3)
    d.rectangle([308, 308, 340, 340], outline=(120, 200, 240), width=2)
    d.line([304, 344, 344, 304], fill=(240, 160, 60), width=3)
    sig = compute_signature(ref_img, (296, 296, 56, 56))

    # 运行时画面：图标右移 24px
    drifted = Image.new("RGB", (800, 600), (17, 17, 17))
    dd = ImageDraw.Draw(drifted)
    dd.rectangle([324, 300, 372, 348], outline=(230, 230, 230), width=3)
    dd.rectangle([332, 308, 364, 340], outline=(120, 200, 240), width=2)
    dd.line([328, 344, 368, 304], fill=(240, 160, 60), width=3)

    cap = _FakeCapture([_png(drifted)])
    monkeypatch.setattr("deskpilot.perception.screenshot.ScreenCapture",
                        lambda: cap)
    action = Action(type=ActionType.CLICK_XY, target="X",
                    params={"xy": [324, 324],  # 旧锚点中心
                            "anchor_bbox": [296, 296, 56, 56],
                            "anchor_signature": sig})
    result = executor.execute(action, hwnd=1)
    assert result.success
    assert result.method_used == "click_xy_relocated"
    cx, cy = executor._test_clicks[0]
    assert abs(cx - 348) <= 14 and abs(cy - 324) <= 14  # 修正后中心


# ── P-11 operator 页上下文预检 ──────────────────────────────────────


def _ptrade_profile_with_tabs():
    p = SoftwareProfile(app_name="PTrade", process_name="PTrade.exe",
                        vision_calibrated=True)
    for i, name in enumerate(["研究标签页", "回测标签页"]):
        p.interactive_elements.append(UIAElement(
            name=name, control_type="TabItem",
            bounding_rect=(57 + i * 81, 37, 80, 32), source="vision",
            confidence=0.9))
    p.interactive_elements.append(UIAElement(
        name="研究页-新建文本文件", control_type="Button",
        bounding_rect=(535, 395, 132, 130), source="vision", confidence=0.8,
        page_context="研究页"))
    return p


async def test_precheck_inserts_nav_when_wrong_page(monkeypatch):
    op = OperatorAgent()
    op.use_profile(_ptrade_profile_with_tabs())
    monkeypatch.setattr(OperatorAgent, "_active_tab_name",
                        staticmethod(lambda hwnd, profile=None: "回测标签页"))
    from deskpilot.models import Task

    action = Action(type=ActionType.CLICK_XY, target="研究页-新建文本文件",
                    params={"xy": [601, 460], "page_context": "研究页"})
    nav = await op._precheck_page(action, Task(id="t", description="d",
                                               target_window=1))
    assert nav is not None
    assert nav.type == ActionType.CLICK_XY
    assert nav.target == "研究标签页"
    assert nav.params["xy"] == (57 + 40, 37 + 16)


async def test_precheck_noop_on_correct_page(monkeypatch):
    op = OperatorAgent()
    op.use_profile(_ptrade_profile_with_tabs())
    monkeypatch.setattr(OperatorAgent, "_active_tab_name",
                        staticmethod(lambda hwnd, profile=None: "研究标签页"))
    from deskpilot.models import Task

    action = Action(type=ActionType.CLICK_XY, target="X",
                    params={"xy": [1, 1], "page_context": "研究页"})
    nav = await op._precheck_page(action, Task(id="t", description="d"))
    assert nav is None


async def test_precheck_noop_on_unknown_active_tab(monkeypatch):
    """选中名为匿名类名/查不到 → 不可知不阻断（安全降级）"""
    op = OperatorAgent()
    op.use_profile(_ptrade_profile_with_tabs())
    monkeypatch.setattr(OperatorAgent, "_active_tab_name",
                        staticmethod(lambda hwnd, profile=None: "Yunji.PTrade.Core.LazyPlugin"))
    from deskpilot.models import Task

    action = Action(type=ActionType.CLICK_XY, target="X",
                    params={"xy": [1, 1], "page_context": "研究页"})
    assert await op._precheck_page(action, Task(id="t", description="d")) is None


async def test_precheck_noop_without_page_context():
    op = OperatorAgent()
    op.use_profile(_ptrade_profile_with_tabs())
    from deskpilot.models import Task

    action = Action(type=ActionType.CLICK_XY, target="X", params={"xy": [1, 1]})
    assert await op._precheck_page(action, Task(id="t", description="d")) is None
