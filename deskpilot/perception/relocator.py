"""relocator：视觉锚点失配自动重定位（v1.3 PTrade 整改批次，P-07）。

锚点 bbox 漂移（主题切换/布局微调/标定估计偏差）时，在原位外扩窗口内
按 anchor_signature 做模板匹配找回真实位置，替代"运行时手工像素取证"。

策略（全域扫描取最优，粗到细两遍，控制耗时）：
1. 粗搜：外扩 ROI（含原位）内按原尺寸滑窗，步长 max(4, min(w,h)//8)，
   签名相似度打分；最优分 < threshold → 找不到；
2. 最优位置在原位附近 → 无漂移返回 None；原位分与最优分接近（差<0.03）
   时保守判无漂移（避免部分重叠场景误搜）；
3. 最优显著优于原位 → 在最优点附近细搜（±步长，步长//2）精化后返回。

返回 (x, y, w, h) 客户区坐标；找不到返回 None。纯 PIL 实现，可合成图单测。
"""
from __future__ import annotations

import logging
from typing import Optional

from deskpilot.perception.pixel_locator import (
    ImageInput,
    compute_signature,
    load_image,
    signature_similarity,
)

logger = logging.getLogger(__name__)

DEFAULT_MARGIN = 0.20        # 外扩比例（每边 bbox 宽高 × 20%）
DEFAULT_THRESHOLD = 0.55     # 相似度命中阈值
NO_DRIFT_EDGE = 0.03         # 原位分与最优分差小于此值时保守判无漂移
MAX_DISPLACEMENT_RATIO = 1.5  # v1.5：最大位移约束（位移不得超过 bbox 宽高的此倍数）


