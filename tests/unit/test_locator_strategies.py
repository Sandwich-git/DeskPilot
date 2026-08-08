"""locator_strategies 单测（v1.4 提速批次，O3）：合成图确定性验证。"""
import io

from PIL import Image, ImageDraw

from deskpilot.perception import locator_strategies as ls


def _png(img) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _panel_with_selection(sel_y=640):
    """深色面板 + 蓝色选中带 + 带内加粗文字行 + 上下普通文字行"""
    img = Image.new("RGB", (560, 1000), (25, 25, 25))
    d = ImageDraw.Draw(img)
    # 上方普通文字行
    for y in (400, 450, 500):
        d.rectangle([100, y, 300, y + 8], fill=(150, 150, 150))
    # 蓝色选中带
    d.rectangle([88, sel_y, 528, sel_y + 40], fill=(50, 130, 220))
    # 带内加粗白色文字行（选中条目名）
    d.rectangle([100, sel_y + 12, 320, sel_y + 28], fill=(255, 255, 255))
    # 下方普通文字行
    for y in (sel_y + 70, sel_y + 120):
        d.rectangle([100, y, 300, y + 8], fill=(150, 150, 150))
    return img


def test_selected_row_finds_band_center():
    img = _panel_with_selection(sel_y=640)
    r = ls.locate(img, {"strategy": "selected_row",
                        "roi": [57, 170, 470, 830]})
    assert r["ok"] is True
    cx, cy = r["xy"]
    assert 88 <= cx <= 528
    assert 640 <= cy <= 690  # 命中选中带范围
    assert r["confidence"] >= 0.6


def test_selected_row_absent_fails():
    img = Image.new("RGB", (560, 1000), (25, 25, 25))
    r = ls.locate(img, {"strategy": "selected_row",
                        "roi": [57, 170, 470, 830]})
    assert r["ok"] is False


def test_bold_text_row_index():
    img = Image.new("RGB", (560, 1000), (25, 25, 25))
    d = ImageDraw.Draw(img)
    for y in (300, 400, 500):
        d.rectangle([100, y, 300, y + 8], fill=(180, 180, 180))
    r_last = ls.locate(img, {"strategy": "bold_text_row", "index": -1,
                             "roi": [57, 170, 470, 830]})
    assert r_last["ok"] is True
    assert 490 <= r_last["xy"][1] <= 520
    r_first = ls.locate(img, {"strategy": "bold_text_row", "index": 0,
                              "roi": [57, 170, 470, 830]})
    assert 290 <= r_first["xy"][1] <= 320


def test_bold_text_row_index_out_of_range():
    img = Image.new("RGB", (560, 1000), (25, 25, 25))
    d = ImageDraw.Draw(img)
    d.rectangle([100, 300, 300, 308], fill=(180, 180, 180))
    r = ls.locate(img, {"strategy": "bold_text_row", "index": 5,
                        "roi": [57, 170, 470, 830]})
    assert r["ok"] is False and "越界" in r["error"]


def test_color_region_finds_target():
    img = Image.new("RGB", (560, 1000), (25, 25, 25))
    d = ImageDraw.Draw(img)
    d.rectangle([200, 400, 260, 460], fill=(240, 160, 60))
    r = ls.locate(img, {"strategy": "color_region",
                        "target_rgb": [240, 160, 60], "tol": 40,
                        "roi": [57, 170, 470, 830]})
    assert r["ok"] is True
    x, y, w, h = r["bbox"]
    assert x <= 210 <= x + w and y <= 410 <= y + h


def test_color_region_missing_target_rgb():
    img = Image.new("RGB", (200, 200), (25, 25, 25))
    r = ls.locate(img, {"strategy": "color_region"})
    assert r["ok"] is False


def test_unknown_strategy_fails():
    img = Image.new("RGB", (200, 200), (25, 25, 25))
    r = ls.locate(img, {"strategy": "不存在"})
    assert r["ok"] is False and "未知定位策略" in r["error"]


def test_icon_row_finds_clusters():
    img = Image.new("RGB", (800, 400), (25, 25, 25))
    d = ImageDraw.Draw(img)
    for x in (100, 220, 340, 460):  # 4 个图标（加粗边框保证簇宽）
        d.rectangle([x, 150, x + 40, 190], outline=(220, 220, 220), width=6)
        d.line([x + 20, 154, x + 20, 186], fill=(220, 220, 220), width=6)
    r = ls.locate(img, {"strategy": "icon_row", "index": 1,
                        "roi": [0, 0, 800, 400]})
    assert r["ok"] is True
    cx, cy = r["xy"]
    assert 200 <= cx <= 280  # 第 2 个图标附近
    assert 140 <= cy <= 200
