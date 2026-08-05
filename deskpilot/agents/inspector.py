"""InspectorAgent：陌生软件探查（docs/03 §3.3，核心差异化）。

运行时 UIA 探查 → 生成结构化 SoftwareProfile（完全离线，不依赖 LLM）。
流程：窗口元数据 → 聚焦扫描 → 菜单结构（C01 安全展开）→ 快捷键提取
      → 功能区聚类 → completeness 评分（C08）→ 视觉兜底标记（C02）。

鲁棒性设计：
- C01：每展开一个顶级菜单后立即 Esc 关闭 + 200ms 稳定等待 + 焦点恢复校验；
      仅展开 MenuBar 直接子项（白名单），不点击任何子菜单项
- C04：展开期间检测进程新增顶层窗口（意外弹窗），计数 ≥3 时中止菜单探查，
      返回 coverage=partial 的部分 Profile
- C02：UIA 可交互元素 <10 时标记 uia_coverage=low（视觉兜底分支桩，Day 7+ OmniParser）
- C06：title_pattern 动态段（文件名/数字/路径）通配为 *，进程名为主键
"""
from __future__ import annotations

import asyncio
import logging
import re
from typing import Optional

from deskpilot.core.window_manager import WindowManager
from deskpilot.perception.uia_scanner import UIAFocusScanner
from deskpilot.profile.models import (
    CalibrationInfo,
    LaunchMethod,
    MenuPath,
    Region,
    Shortcut,
    SoftwareProfile,
    UIAElement,
)

logger = logging.getLogger(__name__)

# 快捷键解析：Ctrl/Alt/Shift/Win 组合（菜单名后缀或 AcceleratorKey）
_SHORTCUT_RE = re.compile(
    r"((?:Ctrl|Alt|Shift|Win)(?:\s*\+\s*(?:Ctrl|Alt|Shift|Win|[A-Za-z0-9]{1,3}|F\d{1,2}|"
    r"Space|Enter|Esc|Tab|Delete|Del|Backspace|Home|End|PageUp|PageDown|Up|Down|Left|Right))+)",
    re.IGNORECASE)
# 菜单名加速器后缀：(Ctrl+S) / （Ctrl+S） / \tCtrl+S
_ACCEL_SUFFIX_RE = re.compile(r"[\(（][^()（）]*[\)）]|\t.*$")

# C02 视觉兜底触发阈值
LOW_UIA_COVERAGE_THRESHOLD = 10
# C04 弹窗中断上限
MAX_POPUP_INTERRUPTS = 3
# C01 菜单展开稳定等待（秒）
MENU_SETTLE_SECONDS = 0.25


