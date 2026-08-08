"""v1.5 坐标换算+感知融合+截图加速 单元测试（docs/17）。

覆盖能力项：
- P0: dHash 感知哈希快筛 (§3.1)
- P0: ratio 归一化比例坐标 (§3.2)
- P0: EffectSignalChain 多信号融合框架 (§3.3)
- P1: offset_from 锚点偏移 (§4.1)
- P1: render_tier 分类判定 (§render_tier)
- P1: UIA 树快照差异检测 (§4.2)
- P2: 基线指纹预计算 (§5.1)
- P2: 分块差异检测 (§5.2)
- P2: UIA 事件监听框架 (§5.3)
"""
from __future__ import annotations

from PIL import Image, ImageDraw

from deskpilot.agents.executor import ActionExecutor, EffectSignalChain
from deskpilot.perception.coord_mapper import (
    from_ratio,
    rect_from_ratio,
    rect_to_ratio,
    to_ratio,
)
from deskpilot.perception.pixel_locator import (
    DHASH_CHANGED,
    DHASH_NO_CHANGE,
    block_diff,
    compute_dhash,
    dhash_distance,
)
from deskpilot.perception.render_tier import (
    HYBRID,
    SELF_DRAWN,
    UIA_RICH,
    detect_render_tier,
    get_anchor_strategy,
    get_effect_signal_strategy,
    should_retier,
)
from deskpilot.perception.uia_differ import uia_tree_changed
from deskpilot.perception.uia_events import UIAEventCollector
from deskpilot.profile.learning import compact_step
from deskpilot.profile.models import (
    SoftwareProfile,
    UIAElement,
)

# ── 辅助：合成图像 ─────────────────────────────────────────────────

def _solid(w: int = 200, h: int = 200, color: tuple = (100, 100, 100)) -> Image.Image:
    return Image.new("RGB", (w, h), color)


def _solid_with_block(w: int = 200, h: int = 200, bg=(100, 100, 100),
                      block_xywh=(50, 50, 40, 40), block_color=(255, 0, 0)) -> Image.Image:
    img = _solid(w, h, bg)
    draw = ImageDraw.Draw(img)
    x, y, bw, bh = block_xywh
    draw.rectangle([x, y, x + bw, y + bh], fill=block_color)
    return img


def _to_png(img: Image.Image) -> bytes:
    import io
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


# ═══════════════════════════════════════════════════════════════════
# P0-§3.1: dHash 感知哈希快筛
# ═══════════════════════════════════════════════════════════════════

class TestDHash:
    def test_identical_images_zero_distance(self):
        """相同图像 → dHash 距离 0"""
        img = _solid()
        h1 = compute_dhash(img)
        h2 = compute_dhash(img)
        assert dhash_distance(h1, h2) == 0

    def test_one_pixel_change_small_distance(self):
        """改 1 像素 → 距离 ≤ 3"""
        img1 = _solid()
        img2 = _solid()
        img2.putpixel((10, 10), (255, 255, 255))
        d = dhash_distance(compute_dhash(img1), compute_dhash(img2))
        assert d <= 3

    def test_large_region_change_big_distance(self):
        """大面积变化 → 距离 ≥ DHASH_CHANGED"""
        img1 = _solid()
        img2 = _solid_with_block(block_xywh=(0, 0, 150, 150), block_color=(255, 255, 255))
        d = dhash_distance(compute_dhash(img1), compute_dhash(img2))
        assert d >= DHASH_CHANGED

    def test_threshold_boundaries(self):
        """阈值常量合理性"""
        assert DHASH_NO_CHANGE < DHASH_CHANGED
        assert DHASH_NO_CHANGE == 4
        assert DHASH_CHANGED == 12

    def test_dhash_deterministic(self):
        """dHash 确定性：同一图像多次计算结果一致"""
        img = _solid_with_block()
        results = {compute_dhash(img) for _ in range(5)}
        assert len(results) == 1

    def test_dhash_png_bytes(self):
        """dHash 支持 PNG bytes 输入"""
        img = _solid()
        png = _to_png(img)
        h = compute_dhash(png)
        assert isinstance(h, int)
        assert h >= 0


