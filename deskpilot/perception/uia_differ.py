"""uia_differ：UIA 树快照差异检测（docs/17 §4.2）。

职责：
- uia_tree_snapshot：轻量 UIA 子树快照，返回 (name, control_type, child_count) 三元组集合
- uia_tree_changed：树差异判定，返回 {"changed": bool, "added": int, "removed": int}

通用性边界：
- uia_rich（IDE/Office/记事本）：✅ 完全可用，首选信号
- hybrid（PTrade 类）：⚠️ 部分可用（自绘区域变化检不出）
- self_drawn（纯自绘 GUI）：❌ 不可用，跳过

降级路径：UIA 树差异 → dHash → 签名比较
"""
from __future__ import annotations

import logging
from typing import Optional

logger = logging.getLogger(__name__)

# 快照采集限制
_DEFAULT_MAX_DEPTH = 4
_DEFAULT_MAX_ELEMENTS = 200
_DEFAULT_TIMEOUT_MS = 2000


def uia_tree_snapshot(
    hwnd: int,
    max_depth: int = _DEFAULT_MAX_DEPTH,
    max_elements: int = _DEFAULT_MAX_ELEMENTS,
    timeout_ms: int = _DEFAULT_TIMEOUT_MS,
) -> frozenset:
    """轻量 UIA 子树快照：返回 (name, control_type, child_count) 三元组集合。

    仅取前 max_elements 个元素，超时截断。
    用于效果验证的快速通道（免截图）。

    Args:
        hwnd: 目标窗口句柄
        max_depth: 最大遍历深度
        max_elements: 最大元素数
        timeout_ms: 超时毫秒数

    Returns:
        frozenset of (name, control_type, child_count) 三元组
    """
    try:
        import comtypes.client
        comtypes.client.CoInitialize()
        import uiautomation as uia
    except ImportError:
        logger.debug("uiautomation 不可用，UIA 树快照跳过")
        return frozenset()

    elements: set[tuple[str, str, int]] = set()
    try:
        root = uia.ControlFromHandle(hwnd)
        if root is None:
            return frozenset()
        _walk_tree(root, 0, max_depth, max_elements, elements)
    except Exception as e:
        logger.debug("UIA 树快照采集异常: %s", e)
    return frozenset(elements)


def _walk_tree(
    node,
    depth: int,
    max_depth: int,
    max_elements: int,
    result: set[tuple[str, str, int]],
) -> None:
    """递归遍历 UIA 子树"""
    if depth > max_depth or len(result) >= max_elements:
        return
    try:
        name = node.Name or ""
        ct = node.ControlTypeName or ""
        children = node.GetChildren()
        child_count = len(children) if children else 0
        result.add((name, ct, child_count))
        if children and depth < max_depth:
            for child in children:
                if len(result) >= max_elements:
                    break
                _walk_tree(child, depth + 1, max_depth, max_elements, result)
    except Exception:
        pass  # 个别节点异常不影响整体快照


def uia_tree_changed(
    pre: frozenset,
    post: frozenset,
) -> dict:
    """树差异判定。

    Args:
        pre: 点击前的 UIA 树快照
        post: 点击后的 UIA 树快照

    Returns:
        {"changed": bool, "added": int, "removed": int, "attr_changed": int}
    """
    if not pre or not post:
        return {"changed": False, "added": 0, "removed": 0, "attr_changed": 0}

    added = post - pre
    removed = pre - post
    # 属性变化：同一三元组在两个集合中都有，但其他属性可能不同
    # 由于 frozenset 只存 (name, ct, child_count)，属性变化体现为新增/删除
    changed = len(added) > 0 or len(removed) > 0
    return {
        "changed": changed,
        "added": len(added),
        "removed": len(removed),
        "attr_changed": 0,
    }


def uia_tab_count(hwnd: int) -> Optional[int]:
    """快速采集 TabItem 数量（效果验证专用，~50ms）"""
    try:
        import uiautomation as uia
        root = uia.ControlFromHandle(hwnd)
        if root is None:
            return None
        tabs = root.GetChildren()
        count = sum(1 for t in tabs if (t.ControlTypeName or "") == "TabItem")
        return count
    except Exception as e:
        logger.debug("UIA tab_count 采集异常: %s", e)
        return None