class InspectorAgent:
    """软件探查 Agent（签名依据 docs/03 §3.3）"""

    def __init__(self, config=None, uia_scanner: Optional[UIAFocusScanner] = None,
                 window_manager: Optional[WindowManager] = None):
        self.config = config
        self.uia_scanner = uia_scanner or UIAFocusScanner()
        self.window_manager = window_manager or WindowManager()

    # ── 主流程 ───────────────────────────────────────────────────────

    async def inspect(self, hwnd: int, app_name_hint: str = "") -> SoftwareProfile:
        """探查一个陌生软件窗口，生成 SoftwareProfile（完全离线）"""
        # ① 窗口元数据
        meta = self.window_manager.get_window_meta(hwnd)
        app_name = app_name_hint or self._derive_app_name(meta.process_name, meta.title)

        # ② 聚焦扫描（可交互元素 + 虚拟化容器）
        elements = await self.uia_scanner.scan(hwnd)

        # ③ 菜单结构（C01 安全展开 + C04 弹窗中断检测）
        menu_paths, menu_coverage = await asyncio.to_thread(self._detect_menus, hwnd)

        # ④ 快捷键提取（AcceleratorKey + 菜单名后缀解析）
        shortcuts = self._extract_shortcuts(elements, menu_paths)

        # ⑤ 功能区聚类
        regions = self._cluster_regions(elements, hwnd)

        # ⑥ title_pattern 生成（C06）
        title_pattern = self.build_title_pattern(meta.title)

        # ⑦ completeness 评分（C08）
        completeness = self.compute_completeness(len(menu_paths), len(shortcuts), len(elements))

        # ⑧ C02 视觉兜底标记
        uia_coverage = "high" if len(elements) >= LOW_UIA_COVERAGE_THRESHOLD else "low"
        if uia_coverage == "low":
            logger.warning("UIA 可交互元素不足（%d < %d），标记 uia_coverage=low（C02 视觉兜底待启用）",
                           len(elements), LOW_UIA_COVERAGE_THRESHOLD)

        # 窗口尺寸/DPI 标定
        cal = self._calibration(hwnd)

        coverage = "full" if menu_coverage == "full" else "partial"
        profile = SoftwareProfile(
            app_name=app_name,
            process_name=meta.process_name,
            window_class=meta.class_name,
            title_pattern=title_pattern,
            launch_method=LaunchMethod(command=meta.process_name, window_class=meta.class_name,
                                       title_pattern=title_pattern),
            interactive_elements=elements,
            menu_structure=menu_paths,
            known_shortcuts=shortcuts,
            functional_regions=regions,
            calibration_info=cal,
            completeness=round(completeness, 3),
            coverage=coverage,
            uia_coverage=uia_coverage,
        )
        logger.info("探查完成: %s（元素=%d, 菜单=%d, 快捷键=%d, completeness=%.2f, coverage=%s）",
                    app_name, len(elements), len(menu_paths), len(shortcuts), completeness, coverage)
        return profile

    # ── 菜单结构检测（C01 + C04）────────────────────────────────────

    def _detect_menus(self, hwnd: int) -> tuple[list[MenuPath], str]:
        """展开 MenuBar 顶级项采集子菜单（同步，运行于工作线程）。

        Returns: (menu_paths, coverage) coverage: "full" | "partial"（C04 中断）
        """
        try:
            import uiautomation as auto
        except ImportError:  # pragma: no cover
            return [], "partial"

        root = auto.ControlFromHandle(hwnd)
        if root is None:
            return [], "partial"

        menubar = self._find_menubar(root, auto)
        if menubar is None:
            return [], "full"  # 无菜单栏软件（如对话框工具）不算缺失

        paths: list[MenuPath] = []
        try:
            top_items = [c for c in menubar.GetChildren()
                         if self._ct(c) == "MenuItem"]
        except Exception:
            return [], "partial"

        popup_interrupts = 0
        pid = self._process_id_of(hwnd)
        windows_before = self._process_window_set(pid)

        for item in top_items:
            top_name = self.clean_menu_name(item.Name)
            if not top_name:
                continue
            expand_pattern = None
            try:
                # C01：优先 ExpandCollapse Pattern 程序化展开（免焦点/免鼠标，比 Click 可靠）
                expand_pattern = item.GetPattern(auto.PatternId.ExpandCollapsePattern)
                if expand_pattern is not None:
                    expand_pattern.Expand()
                else:
                    item.Click()
                self._sleep(MENU_SETTLE_SECONDS)

                sub_items = self._collect_popup_items(root, auto)
                if sub_items:
                    for sub_name, accel in sub_items:
                        shortcut = self.parse_shortcut(accel) or self.parse_shortcut_from_name(sub_name)
                        paths.append(MenuPath(
                            path=[top_name, self.clean_menu_name(sub_name)],
                            shortcut=shortcut,
                            confidence=1.0,
                        ))
                else:
                    # 无弹出菜单：顶级项本身可能是动作项或弹窗中断（C04）
                    if self._has_new_process_window(pid, windows_before):
                        popup_interrupts += 1
                        logger.warning("检测到意外弹窗（C04），计数=%d", popup_interrupts)
            except Exception as e:
                logger.debug("菜单展开异常（%s）: %s", top_name, e)
            # C01：收起菜单（Pattern Collapse 优先，Esc 兜底）+ 稳定等待 + 焦点恢复校验
            try:
                if expand_pattern is not None:
                    expand_pattern.Collapse()
                else:
                    auto.SendKeys("{Esc}")
            except Exception:
                try:
                    auto.SendKeys("{Esc}")
                except Exception:
                    pass
            self._sleep(0.15)
            if not self._menubar_alive(root, auto):
                logger.warning("收起后菜单栏不可用，提前结束菜单探查")
                return paths, "partial"
            if popup_interrupts >= MAX_POPUP_INTERRUPTS:
                logger.warning("弹窗中断达上限（C04），返回部分菜单 coverage=partial")
                return paths, "partial"

        return paths, "full"

    @staticmethod
    def _ct(control) -> str:
        """归一化控件类型名（去 'Control' 后缀，与 uia_scanner 口径一致）"""
        try:
            name = control.ControlTypeName or ""
        except Exception:
            return ""
        return name[:-7] if name.endswith("Control") else name

    @staticmethod
    def _find_menubar(root, auto):
        """定位主菜单栏（多候选遍历，排除标题栏系统菜单）"""
        for idx in range(1, 4):
            try:
                bar = root.Control(ControlType=auto.ControlType.MenuBarControl,
                                   searchDepth=8, foundIndex=idx)
                if not bar.Exists(0.5, 0.1):
                    break
            except Exception:
                break
            try:
                name = (bar.Name or "").strip()
                if name in ("系统", "System"):
                    continue  # 系统菜单不是功能菜单栏，继续找下一个
                if name in ("", "MenuBar") or bar.AutomationId == "MenuBar":
                    # 校验：主菜单栏应有多个顶级菜单项
                    items = [c for c in bar.GetChildren()
                             if InspectorAgent._ct(c) == "MenuItem"]
                    if len(items) >= 2:
                        return bar
            except Exception:
                continue
        return None

    @staticmethod
    def _collect_popup_items(root, auto) -> list[tuple[str, str]]:
        """采集当前展开的弹出菜单项 [(名称, AcceleratorKey)]。

        弹窗可能在应用窗口树下，也可能是独立顶层窗口（WinUI 弹出），
        依次从应用根、桌面根两处搜索 MenuControl。
        """
        items: list[tuple[str, str]] = []
        candidates = [root]
        try:
            candidates.append(auto.GetRootControl())
        except Exception:
            pass
        for scope in candidates:
            try:
                popup = scope.Control(ControlType=auto.ControlType.MenuControl, searchDepth=10)
                if not popup.Exists(0.5, 0.1):
                    continue
                for child in popup.GetChildren():
                    if InspectorAgent._ct(child) == "MenuItem":
                        accel = ""
                        try:
                            accel = child.AcceleratorKey or ""
                        except Exception:
                            pass
                        items.append((child.Name or "", accel))
                if items:
                    return items
            except Exception:
                continue
        return items

    @staticmethod
    def _menubar_alive(root, auto) -> bool:
        try:
            bar = root.Control(ControlType=auto.ControlType.MenuBarControl, searchDepth=8)
            return bar.Exists(1, 0.1)
        except Exception:
            return False

    # ── 快捷键提取 ───────────────────────────────────────────────────

    def _extract_shortcuts(self, elements: list[UIAElement],
                           menu_paths: list[MenuPath]) -> list[Shortcut]:
        """合并三个来源：元素 AcceleratorKey、菜单路径 shortcut、菜单名后缀"""
        seen: dict[str, Shortcut] = {}

        def add(key: Optional[str], action: str) -> None:
            if not key:
                return
            norm = self.normalize_shortcut(key)
            if norm and norm not in seen:
                seen[norm] = Shortcut(key=norm, action=action, is_available=True)

        for el in elements:
            if el.accelerator_key and el.name:
                add(self.parse_shortcut(el.accelerator_key), el.name)
            # 工具栏按钮名后缀解析（如 "加粗(Ctrl+B)"）
            if el.name:
                add(self.parse_shortcut_from_name(el.name),
                    self.clean_menu_name(el.name))
        for mp in menu_paths:
            leaf = mp.path[-1] if mp.path else ""
            add(mp.shortcut, leaf)
            if not mp.shortcut:
                add(self.parse_shortcut_from_name(leaf), leaf)
        return list(seen.values())

    # ── 功能区聚类 ───────────────────────────────────────────────────

    def _cluster_regions(self, elements: list[UIAElement], hwnd: int) -> dict[str, Region]:
        """按 Y 轴比例 + 控件类型聚类为 menubar/toolbar/content/statusbar"""
        try:
            left, top, right, bot = self.window_manager.get_client_rect(hwnd)
            height = max(1, bot - top)
        except Exception:
            height = 1080

        buckets: dict[str, list[str]] = {"menubar": [], "toolbar": [], "content": [], "statusbar": []}
        for el in elements:
            _x, y, _w, h = el.bounding_rect
            ratio = y / height if height else 0
            el_id = el.automation_id or el.name or el.fallback_id
            if el.control_type in ("MenuBar", "MenuItem") and ratio < 0.15:
                buckets["menubar"].append(el_id)
            elif ratio < 0.15 and el.control_type in ("Button", "ToggleButton", "SplitButton", "ComboBox"):
                buckets["toolbar"].append(el_id)
            elif ratio > 0.92:
                buckets["statusbar"].append(el_id)
            else:
                buckets["content"].append(el_id)

        regions: dict[str, Region] = {}
        for name, ids in buckets.items():
            if ids:
                regions[name] = Region(name=name, elements=ids)
        return regions

    def _calibration(self, hwnd: int) -> CalibrationInfo:
        try:
            left, top, right, bot = self.window_manager.get_client_rect(hwnd)
            return CalibrationInfo(window_size=(right - left, bot - top), dpi=96)
        except Exception:
            return CalibrationInfo(window_size=(0, 0), dpi=96)

    # ── 纯逻辑工具（可单测）────────────────────────────────────────

    @staticmethod
    def clean_menu_name(name: str) -> str:
        """清理菜单名：去除加速器后缀与首尾空白"""
        if not name:
            return ""
        return _ACCEL_SUFFIX_RE.sub("", name).strip()

    @staticmethod
    def parse_shortcut(text: str) -> Optional[str]:
        """从 AcceleratorKey 等文本解析标准快捷键（'Ctrl+O' → 'Ctrl+O'）"""
        if not text:
            return None
        m = _SHORTCUT_RE.search(text.strip())
        if not m:
            return None
        return InspectorAgent.normalize_shortcut(m.group(1))

    @staticmethod
    def parse_shortcut_from_name(name: str) -> Optional[str]:
        """从菜单名后缀解析快捷键（'保存(Ctrl+S)' → 'Ctrl+S'）"""
        if not name:
            return None
        m = _SHORTCUT_RE.search(name)
        if not m:
            return None
        return InspectorAgent.normalize_shortcut(m.group(1))

    @staticmethod
    def normalize_shortcut(key: str) -> Optional[str]:
        """标准化快捷键：'ctrl + s' → 'Ctrl+S'"""
        if not key:
            return None
        parts = [p.strip() for p in re.split(r"\+", key) if p.strip()]
        if not parts:
            return None
        canon = []
        for p in parts:
            low = p.lower()
            if low in ("ctrl", "control"):
                canon.append("Ctrl")
            elif low == "shift":
                canon.append("Shift")
            elif low == "alt":
                canon.append("Alt")
            elif low in ("win", "windows"):
                canon.append("Win")
            else:
                canon.append(p.capitalize() if len(p) > 1 else p.upper())
        return "+".join(canon)

    @staticmethod
    def build_title_pattern(title: str) -> str:
        """C06：动态段通配。文件名/路径/纯数字 → *，其余保留"""
        if not title:
            return "*"
        # 文件名（含扩展名）
        pattern = re.sub(r"[^\s\\/:*?\"<>|]+\.\w{1,6}", "*", title)
        # 路径段（C:\... 或 \\...）
        pattern = re.sub(r"[A-Za-z]:\\[^\s]*|\\\\[^\s]*", "*", pattern)
        # 纯数字段
        pattern = re.sub(r"\b\d+\b", "*", pattern)
        # 压缩连续 *
        pattern = re.sub(r"(\*\s*){2,}", "* ", pattern).strip()
        return pattern or "*"

    @staticmethod
    def compute_completeness(menu_count: int, shortcut_count: int, element_count: int) -> float:
        """C08：0.4×菜单完整度 + 0.3×快捷键覆盖率 + 0.3×元素密度"""
        menu_score = min(1.0, menu_count / 10)
        shortcut_score = min(1.0, shortcut_count / 5)
        density_score = min(1.0, element_count / 30)
        return 0.4 * menu_score + 0.3 * shortcut_score + 0.3 * density_score

    @staticmethod
    def _derive_app_name(process_name: str, title: str) -> str:
        """从进程名派生应用名（notepad.exe → Notepad）"""
        if process_name:
            base = process_name.split(".")[0]
            return base.capitalize() if base else (title or "Unknown")
        return title or "Unknown"

    # ── Win32 辅助（C04 弹窗检测）───────────────────────────────────

    @staticmethod
    def _process_id_of(hwnd: int) -> int:
        try:  # pragma: no cover
            import win32process

            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            return pid
        except Exception:
            return 0

    @staticmethod
    def _process_window_set(pid: int) -> set[int]:
        """进程当前可见顶层窗口集合"""
        windows: set[int] = set()
        if not pid:
            return windows
        try:  # pragma: no cover
            import win32gui
            import win32process

            def cb(hwnd: int, _extra) -> bool:
                if win32gui.IsWindowVisible(hwnd):
                    cls = win32gui.GetClassName(hwnd)
                    # 排除 WinUI 视觉弹窗桥（非模态对话框，不属 C04 中断信号）
                    if "SiteBridge" in cls or "PopupWindow" in cls:
                        return True
                    _, w_pid = win32process.GetWindowThreadProcessId(hwnd)
                    if w_pid == pid:
                        windows.add(hwnd)
                return True

            win32gui.EnumWindows(cb, None)
        except Exception:
            pass
        return windows

    def _has_new_process_window(self, pid: int, before: set[int]) -> bool:
        """C04：检测进程是否新增了可见顶层窗口（意外弹窗）"""
        if not pid:
            return False
        now = self._process_window_set(pid)
        return bool(now - before)

    @staticmethod
    def _sleep(seconds: float) -> None:
        import time

        time.sleep(seconds)
