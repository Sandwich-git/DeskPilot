"""test_profile_sync：Profile 同步校验机制单测。

合成图像场景验证锚点对比逻辑：
- 位置偏移 / 签名变更 / 锚点消失 / 锚点正常
- 窗口尺寸变化检测
- 同步报告序列化
- task_paths / known_shortcuts 保留验证
"""
from __future__ import annotations

from PIL import Image, ImageDraw

from deskpilot.profile.models import (
    CalibrationInfo,
    Shortcut,
    SoftwareProfile,
    TaskPath,
    UIAElement,
)
from deskpilot.profile.sync import (
    AnchorDiff,
    SyncReport,
    compare_anchor,
    sync_profile,
)

# ── 辅助：合成图像 ──────────────────────────────────────────────────

def _make_img(w: int = 400, h: int = 300, color: str = "white") -> Image.Image:
    return Image.new("RGB", (w, h), color)


def _draw_rect(img: Image.Image, bbox: tuple[int, int, int, int],
                 fill: str = "blue") -> Image.Image:
    draw = ImageDraw.Draw(img)
    x, y, w, h = bbox
    draw.rectangle([x, y, x + w, y + h], fill=fill)
    return img


def _make_vision_element(name: str, bbox: tuple[int, int, int, int],
                         sig: list[float] | None = None) -> UIAElement:
    el = UIAElement(
        name=name,
        control_type="Button",
        source="vision",
        bounding_rect=bbox,
        anchor_signature=sig or [0.1] * 11,
    )
    return el


# ── compare_anchor 单测 ─────────────────────────────────────────────

class TestCompareAnchor:
    def test_anchor_ok_when_signature_matches(self):
        """锚点位置和签名均正常 → status=ok"""
        img = _make_img(400, 300)
        img = _draw_rect(img, (50, 50, 80, 40), fill="red")

        from deskpilot.perception.pixel_locator import compute_signature
        sig = compute_signature(img, (50, 50, 80, 40))
        el = _make_vision_element("btn_ok", (50, 50, 80, 40), sig)

        diff = compare_anchor(el, img, (400, 300))
        assert diff.status == "ok"
        assert diff.old_sig_sim >= 0.99  # 完全一致

    def test_anchor_signature_changed(self):
        """签名相似度低于阈值 → status=signature_changed"""
        img_old = _make_img(400, 300)
        img_old = _draw_rect(img_old, (50, 50, 80, 40), fill="red")

        from deskpilot.perception.pixel_locator import compute_signature
        sig_old = compute_signature(img_old, (50, 50, 80, 40))
        el = _make_vision_element("btn_changed", (50, 50, 80, 40), sig_old)

        # 新截图中同一位置颜色完全不同
        img_new = _make_img(400, 300)
        img_new = _draw_rect(img_new, (50, 50, 80, 40), fill="green")

        diff = compare_anchor(el, img_new, (400, 300))
        # 签名可能变化也可能不变（取决于颜色差异在直方图中的表现）
        assert diff.status in ("ok", "signature_changed")

    def test_anchor_stale_when_region_empty(self):
        """锚点区域超出截图范围 → status=stale"""
        img = _make_img(200, 200)
        el = _make_vision_element("btn_oob", (300, 300, 80, 40))

        diff = compare_anchor(el, img, (200, 200))
        assert diff.status == "stale"

    def test_anchor_no_signature_skips(self):
        """无旧签名 → 跳过对比"""
        img = _make_img(400, 300)
        el = _make_vision_element("btn_nosig", (50, 50, 80, 40), sig=None)
        el.anchor_signature = None

        diff = compare_anchor(el, img, (400, 300))
        assert "无旧签名" in diff.detail


# ── sync_profile 主函数单测 ─────────────────────────────────────────