def relocate_anchor(img: ImageInput, bbox: tuple[int, int, int, int],
                    signature: Optional[list[float]],
                    margin: float = DEFAULT_MARGIN,
                    threshold: float = DEFAULT_THRESHOLD
                    ) -> Optional[tuple[int, int, int, int]]:
    """锚点重定位：漂移时返回修正后 bbox，无漂移/找不到返回 None"""
    if not signature:
        return None
    im = load_image(img)
    W, H = im.size
    x, y, w, h = bbox
    if w <= 4 or h <= 4:
        return None

    # 外扩 ROI（裁剪到图内；含原位，统一扫描口径）
    mx, my = int(w * margin), int(h * margin)
    rx0, ry0 = max(0, x - mx), max(0, y - my)
    rx1, ry1 = min(W, x + w + mx), min(H, y + h + my)
    if rx1 - rx0 < w or ry1 - ry0 < h:
        return None

    step = max(4, min(w, h) // 8)
    best = _scan(im, signature, rx0, ry0, rx1, ry1, w, h, step)
    if best is None:
        return None
    (bx, by), score = best
    if score < threshold:
        return None  # 全域无命中 → 不乱猜
    if abs(bx - x) <= step // 2 and abs(by - y) <= step // 2:
        return None  # 最优即原位 → 无漂移
    # v1.5 最大位移约束：防止跳到相邻同类元素（如启动页卡片间距）
    max_dx = w * MAX_DISPLACEMENT_RATIO
    max_dy = h * MAX_DISPLACEMENT_RATIO
    if abs(bx - x) > max_dx or abs(by - y) > max_dy:
        logger.debug("锚点 relocate 位移过大 (%d,%d)→(%d,%d) 超过 %.1f×bbox，拒绝",
                     x, y, bx, by, MAX_DISPLACEMENT_RATIO)
        return None
    origin_sig = compute_signature(im, bbox)
    origin_score = signature_similarity(origin_sig, signature)
    if origin_score >= score - NO_DRIFT_EDGE:
        return None  # 原位与最优接近：部分重叠场景保守判无漂移
    # 粗搜命中 → 细搜精化
    fine = _scan(im, signature,
                 max(rx0, bx - step), max(ry0, by - step),
                 min(rx1, bx + w + step), min(ry1, by + h + step),
                 w, h, max(2, step // 2))
    if fine is not None and fine[1] >= score:
        (bx, by), score = fine
    if score >= threshold and not (abs(bx - x) <= 2 and abs(by - y) <= 2):
        logger.info("锚点 relocate 命中: (%d,%d)→(%d,%d) score=%.2f",
                    x, y, bx, by, score)
        return (bx, by, w, h)
    return None


def _scan(im, signature: list[float], rx0: int, ry0: int, rx1: int, ry1: int,
          w: int, h: int, step: int
          ) -> Optional[tuple[tuple[int, int], float]]:
    """ROI 内滑窗打分，返回 (最优位置, 分数)；候选过多时提前剪枝"""
    best_pos: Optional[tuple[int, int]] = None
    best_score = 0.0
    budget = 400  # 单遍打分预算上限（防大窗口组合爆炸）
    count = 0
    for cy in range(ry0, max(ry0 + 1, ry1 - h + 1), step):
        for cx in range(rx0, max(rx0 + 1, rx1 - w + 1), step):
            sig = compute_signature(im, (cx, cy, w, h))
            score = signature_similarity(sig, signature)
            if score > best_score:
                best_score = score
                best_pos = (cx, cy)
            count += 1
            if count >= budget:
                break
        if count >= budget:
            break
    if best_pos is None:
        return None
    return best_pos, best_score


# ── v1.8 DPI 感知锚点重定位 ────────────────────────────────────────────────


def relocate_anchor_dpi_aware(
    img: ImageInput,
    bbox: tuple[int, int, int, int],
    signature: Optional[list[float]],
    cal_dpi: int = 96,
    current_dpi: int = 96,
    margin: float = DEFAULT_MARGIN,
    threshold: float = DEFAULT_THRESHOLD,
) -> Optional[tuple[int, int, int, int]]:
    """DPI 感知锚点重定位（v1.8 改进 B）。

    当标定 DPI 与运行时 DPI 不同时，将 bbox 按 DPI 比例缩放到预期位置，
    再在缩放后位置附近扩大搜索 ROI 做模板匹配。

    参数:
        cal_dpi: 标定时的 DPI（来自 Profile.calibration_info.dpi）
        current_dpi: 运行时 DPI（来自 get_system_dpi()）
        其余参数同 relocate_anchor

    返回: (x, y, w, h) 客户区坐标；无漂移/找不到返回 None
    """
    if not signature:
        return None
    # DPI 几乎没变（±5%），走标准路径
    if cal_dpi <= 0 or abs(current_dpi / cal_dpi - 1.0) < 0.05:
        return relocate_anchor(img, bbox, signature, margin, threshold)

    dpi_ratio = current_dpi / cal_dpi
    x, y, w, h = bbox

    # 将 bbox 按 DPI 比例缩放到预期位置
    sx = int(round(x * dpi_ratio))
    sy = int(round(y * dpi_ratio))
    sw = int(round(w * dpi_ratio))
    sh = int(round(h * dpi_ratio))

    # 动态调整搜索参数：DPI 差异越大，搜索范围越宽
    adjusted_margin = max(margin, abs(dpi_ratio - 1.0) + 0.1)
    # 阈值随 DPI 差异适度放宽（像素特征在不同 DPI 下有差异）
    adjusted_threshold = max(0.35,
                             threshold * (1.0 - abs(dpi_ratio - 1.0) * 0.15))

    logger.debug("DPI 感知 relocate: cal_dpi=%d cur_dpi=%d ratio=%.2f "
                 "bbox=(%d,%d,%d,%d)→(%d,%d,%d,%d) margin=%.2f thresh=%.2f",
                 cal_dpi, current_dpi, dpi_ratio,
                 x, y, w, h, sx, sy, sw, sh,
                 adjusted_margin, adjusted_threshold)

    return relocate_anchor(img, (sx, sy, sw, sh), signature,
                           margin=adjusted_margin,
                           threshold=adjusted_threshold)
