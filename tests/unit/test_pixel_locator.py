"""pixel_locator 单测（v1.3 PTrade 整改批次）：合成图像确定性验证。

黄金用例复刻 PTrade 实测取证场景：工具条图标行定位、蓝色按钮定位、
区域内容存在性检查、锚点签名稳定性。
"""
import io

import pytest
from PIL import Image, ImageDraw

from deskpilot.perception.pixel_locator import (
    SIG_DIM,
    compute_signature,
    crop_bbox,
    find_bright_bands,
    find_clusters_in_band,
    find_color_regions,
    load_image,
    region_has_content,
    signature_similarity,
)


def _png(img) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _dark_canvas(w=800, h=600, bg=17) -> Image.Image:
    return Image.new("RGB", (w, h), (bg, bg, bg))


def _draw_icon(img, x, y, size=40, color=(220, 220, 220)):
    """画一个有内容的图标块（十字形，带边缘梯度）"""
    d = ImageDraw.Draw(img)
    d.rectangle([x, y, x + size, y + size], outline=color, width=3)
    d.line([x + size // 2, y + 4, x + size // 2, y + size - 4], fill=color, width=3)
    d.line([x + 4, y + size // 2, x + size - 4, y + size // 2], fill=color, width=3)


# ── region_has_content（P-06 标定期交叉检查）─────────────────────────


def test_region_has_content_true_for_icon():
    img = _dark_canvas()
    _draw_icon(img, 300, 300)
    assert region_has_content(img, (290, 290, 60, 60)) is True


def test_region_has_content_false_for_pure_background():
    img = _dark_canvas()
    assert region_has_content(img, (100, 100, 80, 80)) is False


def test_region_has_content_false_for_empty_bbox():
    img = _dark_canvas()
    assert region_has_content(img, (0, 0, 0, 0)) is False


def test_region_has_content_accepts_png_bytes():
    img = _dark_canvas()
    _draw_icon(img, 300, 300)
    assert region_has_content(_png(img), (290, 290, 60, 60)) is True


# ── compute_signature / similarity ──────────────────────────────────


def test_signature_dim_and_determinism():
    img = _dark_canvas()
    _draw_icon(img, 300, 300)
    s1 = compute_signature(img, (290, 290, 60, 60))
    s2 = compute_signature(img, (290, 290, 60, 60))
    assert s1 is not None and len(s1) == SIG_DIM
    assert s1 == s2


def test_signature_self_similarity_near_one():
    img = _dark_canvas()
    _draw_icon(img, 300, 300)
    s = compute_signature(img, (290, 290, 60, 60))
    assert signature_similarity(s, s) == pytest.approx(1.0, abs=0.01)


def test_signature_different_content_low_similarity():
    img = _dark_canvas()
    _draw_icon(img, 100, 100, color=(220, 220, 220))
    d = ImageDraw.Draw(img)
    d.rectangle([400, 400, 460, 460], fill=(30, 120, 200))  # 实心色块
    s_icon = compute_signature(img, (95, 95, 50, 50))
    s_block = compute_signature(img, (398, 398, 64, 64))
    assert signature_similarity(s_icon, s_block) < 0.9


def test_signature_none_for_empty_bbox():
    img = _dark_canvas()
    assert compute_signature(img, (0, 0, 0, 0)) is None


def test_similarity_invalid_inputs():
    assert signature_similarity(None, [0.1] * SIG_DIM) == 0.0
    assert signature_similarity([0.1] * 3, [0.1] * SIG_DIM) == 0.0


# ── 行/列投影（工具条/卡片行定位）────────────────────────────────────


def test_find_bright_bands_detects_toolbar():
    img = _dark_canvas()
    for x in range(100, 400, 60):  # 一条图标带 y=96-136
        _draw_icon(img, x, 96)
    bands = find_bright_bands(img, roi=(0, 0, 800, 600), lum_min=90)
    assert any(abs(b[0] - 96) < 8 for b in bands)


def test_find_clusters_in_band_enumerates_icons():
    img = _dark_canvas()
    centers = [100, 200, 300, 400]
    for x in centers:
        _draw_icon(img, x, 96)
    clusters = find_clusters_in_band(img, (90, 145), x0=0, x1=800, lum_min=90)
    assert len(clusters) >= 4
    for cx in centers:
        assert any(a <= cx + 20 <= b + 20 for a, b in clusters)


# ── 特征色区域（蓝色"+"按钮场景）────────────────────────────────────


def test_find_color_regions_blue_button():
    img = _dark_canvas()
    d = ImageDraw.Draw(img)
    d.rectangle([120, 100, 160, 136], fill=(50, 130, 220))  # 蓝色按钮
    d.line([140, 108, 140, 128], fill=(255, 255, 255), width=3)
    d.line([130, 118, 150, 118], fill=(255, 255, 255), width=3)
    regions = find_color_regions(img, (50, 130, 220), tol=40)
    assert regions
    x, y, w, h = regions[0]
    assert x <= 125 <= x + w and y <= 105 <= y + h


def test_crop_bbox_clamps_and_rejects_empty():
    img = _dark_canvas()
    assert crop_bbox(img, (790, 590, 100, 100)) is not None  # 越界收敛
    assert crop_bbox(img, (0, 0, 2, 2)) is None


def test_load_image_passthrough():
    img = _dark_canvas()
    assert load_image(img).size == (800, 600)
    assert load_image(_png(img)).size == (800, 600)