# ═══════════════════════════════════════════════════════════════════
# P0-§3.2: ratio 归一化比例坐标
# ═══════════════════════════════════════════════════════════════════

class TestRatioCoord:
    def test_to_ratio_and_back(self):
        """to_ratio → from_ratio 往返一致"""
        cal = (1920, 1080)
        xy = (960, 540)
        ratio = to_ratio(xy, cal)
        assert abs(ratio[0] - 0.5) < 0.001
        assert abs(ratio[1] - 0.5) < 0.001
        back = from_ratio(ratio, cal)
        assert back == xy

    def test_from_ratio_different_size(self):
        """不同窗口尺寸下 ratio 换算"""
        ratio = (0.5, 0.5)
        assert from_ratio(ratio, (1000, 800)) == (500, 400)
        assert from_ratio(ratio, (2560, 1440)) == (1280, 720)

    def test_rect_ratio_roundtrip(self):
        """rect_to_ratio → rect_from_ratio 往返"""
        cal = (1920, 1080)
        bbox = (100, 200, 300, 400)
        ratio_bbox = rect_to_ratio(bbox, cal)
        back = rect_from_ratio(ratio_bbox, cal)
        # 允许 1px 舍入误差
        for a, b in zip(bbox, back):
            assert abs(a - b) <= 1

    def test_zero_size_safety(self):
        """零尺寸不崩溃"""
        assert to_ratio((100, 200), (0, 0)) == (0.0, 0.0)
        assert rect_to_ratio((10, 20, 30, 40), (0, 0)) == (0.0, 0.0, 0.0, 0.0)


# ═══════════════════════════════════════════════════════════════════
# P0-§3.3: EffectSignalChain
# ═══════════════════════════════════════════════════════════════════

class TestEffectSignalChain:
    def test_priority_order(self):
        """信号链按优先级排序"""
        chain = EffectSignalChain()
        order = []
        chain.register("low", lambda *a, **kw: None, priority=100)
        chain.register("high", lambda *a, **kw: (order.append("high"), True)[1], priority=10)
        chain.register("mid", lambda *a, **kw: (order.append("mid"), True)[1], priority=50)
        result = chain.evaluate(1, {}, {})
        assert result is True
        assert order == ["high"]  # 高优先级返回 True 后不再调低优先级

    def test_all_none_returns_none(self):
        """所有信号源返回 None → evaluate 返回 None"""
        chain = EffectSignalChain()
        chain.register("a", lambda *a, **kw: None)
        chain.register("b", lambda *a, **kw: None)
        assert chain.evaluate(1, {}, {}) is None

    def test_exception_skipped(self):
        """信号源异常不影响后续信号"""
        chain = EffectSignalChain()
        chain.register("bad", lambda *a, **kw: (_ for _ in ()).throw(ValueError("x")), priority=10)
        chain.register("good", lambda *a, **kw: True, priority=20)
        assert chain.evaluate(1, {}, {}) is True

    def test_false_short_circuit(self):
        """信号源返回 False 短路"""
        chain = EffectSignalChain()
        chain.register("false_sig", lambda *a, **kw: False, priority=10)
        chain.register("true_sig", lambda *a, **kw: True, priority=20)
        assert chain.evaluate(1, {}, {}) is False


# ═══════════════════════════════════════════════════════════════════
# P1-§4.1: offset_from 锚点偏移
# ═══════════════════════════════════════════════════════════════════

