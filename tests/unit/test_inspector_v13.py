"""inspector v1.3 探查可信单测（PTrade 整改批次：P-01/P-03/P-04/P-05）。

核心验收：PTrade 形态（28 元素全在外壳层）必须判 low 并提报 content_density
弱项与匿名标签页；经典布局（记事本形态）行为不变。
"""
import pytest

from deskpilot.agents.inspector import InspectorAgent
from deskpilot.profile.models import UIAElement


def _el(name, ct, x, y, w=40, h=20, tag=""):
    return UIAElement(name=name, control_type=ct, bounding_rect=(x, y, w, h),
                      semantic_tag=tag)


# ── P-01 内容区密度判定 ─────────────────────────────────────────────


def test_ptrade_shell_heavy_layout_low_density():
    """PTrade 形态：28 个元素全在顶栏/底栏带 → 内容区密度≈0"""
    els = []
    for i in range(14):
        els.append(_el(f"top{i}", "Button", 20 + i * 60, 10))      # 顶栏带
    for i in range(9):
        els.append(_el(f"tab{i}", "TabItem", 57 + i * 81, 37))     # 标签栏
    for i in range(5):
        els.append(_el(f"st{i}", "Button", 100 + i * 200, 1380))   # 状态栏带
    count, density = InspectorAgent.compute_content_density(els, (2576, 1408))
    assert count < 3
    assert density < 1.0


def test_rich_content_layout_high_density():
    """记事本/画图等经典形态：内容区元素充足 → 密度达标"""
    els = [_el(f"c{i}", "Button", 100 + (i % 6) * 120, 200 + (i // 6) * 90)
           for i in range(30)]
    count, density = InspectorAgent.compute_content_density(els, (1200, 900))
    assert count == 30
    assert density >= 1.0


def test_semantic_tag_content_region_counted():
    els = [_el("x", "Pane", 10, 10, tag="content/tool")]
    count, _ = InspectorAgent.compute_content_density(els, (1000, 800))
    assert count == 1


def test_toolbar_statusbar_tags_excluded():
    els = [_el("a", "Button", 10, 300, tag="toolbar/button"),
           _el("b", "Text", 10, 900, tag="statusbar/text")]
    count, _ = InspectorAgent.compute_content_density(els, (1000, 800))
    assert count == 0


def test_zero_window_size_fallback():
    els = [_el("c", "Button", 100, 300)]
    count, density = InspectorAgent.compute_content_density(els, (0, 0))
    assert count == 1 and density > 0


# ── P-04 completeness 维度分解 ──────────────────────────────────────


def test_breakdown_with_menubar():
    bd = InspectorAgent.compute_completeness_breakdown(10, 5, 30, 1.0,
                                                       has_menubar=True)
    assert bd["menu"] == 1.0 and bd["shortcut"] == 1.0
    assert bd["weighted"] == pytest.approx(1.0, abs=0.01)


def test_breakdown_no_menubar_renormalizes():
    """无菜单栏布局：menu 维标记 not_applicable（-1），权重归一不再机械失分"""
    bd = InspectorAgent.compute_completeness_breakdown(0, 5, 30, 1.0,
                                                       has_menubar=False)
    assert bd["menu"] == -1.0
    assert bd["weighted"] == pytest.approx(0.35 + 0.20 + 0.45, abs=0.01)


def test_breakdown_ptrade_shape_points_at_content():
    """PTrade 形态：content 维得分≈0，弱项可被提取"""
    bd = InspectorAgent.compute_completeness_breakdown(0, 0, 28, 0.0,
                                                       has_menubar=False)
    assert bd["content"] < 0.3
    assert bd["shortcut"] < 0.3


# ── P-03 匿名标签页识别 ─────────────────────────────────────────────


def test_anonymous_tabs_lazy_plugin_classnames():
    """PTrade 实测形态：5 个同名类名 TabItem → 全部提报"""
    els = [_el("Yunji.PTrade.Core.LazyPlugin", "TabItem", 57 + i * 81, 37)
           for i in range(5)]
    anon = InspectorAgent.detect_anonymous_tabs(els)
    assert len(anon) == 5
    assert anon[0]["index"] == 0 and anon[0]["bbox"] == [57, 37, 40, 20]


def test_anonymous_tabs_mixed_empty_and_classname():
    els = [_el("", "TabItem", 0, 0),
           _el("Some.Namespace.Plugin", "TabItem", 100, 0),
           _el("正常页", "TabItem", 200, 0)]
    anon = InspectorAgent.detect_anonymous_tabs(els)
    assert len(anon) == 2  # 空名 + 类名，正常页不提报


def test_named_tabs_not_anonymous():
    els = [_el("研究", "TabItem", 0, 0), _el("回测", "TabItem", 100, 0)]
    assert InspectorAgent.detect_anonymous_tabs(els) == []


def test_single_tab_not_reported():
    assert InspectorAgent.detect_anonymous_tabs(
        [_el("X.Y.Plugin", "TabItem", 0, 0)]) == []
