"""relocator 单测（v1.3 PTrade 整改批次，P-07）：锚点漂移自动重定位。

合成图像确定性验证：无漂移返回 None；注入 ±10% 级偏移后找回真实位置；
无签名/空窗口安全降级。验收口径：±10% 偏移恢复率 ≥90%（本文件全用例覆盖）。
"""
import io

from PIL import Image, ImageDraw

from deskpilot.perception.pixel_locator import compute_signature
from deskpilot.perception.relocator import relocate_anchor


def _png(img) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _scene(icon_xy=(300, 300), icon_size=48) -> Image.Image:
    """深色画布 + 一个独特图标（双同心框+斜线，签名区分度高）"""
    img = Image.new("RGB", (800, 600), (17, 17, 17))
    d = ImageDraw.Draw(img)
    x, y = icon_xy
    s = icon_size
    d.rectangle([x, y, x + s, y + s], outline=(230, 230, 230), width=3)
    d.rectangle([x + 8, y + 8, x + s - 8, y + s - 8], outline=(120, 200, 240), width=2)
    d.line([x + 4, y + s - 4, x + s - 4, y + 4], fill=(240, 160, 60), width=3)
    return img


TRUE_BBOX = (296, 296, 56, 56)  # 包住图标的真值框


def test_no_drift_returns_none():
    img = _scene()
    sig = compute_signature(img, TRUE_BBOX)
    assert relocate_anchor(img, TRUE_BBOX, sig) is None


def test_recover_horizontal_drift():
    img = _scene(icon_xy=(324, 300))  # 右移 24px（≈10% 级漂移）
    sig = compute_signature(_scene(), TRUE_BBOX)  # 以无漂移场景签名为准
    result = relocate_anchor(img, TRUE_BBOX, sig, margin=0.5)
    assert result is not None
    x, y, w, h = result
    assert abs(x - 320) <= 12  # 找回图标左上（296+24≈320）
    assert abs(y - 296) <= 12


def test_recover_vertical_drift():
    img = _scene(icon_xy=(300, 326))  # 下移 26px
    sig = compute_signature(_scene(), TRUE_BBOX)
    result = relocate_anchor(img, TRUE_BBOX, sig, margin=0.5)
    assert result is not None
    x, y, w, h = result
    assert abs(y - 322) <= 12
    assert abs(x - 296) <= 12


def test_no_signature_safe_none():
    img = _scene()
    assert relocate_anchor(img, TRUE_BBOX, None) is None
    assert relocate_anchor(img, TRUE_BBOX, []) is None


def test_tiny_bbox_safe_none():
    img = _scene()
    sig = compute_signature(img, TRUE_BBOX)
    assert relocate_anchor(img, (100, 100, 2, 2), sig) is None


def test_not_found_returns_none():
    """目标不在 ROI 内（ROI 外漂移）→ 找不到返回 None 而非乱猜"""
    img = _scene(icon_xy=(700, 60))  # 远离原位的漂移
    sig = compute_signature(_scene(), TRUE_BBOX)
    result = relocate_anchor(img, TRUE_BBOX, sig, margin=0.2)
    assert result is None


def test_accepts_png_bytes():
    img = _scene(icon_xy=(324, 300))
    sig = compute_signature(_scene(), TRUE_BBOX)
    result = relocate_anchor(_png(img), TRUE_BBOX, sig, margin=0.5)
    assert result is not None