class TestOffsetFrom:
    def test_compact_step_preserves_offset(self):
        """compact_step 保留 offset_from"""
        step = {"type": "click_xy", "params": {"xy": [100, 200]},
                "offset_from": {"ref": "toolbar", "dx": 10, "dy": 20}}
        result = compact_step(step)
        assert result["params"].get("offset_from") == {"ref": "toolbar", "dx": 10, "dy": 20}

    def test_compact_step_adds_ratio(self):
        """compact_step 带 calibration_size 时自动计算 ratio_xy"""
        step = {"type": "click_xy", "params": {"xy": [960, 540]}}
        result = compact_step(step, calibration_size=(1920, 1080))
        assert "ratio_xy" in result["params"]
        assert abs(result["params"]["ratio_xy"][0] - 0.5) < 0.001


# ═══════════════════════════════════════════════════════════════════
# P1: render_tier 分类判定
# ═══════════════════════════════════════════════════════════════════

class TestRenderTier:
    def _profile(self, uia_coverage="high", n_elements=30, vision_calibrated=False):
        elems = [UIAElement(name=f"e{i}") for i in range(n_elements)]
        return SoftwareProfile(
            app_name="test",
            uia_coverage=uia_coverage,
            interactive_elements=elems,
            vision_calibrated=vision_calibrated,
        )

    def test_uia_rich(self):
        """UIA 丰富 → uia_rich"""
        p = self._profile(uia_coverage="high", n_elements=30)
        assert detect_render_tier(p) == UIA_RICH

    def test_self_drawn(self):
        """纯自绘 → self_drawn"""
        p = self._profile(uia_coverage="low", n_elements=5, vision_calibrated=True)
        assert detect_render_tier(p) == SELF_DRAWN

    def test_hybrid(self):
        """混合 → hybrid"""
        p = self._profile(uia_coverage="low", n_elements=5, vision_calibrated=False)
        assert detect_render_tier(p) == HYBRID

    def test_anchor_strategy(self):
        """不同 tier 对应不同锚点策略"""
        assert get_anchor_strategy(UIA_RICH) == "uia_first"
        assert get_anchor_strategy(SELF_DRAWN) == "vision_first"
        assert get_anchor_strategy(HYBRID) == "mixed"

    def test_effect_signal_strategy(self):
        """不同 tier 对应不同效果验证策略"""
        assert get_effect_signal_strategy(UIA_RICH) == "uia_then_screenshot"
        assert get_effect_signal_strategy(SELF_DRAWN) == "dhash_then_screenshot"
        assert get_effect_signal_strategy(HYBRID) == "uia_then_dhash"

    def test_should_retier(self):
        """元素变化 >20% 触发重判定"""
        p = self._profile(n_elements=10)
        assert should_retier(p, 13) is True   # 30% 变化
        assert should_retier(p, 11) is False  # 10% 变化
        assert should_retier(p, 0) is True    # 空列表


# ═══════════════════════════════════════════════════════════════════
# P1-§4.2: UIA 树快照差异检测
# ═══════════════════════════════════════════════════════════════════

class TestUIADiffer:
    def test_no_change(self):
        """相同快照 → 无变化"""
        snap = frozenset([("btn", "Button", 0), ("edit", "Edit", 3)])
        result = uia_tree_changed(snap, snap)
        assert result["changed"] is False

    def test_element_added(self):
        """新增元素 → 有变化"""
        pre = frozenset([("btn", "Button", 0)])
        post = frozenset([("btn", "Button", 0), ("edit", "Edit", 3)])
        result = uia_tree_changed(pre, post)
        assert result["changed"] is True
        assert result["added"] == 1

    def test_element_removed(self):
        """删除元素 → 有变化"""
        pre = frozenset([("btn", "Button", 0), ("edit", "Edit", 3)])
        post = frozenset([("btn", "Button", 0)])
        result = uia_tree_changed(pre, post)
        assert result["changed"] is True
        assert result["removed"] == 1

    def test_empty_snapshots(self):
        """空快照 → 不崩溃"""
        result = uia_tree_changed(frozenset(), frozenset())
        assert result["changed"] is False


