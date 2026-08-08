"""单测：探测问题修复批次（容器回传/滚动描述符/设值域/区域谱系标注/
自适应限额/真实DPI/ProfileMerger/语义标注）。"""
from __future__ import annotations

import pytest

from deskpilot.agents.inspector import InspectorAgent
from deskpilot.perception.uia_scanner import UIAFocusScanner
from deskpilot.profile.merger import apply_annotations, merge_profiles
from deskpilot.profile.models import (
    DragDescriptor,
    ScrollDescriptor,
    Shortcut,
    SoftwareProfile,
    UIAElement,
)
from deskpilot.profile.shard_models import ProfileShard
from deskpilot.profile.sharding import ShardedProfileStore, migrate_to_shards
from deskpilot.profile.store import SoftwareProfileStore

# ── mock 控件（duck typing，不依赖真实 UIA）─────────────────────────


class _Rect:
    def __init__(self, left, top, right, bottom):
        self.left, self.top, self.right, self.bottom = left, top, right, bottom


class _RangeValuePattern:
    Min, Max, Value, SmallChange, IsReadOnly = 0.0, 100.0, 50.0, 1.0, False


class _ScrollPattern:
    VerticallyScrollable, HorizontallyScrollable = True, False


class MockControl:
    def __init__(self, ctype, name="", auto_id="", children=None, patterns=None,
                 rect=(0, 0, 10, 10)):
        self.ControlTypeName = ctype + "Control"
        self.Name = name
        self.AutomationId = auto_id
        self.ClassName = ""
        self.IsEnabled = True
        self.AcceleratorKey = ""
        self.HelpText = ""
        self.BoundingRectangle = _Rect(*rect)
        self._children = children or []
        self._patterns = patterns or {}

    def GetChildren(self):
        return self._children

    def GetPattern(self, pid):
        return self._patterns.get(pid)


def _tree():
    """root → ToolBar/Button + List(滚动容器) + Slider(RangeValue)"""
    button = MockControl("Button", name="放大", auto_id="btn_zoom", rect=(10, 5, 30, 15))
    toolbar = MockControl("ToolBar", children=[button])
    list_box = MockControl("List", auto_id="lst",
                           patterns={10004: _ScrollPattern()}, rect=(0, 100, 200, 400))
    slider = MockControl("Slider", name="不透明度", auto_id="sld",
                         patterns={10003: _RangeValuePattern()}, rect=(0, 50, 100, 60))
    return MockControl("Window", children=[toolbar, list_box, slider])


@pytest.fixture
def scanner():
    return UIAFocusScanner()


def _patch_root(monkeypatch, scanner, root):
    monkeypatch.setattr(UIAFocusScanner, "_get_root_and_origin",
                        staticmethod(lambda hwnd: (root, (0, 0))))


# ── 扫描器：容器回传 / 滚动方向 / 设值域 / 谱系标注 ────────────────


async def test_scan_with_meta_returns_containers(monkeypatch, scanner):
    _patch_root(monkeypatch, scanner, _tree())
    elements, containers = await scanner.scan_with_meta(1)
    assert len(containers) == 1
    assert containers[0]["automation_id"] == "lst"
    assert containers[0]["has_scroll"] is True
    assert containers[0]["directions"] == ["vertical"]


async def test_scan_backward_compat_returns_elements_only(monkeypatch, scanner):
    _patch_root(monkeypatch, scanner, _tree())
    elements = await scanner.scan(1)
    assert all(isinstance(e, UIAElement) for e in elements)


async def test_region_lineage_semantic_tag(monkeypatch, scanner):
    # ToolBar 祖先 → 子按钮预标注 "toolbar/Button"
    _patch_root(monkeypatch, scanner, _tree())
    elements, _ = await scanner.scan_with_meta(1)
    btn = next(e for e in elements if e.automation_id == "btn_zoom")
    assert btn.semantic_tag == "toolbar/Button"


async def test_value_capability_range_value(monkeypatch, scanner):
    _patch_root(monkeypatch, scanner, _tree())
    elements, _ = await scanner.scan_with_meta(1)
    sld = next(e for e in elements if e.automation_id == "sld")
    assert sld.value_capability is not None
    assert sld.value_capability.pattern == "RangeValue"
    assert sld.value_capability.min_value == 0.0
    assert sld.value_capability.max_value == 100.0
    assert sld.value_capability.current_value == 50.0
    assert sld.value_capability.is_read_only is False


async def test_adapt_limits_on_truncation(monkeypatch):
    scanner = UIAFocusScanner(max_elements=200)
    # 250 个按钮触顶（cap=200）→ 自动降限到 100（下限不击穿）
    buttons = [MockControl("Button", name=f"b{i}", auto_id=f"b{i}", rect=(i, 0, i + 5, 5))
               for i in range(250)]
    _patch_root(monkeypatch, scanner, MockControl("Window", children=buttons))
    elements, _ = await scanner.scan_with_meta(1)
    assert len(elements) == 200
    assert scanner.max_elements == 100


def test_adapt_limits_floor():
    scanner = UIAFocusScanner(max_elements=100)
    scanner.adapt_limits()
    assert scanner.max_elements == 100  # 不击穿下限


# ── 探查器：树优先聚类 / DPI 兜底 ──────────────────────────────────


class _FakeWM:
    def get_window_meta(self, hwnd):
        from types import SimpleNamespace
        return SimpleNamespace(process_name="fake.exe", title="假窗口", class_name="Fake")

    def get_client_rect(self, hwnd):
        return (0, 0, 800, 600)


