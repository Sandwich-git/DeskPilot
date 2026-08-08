"""active_tab 语义映射单测（v1.4 提速批次，O6）：IoU + 匿名 TabItem 映射。"""
from types import SimpleNamespace

from deskpilot.agents.operator import OperatorAgent
from deskpilot.perception.pixel_locator import iou
from deskpilot.profile.models import SoftwareProfile, UIAElement

# ── iou 纯函数 ─────────────────────────────────────────────────────


def test_iou_identical():
    assert iou((10, 10, 50, 30), (10, 10, 50, 30)) == 1.0


def test_iou_disjoint():
    assert iou((0, 0, 10, 10), (100, 100, 10, 10)) == 0.0


def test_iou_partial():
    v = iou((0, 0, 10, 10), (5, 0, 10, 10))
    assert 0.3 < v < 0.4  # 交集 50 / 并集 150


def test_iou_zero_area_safe():
    assert iou((0, 0, 0, 0), (0, 0, 10, 10)) == 0.0


# ── _map_tab_to_page：匿名 TabItem bbox → 页语义锚点 ──────────────


def _profile_with_tab_anchors():
    p = SoftwareProfile(app_name="PTrade", process_name="PTrade.exe",
                        vision_calibrated=True)
    for i, name in enumerate(["研究标签页", "回测标签页", "交易标签页"]):
        p.interactive_elements.append(UIAElement(
            name=name, control_type="TabItem",
            bounding_rect=(57 + i * 81, 37, 80, 32), source="vision",
            confidence=0.8))
    # 非 TabItem 锚点不应参与映射
    p.interactive_elements.append(UIAElement(
        name="研究页-新建文本文件", control_type="Button",
        bounding_rect=(57, 37, 80, 32), source="vision", confidence=0.8))
    return p


def test_map_tab_matches_anchor_by_iou(monkeypatch):
    monkeypatch.setattr("win32gui.ClientToScreen", lambda hwnd, pt: (0, 0))
    # 选中 Tab 屏幕坐标 = 回测标签页客户区坐标（窗口原点为 0）
    control = SimpleNamespace(BoundingRectangle=SimpleNamespace(
        left=138, top=37, right=218, bottom=69))
    name = OperatorAgent._map_tab_to_page(control, 1,
                                          _profile_with_tab_anchors())
    assert name == "回测标签页"


def test_map_tab_no_match_returns_empty(monkeypatch):
    monkeypatch.setattr("win32gui.ClientToScreen", lambda hwnd, pt: (0, 0))
    control = SimpleNamespace(BoundingRectangle=SimpleNamespace(
        left=900, top=500, right=980, bottom=532))  # 远离所有锚点
    assert OperatorAgent._map_tab_to_page(
        control, 1, _profile_with_tab_anchors()) == ""


def test_map_tab_window_origin_offset(monkeypatch):
    """窗口原点偏移换算：屏幕坐标 - 原点 = 客户区坐标"""
    monkeypatch.setattr("win32gui.ClientToScreen", lambda hwnd, pt: (100, 50))
    control = SimpleNamespace(BoundingRectangle=SimpleNamespace(
        left=100 + 57, top=50 + 37, right=100 + 137, bottom=50 + 69))
    name = OperatorAgent._map_tab_to_page(control, 1,
                                          _profile_with_tab_anchors())
    assert name == "研究标签页"
