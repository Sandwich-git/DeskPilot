"""pixel_locator：像素级定位取证库（v1.3 PTrade 整改批次，P-07 产品化）。

把 PTrade 实测中"手工像素取证"的能力沉淀为纯函数库：
- 区域内容存在性检查（标定期交叉检查，拒绝全背景色 bbox）
- 区域像素特征签名（anchor_signature：灰度直方图 + 亮度统计 + 边缘密度）
- 签名相似度（relocate 匹配口径）
- 行/列投影找亮色带与簇（工具条/卡片行定位）
- 特征色区域聚类（蓝色按钮等显著色定位）

全部为无系统依赖的纯函数（仅依赖 Pillow），输入 PIL.Image 或 PNG bytes，
可用合成图像做确定性单测。
"""
from __future__ import annotations

import io
from typing import Optional, Union

from PIL import Image

ImageInput = Union[bytes, Image.Image]

# 签名维度：8-bin 灰度直方图 + 平均亮度 + 亮度方差(归一) + 边缘密度 = 11 维
SIG_HIST_BINS = 8
SIG_DIM = SIG_HIST_BINS + 3


def load_image(src: ImageInput) -> Image.Image:
    """PNG bytes / PIL.Image 归一化为 RGB PIL.Image"""
    if isinstance(src, Image.Image):
        return src.convert("RGB")
    return Image.open(io.BytesIO(src)).convert("RGB")


def crop_bbox(img: Image.Image, bbox: tuple[int, int, int, int]) -> Optional[Image.Image]:
    """按 (x, y, w, h) 裁剪；越界自动收敛，空区域返回 None"""
    w, h = img.size
    x, y, bw, bh = bbox
    x0, y0 = max(0, x), max(0, y)
    x1, y1 = min(w, x + bw), min(h, y + bh)
    if x1 - x0 <= 2 or y1 - y0 <= 2:
        return None
    return img.crop((x0, y0, x1, y1))