def test_cluster_regions_tree_first():
    insp = InspectorAgent(window_manager=_FakeWM())
    els = [
        # 树标注 toolbar → 即便 Y 比例落在 content 区也归 toolbar（修复比例误判）
        UIAElement(name="b1", control_type="Button", automation_id="a1",
                   bounding_rect=(10, 300, 20, 20), semantic_tag="toolbar/Button"),
        UIAElement(name="c1", control_type="Edit", automation_id="a2",
                   bounding_rect=(10, 300, 20, 20)),
    ]
    regions = insp._cluster_regions(els, 0)
    assert "a1" in regions["toolbar"].elements
    assert "a2" in regions["content"].elements


def test_detect_dpi_fallback():
    dpi = InspectorAgent._detect_dpi(999999)
    assert dpi >= 96  # 真实窗口不存在 → GetDpiForWindow/GetDeviceCaps 兜底


async def test_inspect_fills_new_fields(monkeypatch):
    # 全链路（mock 扫描器）：容器/滚动描述符/语义标签/标定指引落位
    scanner = UIAFocusScanner()
    _patch_root(monkeypatch, scanner, _tree())
    insp = InspectorAgent(uia_scanner=scanner, window_manager=_FakeWM())
    profile = await insp.inspect(999999, app_name_hint="Fake")
    assert len(profile.virtualized_containers) == 1
    assert profile.virtualized_containers[0].has_scroll
    assert len(profile.scroll_descriptors) == 1
    assert profile.scroll_descriptors[0].directions == ["vertical"]
    assert "toolbar" in profile.semantic_tags
    # 元素 <10 → 低覆盖标定指引
    assert profile.uia_coverage == "low"
    assert "deskpilot_calibrate" in profile.inspection_hint


# ── ProfileMerger ──────────────────────────────────────────────────


def _old_profile():
    return SoftwareProfile(
        app_name="X",
        known_shortcuts=[
            Shortcut(key="Ctrl+F", action="查找", source="learned",
                     success_count=3, fail_count=0),
            Shortcut(key="Ctrl+9", action="旧经验键", source="candidate"),
        ],
        interactive_elements=[
            UIAElement(name="视觉按钮", control_type="Button", automation_id="v1",
                       source="vision"),
            UIAElement(name="标注元素", control_type="Button", automation_id="t1",
                       semantic_tag="图层面板/混合模式"),
        ],
        drag_descriptors=[DragDescriptor(name="图层下移", source="learned")],
        scroll_descriptors=[ScrollDescriptor(container_name="列表", automation_id="lst",
                                             content_kind="图层列表")],
        vision_calibrated=True,
        semantic_tags=["layers"],
    )


def _new_profile():
    return SoftwareProfile(
        app_name="X",
        known_shortcuts=[Shortcut(key="Ctrl+F", action="查找")],
        interactive_elements=[
            UIAElement(name="标注元素", control_type="Button", automation_id="t1",
                       semantic_tag="toolbar/Button"),
        ],
        scroll_descriptors=[ScrollDescriptor(container_name="列表", automation_id="lst")],
        semantic_tags=["toolbar"],
    )


def test_merge_preserves_experience_assets():
    merged = merge_profiles(_old_profile(), _new_profile())
    keys = {sc.key: sc for sc in merged.known_shortcuts}
    # 同键经验继承
    assert keys["Ctrl+F"].source == "learned"
    assert keys["Ctrl+F"].success_count == 3
    # 新探查无该键 → 经验条目保留
    assert keys["Ctrl+9"].source == "candidate"
    # vision 元素保留（新探查无同键）
    assert any(el.automation_id == "v1" and el.source == "vision"
               for el in merged.interactive_elements)
    # 旧语义标注优先于新规则标注
    t1 = next(el for el in merged.interactive_elements if el.automation_id == "t1")
    assert t1.semantic_tag == "图层面板/混合模式"
    # 拖拽经验全保留
    assert merged.drag_descriptors and merged.drag_descriptors[0].source == "learned"
    # 滚动同容器：content_kind 合并
    assert merged.scroll_descriptors[0].content_kind == "图层列表"
    # 标定标记继承 + 语义标签并集
    assert merged.vision_calibrated
    assert set(merged.semantic_tags) == {"layers", "toolbar"}


def test_merge_first_inspection_passthrough():
    new = _new_profile()
    assert merge_profiles(None, new) is new


def test_apply_annotations_by_id_and_name():
    p = _new_profile()
    hit = apply_annotations(p, {"t1": "图层面板/混合模式", "不存在": "x/y"})
    assert hit == 1
    assert p.interactive_elements[0].semantic_tag == "图层面板/混合模式"
    assert "图层面板" in p.semantic_tags


def test_apply_annotations_on_shard_model():
    shard = ProfileShard(shard_id="s", interactive_elements=[
        UIAElement(name="e", control_type="Button", automation_id="a")])
    assert apply_annotations(shard, {"a": "域/元素"}) == 1
    assert shard.interactive_elements[0].semantic_tag == "域/元素"


# ── 分片型标注回写 ─────────────────────────────────────────────────


async def test_sharded_apply_annotations(tmp_path):
    legacy = SoftwareProfileStore(cache_dir=str(tmp_path), ttl_seconds=3600)
    sharded = ShardedProfileStore(cache_dir=str(tmp_path), ttl_seconds=3600)
    profile = SoftwareProfile(
        app_name="Anno",
        interactive_elements=[UIAElement(name="图层", control_type="ListItem",
                                         automation_id="lyr",
                                         semantic_tag="layers/面板")],
        menu_structure=[],
    )
    await legacy.save(profile)
    await migrate_to_shards("Anno", legacy_store=legacy, sharded_store=sharded)
    hit = await sharded.apply_annotations("Anno", {"lyr": "图层面板/图层列表"})
    assert hit == 1
    # 回写后检索按新标签可命中
    result = await sharded.build_llm_context("Anno", "图层面板操作", 2000)
    assert result["shard_ids"]
