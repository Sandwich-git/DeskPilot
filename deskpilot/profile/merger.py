"""ProfileMerger：重探合并策略 + 语义标注应用（探测问题修复批次）。

问题：重探（inspect）整体覆盖旧 Profile，learned/candidate 经验、vision
元素与人工标注会被冲掉。本模块提供合并口径：

- merge_profiles(old, new)：以新探查结果为基座，嫁接旧 Profile 的经验资产
- apply_annotations(profile, annotations)：宿主批量语义标注回写（deskpilot_annotate）

合并规则（docs/14 后续补全项，经验沉淀层底线）：
1. 快捷键：旧 learned/candidate 条目按 key 保留；同 key 新探查条目继承经验计数
2. vision 元素：旧 source=vision 锚点在新探查无同键元素时保留（标定资产）
3. 拖拽/滚动描述符：新探查不生产拖拽 → 旧拖拽全保留；滚动按容器键去重
4. 语义标注：旧 semantic_tag 优先保留（标注资产贵于规则标注）
5. 视觉标定标记：vision_calibrated 继承，vision_stale 取或
"""
from __future__ import annotations

import logging
from typing import Optional

from deskpilot.profile.models import (
    ScrollDescriptor,
    Shortcut,
    SoftwareProfile,
    UIAElement,
)

logger = logging.getLogger(__name__)

_EXPERIENCE_SOURCES = ("learned", "candidate")


def _element_key(el: UIAElement) -> str:
    """元素唯一键（automation_id 回退 fallback_id，与 docs/14 §5.3 口径一致）"""
    return el.automation_id or el.fallback_id


def _scroll_key(sd: ScrollDescriptor) -> str:
    return sd.automation_id or f"{sd.control_type}|{sd.container_name or ''}"


def _dedup_elements(profile: SoftwareProfile) -> None:
    """v1.7 去重守卫：按元素唯一键去重 interactive_elements，保留首个。

    去重键优先级：automation_id > fallback_id（name+class_name+bbox）。
    同时清理 context_menus 和 dialog_elements 的重复项。
    """
    # 元素去重
    seen_keys: set[str] = set()
    deduped: list[UIAElement] = []
    for el in profile.interactive_elements:
        key = _element_key(el)
        if key not in seen_keys:
            seen_keys.add(key)
            deduped.append(el)
    removed = len(profile.interactive_elements) - len(deduped)
    profile.interactive_elements = deduped

    # 右键菜单去重
    menu_seen: set[tuple[str, str]] = set()
    deduped_menus: list = []
    for cm in profile.context_menus:
        key = (cm.label, cm.trigger_element)
        if key not in menu_seen:
            menu_seen.add(key)
            deduped_menus.append(cm)
    profile.context_menus = deduped_menus

    # 对话框元素去重
    dialog_seen: set[tuple[str, str]] = set()
    deduped_dialogs: list = []
    for de in profile.dialog_elements:
        key = (de.dialog_title, de.element_name)
        if key not in dialog_seen:
            dialog_seen.add(key)
            deduped_dialogs.append(de)
    profile.dialog_elements = deduped_dialogs

    if removed:
        logger.info("去重守卫: 移除 %d 个重复元素", removed)