def iou(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> float:
    """两个 (x, y, w, h) 矩形的交并比（v1.4：active_tab 语义映射用）"""
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    ix0, iy0 = max(ax, bx), max(ay, by)
    ix1, iy1 = min(ax + aw, bx + bw), min(ay + ah, by + bh)
    iw, ih = max(0, ix1 - ix0), max(0, iy1 - iy0)
    inter = iw * ih
    if inter <= 0:
        return 0.0
    union = aw * ah + bw * bh - inter
    return inter / union if union > 0 else 0.0


# ── 区域内容存在性（标定期交叉检查）──────────────────────────────────


def region_has_content(img: ImageInput, bbox: tuple[int, int, int, int],
                       bg_tol: int = 18, sample_step: int = 3) -> bool:
    """区域是否含"非背景"内容（P-06：拒绝全背景色 bbox 入库）。

    口径：以区域边缘一圈像素的中位色为局部背景估计，内部采样点中
    与背景差异 > bg_tol 的占比 ≥ 2% 即判为有内容。
    """
    im = load_image(img)
    region = crop_bbox(im, bbox)
    if region is None:
        return False
    w, h = region.size
    px = region.load()

    # 边缘采样估计背景色（取四边像素亮度中位数对应的像素）
    edge: list[int] = []
    for x in range(0, w, max(1, w // 20)):
        edge.append(sum(px[x, 0]))
        edge.append(sum(px[x, h - 1]))
    for y in range(0, h, max(1, h // 20)):
        edge.append(sum(px[0, y]))
        edge.append(sum(px[w - 1, y]))
    edge.sort()
    bg_lum = edge[len(edge) // 2] / 3.0

    total = 0
    diff = 0
    for y in range(1, h - 1, sample_step):
        for x in range(1, w - 1, sample_step):
            r, g, b = px[x, y]
            total += 1
            if abs((r + g + b) / 3.0 - bg_lum) > bg_tol:
                diff += 1
    if total == 0:
        return False
    return diff / total >= 0.02


# ── 锚点特征签名（relocate 匹配用）──────────────────────────────────


def compute_signature(img: ImageInput, bbox: tuple[int, int, int, int],
                      edge_step: int = 2) -> Optional[list[float]]:
    """区域像素特征签名（11 维，旋转敏感/平移不敏感，供失配 relocate）。

    构成：8-bin 灰度直方图（归一）+ 平均亮度/255 + 亮度标准差/128 + 边缘密度。
    bbox 越界/空区域返回 None。
    """
    im = load_image(img)
    region = crop_bbox(im, bbox)
    if region is None:
        return None
    gray = region.convert("L")
    hist = gray.histogram()
    # 256 → 8 bin 压缩
    bins = [sum(hist[i * 32:(i + 1) * 32]) for i in range(SIG_HIST_BINS)]
    total = sum(bins) or 1
    hist_norm = [b / total for b in bins]

    w, h = gray.size
    px = gray.load()
    n = 0
    s = 0.0
    sq = 0.0
    for y in range(0, h, 2):
        for x in range(0, w, 2):
            v = px[x, y]
            s += v
            sq += v * v
            n += 1
    mean = s / n if n else 0.0
    var = max(0.0, sq / n - mean * mean) if n else 0.0
    std_norm = min(1.0, var ** 0.5 / 128.0)

    # 边缘密度：相邻采样点梯度 > 24 的占比（图标/文字轮廓信号）
    edges = 0
    pairs = 0
    for y in range(0, h, edge_step):
        for x in range(0, w - edge_step, edge_step):
            pairs += 1
            if abs(px[x, y] - px[x + edge_step, y]) > 24:
                edges += 1
    edge_density = edges / pairs if pairs else 0.0

    sig = [round(v, 5) for v in hist_norm]
    sig.append(round(mean / 255.0, 5))
    sig.append(round(std_norm, 5))
    sig.append(round(edge_density, 5))
    return sig


def signature_similarity(a: Optional[list[float]], b: Optional[list[float]]) -> float:
    """签名相似度 ∈ [0,1]：直方图交集（权重 0.6）+ 标量近似度（权重 0.4）"""
    if not a or not b or len(a) != SIG_DIM or len(b) != SIG_DIM:
        return 0.0
    inter = sum(min(x, y) for x, y in zip(a[:SIG_HIST_BINS], b[:SIG_HIST_BINS]))
    scalar_sim = 0.0
    for x, y in zip(a[SIG_HIST_BINS:], b[SIG_HIST_BINS:]):
        scalar_sim += max(0.0, 1.0 - abs(x - y) * 2.5)
    scalar_sim /= SIG_DIM - SIG_HIST_BINS
    return 0.6 * min(1.0, inter) + 0.4 * scalar_sim


# ── 行/列投影（工具条/卡片行定位）────────────────────────────────────


def find_bright_bands(img: ImageInput, roi: Optional[tuple[int, int, int, int]] = None,
                      lum_min: int = 55, row_thresh: int = 3,
                      min_band_rows: int = 4, step: int = 2) -> list[tuple[int, int]]:
    """行投影：找亮度像素密度高的水平带 [(y0, y1), ...]（roi=(x,y,w,h)）"""
    im = load_image(img)
    W, H = im.size
    if roi:
        x0, y0, rw, rh = roi
        x1, y1 = min(W, x0 + rw), min(H, y0 + rh)
        x0, y0 = max(0, x0), max(0, y0)
    else:
        x0, y0, x1, y1 = 0, 0, W, H
    gray = im.convert("L")
    bands: list[tuple[int, int]] = []
    cur_start: Optional[int] = None
    run = 0
    for y in range(y0, y1, step):
        cnt = 0
        for x in range(x0, x1, step):
            if gray.getpixel((x, y)) > lum_min:
                cnt += 1
        if cnt >= row_thresh:
            if cur_start is None:
                cur_start = y
            run += 1
        else:
            if cur_start is not None and run >= min_band_rows:
                bands.append((cur_start, y - step))
            cur_start, run = None, 0
    if cur_start is not None and run >= min_band_rows:
        bands.append((cur_start, y1))
    return bands


def find_clusters_in_band(img: ImageInput, band: tuple[int, int],
                          x0: int = 0, x1: Optional[int] = None,
                          lum_min: int = 55, col_thresh: int = 3,
                          min_cluster_cols: int = 4, step: int = 2
                          ) -> list[tuple[int, int]]:
    """列投影：水平带内的亮色簇 [(cx0, cx1), ...]（图标/按钮定位）"""
    im = load_image(img)
    W, _ = im.size
    xa, xb = max(0, x0), min(W, x1 if x1 is not None else W)
    ya, yb = band
    gray = im.convert("L")
    clusters: list[tuple[int, int]] = []
    cur_start: Optional[int] = None
    run = 0
    for x in range(xa, xb, step):
        cnt = 0
        for y in range(ya, yb, step):
            if gray.getpixel((x, y)) > lum_min:
                cnt += 1
        if cnt >= col_thresh:
            if cur_start is None:
                cur_start = x
            run += 1
        else:
            if cur_start is not None and run >= min_cluster_cols:
                clusters.append((cur_start, x - step))
            cur_start, run = None, 0
    if cur_start is not None and run >= min_cluster_cols:
        clusters.append((cur_start, xb))
    return clusters


# ── 特征色区域聚类（显著色按钮定位）──────────────────────────────────


# ── 感知哈希（dHash：效果验证快筛）────────────────────────────────

# dHash 判定阈值
DHASH_NO_CHANGE = 4     # 汉明距离 ≤ 4 → 基本无变化
DHASH_CHANGED = 12      # 汉明距离 ≥ 12 → 有明显变化


def compute_dhash(img: ImageInput, hash_size: int = 8) -> int:
    """差异哈希（dHash）：hash_size×(hash_size+1) 灰度相邻像素差 → 64-bit 指纹。

    纯函数，仅依赖 PIL。用于效果验证快速通道：
    - distance ≤ DHASH_NO_CHANGE → 无变化
    - distance ≥ DHASH_CHANGED → 有变化
    - 中间地带 → 需详细签名比较
    """
    im = load_image(img)
    small = im.convert("L").resize((hash_size + 1, hash_size), Image.LANCZOS)
    pixels = list(small.getdata())
    bits = 0
    for row in range(hash_size):
        for col in range(hash_size):
            idx = row * (hash_size + 1) + col
            if pixels[idx] > pixels[idx + 1]:
                bits |= 1 << (row * hash_size + col)
    return bits


def dhash_distance(a: int, b: int) -> int:
    """两个 dHash 的汉明距离（不同 bit 数，0=完全相同，64=完全不同）"""
    return bin(a ^ b).count("1")


# ── 分块差异检测（P2：精确定位变化区域）─────────────────────────────


def block_diff(img_pre: ImageInput, img_post: ImageInput,
               block_size: int = 32, lum_thresh: int = 20
               ) -> list[tuple[int, int, int, int]]:
    """分块差异检测：返回变化块列表 [(x, y, w, h), ...]。

    降采样到 1/4 做初筛，再原分辨率确认。用于精确定位"哪个区域变了"，
    供 locator_strategies 缩小搜索范围。
    """
    pre = load_image(img_pre)
    post = load_image(img_post)
    W, H = pre.size
    # 降采样到 1/4 做初筛
    small_pre = pre.resize((max(1, W // 4), max(1, H // 4)), Image.LANCZOS)
    small_post = post.resize((max(1, W // 4), max(1, H // 4)), Image.LANCZOS)
    sp = list(small_pre.convert("L").getdata())
    spo = list(small_post.convert("L").getdata())
    sw, sh = small_pre.size
    bs4 = max(1, block_size // 4)
    changed_blocks: list[tuple[int, int, int, int]] = []
    for by in range(0, sh, bs4):
        for bx in range(0, sw, bs4):
            diff_sum = 0
            count = 0
            for dy in range(min(bs4, sh - by)):
                for dx in range(min(bs4, sw - bx)):
                    idx = (by + dy) * sw + (bx + dx)
                    if idx < len(sp) and idx < len(spo):
                        diff_sum += abs(sp[idx] - spo[idx])
                        count += 1
            if count > 0 and diff_sum / count > lum_thresh:
                # 映射回原图坐标
                changed_blocks.append((bx * 4, by * 4, block_size, block_size))
    return changed_blocks


# ── 特征色区域聚类（显著色按钮定位）──────────────────────────────


def find_color_regions(img: ImageInput, target_rgb: tuple[int, int, int],
                       tol: int = 40, roi: Optional[tuple[int, int, int, int]] = None,
                       grid: int = 8, min_cells: int = 3) -> list[tuple[int, int, int, int]]:
    """找目标色区域 [(x, y, w, h), ...]：网格聚类口径（蓝色"+"按钮场景）"""
    im = load_image(img)
    W, H = im.size
    if roi:
        rx, ry, rw, rh = roi
        x0, y0 = max(0, rx), max(0, ry)
        x1, y1 = min(W, rx + rw), min(H, ry + rh)
    else:
        x0, y0, x1, y1 = 0, 0, W, H
    r0, g0, b0 = target_rgb
    px = im.load()
    cells: set[tuple[int, int]] = set()
    for y in range(y0, y1, 2):
        for x in range(x0, x1, 2):
            r, g, b = px[x, y]
            if abs(r - r0) <= tol and abs(g - g0) <= tol and abs(b - b0) <= tol:
                cells.add((x // grid, y // grid))
    # 8 连通网格聚类
    visited: set[tuple[int, int]] = set()
    regions: list[tuple[int, int, int, int]] = []
    for c in cells:
        if c in visited:
            continue
        stack = [c]
        comp: list[tuple[int, int]] = []
        while stack:
            cur = stack.pop()
            if cur in visited:
                continue
            visited.add(cur)
            comp.append(cur)
            gx, gy = cur
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    n = (gx + dx, gy + dy)
                    if n in cells and n not in visited:
                        stack.append(n)
        if len(comp) >= min_cells:
            xs = [g[0] for g in comp]
            ys = [g[1] for g in comp]
            regions.append((min(xs) * grid, min(ys) * grid,
                            (max(xs) - min(xs) + 1) * grid,
                            (max(ys) - min(ys) + 1) * grid))
    regions.sort(key=lambda r: r[2] * r[3], reverse=True)
    return regions


# ── 结构拓扑签名（v1.8 DPI 不变辅助匹配，docs/20 §9.5）──────────────────

# 8 方向编码：顺时针从正东开始
_DIRECTION_LABELS = ("E", "NE", "N", "NW", "W", "SW", "S", "SE")
# 控件类型 → 整数 ID（稳定编码，不依赖具体软件）
_TYPE_ID_MAP = {
    "Button": 1, "ToggleButton": 1, "SplitButton": 1,
    "Edit": 2, "ComboBox": 2, "ListItem": 2,
    "TabItem": 3, "Tab": 3,
    "MenuItem": 4,
    "Text": 5, "Document": 5,
    "TreeItem": 6, "Tree": 6,
    "DataItem": 7, "DataGrid": 7,
    "CheckBox": 8, "RadioButton": 8,
    "Slider": 9, "Spinner": 9,
    "ScrollBar": 10,
    "Pane": 11, "Group": 11, "Window": 11,
}


def compute_structural_signature(
    target_bbox: tuple[int, int, int, int],
    all_bboxes: list[tuple[tuple[int, int, int, int], str]],
    k: int = 5,
) -> Optional[dict]:
    """结构拓扑签名（DPI 不变，docs/20 §9.5）。

    提取目标元素与最近邻 k 个元素的空间关系：
    - 方位角：atan2(dy, dx) → 8 方向编码
    - 距离比：dist / max_dist → 归一化到 [0, 1]
    - 类型编码：control_type → 整数 ID

    参数:
        target_bbox: 目标元素 bbox (x, y, w, h)
        all_bboxes: 其他元素的 [(bbox, control_type), ...] 列表
        k: 最近邻数量

    返回: {
        "neighbors": [(direction, dist_ratio, type_id), ...],
        "density": float,  # 邻域元素密度
    }
    无有效邻居时返回 None
    """
    import math

    cx = target_bbox[0] + target_bbox[2] // 2
    cy = target_bbox[1] + target_bbox[3] // 2

    # 计算到所有其他元素的距离和方向
    distances: list[tuple[float, int, str, int, int]] = []  # (dist, angle_idx, type_id, dx, dy)
    for bbox, ctype in all_bboxes:
        ox = bbox[0] + bbox[2] // 2
        oy = bbox[1] + bbox[3] // 2
        if ox == cx and oy == cy:
            continue  # 跳过自身
        dx = ox - cx
        dy = oy - cy
        dist = math.sqrt(dx * dx + dy * dy)
        if dist < 1.0:
            continue  # 重叠元素跳过
        # 8 方向量化：角度 → 0~7
        angle = math.atan2(-dy, dx)  # 屏幕坐标 y 轴向下，取负得数学坐标
        if angle < 0:
            angle += 2 * math.pi
        angle_idx = int(angle / (math.pi / 4) + 0.5) % 8
        type_id = _TYPE_ID_MAP.get(ctype, 0)
        distances.append((dist, angle_idx, type_id, dx, dy))

    if not distances:
        return None

    # 取最近邻 k 个
    distances.sort(key=lambda t: t[0])
    neighbors_raw = distances[:k]

    # 距离归一化：用第 k 近的距离作为 max_dist
    max_dist = neighbors_raw[-1][0] if neighbors_raw else 1.0
    if max_dist < 1.0:
        max_dist = 1.0

    neighbors = []
    for dist, angle_idx, type_id, _, _ in neighbors_raw:
        dist_ratio = round(dist / max_dist, 4)
        neighbors.append((_DIRECTION_LABELS[angle_idx], dist_ratio, type_id))

    # 邻域密度：单位距离内的元素数
    all_dists = [d[0] for d in distances]
    radius = max_dist if max_dist > 0 else 1.0
    density = round(len(distances) / (radius * radius) * 1000, 4)

    return {"neighbors": neighbors, "density": density}


def structural_signature_similarity(
    a: Optional[dict], b: Optional[dict]
) -> float:
    """结构签名相似度 ∈ [0, 1]。

    匹配策略：
    - 方向一致 +0.4（权重 0.4）
    - 距离比接近 +0.3（权重 0.3）
    - 类型一致 +0.3（权重 0.3）
    按最近邻位置逐对比较，缺失邻居记 0 分。
    """
    if not a or not b:
        return 0.0
    na = a.get("neighbors", [])
    nb = b.get("neighbors", [])
    if not na or not nb:
        return 0.0

    max_k = max(len(na), len(nb))
    total_score = 0.0
    for i in range(max_k):
        if i >= len(na) or i >= len(nb):
            continue  # 缺失邻居记 0
        dir_a, dist_a, type_a = na[i]
        dir_b, dist_b, type_b = nb[i]
        # 方向一致
        dir_score = 1.0 if dir_a == dir_b else 0.0
        # 距离比接近
        dist_score = max(0.0, 1.0 - abs(dist_a - dist_b) * 2.5)
        # 类型一致
        type_score = 1.0 if type_a == type_b else (0.3 if abs(type_a - type_b) <= 1 else 0.0)
        total_score += 0.4 * dir_score + 0.3 * dist_score + 0.3 * type_score

    # 按实际匹配数归一化
    matched = min(len(na), len(nb))
    if matched == 0:
        return 0.0
    return total_score / max_k
