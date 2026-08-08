"""locator_strategies：像素取证策略注册表（v1.4 提速批次，O3 取证工具化）。

把宿主"每遍现写 Python 取证脚本"沉淀为服务端可调用的定位策略，
供 deskpilot_locate MCP 工具与 act_batch 内 locate 步骤共用（口径唯一）。

策略均为纯函数：fn(img: PIL.Image, request: dict) -> dict，
返回 {"ok": bool, "xy": [cx, cy], "bbox": [x,y,w,h], "confidence": float}。
PTrade 实证口径（MM2 轮）：选中行蓝带 + 带内加粗文字行定中心，误差 ≤ 半行高。
"""
from __future__ import annotations

import logging
from typing import Callable

from PIL import Image

from deskpilot.perception.pixel_locator import (
    find_bright_bands,
    find_clusters_in_band,
    find_color_regions,
)

logger = logging.getLogger(__name__)

# 文件面板选中行的候选蓝色（PTrade 实测多候选 + 宽容差）
_SELECTION_BLUES = [(40, 120, 200), (50, 130, 220), (60, 140, 230)]
# 缺省面板 ROI（x, y, w, h）：左侧文件面板区域（PTrade 2576×1408 口径）
_DEFAULT_PANEL_ROI = (57, 170, 470, 1030)


def _result(bbox, confidence: float) -> dict:
    x, y, w, h = bbox
    return {"ok": True, "xy": [x + w // 2, y + h // 2],
            "bbox": [x, y, w, h], "confidence": round(confidence, 3)}


def _fail(reason: str) -> dict:
    return {"ok": False, "error": reason}


def _roi_of(request: dict) -> tuple[int, int, int, int]:
    roi = request.get("roi")
    if isinstance(roi, (list, tuple)) and len(roi) == 4:
        return tuple(int(v) for v in roi)  # type: ignore[return-value]
    return _DEFAULT_PANEL_ROI


# ── 策略：选中行（蓝带 + 带内加粗文字行定中心）────────────────────


def selected_row(img: Image.Image, request: dict) -> dict:
    """面板内蓝色选中行定位：候选色扫描 → 宽度过滤 → 带内文字行精化"""
    roi = _roi_of(request)
    best = None
    for blue in request.get("colors", _SELECTION_BLUES):
        regions = find_color_regions(img, tuple(blue), tol=45, roi=roi, min_cells=8)
        wide = [r for r in regions if r[2] > 200]
        if wide:
            best = max(wide, key=lambda r: r[2] * r[3])
            break
    if best is None:
        return _fail("未找到选中行蓝带")
    # 带内文字行精化：加粗行（更高更亮）为选中条目
    bx, by, bw, bh = best
    bands = find_bright_bands(img, roi=(bx, by, bw, bh), lum_min=110,
                              row_thresh=8, min_band_rows=2)
    if bands:
        text_band = max(bands, key=lambda b: (b[1] - b[0]))
        ty = (text_band[0] + text_band[1]) // 2
        return _result((bx, ty - bh // 4, bw, bh // 2), 0.9)
    return _result(best, 0.6)


def bold_text_row(img: Image.Image, request: dict) -> dict:
    """面板内文字行定位：行投影取全部文字带，index 选取（默认末行）"""
    roi = _roi_of(request)
    bands = find_bright_bands(img, roi=roi, lum_min=110,
                              row_thresh=8, min_band_rows=2)
    if not bands:
        return _fail("未找到文字行")
    idx = int(request.get("index", -1))
    try:
        band = bands[idx]
    except IndexError:
        return _fail(f"行索引越界: {idx}（共 {len(bands)} 行）")
    rx, _ry, rw, _rh = roi
    y = (band[0] + band[1]) // 2
    return _result((rx + 20, y - 12, rw - 40, 24), 0.8)


def color_region(img: Image.Image, request: dict) -> dict:
    """特征色区域定位：target_rgb + tol 透传 find_color_regions"""
    target = request.get("target_rgb")
    if not (isinstance(target, (list, tuple)) and len(target) == 3):
        return _fail("color_region 需要 target_rgb: [r,g,b]")
    roi = _roi_of(request)
    regions = find_color_regions(img, tuple(target),
                                 tol=int(request.get("tol", 40)),
                                 roi=roi, min_cells=int(request.get("min_cells", 3)))
    if not regions:
        return _fail("未找到目标色区域")
    idx = int(request.get("index", 0))
    try:
        return _result(regions[idx], 0.7)
    except IndexError:
        return _fail(f"区域索引越界: {idx}（共 {len(regions)} 个）")


def icon_row(img: Image.Image, request: dict) -> dict:
    """图标行枚举：亮色带 + 列投影取第 index 个簇（工具条/卡片行）"""
    roi = _roi_of(request)
    bands = find_bright_bands(img, roi=roi, lum_min=int(request.get("lum_min", 80)),
                              row_thresh=6, min_band_rows=4)
    if not bands:
        return _fail("未找到图标行")
    band = max(bands, key=lambda b: b[1] - b[0])
    rx, _ry, rw, _rh = roi
    clusters = find_clusters_in_band(img, band, x0=rx, x1=rx + rw,
                                     lum_min=int(request.get("lum_min", 80)),
                                     col_thresh=4, min_cluster_cols=3)
    if not clusters:
        return _fail("图标行内未找到簇")
    idx = int(request.get("index", 0))
    try:
        a, b = clusters[idx]
    except IndexError:
        return _fail(f"簇索引越界: {idx}（共 {len(clusters)} 个）")
    y = (band[0] + band[1]) // 2
    return _result((a, y - (band[1] - band[0]), b - a, (band[1] - band[0]) * 2), 0.7)


STRATEGIES: dict[str, Callable[[Image.Image, dict], dict]] = {
    "selected_row": selected_row,
    "bold_text_row": bold_text_row,
    "color_region": color_region,
    "icon_row": icon_row,
}


def locate(img: Image.Image, request: dict) -> dict:
    """策略分派入口：未知策略/异常安全返回 {ok:False}"""
    fn = STRATEGIES.get(request.get("strategy", ""))
    if fn is None:
        return _fail(f"未知定位策略: {request.get('strategy')}"
                     f"（可用: {', '.join(STRATEGIES)}）")
    try:
        return fn(img, request)
    except Exception as e:
        logger.warning("定位策略 %s 异常: %s", request.get("strategy"), e)
        return _fail(f"策略执行异常: {e}")
