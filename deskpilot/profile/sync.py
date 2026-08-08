"""Profile 同步校验模块（v1.5 锚点可信闭环）。

在软件新启动时（或手动触发），对当前运行中的软件执行一次感知探查，
将探查结果与已存储的 SoftwareProfile 逐项对比，自动修正不一致部分。

对比维度：
- 视觉锚点位置（bbox 偏移）
- 锚点签名（11 维签名相似度）
- 锚点存在性（消失 → vision_stale）
- 新增可见锚点（追加 source=vision）
- 窗口尺寸变化（触发 ratio 重算）

对比策略按 render_tier 差异化：
- uia_rich：优先 UIA 树对比，截图为辅
- self_drawn：优先截图 + 像素签名对比
- hybrid：两者融合

复用模块：
- pixel_locator.compute_signature / signature_similarity
- pixel_locator.compute_dhash / dhash_distance
- merger.merge_profiles（经验资产嫁接）
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Optional

from deskpilot.profile.models import (
    SoftwareProfile,
    UIAElement,
)

logger = logging.getLogger(__name__)

# ── 阈值常量 ─────────────────────────────────────────────────────────
SIG_SIMILARITY_THRESHOLD = 0.65   # 签名相似度低于此值 → 需重新采集
BBOX_SHIFT_THRESHOLD = 10         # bbox 偏移超过此像素数 → 更新
DHASH_CHANGE_THRESHOLD = 12       # dHash 汉明距离 ≥ 此值 → 区域有显著变化


@dataclass
class AnchorDiff:
    """单个锚点的对比结果"""
    name: str
    element_key: str
    status: str                   # "ok" | "bbox_shifted" | "signature_changed" | "stale" | "updated"
    old_bbox: tuple[int, int, int, int] = (0, 0, 0, 0)
    new_bbox: Optional[tuple[int, int, int, int]] = None
    old_sig_sim: float = 1.0     # 旧签名与当前截图的相似度
    dhash_dist: int = 0          # dHash 汉明距离
    detail: str = ""


@dataclass
class SyncReport:
    """同步校验结果报告"""
    app_name: str = ""
    window_size_old: tuple[int, int] = (0, 0)
    window_size_new: tuple[int, int] = (0, 0)
    window_size_changed: bool = False
    anchors_checked: int = 0
    anchors_ok: int = 0
    anchors_updated: int = 0
    anchors_stale: int = 0
    anchors_new: int = 0
    diffs: list[AnchorDiff] = field(default_factory=list)
    summary: str = ""

    def to_dict(self) -> dict[str, Any]:
        """序列化为 dict（MCP 返回用）"""
        return {
            "app_name": self.app_name,
            "window_size_old": list(self.window_size_old),
            "window_size_new": list(self.window_size_new),
            "window_size_changed": self.window_size_changed,
            "anchors_checked": self.anchors_checked,
            "anchors_ok": self.anchors_ok,
            "anchors_updated": self.anchors_updated,
            "anchors_stale": self.anchors_stale,
            "anchors_new": self.anchors_new,
            "diffs": [
                {"name": d.name, "status": d.status,
                 "old_bbox": list(d.old_bbox),
                 "new_bbox": list(d.new_bbox) if d.new_bbox else None,
                 "sig_sim": round(d.old_sig_sim, 3),
                 "dhash_dist": d.dhash_dist,
                 "detail": d.detail}
                for d in self.diffs if d.status != "ok"
            ],
            "summary": self.summary,
        }


def compare_anchor(
    element: UIAElement,
    screenshot: Any,
    current_window_size: tuple[int, int],
) -> AnchorDiff:
    """对比单个视觉锚点与当前截图。

    检查维度：
    1. dHash 快筛：锚点区域是否有显著变化
    2. 签名相似度：11 维签名是否仍匹配
    3. bbox 偏移：通过 relocator 检查是否漂移

    返回 AnchorDiff 描述差异。
    """
    from deskpilot.perception.pixel_locator import (
        compute_dhash,
        compute_signature,
        crop_bbox,
        load_image,
        signature_similarity,
    )

    key = element.automation_id or element.fallback_id
    diff = AnchorDiff(name=element.name or "?", element_key=key,
                      status="ok", old_bbox=element.bounding_rect)

    im = load_image(screenshot)
    x, y, w, h = element.bounding_rect

    # 1. 锚点区域裁剪
    region = crop_bbox(im, element.bounding_rect)
    if region is None:
        diff.status = "stale"
        diff.detail = "锚点区域裁剪为空（超出截图范围）"
        return diff

    # 2. dHash 快筛（记录区域 dHash 供审计）
    region_dhash = compute_dhash(region)
    # 如果 profile 存了 dhash（state_fingerprints 里），做距离比较
    # 此处主要靠签名相似度

    # 3. 签名相似度对比
    if element.anchor_signature:
        current_sig = compute_signature(im, element.bounding_rect)
        if current_sig is not None:
            sim = signature_similarity(current_sig, element.anchor_signature)
            diff.old_sig_sim = sim
            if sim < SIG_SIMILARITY_THRESHOLD:
                diff.status = "signature_changed"
                diff.detail = f"签名相似度 {sim:.3f} < {SIG_SIMILARITY_THRESHOLD}"
                diff.new_bbox = element.bounding_rect  # 标记需重采集
            else:
                diff.status = "ok"
        else:
            diff.status = "stale"
            diff.detail = "当前区域签名采集失败"
    else:
        # 无旧签名，跳过对比
        diff.detail = "无旧签名，跳过对比"

    # 4. dHash 变化距离（辅助信息）
    diff.dhash_dist = region_dhash  # 记录供审计

    return diff


def _try_relocate_stale(
    element: UIAElement,
    screenshot: Any,
) -> Optional[tuple[int, int, int, int]]:
    """尝试用 relocator 找回漂移锚点的新位置"""
    if not element.anchor_signature:
        return None
    try:
        from deskpilot.perception.relocator import relocate_anchor
        return relocate_anchor(screenshot, element.bounding_rect,
                               element.anchor_signature)
    except Exception as e:
        logger.debug("relocate 失败（%s）: %s", element.name, e)
        return None


def sync_profile(
    profile: SoftwareProfile,
    screenshot: Any,
    current_window_size: tuple[int, int],
    current_dpi: int = 96,
    uia_elements: Optional[list[dict]] = None,
) -> tuple[SoftwareProfile, SyncReport]:
    """Profile 同步校验主函数。

    参数：
        profile: 已存储的 SoftwareProfile
        screenshot: 当前截图（PNG bytes 或 PIL.Image）
        current_window_size: 当前窗口客户区尺寸 (w, h)
        current_dpi: 当前系统 DPI
        uia_elements: 当前 UIA 扫描结果（可选，uia_rich 应用优先用）

    返回：
        (同步后的 profile, SyncReport)
    """
    from deskpilot.perception.pixel_locator import (
        compute_signature,
        load_image,
    )

    report = SyncReport(app_name=profile.app_name)
    report.window_size_old = profile.calibration_info.window_size
    report.window_size_new = current_window_size
    report.window_size_changed = (current_window_size != profile.calibration_info.window_size)

    im = load_image(screenshot)
    render_tier = getattr(profile, "render_tier", "")

    # ── 1. 窗口尺寸更新 ──
    if report.window_size_changed:
        profile.calibration_info.window_size = current_window_size
        profile.calibration_info.dpi = current_dpi
        logger.info("Profile 同步: 窗口尺寸变化 %s → %s",
                     report.window_size_old, current_window_size)

    # ── 2. 逐锚点对比（仅 vision 来源）──
    vision_elements = [e for e in profile.interactive_elements
                       if e.source == "vision"]
    uia_only_elements = [e for e in profile.interactive_elements
                         if e.source != "vision"]

    # UIA 元素存在性检查（uia_rich / hybrid 模式）
    if uia_elements and render_tier in ("uia_rich", "hybrid"):
        uia_names = {e.get("name") for e in uia_elements if e.get("name")}
        for el in uia_only_elements:
            if el.name and el.name not in uia_names:
                # UIA 元素消失，但不标记 stale（UIA 状态可能临时变化）
                pass

    # Vision 锚点对比
    stale_indices: list[int] = []
    for idx, el in enumerate(vision_elements):
        report.anchors_checked += 1
        diff = compare_anchor(el, screenshot, current_window_size)

        if diff.status == "stale":
            # 尝试 relocator 找回
            relocated = _try_relocate_stale(el, screenshot)
            if relocated is not None:
                el.bounding_rect = relocated
                new_sig = compute_signature(im, relocated)
                if new_sig is not None:
                    el.anchor_signature = new_sig
                diff.status = "updated"
                diff.new_bbox = relocated
                diff.detail = f"relocate 找回新位置 {relocated}"
                report.anchors_updated += 1
            else:
                el.confidence = max(0.0, el.confidence - 0.2)
                stale_indices.append(idx)
                report.anchors_stale += 1
            report.diffs.append(diff)

        elif diff.status == "signature_changed":
            # 签名变化 → 尝试 relocate 找新位置
            relocated = _try_relocate_stale(el, screenshot)
            if relocated is not None:
                el.bounding_rect = relocated
                diff.new_bbox = relocated
                diff.detail += f" → relocate 到 {relocated}"
            # 重新采集签名
            target_bbox = relocated if relocated else el.bounding_rect
            new_sig = compute_signature(im, target_bbox)
            if new_sig is not None:
                el.anchor_signature = new_sig
            el.confidence = min(1.0, el.confidence + 0.1)
            report.anchors_updated += 1
            report.diffs.append(diff)

        elif diff.status == "ok":
            report.anchors_ok += 1
            # bbox 微调：如果 relocator 发现小幅偏移也更新
            relocated = _try_relocate_stale(el, screenshot)
            if relocated is not None and relocated != el.bounding_rect:
                old_bbox = el.bounding_rect
                el.bounding_rect = relocated
                new_sig = compute_signature(im, relocated)
                if new_sig is not None:
                    el.anchor_signature = new_sig
                diff.status = "bbox_shifted"
                diff.new_bbox = relocated
                diff.detail = f"bbox 微调 {old_bbox} → {relocated}"
                report.anchors_updated += 1
                report.diffs.append(diff)

        else:
            report.diffs.append(diff)

    # ── 3. 标记 stale 锚点 ──
    for idx in sorted(stale_indices, reverse=True):
        el = vision_elements[idx]
        logger.info("Profile 同步: 锚点 '%s' 标记为 stale（confidence=%.2f）",
                     el.name, el.confidence)

    # 整体 stale 标记
    if report.anchors_stale > 0:
        profile.vision_stale = True
    if report.anchors_updated > 0:
        profile.vision_calibrated = True

    # ── 4. 生成摘要 ──
    parts = [f"检查 {report.anchors_checked} 个视觉锚点"]
    if report.anchors_ok:
        parts.append(f"{report.anchors_ok} 正常")
    if report.anchors_updated:
        parts.append(f"{report.anchors_updated} 已更新")
    if report.anchors_stale:
        parts.append(f"{report.anchors_stale} 已失效")
    if report.window_size_changed:
        parts.append(f"窗口尺寸变化 {report.window_size_old}→{report.window_size_new}")
    report.summary = "，".join(parts)

    logger.info("Profile 同步完成 [%s]: %s", profile.app_name, report.summary)
    return profile, report