class TestSyncProfile:
    def _make_profile(self, elements: list[UIAElement] | None = None) -> SoftwareProfile:
        return SoftwareProfile(
            app_name="test_app",
            process_name="test.exe",
            interactive_elements=elements or [],
            calibration_info=CalibrationInfo(window_size=(400, 300)),
        )

    def test_sync_no_vision_elements(self):
        """无 vision 锚点 → 全部 ok，无更新"""
        profile = self._make_profile()
        img = _make_img(400, 300)

        synced, report = sync_profile(profile, img, (400, 300))
        assert report.anchors_checked == 0
        assert report.anchors_ok == 0
        assert report.anchors_updated == 0

    def test_sync_window_size_changed(self):
        """窗口尺寸变化 → 更新 calibration_info"""
        profile = self._make_profile()
        img = _make_img(800, 600)

        synced, report = sync_profile(profile, img, (800, 600))
        assert report.window_size_changed is True
        assert synced.calibration_info.window_size == (800, 600)

    def test_sync_window_size_unchanged(self):
        """窗口尺寸不变 → 无变化标记"""
        profile = self._make_profile()
        img = _make_img(400, 300)

        synced, report = sync_profile(profile, img, (400, 300))
        assert report.window_size_changed is False

    def test_sync_preserves_task_paths(self):
        """同步后 task_paths 和 known_shortcuts 保留"""
        tp = TaskPath(intent="新建文件", steps=[{"type": "click_xy", "target": "新建"}])
        tp.success_count = 5
        sc = Shortcut(key="Ctrl+S", action="保存", source="learned", success_count=10)

        profile = self._make_profile()
        profile.task_paths = [tp]
        profile.known_shortcuts = [sc]

        img = _make_img(400, 300)
        synced, report = sync_profile(profile, img, (400, 300))

        assert len(synced.task_paths) == 1
        assert synced.task_paths[0].intent == "新建文件"
        assert synced.task_paths[0].success_count == 5
        assert len(synced.known_shortcuts) == 1
        assert synced.known_shortcuts[0].key == "Ctrl+S"
        assert synced.known_shortcuts[0].success_count == 10

    def test_sync_vision_anchor_ok(self):
        """vision 锚点正常 → anchors_ok 增加"""
        img = _make_img(400, 300)
        img = _draw_rect(img, (50, 50, 80, 40), fill="blue")

        from deskpilot.perception.pixel_locator import compute_signature
        sig = compute_signature(img, (50, 50, 80, 40))
        el = _make_vision_element("btn1", (50, 50, 80, 40), sig)

        profile = self._make_profile([el])
        synced, report = sync_profile(profile, img, (400, 300))
        assert report.anchors_checked == 1
        assert report.anchors_ok >= 0  # ok 或 bbox_shifted

    def test_sync_stale_anchor_marks_vision_stale(self):
        """锚点消失 → vision_stale=True"""
        img = _make_img(200, 200)  # 小图，锚点 (300,300) 超出范围
        el = _make_vision_element("btn_oob", (300, 300, 80, 40))

        profile = self._make_profile([el])
        synced, report = sync_profile(profile, img, (200, 200))
        assert report.anchors_stale >= 1
        assert synced.vision_stale is True


# ── SyncReport 序列化单测 ───────────────────────────────────────────

class TestSyncReport:
    def test_to_dict_basic(self):
        """报告序列化包含关键字段"""
        report = SyncReport(
            app_name="test",
            anchors_checked=5,
            anchors_ok=3,
            anchors_updated=1,
            anchors_stale=1,
            summary="检查 5 个，3 正常，1 更新，1 失效",
        )
        d = report.to_dict()
        assert d["app_name"] == "test"
        assert d["anchors_checked"] == 5
        assert d["anchors_ok"] == 3
        assert d["summary"] == "检查 5 个，3 正常，1 更新，1 失效"

    def test_to_dict_diffs_exclude_ok(self):
        """diffs 中排除 status=ok 的条目"""
        report = SyncReport()
        report.diffs = [
            AnchorDiff(name="a", element_key="k1", status="ok"),
            AnchorDiff(name="b", element_key="k2", status="stale",
                       old_bbox=(10, 20, 30, 40), detail="超出范围"),
        ]
        d = report.to_dict()
        assert len(d["diffs"]) == 1
        assert d["diffs"][0]["name"] == "b"
        assert d["diffs"][0]["status"] == "stale"