def merge_profiles(old: Optional[SoftwareProfile],
                   new: SoftwareProfile) -> SoftwareProfile:
    """重探合并：new 为基座，old 的经验/标注/标定资产嫁接其上。

    old 为 None 时直接返回 new（首次探查路径不变）。
    v1.7 增强：所有写入前执行去重守卫，防止重复元素累积。
    """
    if old is None:
        # ── v1.7 去重守卫：首次探查也去重 ──
        _dedup_elements(new)
        return new

    merged = new.model_copy(deep=True)

    # ── 1. 快捷键：经验条目保留 + 同键经验计数继承 ──
    new_by_key = {sc.key: sc for sc in merged.known_shortcuts}
    kept: list[Shortcut] = []
    for sc in old.known_shortcuts:
        if sc.source in _EXPERIENCE_SOURCES:
            if sc.key in new_by_key:
                # 新探查也有该键：继承经验计数，source 保持经验来源
                tgt = new_by_key[sc.key]
                tgt.source = sc.source
                tgt.success_count = sc.success_count
                tgt.fail_count = sc.fail_count
                tgt.last_used_at = sc.last_used_at
                tgt.risk_level = sc.risk_level
            else:
                kept.append(sc.model_copy(deep=True))
    merged.known_shortcuts = merged.known_shortcuts + kept

    # ── 2. vision 元素：新探查无同键时保留（标定资产）──
    new_keys = {_element_key(el) for el in merged.interactive_elements}
    for el in old.interactive_elements:
        if el.source == "vision" and _element_key(el) not in new_keys:
            merged.interactive_elements.append(el.model_copy(deep=True))

    # ── 3. 语义标注：旧 tag 优先（人工/宿主标注贵于规则标注）──
    old_tags = {_element_key(el): el.semantic_tag
                for el in old.interactive_elements if el.semantic_tag}
    for el in merged.interactive_elements:
        old_tag = old_tags.get(_element_key(el))
        if old_tag:
            el.semantic_tag = old_tag

    # ── 4. 拖拽描述符：新探查不生产 → 旧条目全保留 ──
    merged.drag_descriptors = (merged.drag_descriptors
                               + [dd.model_copy(deep=True)
                                  for dd in old.drag_descriptors])

    # ── 5. 滚动描述符：按容器键去重，保留旧条目的 content_kind 标注 ──
    new_scroll = {_scroll_key(sd) for sd in merged.scroll_descriptors}
    for sd in old.scroll_descriptors:
        if _scroll_key(sd) in new_scroll:
            # 同容器：把旧的语义标注合并到新条目
            if sd.content_kind:
                for tgt in merged.scroll_descriptors:
                    if _scroll_key(tgt) == _scroll_key(sd) and not tgt.content_kind:
                        tgt.content_kind = sd.content_kind
        else:
            merged.scroll_descriptors.append(sd.model_copy(deep=True))

    # ── 6. 视觉标定标记继承 ──
    merged.vision_calibrated = old.vision_calibrated or merged.vision_calibrated
    merged.vision_stale = old.vision_stale or merged.vision_stale

    # ── 7. Profile 级语义标签并集 ──
    merged.semantic_tags = sorted(set(old.semantic_tags) | set(merged.semantic_tags))

    # ─ 8. v1.7 右键菜单合并（去重）──
    old_menu_keys = {(cm.label, cm.trigger_element) for cm in old.context_menus}
    for cm in merged.context_menus:
        key = (cm.label, cm.trigger_element)
        if key in old_menu_keys:
            # 旧菜单项优先（可能有人工标注）
            old_cm = next((c for c in old.context_menus
                          if (c.label, c.trigger_element) == key), None)
            if old_cm and old_cm.source in ("manual", "ocr"):
                cm.source = old_cm.source
                cm.ocr_confidence = old_cm.ocr_confidence
    # 合并旧菜单中新增的项
    new_menu_keys = {(cm.label, cm.trigger_element) for cm in merged.context_menus}
    for cm in old.context_menus:
        if (cm.label, cm.trigger_element) not in new_menu_keys:
            merged.context_menus.append(cm.model_copy(deep=True))

    # ── 9. v1.7 对话框元素合并（去重）──
    old_dialog_keys = {(de.dialog_title, de.element_name)
                       for de in old.dialog_elements}
    new_dialog_keys = {(de.dialog_title, de.element_name)
                       for de in merged.dialog_elements}
    for de in old.dialog_elements:
        if (de.dialog_title, de.element_name) not in new_dialog_keys:
            merged.dialog_elements.append(de.model_copy(deep=True))

    # ── 10. v1.7 最终去重守卫 ──
    _dedup_elements(merged)

    logger.info("Profile 合并完成: %s（保留经验快捷键=%d, vision元素=%d, 拖拽=%d）",
                merged.app_name, len(kept),
                len(merged.interactive_elements) - len(new.interactive_elements),
                len(old.drag_descriptors))
    return merged


def apply_annotations(profile, annotations: dict[str, str]) -> int:
    """宿主批量语义标注回写（deskpilot_annotate 工具的核心逻辑）。

    兼容 SoftwareProfile 与 ProfileShard（后者无 semantic_tags 字段则跳过汇总）。
    annotations: {元素标识(automation_id 或 name) → semantic_tag}。
    返回命中的元素数；命中后同步刷新 Profile 级 semantic_tags。
    """
    if not annotations:
        return 0
    hit = 0
    for el in profile.interactive_elements:
        tag = annotations.get(el.automation_id or "") or annotations.get(el.name or "")
        if tag:
            el.semantic_tag = tag
            hit += 1
    if hit and hasattr(profile, "semantic_tags"):
        prefixes = {el.semantic_tag.split("/")[0]
                    for el in profile.interactive_elements if el.semantic_tag}
        profile.semantic_tags = sorted(prefixes | set(profile.semantic_tags))
    return hit
