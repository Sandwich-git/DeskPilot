"""单测：探查双通道视觉补全（docs/16 §2.3；A 轨 OmniParser 真并行 / B 轨宿主信号）。

覆盖：融合三态（uia/fused/vision）、fused 名称补全、OmniParser 响应解析、
稀疏触发/高覆盖不触发/开关关闭/A 轨失败回退/B 轨信号、
vision_calibrated 不被探查期误置位。
"""
from __future__ import annotations

from deskpilot.agents.inspector import LOW_UIA_COVERAGE_THRESHOLD, InspectorAgent
from deskpilot.perception.element_fusion import ElementFusion
from deskpilot.perception.omni_client import OmniParserClient
from deskpilot.perception.uia_scanner import UIAFocusScanner
from deskpilot.perception.vision_filler import VisionBlindFiller
from deskpilot.profile.models import UIAElement

# ── ElementFusion 三态融合 ──────────────────────────────────────────


def _el(name, rect, source="uia", auto_id=None, control_type="Button"):
    return UIAElement(name=name, control_type=control_type, automation_id=auto_id,
                      bounding_rect=rect, source=source)


def test_fusion_vision_only_kept_with_confidence():
    merged = ElementFusion().merge(
        [_el("按钮A", (0, 0, 50, 20))],
        [_el("发送", (200, 300, 60, 30), source="vision", control_type="Button")])
    assert len(merged) == 2
    ve = next(e for e in merged if e.name == "发送")
    assert ve.source == "vision" and ve.confidence == 0.8
    assert ve.semantic_tag == "vision/发送"


def test_fusion_fused_name_backfill():
    # UIA 无名骨架控件 + 视觉给出名称 → fused 语义补全
    uia = _el(None, (100, 100, 80, 30), auto_id="ghost")
    vision = _el("混合模式", (102, 101, 79, 29), source="vision")
    merged = ElementFusion().merge([uia], [vision])
    assert len(merged) == 1                     # IoU 命中不新增
    assert merged[0].source == "fused"
    assert merged[0].name == "混合模式"
    assert merged[0].semantic_tag == "vision/混合模式"
    assert merged[0].automation_id == "ghost"   # UIA 语义主体保留


def test_fusion_named_uia_stays_uia():
    uia = _el("保存", (10, 10, 50, 20))
    vision = _el("Save", (10, 10, 50, 20), source="vision")
    merged = ElementFusion().merge([uia], [vision])
    assert len(merged) == 1 and merged[0].source == "uia"


# ── OmniParser 响应解析 ────────────────────────────────────────────


def test_omni_to_elements_box_2d_xyxy():
    els = OmniParserClient._to_elements({"boxes": [
        {"box_2d": [100, 50, 130, 150], "label": "确定", "type": "Button"},
        {"bbox": [200, 10, 60, 25], "label": "取消"},
        {"bbox": [0, 0, 0, 0]},                 # 零尺寸过滤
    ]})
    assert len(els) == 2
    assert els[0].bounding_rect == (50, 100, 100, 30)   # [y1,x1,y2,x2] → xywh
    assert els[1].bounding_rect == (200, 10, 60, 25)
    assert all(e.source == "vision" and e.confidence == 0.8 for e in els)


async def test_vision_filler_empty_screenshot():
    assert await VisionBlindFiller().fill_blind_spots(b"", []) == []


# ── Inspector 双通道编排 ───────────────────────────────────────────


class _Rect:
    def __init__(self, left, top, right, bottom):
        self.left, self.top, self.right, self.bottom = left, top, right, bottom


class _MockControl:
    def __init__(self, ctype, name="", auto_id="", children=None, rect=(0, 0, 10, 10)):
        self.ControlTypeName = ctype + "Control"
        self.Name = name
        self.AutomationId = auto_id
        self.ClassName = ""
        self.IsEnabled = True
        self.AcceleratorKey = ""
        self.HelpText = ""
        self.BoundingRectangle = _Rect(*rect)
        self._children = children or []

    def GetChildren(self):
        return self._children

    def GetPattern(self, pid):
        return None


def _sparse_tree(n=3):
    """n 个按钮的稀疏窗口（n < 30 触发视觉补全）。

    v1.3 密度判定口径：按钮分布在内容区（y≈300），避免外壳层布局
    干扰高覆盖用例的密度判定。
    """
    buttons = [_MockControl("Button", name=f"b{i}", auto_id=f"b{i}",
                            rect=(i * 20, 300 + (i % 5) * 40,
                                  i * 20 + 15, 315 + (i % 5) * 40))
               for i in range(n)]
    return _MockControl("Window", children=buttons)