# ═══════════════════════════════════════════════════════════════════
# P2-§5.1: 基线指纹预计算
# ═══════════════════════════════════════════════════════════════════

class TestBaselineFingerprint:
    def test_match_baseline(self):
        """基线匹配：相同 dHash → 命中"""
        executor = ActionExecutor()
        profile = SoftwareProfile(
            app_name="test",
            state_fingerprints={
                "startup_page": {"dhash": 12345},
            },
        )
        assert executor._match_baseline(profile, 12345) == "startup_page"

    def test_no_match(self):
        """基线不匹配 → 返回 None"""
        executor = ActionExecutor()
        profile = SoftwareProfile(
            app_name="test",
            state_fingerprints={
                "startup_page": {"dhash": 12345},
            },
        )
        assert executor._match_baseline(profile, 99999) is None

    def test_empty_fingerprints(self):
        """无基线 → 返回 None"""
        executor = ActionExecutor()
        profile = SoftwareProfile(app_name="test")
        assert executor._match_baseline(profile, 12345) is None


# ═══════════════════════════════════════════════════════════════════
# P2-§5.2: 分块差异检测
# ═══════════════════════════════════════════════════════════════════

class TestBlockDiff:
    def test_identical_no_blocks(self):
        """相同图像 → 无变化块"""
        img = _solid()
        blocks = block_diff(img, img)
        assert len(blocks) == 0

    def test_injected_change_detected(self):
        """注入变化块 → 检出"""
        img1 = _solid()
        img2 = _solid_with_block(block_xywh=(20, 20, 100, 100), block_color=(255, 0, 0))
        blocks = block_diff(img1, img2, block_size=32, lum_thresh=10)
        assert len(blocks) > 0

    def test_different_images(self):
        """完全不同图像 → 大量变化块"""
        img1 = _solid(color=(0, 0, 0))
        img2 = _solid(color=(255, 255, 255))
        blocks = block_diff(img1, img2, block_size=32)
        assert len(blocks) > 5


# ═══════════════════════════════════════════════════════════════════
# P2-§5.3: UIA 事件监听框架
# ═══════════════════════════════════════════════════════════════════

class TestUIAEvents:
    def test_collector_lifecycle(self):
        """UIAEventCollector 生命周期"""
        collector = UIAEventCollector()
        assert not collector.is_running
        # start 在无 uiautomation 环境不崩溃
        collector.start(0, ["StructureChanged"], duration_s=1.0)
        events = collector.collect()
        assert isinstance(events, list)
        collector.stop()
        assert not collector.is_running

    def test_collector_empty_events(self):
        """无事件时返回空列表"""
        collector = UIAEventCollector()
        assert collector.collect() == []

    def test_elapsed_zero_when_not_running(self):
        """未运行时 elapsed 为 0"""
        collector = UIAEventCollector()
        assert collector.elapsed == 0.0


# ═══════════════════════════════════════════════════════════════════
# Profile 模型扩展
# ═══════════════════════════════════════════════════════════════════

class TestProfileV15:
    def test_render_tier_default_empty(self):
        """render_tier 默认空串"""
        p = SoftwareProfile(app_name="test")
        assert p.render_tier == ""

    def test_state_fingerprints_default_empty(self):
        """state_fingerprints 默认空 dict"""
        p = SoftwareProfile(app_name="test")
        assert p.state_fingerprints == {}

    def test_uia_element_ratio_rect(self):
        """UIAElement ratio_rect 可选"""
        el = UIAElement(name="test")
        assert el.ratio_rect is None
        el.ratio_rect = [0.1, 0.2, 0.3, 0.4]
        assert el.ratio_rect == [0.1, 0.2, 0.3, 0.4]

    def test_uia_element_offset_from(self):
        """UIAElement offset_from 可选"""
        el = UIAElement(name="test")
        assert el.offset_from is None
        el.offset_from = {"ref": "toolbar", "dx": 10, "dy": 20}
        assert el.offset_from["ref"] == "toolbar"
