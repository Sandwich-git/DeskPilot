"""UIAFocusScanner：UIA 聚焦扫描器（docs/01 §3.2）。

关键优化（docs/01 §6）：
- 只扫可交互类型（INTERACTIVE_TYPES）
- 限制深度 ≤5、数量 ≤300；触顶/超时自适应降限（§6.4 落地）
- 坐标统一转为窗口客户区坐标（(x, y, w, h)，与 docs/01 §2.1 契约一致）

v1.2+ 探查端填充（探测问题修复批次）：
- 虚拟化容器元数据随 scan_with_meta 回传（不再丢弃），含滚动方向
- Slider/Spinner/Edit 设值域（RangeValue/Value Pattern → ValueCapability）
- 区域谱系规则标注：祖先链判定 toolbar/menubar/statusbar → semantic_tag 前缀

线程约定（docs/09 §6.1）：UIA 调用为阻塞 COM 操作，scan() 用 asyncio.to_thread 包裹；
MVP 阶段接受线程池调度，后续升级为专用单线程队列（R1）。
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Optional

from deskpilot.exceptions import UIAError, UIATimeoutError
from deskpilot.profile.models import UIAElement, ValueCapability

logger = logging.getLogger(__name__)

# 可交互控件类型（docs/01 §3.2）
INTERACTIVE_TYPES = {
    "Button", "Edit", "ComboBox", "CheckBox", "RadioButton",
    "ListItem", "TreeItem", "MenuItem", "TabItem", "Hyperlink",
    "Slider", "Spinner", "ToggleButton", "SplitButton",
    "DataGrid", "DataItem", "Header", "Thumb", "Menu", "MenuBar",
}

# 虚拟化容器类型（C03：只记容器不枚举子项）
VIRTUALIZED_CONTAINER_TYPES = {"DataGrid", "List", "Tree", "Table"}

# 设值域采集目标控件（RangeValue/Value Pattern → ValueCapability）
VALUE_CAPABILITY_TYPES = {"Slider", "Spinner", "Edit"}

# 区域谱系：祖先控件类型 → 区域名（树优先聚类依据）
_ANCESTOR_REGION_HINTS = {
    "ToolBar": "toolbar",
    "MenuBar": "menubar",
    "StatusBar": "statusbar",
}

# 自适应限额下限（§6.4：失效软件降限不击穿）
_MIN_MAX_ELEMENTS = 100


def normalize_control_type(name: Optional[str]) -> str:
    """归一化控件类型名：uiautomation 的 ControlTypeName 带 'Control' 后缀
    （如 'ButtonControl'），统一去后缀与契约/文档口径（'Button'）对齐。"""
    if not name:
        return ""
    return name[:-7] if name.endswith("Control") else name

# Pattern 名称 → uiautomation PatternId 数值
_PATTERN_IDS: dict[str, int] = {
    "Invoke": 10000,
    "Value": 10002,
    "RangeValue": 10003,
    "Toggle": 10015,
    "ExpandCollapse": 10005,
    "SelectionItem": 10010,
    "Scroll": 10004,
    "ScrollItem": 10017,
    "Text": 10014,
}


class UIAFocusScanner:
    """UIA 聚焦扫描器（签名依据 docs/01 §3.2）"""

    def __init__(self, max_depth: int = 5, max_elements: int = 300):
        self.max_depth = max_depth
        self.max_elements = max_elements

    # ── 公开接口 ─────────────────────────────────────────────────────

    async def scan(self, hwnd: int, target_hint: str = "") -> list[UIAElement]:
        """聚焦扫描，返回可交互元素列表（客户区坐标；向后兼容签名）"""
        elements, _containers = await self.scan_with_meta(hwnd)
        return elements

    async def scan_with_meta(self, hwnd: int) -> tuple[list[UIAElement], list[dict]]:
        """聚焦扫描 + 容器元数据（修复：容器不再丢弃）

        Returns: (elements, containers_meta)；containers_meta 项含
        control_type/automation_id/name/bounding_rect/has_scroll/directions。
        """
        try:
            elements, containers = await asyncio.wait_for(
                asyncio.to_thread(self._scan_sync, hwnd), timeout=5.0
            )
        except asyncio.TimeoutError as e:
            self.adapt_limits()  # §6.4：超时也触发自适应降限
            raise UIATimeoutError(
                f"UIA 扫描超时（hwnd={hwnd}）", context={"hwnd": hwnd}
            ) from e
        return elements, containers

    async def scan_top_level(self, hwnd: int) -> list[UIAElement]:
        """L0 快照：仅一级子元素（docs/01 L0 层）"""
        return await asyncio.to_thread(self._scan_top_level_sync, hwnd)

    @staticmethod
    def fuzzy_match(name: Optional[str], hint: str) -> bool:
        """目标模糊匹配（L0/L1 退出判据用，docs/01 _can_resolve_l0）"""
        if not hint:
            return False
        if not name:
            return False
        return hint.lower() in name.lower() or name.lower() in hint.lower()

    # ── 内部实现 ─────────────────────────────────────────────────────

    def adapt_limits(self) -> None:
        """自适应降限（docs/01 §6.4）：扫描触顶/超时时降低元素上限，不击穿下限"""
        if self.max_elements > _MIN_MAX_ELEMENTS:
            self.max_elements = max(_MIN_MAX_ELEMENTS, self.max_elements // 2)
            logger.warning("UIA 扫描自适应降限: max_elements=%d", self.max_elements)

    def _scan_sync(self, hwnd: int) -> tuple[list[UIAElement], list[dict]]:
        """同步扫描（阻塞 COM，运行于工作线程）；返回 (元素, 容器元数据)"""
        root, client_origin = self._get_root_and_origin(hwnd)
        elements: list[UIAElement] = []
        containers: list[dict[str, Any]] = []

        def walk(control: Any, depth: int, region_hint: str = "") -> None:
            if depth > self.max_depth or len(elements) >= self.max_elements:
                return
            try:
                control_type = normalize_control_type(control.ControlTypeName)
            except Exception:
                return  # 元素已失效，跳过（C10 同源异常防御）

            if control_type in VIRTUALIZED_CONTAINER_TYPES and depth >= 1:
                # C03：虚拟化容器只记元数据，不下钻枚举子项
                containers.append(self._container_meta(control, client_origin))
                return
            if control_type in INTERACTIVE_TYPES:
                elem = self.simplify(control, client_origin, region_hint=region_hint)
                if elem is not None:
                    elements.append(elem)
            try:
                children = control.GetChildren()
            except Exception:
                return
            # 区域谱系：祖先链优先（树优先聚类的依据）
            child_hint = _ANCESTOR_REGION_HINTS.get(control_type, region_hint)
            for child in children:
                walk(child, depth + 1, child_hint)

        walk(root, 0)
        if len(elements) >= self.max_elements:
            self.adapt_limits()  # §6.4：触顶降限
        if containers:
            logger.info("发现 %d 个虚拟化容器（仅记录元数据，C03）", len(containers))
        return elements, containers

    def _scan_top_level_sync(self, hwnd: int) -> list[UIAElement]:
        root, client_origin = self._get_root_and_origin(hwnd)
        elements: list[UIAElement] = []
        try:
            children = root.GetChildren()
        except Exception as e:
            raise UIAError("获取一级子元素失败", context={"hwnd": hwnd}) from e
        for child in children:
            elem = self.simplify(child, client_origin)
            if elem is not None:
                elements.append(elem)
        return elements

    @staticmethod
    def _get_root_and_origin(hwnd: int) -> tuple[Any, tuple[int, int]]:
        """获取 UIA 根控件与客户区屏幕原点"""
        try:
            import uiautomation as auto
        except ImportError as e:  # pragma: no cover
            raise UIAError("uiautomation 未安装", context={"hint": "pip install uiautomation"}) from e

        root = auto.ControlFromHandle(hwnd)
        if root is None:
            raise UIAError("无法获取窗口 UIA 根节点", context={"hwnd": hwnd})
        try:
            import win32gui

            origin = win32gui.ClientToScreen(hwnd, (0, 0))
        except Exception:  # pragma: no cover - win32 不可用时退回屏幕坐标
            origin = (0, 0)
        return root, origin

    @staticmethod
    def simplify(control: Any, client_origin: tuple[int, int] = (0, 0),
                 region_hint: str = "") -> Optional[UIAElement]:
        """简化 UIA 控件为 UIAElement（duck typing，可 mock 单测）

        region_hint：祖先链区域提示（toolbar/menubar/statusbar），非空时生成
        规则预标注 semantic_tag="<region>/<control_type>"（分片检索预埋）。
        """
        try:
            rect = control.BoundingRectangle  # (left, top, right, bottom) 屏幕坐标
            w = rect.right - rect.left
            h = rect.bottom - rect.top
            if w <= 0 or h <= 0:
                return None  # 零尺寸元素跳过
            bounding = (
                rect.left - client_origin[0],
                rect.top - client_origin[1],
                w,
                h,
            )
            patterns = UIAFocusScanner._detect_patterns(control)
            control_type = normalize_control_type(control.ControlTypeName)
            return UIAElement(
                name=(control.Name or None),
                control_type=control_type,
                automation_id=(control.AutomationId or None),
                class_name=(control.ClassName or None),
                bounding_rect=bounding,
                is_enabled=bool(control.IsEnabled),
                supported_patterns=patterns,
                accelerator_key=(getattr(control, "AcceleratorKey", "") or None),
                help_text=(getattr(control, "HelpText", "") or None),
                source="uia",
                confidence=1.0,
                semantic_tag=(f"{region_hint}/{control_type}" if region_hint else ""),
                value_capability=UIAFocusScanner._value_capability(control, control_type),
            )
        except Exception as e:
            logger.debug("元素简化失败（跳过）: %s", e)
            return None

    @staticmethod
    def _detect_patterns(control: Any) -> list[str]:
        """探测控件支持的 UIA Pattern（GetPattern 成功即支持）"""
        patterns: list[str] = []
        get_pattern = getattr(control, "GetPattern", None)
        if get_pattern is None:
            return patterns
        for name, pid in _PATTERN_IDS.items():
            try:
                if get_pattern(pid) is not None:
                    patterns.append(name)
            except Exception:
                continue
        return patterns

    @staticmethod
    def _value_capability(control: Any, control_type: str) -> Optional[ValueCapability]:
        """设值域采集：RangeValue Pattern 读 min/max/current/small_change；
        Value Pattern 读 is_read_only（护栏据此禁发设值动作）"""
        if control_type not in VALUE_CAPABILITY_TYPES:
            return None
        get_pattern = getattr(control, "GetPattern", None)
        if get_pattern is None:
            return None
        try:
            rp = get_pattern(_PATTERN_IDS["RangeValue"])
            if rp is not None:
                return ValueCapability(
                    pattern="RangeValue",
                    min_value=float(rp.Min),
                    max_value=float(rp.Max),
                    current_value=float(rp.Value),
                    small_change=float(rp.SmallChange) if rp.SmallChange else None,
                    is_read_only=bool(rp.IsReadOnly),
                )
        except Exception:
            pass
        try:
            vp = get_pattern(_PATTERN_IDS["Value"])
            if vp is not None:
                return ValueCapability(pattern="Value",
                                       is_read_only=bool(vp.IsReadOnly))
        except Exception:
            pass
        return None

    @staticmethod
    def _container_meta(control: Any, client_origin: tuple[int, int]) -> dict[str, Any]:
        try:
            rect = control.BoundingRectangle
            bounding = (
                rect.left - client_origin[0], rect.top - client_origin[1],
                rect.right - rect.left, rect.bottom - rect.top,
            )
        except Exception:
            bounding = (0, 0, 0, 0)
        has_scroll, directions = UIAFocusScanner._scroll_info(control)
        return {
            "control_type": normalize_control_type(getattr(control, "ControlTypeName", "")),
            "automation_id": getattr(control, "AutomationId", None),
            "name": getattr(control, "Name", None),
            "bounding_rect": bounding,
            "has_scroll": has_scroll,
            "directions": directions,
        }

    @staticmethod
    def _scroll_info(control: Any) -> tuple[bool, list[str]]:
        """Scroll Pattern 探测：是否可滚动 + 方向（Horizontally/VerticallyScrollable）"""
        get_pattern = getattr(control, "GetPattern", None)
        if get_pattern is None:
            return False, []
        try:
            sp = get_pattern(_PATTERN_IDS["Scroll"])
            if sp is None:
                return False, []
            directions: list[str] = []
            try:
                if sp.VerticallyScrollable:
                    directions.append("vertical")
            except Exception:
                pass
            try:
                if sp.HorizontallyScrollable:
                    directions.append("horizontal")
            except Exception:
                pass
            return True, directions or ["vertical"]
        except Exception:
            return False, []