class _FakeWM:
    def get_window_meta(self, hwnd):
        from types import SimpleNamespace
        return SimpleNamespace(process_name="fake.exe", title="假窗口", class_name="Fake")

    def get_client_rect(self, hwnd):
        return (0, 0, 800, 600)


class _MockFiller:
    """A 轨 mock：返回一个与 UIA 元素重叠（触发 fused）+ 一个独立 vision 元素"""

    def __init__(self, fail=False):
        self.fail = fail

    async def fill_blind_spots(self, screenshot, uia_elements):
        if self.fail:
            raise RuntimeError("sidecar 不可达")
        return [
            UIAElement(name="骨架按钮0", control_type="Button",
                       bounding_rect=(0, 0, 15, 15), source="vision"),
            UIAElement(name="自绘浮层按钮", control_type="Button",
                       bounding_rect=(400, 400, 60, 30), source="vision"),
        ]


def _patch_scan(monkeypatch, tree):
    monkeypatch.setattr(UIAFocusScanner, "_get_root_and_origin",
                        staticmethod(lambda hwnd: (tree, (0, 0))))
    monkeypatch.setattr(InspectorAgent, "_capture_screenshot",
                        staticmethod(lambda hwnd: _fake_shot(hwnd)))


async def _fake_shot(hwnd):
    return b"\x89PNG-fake"


async def test_dual_channel_track_a_fusion(monkeypatch):
    monkeypatch.setenv("DESKPILOT_OMNI_ENABLED", "true")
    _patch_scan(monkeypatch, _sparse_tree(1))  # 无名按钮 b0 位于 (0,0,15,15)
    insp = InspectorAgent(uia_scanner=UIAFocusScanner(), window_manager=_FakeWM(),
                          vision_filler=_MockFiller())
    profile = await insp.inspect(999999, app_name_hint="Fake")
    sources = {e.name: e.source for e in profile.interactive_elements}
    # 重叠元素被 fused 补名（UIA 元素名为 b0 非空 → 不触发补名，保持 uia）
    assert sources.get("自绘浮层按钮") == "vision"
    assert profile.vision_fallback_used is True
    assert profile.vision_calibrated is False       # 探查期绝不置位标定
    assert "补全" in profile.inspection_hint
    assert profile.uia_coverage == "low"            # 口径：纯 UIA 计数，不被视觉掩盖


async def test_dual_channel_track_a_failure_fallback(monkeypatch):
    monkeypatch.setenv("DESKPILOT_OMNI_ENABLED", "true")
    _patch_scan(monkeypatch, _sparse_tree(2))
    insp = InspectorAgent(uia_scanner=UIAFocusScanner(), window_manager=_FakeWM(),
                          vision_filler=_MockFiller(fail=True))
    profile = await insp.inspect(999999, app_name_hint="Fake")
    assert profile.vision_fallback_used is False    # A 轨失败静默降级
    assert len(profile.interactive_elements) == 2   # 纯 UIA 结果


async def test_dual_channel_track_b_host_signal(monkeypatch):
    # 默认 omni_enabled=False → B 轨发宿主标定信号
    _patch_scan(monkeypatch, _sparse_tree(2))
    insp = InspectorAgent(uia_scanner=UIAFocusScanner(), window_manager=_FakeWM())
    profile = await insp.inspect(999999, app_name_hint="Fake")
    assert profile.vision_fallback_used is False
    assert "deskpilot_calibrate" in profile.inspection_hint


async def test_dual_channel_disabled_by_switch(monkeypatch):
    monkeypatch.setenv("DESKPILOT_OMNI_ENABLED", "true")
    monkeypatch.setenv("DESKPILOT_INSPECT_VISION_FALLBACK", "false")
    _patch_scan(monkeypatch, _sparse_tree(2))
    insp = InspectorAgent(uia_scanner=UIAFocusScanner(), window_manager=_FakeWM(),
                          vision_filler=_MockFiller())
    profile = await insp.inspect(999999, app_name_hint="Fake")
    assert profile.vision_fallback_used is False
    assert len(profile.interactive_elements) == 2


async def test_high_coverage_no_vision_trigger(monkeypatch):
    monkeypatch.setenv("DESKPILOT_OMNI_ENABLED", "true")
    _patch_scan(monkeypatch, _sparse_tree(LOW_UIA_COVERAGE_THRESHOLD))
    insp = InspectorAgent(uia_scanner=UIAFocusScanner(), window_manager=_FakeWM(),
                          vision_filler=_MockFiller())
    profile = await insp.inspect(999999, app_name_hint="Fake")
    assert profile.uia_coverage == "high"
    assert profile.vision_fallback_used is False    # 高覆盖不触发，行为不变
    assert profile.inspection_hint == ""
