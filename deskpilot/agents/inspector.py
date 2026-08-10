"""InspectorAgent：陌生软件探查（docs/03 §3.3，核心差异化）。

运行时 UIA 探查 → 生成结构化 SoftwareProfile（完全离线，不依赖 LLM）。
流程：窗口元数据 → 聚焦扫描（含容器/设值域/区域谱系标注）→ 菜单结构
      （C01 安全展开，支持受控深度）→ 快捷键提取 → 功能区聚类（树优先）
      → completeness 评分（C08）→ 视觉兜底标记（C02）。

鲁棒性设计：
- C01：每展开一个顶级菜单后立即收起 + 稳定等待 + 焦点恢复校验；
      深度探查仅对带 ExpandCollapse Pattern 的子菜单程序化展开（白名单）
- C04：展开期间检测进程新增顶层窗口（意外弹窗），计数 ≥3 时中止菜单探查，
      返回 coverage=partial 的部分 Profile
- C02：UIA 可交互元素 <30 或内容区元素密度不足时标记 uia_coverage=low，
      并在 inspection_hint 给出视觉标定通道指引（calibrate 衔接）；
      v1.3 密度判定修复"元素够但全在外壳层"的误判（PTrade 整改）
- C06：title_pattern 动态段（文件名/数字/路径）通配为 *，进程名为主键

探测问题修复批次：容器元数据落盘（virtualized_containers）、滚动容器描述符
（scroll_descriptors）、真实 DPI 采集、辅助窗口枚举（auxiliary_windows）。
"""
from __future__ import annotations

import asyncio
import logging
import re
from typing import Optional

from deskpilot.core.window_manager import WindowManager
from deskpilot.perception.uia_scanner import UIAFocusScanner
from deskpilot.profile.app_families import detect_family
from deskpilot.profile.models import (
    CalibrationInfo,
    ContainerInfo,
    ContextMenuItem,
    DialogElement,
    LaunchMethod,
    MenuPath,
    Region,
    ScrollDescriptor,
    Shortcut,
    SoftwareProfile,
    StateVariant,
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

# C02 视觉兜底触发阈值（双通道视觉补全口径：提高到 30，使半自绘软件
# 也能获得视觉补全；高覆盖软件（≥30 可交互元素）不触发，行为不变）
LOW_UIA_COVERAGE_THRESHOLD = 30
# C04 弹窗中断上限
MAX_POPUP_INTERRUPTS = 3
# C01 菜单展开稳定等待（秒）
MENU_SETTLE_SECONDS = 0.25


class InspectorAgent:
    """软件探查 Agent（签名依据 docs/03 §3.3）"""

    def __init__(self, config=None, uia_scanner: Optional[UIAFocusScanner] = None,
                 window_manager: Optional[WindowManager] = None,
                 vision_filler=None):
        self.config = config
        self.uia_scanner = uia_scanner or UIAFocusScanner()
        self.window_manager = window_manager or WindowManager()
        self.vision_filler = vision_filler  # 可注入（单测 mock）；缺省懒装配

    # ── 主流程 ───────────────────────────────────────────────────────

    async def inspect(self, hwnd: int, app_name_hint: str = "",
                      max_menu_depth: int = 2, deep: bool = False) -> SoftwareProfile:
        """探查一个陌生软件窗口，生成 SoftwareProfile（完全离线）

        max_menu_depth：菜单探查深度（2=顶级+一级子菜单，默认保持原行为；
        3=受控深度探查，仅对带 ExpandCollapse Pattern 的子菜单展开）。
        deep：v1.3 受控多页探查（P-05）——仅对带 SelectionItem Pattern 的
        TabItem 白名单逐页选中+扫描，产出 page_snapshots；需配置
        deep_inspect_enabled=True 且显式传入 deep=True 才生效。
        """
        # ① 窗口元数据
        meta = self.window_manager.get_window_meta(hwnd)
        app_name = app_name_hint or self._derive_app_name(meta.process_name, meta.title)

        # ② 双通道并行预取（docs/16 §2.3）：UIA 扫描 ∥ 截图捕获
        #    截图廉价且是视觉通道的输入，预先并行避免触发后等待
        uia_task = asyncio.ensure_future(self.uia_scanner.scan_with_meta(hwnd))
        shot_task = asyncio.ensure_future(self._capture_screenshot(hwnd))
        try:
            elements, containers_meta = await uia_task
        except Exception:
            shot_task.cancel()
            raise
        shot_png = await shot_task  # _capture_screenshot 内部吞异常，失败为 None

        containers = [ContainerInfo(
            control_type=c.get("control_type", ""),
            automation_id=c.get("automation_id"),
            name=c.get("name"),
            bounding_rect=tuple(c.get("bounding_rect", (0, 0, 0, 0))),
            has_scroll=bool(c.get("has_scroll", False)),
        ) for c in containers_meta]
        # 滚动容器描述符（v1.2 ScrollDescriptor：容器+方向+触达方式）
        scroll_descriptors = [ScrollDescriptor(
            container_name=c.get("name"),
            automation_id=c.get("automation_id"),
            control_type=c.get("control_type", ""),
            directions=c.get("directions") or ["vertical"],
            method="uia_pattern",
            has_virtualization=True,
        ) for c in containers_meta if c.get("has_scroll")]

        # ③ 菜单结构（C01 安全展开 + C04 弹窗中断检测，支持受控深度）
        menu_paths, menu_coverage = await asyncio.to_thread(
            self._detect_menus, hwnd, max_menu_depth)

        # ④ 快捷键提取（AcceleratorKey + 菜单名后缀解析）
        shortcuts = self._extract_shortcuts(elements, menu_paths)

        # ⑤ 功能区聚类
        regions = self._cluster_regions(elements, hwnd)

        # ⑤-b 参照锚点预选（v1.5.2）：从 UIA 元素中识别 S1/S2 级稳定参照
        ref_anchors = self._select_ref_anchors(elements, regions)

        # ⑥ title_pattern 生成（C06）
        title_pattern = self.build_title_pattern(meta.title)

        # ⑧ completeness 评分（C08）+ v1.3 维度分解与弱项提报
        completeness = self.compute_completeness(len(menu_paths), len(shortcuts), len(elements))
        cal_for_density = self._calibration(hwnd)
        content_count, content_density = self.compute_content_density(
            elements, cal_for_density.window_size)
        has_menubar = bool(regions.get("menubar")) if regions else False
        breakdown = self.compute_completeness_breakdown(
            len(menu_paths), len(shortcuts), len(elements),
            content_density, has_menubar=has_menubar)

        # ⑨ C02 视觉兜底标记 + 双通道视觉补全（docs/16 §2.3）
        #    v1.3 密度判定（P-01）：计数 OR 内容区密度任一不达标即 low，
        #    修复"28 个元素全在外壳层却判 high"的阈值误判
        settings = self._settings()
        uia_count = len(elements)  # 判定口径：纯 UIA 元素数（视觉补全不掩盖信号）
        low_by_count = uia_count < LOW_UIA_COVERAGE_THRESHOLD
        low_by_density = (settings.inspector_density_check
                          and (content_count < settings.inspector_min_content_elements
                               or content_density < 1.0))
        uia_coverage = "low" if (low_by_count or low_by_density) else "high"
        inspection_hint = ""
        vision_fallback_used = False
        if uia_coverage == "low":
            elements, vision_added, vision_mode = await self._vision_fallback(
                hwnd, elements, shot_png)
            if vision_added:
                vision_fallback_used = True
                inspection_hint = (f"UIA 信号稀疏，视觉通道已补全 {vision_added} 个元素"
                                   f"（source=vision/fused，CLICK_XY + 缩放守卫口径）")
            elif vision_mode == "host":
                inspection_hint = ("UIA 可交互元素不足，建议走视觉标定通道："
                                   "deskpilot_calibrate 获取截图 → 宿主视觉理解 → "
                                   "deskpilot_commit_calibration 回写元素")
            else:
                inspection_hint = ("UIA 可交互元素不足；本地视觉通道不可用且宿主无视觉能力，"
                                   "建议依赖快捷键/剪贴板通道或人工导入 Profile")
            logger.warning("UIA 可交互元素不足（%d < %d 或内容区密度不足："
                           "content=%d density=%.2f），uia_coverage=low（C02）",
                           uia_count, LOW_UIA_COVERAGE_THRESHOLD,
                           content_count, content_density)

        # ⑨-b v1.3 匿名标签页提报（P-03）：类名/空名 TabItem → 宿主标定/标注回填语义
        anonymous = self.detect_anonymous_tabs(elements)
        if anonymous:
            tab_hint = (f"发现 {len(anonymous)} 个匿名标签页（名称为类名/空），"
                        "建议标定后用 deskpilot_annotate 回填语义")
            inspection_hint = f"{inspection_hint}\n{tab_hint}" if inspection_hint else tab_hint

        # ⑩ 应用族识别（P0-2：常识快捷键兜底依据）
        app_family = detect_family(meta.process_name, meta.class_name, meta.title)

        # 窗口尺寸/真实 DPI 标定
        cal = self._calibration(hwnd)

        # 辅助窗口枚举（多窗口软件元数据，JIT 增量探查依据）
        auxiliary = self._auxiliary_windows(hwnd)

        # Profile 级语义标签（区域谱系规则标注前缀，分片检索预埋）
        semantic_tags = sorted({el.semantic_tag.split("/")[0]
                                for el in elements if el.semantic_tag})

        coverage = "full" if menu_coverage == "full" else "partial"
        # v1.3 弱项清单：breakdown 中得分 <0.3 的维度（content/vision 另判）
        weakness = [dim for dim, score in breakdown.items()
                    if score < 0.3 and dim in ("menu", "shortcut", "density")]
        if low_by_density:
            weakness.append("content_density")
        # 低覆盖且视觉通道未补全 → 视觉能力缺口（探查期 vision_calibrated 必为 False）
        if uia_coverage == "low" and not vision_fallback_used:
            weakness.append("vision")

        # ── v1.7 经验 #1：render_tier 自动判定（自绘 UI 检测）──
        render_tier = self._detect_render_tier(uia_count, content_count, content_density)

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
            virtualized_containers=containers,
            scroll_descriptors=scroll_descriptors,
            calibration_info=cal,
            completeness=round(completeness, 3),
            coverage=coverage,
            uia_coverage=uia_coverage,
            app_family=app_family,
            semantic_tags=semantic_tags,
            auxiliary_windows=auxiliary,
            inspection_hint=inspection_hint,
            vision_fallback_used=vision_fallback_used,
            completeness_breakdown=breakdown,
            coverage_weakness=sorted(set(weakness)),
            content_density=round(content_density, 3),
            anonymous_tabs=anonymous,
            ref_anchor_names=[e.name for e in ref_anchors if e.name],
            render_tier=render_tier,
        )
        # ── v1.8 改进 A：UIA 元素坐标归一化（ratio_rect + offset_from）──
        self._normalize_uia_coordinates(elements, cal.window_size, ref_anchors)
        # ── v1.8 改进 C：结构拓扑签名（DPI 不变辅助匹配）──
        self._compute_structural_signatures(elements)
        # v1.3 受控多页探查（P-05）：逐页快照摘要，供宿主逐页标定
        if deep and self._settings().deep_inspect_enabled:
            try:
                profile.page_snapshots = await asyncio.to_thread(
                    self._deep_pages, hwnd, elements)
            except Exception as e:
                logger.warning("deep 探查异常降级（不影响主 Profile）: %s", e)
        # ── v1.6 增强探查（PTrade 完整探查方案）──
        # 所有增强探查在 profile 构建后、返回前执行，结果合并到 profile
        # 每项增强独立降级，不影响其他项和主 Profile
        await self._run_enhanced_inspections(
            hwnd, profile, elements, auxiliary, deep)
        logger.info("探查完成: %s（元素=%d, 菜单=%d, 快捷键=%d, 容器=%d, 滚动=%d, "
                    "completeness=%.2f, coverage=%s, family=%s）",
                    app_name, len(profile.interactive_elements),
                    len(menu_paths), len(shortcuts),
                    len(containers), len(scroll_descriptors),
                    completeness, coverage, app_family)
        return profile

    async def _run_enhanced_inspections(self, hwnd: int,
                                        profile: SoftwareProfile,
                                        base_elements: list[UIAElement],
                                        auxiliary: list[dict],
                                        deep: bool) -> None:
        """v1.6 增强探查编排：依次执行滚动/右键/对话框/多状态/辅助窗口探查。

        每项增强独立降级，结果合并到 profile。运行于工作线程（asyncio.to_thread）
        因为底层 UIA 操作是同步的。
        """
        settings = self._settings()
        # ① 滚动探查
        if settings.scroll_explore_enabled:
            try:
                scroll_els, done = await asyncio.to_thread(
                    self._scroll_explore, hwnd, base_elements)
                if done:
                    profile.scroll_explored = True
                    before = len(profile.interactive_elements)
                    profile.interactive_elements.extend(scroll_els)
                    # 提取新增元素的快捷键
                    for el in scroll_els:
                        if el.accelerator_key and el.name:
                            sc = self.parse_shortcut(el.accelerator_key)
                            if sc:
                                profile.known_shortcuts.append(
                                    Shortcut(key=sc, action=el.name,
                                             source="inspection"))
                    logger.info("滚动探查合并: +%d 元素", len(scroll_els))
            except Exception as e:
                logger.warning("滚动探查降级: %s", e)
        # ② 右键菜单探查
        if settings.context_menu_explore_enabled:
            try:
                menus, done = await asyncio.to_thread(
                    self._context_menu_explore, hwnd, base_elements)
                if done:
                    profile.context_menu_explored = True
                    profile.context_menus = menus
                    # 右键菜单中的快捷键也合并到 known_shortcuts
                    for mi in menus:
                        if mi.shortcut:
                            profile.known_shortcuts.append(
                                Shortcut(key=mi.shortcut, action=mi.label,
                                         source="inspection"))
                    logger.info("右键菜单探查合并: %d 个菜单项", len(menus))
            except Exception as e:
                logger.warning("右键菜单探查降级: %s", e)
        # ③ 对话框探查
        if settings.dialog_explore_enabled:
            try:
                dialog_els, done = await asyncio.to_thread(
                    self._dialog_explore, hwnd, base_elements)
                if done:
                    profile.dialog_explored = True
                    profile.dialog_elements = dialog_els
                    # 对话框元素也加入 interactive_elements（带 dialog 页上下文）
                    for de in dialog_els:
                        profile.interactive_elements.append(UIAElement(
                            name=de.element_name,
                            control_type=de.control_type,
                            bounding_rect=de.bounding_rect,
                            source="uia",
                            page_context=f"dialog:{de.dialog_title[:20]}",
                            semantic_tag="dialog",
                        ))
                    logger.info("对话框探查合并: %d 个元素", len(dialog_els))
            except Exception as e:
                logger.warning("对话框探查降级: %s", e)
        # ④ 多状态探查（依赖 deep 模式）
        if deep and settings.multi_state_inspect_enabled:
            try:
                variants = await asyncio.to_thread(
                    self._multi_state_inspect, hwnd, base_elements)
                profile.state_variants = variants
                # 状态变体中的新元素名也加入 interactive_elements
                existing_names = {(el.name or "")
                                   for el in profile.interactive_elements}
                for v in variants:
                    for name in v.new_element_names:
                        if name and name not in existing_names:
                            existing_names.add(name)
                            profile.interactive_elements.append(UIAElement(
                                name=name, source="uia",
                                page_context=v.page_context,
                            ))
                logger.info("多状态探查合并: %d 个状态变体", len(variants))
            except Exception as e:
                logger.warning("多状态探查降级: %s", e)
        # ⑤ 辅助窗口增量探查
        if settings.auxiliary_window_inspect_enabled:
            try:
                aux_els, done = await asyncio.to_thread(
                    self._auxiliary_window_inspect, hwnd, auxiliary)
                if done:
                    profile.auxiliary_inspected = True
                    profile.interactive_elements.extend(aux_els)
                    logger.info("辅助窗口探查合并: +%d 元素", len(aux_els))
            except Exception as e:
                logger.warning("辅助窗口探查降级: %s", e)

    # ── 双通道视觉补全（docs/16 §2.3）───────────────────────────

    @staticmethod
    async def _capture_screenshot(hwnd: int) -> Optional[bytes]:
        """并行预取客户区截图（廉价操作）；任何失败静默返回 None，不影响主流程"""
        try:
            from deskpilot.perception.screenshot import ScreenCapture

            return await asyncio.to_thread(ScreenCapture().capture_client, hwnd)
        except Exception as e:
            logger.debug("探查期截图预取失败（视觉通道跳过）: %s", e)
            return None

    async def _vision_fallback(self, hwnd: int, elements: list[UIAElement],
                               shot_png: Optional[bytes]) -> tuple[list[UIAElement], int, str]:
        """UIA 稀疏时的视觉补全（仅在探查期触发，vision_calibrated 不置位）。

        Returns: (融合后元素列表, 视觉新增数, 模式)
        模式: "omni"（A 轨本地真并行）| "host"（B 轨宿主标定信号）| "none"

        回退铁律：视觉通道任何异常静默降级为纯 UIA 结果。
        """
        from deskpilot.config import get_settings

        settings = get_settings()
        if not settings.inspect_vision_fallback:
            return elements, 0, "none"
        if settings.omni_enabled and shot_png:
            # A 轨：本地 OmniParser sidecar 真并行（截图已预取，零等待）
            try:
                from deskpilot.perception.element_fusion import ElementFusion
                from deskpilot.perception.vision_filler import VisionBlindFiller

                filler = self.vision_filler or VisionBlindFiller(
                    omni_endpoint=settings.omni_endpoint,
                    timeout=settings.vision_inspect_timeout)
                vision_els = await asyncio.wait_for(
                    filler.fill_blind_spots(shot_png, elements),
                    timeout=settings.vision_inspect_timeout + 1.0)
                # ── v1.7 经验 #2/#3：视觉元素自动标注 semantic_tag ──
                for el in vision_els:
                    if el.source in ("vision", "fused") and not el.semantic_tag:
                        el.semantic_tag = self._auto_semantic_tag(el)
                before = len(elements)
                merged = ElementFusion().merge(elements, vision_els)
                added = len(merged) - before
                if added or any(e.source == "fused" for e in merged):
                    logger.info("A 轨视觉补全完成：新增 %d 个 vision 元素", added)
                return merged, added, "omni"
            except Exception as e:
                logger.warning("A 轨视觉补全失败（降级纯 UIA）: %s", e)
                return elements, 0, "none"
        # B 轨：host_reuse 默认——探查不阻塞，仅发标定信号由宿主异步回写
        return elements, 0, "host"

    # ── 菜单结构检测（C01 + C04）────────────────────────────────────

    def _detect_menus(self, hwnd: int, max_menu_depth: int = 2) -> tuple[list[MenuPath], str]:
        """展开 MenuBar 顶级项采集子菜单（同步，运行于工作线程）。

        max_menu_depth ≥3 时对带 ExpandCollapse Pattern 的子菜单程序化深探
        （白名单策略，不 Click 任何子项）。

        Returns: (menu_paths, coverage) coverage: "full" | "partial"（C04 中断）
        """
        try:
            import uiautomation as auto
        except ImportError:  # pragma: no cover
            return [], "partial"

        try:
            import win32gui

            if not win32gui.IsWindow(hwnd):
                return [], "partial"  # 无效句柄前置拦截：ControlFromHandle 对
                                      # 非窗口句柄可能 C 层崩溃，不可依赖 try 捕获
            try:
                # 工作线程（asyncio.to_thread）无 COM 初始化，显式初始化防崩溃
                import pythoncom

                pythoncom.CoInitialize()
            except Exception:
                pass
            root = auto.ControlFromHandle(hwnd)
        except Exception:
            root = None  # COM 异常防御（探测修复批次）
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
            top_mnemonic = self._mnemonic_of(item)  # P0-4：顶级菜单助记符
            expand_pattern = None
            try:
                # C01：优先 ExpandCollapse Pattern 程序化展开（免焦点/免鼠标，比 Click 可靠）
                expand_pattern = item.GetPattern(auto.PatternId.ExpandCollapsePattern)
                if expand_pattern is not None:
                    expand_pattern.Expand()
                else:
                    item.Click()
                self._sleep(MENU_SETTLE_SECONDS)

                sub_items, _popup_key = self._collect_popup_items(root, auto)
                if sub_items:
                    for sub_control, sub_name, accel, sub_mnemonic in sub_items:
                        shortcut = self.parse_shortcut(accel) or self.parse_shortcut_from_name(sub_name)
                        # P0-4：两级助记符齐全才记录助记符链（缺一则置 None，planner 跳过）
                        mnemonics = ([top_mnemonic, sub_mnemonic]
                                     if top_mnemonic and sub_mnemonic else None)
                        paths.append(MenuPath(
                            path=[top_name, self.clean_menu_name(sub_name)],
                            shortcut=shortcut,
                            mnemonics=mnemonics,
                            confidence=1.0,
                        ))
                        # 受控深度探查（默认 depth=2 不进入，行为不变）
                        if max_menu_depth >= 3 and sub_control is not None:
                            popup_interrupts = self._expand_submenu(
                                sub_control, [top_name, self.clean_menu_name(sub_name)],
                                depth=2, max_depth=max_menu_depth, paths=paths,
                                root=root, auto=auto, pid=pid,
                                windows_before=windows_before,
                                popup_interrupts=popup_interrupts)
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

    def _expand_submenu(self, item, prefix_path: list[str], depth: int, max_depth: int,
                        paths: list[MenuPath], root, auto, pid: int,
                        windows_before: set[int], popup_interrupts: int,
                        seen_menus: Optional[set] = None) -> int:
        """受控深度菜单探查：仅对带 ExpandCollapse Pattern 的子项程序化展开。

        白名单策略（C01 延伸）：无 Pattern 的子项一律不碰，避免误触动作项；
        每层展开后 Collapse 收起；异常静默降级。返回更新后的弹窗中断计数。
        """
        if depth >= max_depth or popup_interrupts >= MAX_POPUP_INTERRUPTS:
            return popup_interrupts
        seen_menus = seen_menus if seen_menus is not None else set()
        pattern = None
        try:
            pattern = item.GetPattern(auto.PatternId.ExpandCollapsePattern)
        except Exception:
            return popup_interrupts
        if pattern is None:
            return popup_interrupts
        try:
            pattern.Expand()
            self._sleep(MENU_SETTLE_SECONDS)
            sub_items, popup_key = self._collect_popup_items(root, auto, skip=seen_menus)
            if popup_key is not None:
                seen_menus.add(popup_key)
            if sub_items:
                for sub_control, sub_name, accel, sub_mnemonic in sub_items:
                    name = self.clean_menu_name(sub_name)
                    if not name:
                        continue
                    paths.append(MenuPath(
                        path=prefix_path + [name],
                        shortcut=self.parse_shortcut(accel) or self.parse_shortcut_from_name(sub_name),
                        confidence=0.9,  # 深探路径置信度降档
                    ))
                    if sub_control is not None:
                        popup_interrupts = self._expand_submenu(
                            sub_control, prefix_path + [name], depth + 1, max_depth,
                            paths, root, auto, pid, windows_before,
                            popup_interrupts, seen_menus)
            elif self._has_new_process_window(pid, windows_before):
                popup_interrupts += 1
                logger.warning("深探期间检测到意外弹窗（C04），计数=%d", popup_interrupts)
        except Exception as e:
            logger.debug("子菜单深探异常: %s", e)
        finally:
            try:
                pattern.Collapse()
            except Exception:
                pass
            self._sleep(0.1)
        return popup_interrupts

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
    def _collect_popup_items(root, auto,
                             skip: Optional[set] = None) -> tuple[list[tuple], object]:
        """采集当前展开的弹出菜单项 [(控件, 名称, AcceleratorKey, 助记符)]（P0-4）。

        弹窗可能在应用窗口树下，也可能是独立顶层窗口（WinUI 弹出），
        依次从应用根、桌面根两处搜索 MenuControl；skip 用于深探时排除
        已采集过的菜单（按 NativeWindowHandle 去重，不可得时回退 id）。
        第二个返回值为本次命中菜单的去重键（未命中为 None）。
        """
        skip = skip or set()
        candidates = [root]
        try:
            candidates.append(auto.GetRootControl())
        except Exception:
            pass
        # 修复（v1.3 回归排查）：tuple + generator 会抛 TypeError 被外层吞掉，
        # 导致菜单采集静默全灭；必须先物化为 tuple 再拼接
        scopes = ((True, candidates[0]),) + tuple(
            (False, s) for s in candidates[1:])
        for deep, scope in scopes:
            for popup in InspectorAgent._find_menus_in(scope, auto, deep=deep):
                try:
                    key = popup.NativeWindowHandle
                except Exception:
                    key = None
                key = key if key else id(popup)
                if key in skip:
                    continue
                items: list[tuple] = []
                try:
                    for child in popup.GetChildren():
                        if InspectorAgent._ct(child) == "MenuItem":
                            accel = ""
                            try:
                                accel = child.AcceleratorKey or ""
                            except Exception:
                                pass
                            items.append((child, child.Name or "", accel,
                                          InspectorAgent._mnemonic_of(child)))
                except Exception:
                    continue
                if items:
                    return items, key
        return [], None

    @staticmethod
    def _find_menus_in(scope, auto, deep: bool = True) -> list:
        """搜索 scope 下的 MenuControl（深探需枚举多个并列弹出菜单）。

        应用窗口树内用受限递归枚举（深）；桌面根用单点快搜（浅，
        WinUI 独立弹窗场景），避免全桌面深遍历的性能风险。
        """
        if not deep:
            try:
                popup = scope.Control(ControlType=auto.ControlType.MenuControl, searchDepth=10)
                return [popup] if popup.Exists(0.5, 0.1) else []
            except Exception:
                return []
        found: list = []

        def walk(ctrl, depth: int) -> None:
            if depth > 10 or len(found) >= 8:
                return
            try:
                children = ctrl.GetChildren()
            except Exception:
                return
            for c in children:
                if len(found) >= 8:
                    return
                if InspectorAgent._ct(c) == "Menu":
                    found.append(c)
                else:
                    walk(c, depth + 1)

        walk(scope, 0)
        return found

    @staticmethod
    def _mnemonic_of(control) -> str:
        """提取控件的 Alt 助记字符（P0-4）。

        优先 UIA AccessKey（可能带修饰键前缀，如 "Alt+F" → "F"）；
        缺失时回退菜单名中的 & 标记（"&文件" → "F" 不可得时返回空，
        中文菜单无拉丁助记符属正常情况）。
        """
        access = ""
        try:
            access = (control.AccessKey or "").strip()
        except Exception:
            pass
        if access:
            token = access.replace("+", " ").split()[-1] if "+" in access else access
            if len(token) == 1:
                return token.upper()
        try:
            raw = control.Name or ""
            idx = raw.find("&")
            if 0 <= idx < len(raw) - 1 and raw[idx + 1].isalnum():
                return raw[idx + 1].upper()
        except Exception:
            pass
        return ""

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
        """功能区聚类：UIA 树优先（semantic_tag 区域谱系前缀），Y 轴比例兜底"""
        try:
            left, top, right, bot = self.window_manager.get_client_rect(hwnd)
            height = max(1, bot - top)
        except Exception:
            height = 1080

        buckets: dict[str, list[str]] = {"menubar": [], "toolbar": [], "content": [], "statusbar": []}
        _TAG_REGIONS = {"menubar", "toolbar", "statusbar"}
        for el in elements:
            _x, y, _w, h = el.bounding_rect
            ratio = y / height if height else 0
            el_id = el.automation_id or el.name or el.fallback_id
            # 树优先：祖先链谱系标注（修复固定比例阈值对侧边栏布局的误判）
            tag_region = el.semantic_tag.split("/")[0] if el.semantic_tag else ""
            if tag_region in _TAG_REGIONS:
                buckets[tag_region].append(el_id)
            elif el.control_type in ("MenuBar", "MenuItem") and ratio < 0.15:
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

    def _select_ref_anchors(self, elements: list[UIAElement],
                              regions: dict) -> list[UIAElement]:
        """v1.5.2 参照锚点预选：从 UIA 元素中识别 S1/S2 级稳定参照锚点。

        评分规则（按结构稳定性 + UIA 可重定位性）：
          +3: semantic_tag 以 toolbar/statusbar 开头（结构固定区）
          +2: semantic_tag 以 menubar 开头
          +2: control_type 属于 {Button, ToggleButton, SplitButton, TabItem, MenuItem}
          +1: automation_id 非空（UIA 可重定位）
          +1: name 非空且非通用名
          +1: source == "uia"（非视觉补全元素）
          -2: control_type 属于 {Pane, Group, ListItem}（通用容器，不可靠）

        仅保留评分 >= 3 的元素，按评分降序取 Top-8。
        >= 5 → S1（结构固定），>= 3 → S2（半稳定）。
        """
        _STABLE_TYPES = {"Button", "ToggleButton", "SplitButton", "TabItem", "MenuItem"}
        _GENERIC_TYPES = {"Pane", "Group", "ListItem"}
        _GENERIC_NAMES = {"Pane", "Group", "Container", "Content", "Border", "Grid"}
        _MAX_REF_ANCHORS = 8

        scored: list[tuple[int, UIAElement]] = []
        for el in elements:
            score = 0
            tag_region = el.semantic_tag.split("/")[0] if el.semantic_tag else ""

            # 结构区域加分
            if tag_region in ("toolbar", "statusbar"):
                score += 3
            elif tag_region == "menubar":
                score += 2

            # 控件类型加分
            if el.control_type in _STABLE_TYPES:
                score += 2
            elif el.control_type in _GENERIC_TYPES:
                score -= 2

            # UIA 可重定位性
            if el.automation_id:
                score += 1

            # 名称质量
            name = (el.name or "").strip()
            if name and name not in _GENERIC_NAMES:
                score += 1

            # 来源可信度
            if el.source == "uia":
                score += 1

            if score >= 3:
                scored.append((score, el))

        # 按评分降序取 Top-K，仅对入选元素设置标记
        scored.sort(key=lambda t: t[0], reverse=True)
        top_k = scored[:_MAX_REF_ANCHORS]
        result = []
        for sc, el in top_k:
            el.is_ref_anchor = True
            el.ref_stability = "S1" if sc >= 5 else "S2"
            result.append(el)
        if result:
            logger.info("参照锚点预选: %d 个（S1=%d, S2=%d）",
                        len(result),
                        sum(1 for e in result if e.ref_stability == "S1"),
                        sum(1 for e in result if e.ref_stability == "S2"))
        return result

    # ── v1.8 改进 A：探查阶段 UIA 元素坐标归一化（跨分辨率可移植）──

    @staticmethod
    def _normalize_uia_coordinates(
        elements: list[UIAElement],
        window_size: tuple[int, int],
        ref_anchors: list[UIAElement],
    ) -> int:
        """为 UIA 元素补算 ratio_rect 和 offset_from（纯算术，无需截图）。

        与标定阶段 learning.py 计算口径一致，区别：
        - 不需要截图（无 anchor_signature 采集）
        - 参照锚点来自 UIA 预选结果（is_ref_anchor=True）+ 全部 UIA 元素
        - 仅处理 source="uia" 且有 name 和有效 bbox 的元素

        Returns: 已归一化的元素数量
        """
        if not window_size or window_size == (0, 0):
            return 0
        from deskpilot.perception.coord_mapper import rect_to_ratio

        # 构造参照锚点池（供 offset_from 选择）
        ref_pool: list[dict] = []
        for e in ref_anchors:
            if e.name and e.is_ref_anchor:
                ref_pool.append({"name": e.name, "bbox": e.bounding_rect})
        # 补充所有有名称的 UIA 元素作为候选参照（扩大选择范围）
        all_pool = ref_pool + [
            {"name": e.name, "bbox": e.bounding_rect}
            for e in elements if e.name and e.source == "uia"
            and e.bounding_rect != (0, 0, 0, 0)
        ]

        count = 0
        for el in elements:
            if el.source != "uia" or not el.name:
                continue
            if el.bounding_rect == (0, 0, 0, 0):
                continue
            # ratio_rect：归一化比例 bbox
            el.ratio_rect = list(rect_to_ratio(el.bounding_rect, window_size))
            # offset_from：X/Y 轴分离偏移
            el.offset_from = InspectorAgent._compute_uia_offset_from(
                el.bounding_rect, all_pool, el.name
            )
            count += 1
        if count:
            logger.info("UIA 坐标归一化: %d 个元素（ratio_rect + offset_from）", count)
        return count

    @staticmethod
    def _compute_uia_offset_from(
        bbox: tuple[int, int, int, int],
        all_elements: list[dict],
        self_name: str,
    ) -> Optional[dict]:
        """计算 bbox 中心相对于参照锚点的 X/Y 轴分离偏移（与 learning.py 同口径）。

        X 轴：优先选目标左侧最近锚点；Y 轴：优先选目标上方最近锚点。
        无合适参照时回退窗口左上角。
        """
        cx = bbox[0] + bbox[2] // 2
        cy = bbox[1] + bbox[3] // 2

        candidates = [e for e in all_elements
                      if e.get("name") and e["name"] != self_name]
        if not candidates:
            return {"ref": "__window_top_left__", "dx": cx, "dy": cy}

        # ── X 轴参照：选目标左侧 X 最大的锚点 ──
        left_refs = [e for e in candidates
                     if (e["bbox"][0] + e["bbox"][2] // 2) < bbox[0]]
        if left_refs:
            x_ref = max(left_refs,
                        key=lambda e: e["bbox"][0] + e["bbox"][2] // 2)
        else:
            x_ref = min(candidates,
                        key=lambda e: e["bbox"][0] + e["bbox"][2] // 2)
        x_ref_cx = x_ref["bbox"][0] + x_ref["bbox"][2] // 2

        # ── Y 轴参照：选目标上方 Y 最大的锚点 ──
        top_refs = [e for e in candidates
                    if (e["bbox"][1] + e["bbox"][3] // 2) < bbox[1]]
        if top_refs:
            y_ref = max(top_refs,
                        key=lambda e: e["bbox"][1] + e["bbox"][3] // 2)
        else:
            y_ref = min(candidates,
                        key=lambda e: e["bbox"][1] + e["bbox"][3] // 2)
        y_ref_cy = y_ref["bbox"][1] + y_ref["bbox"][3] // 2

        return {
            "x": {"ref": x_ref["name"], "dx": cx - x_ref_cx},
            "y": {"ref": y_ref["name"], "dy": cy - y_ref_cy},
        }

    # ── v1.8 改进 C：结构拓扑签名（DPI 不变辅助匹配，docs/20 §9.5）──

    @staticmethod
    def _compute_structural_signatures(elements: list[UIAElement], k: int = 5) -> int:
        """为所有有效 UIA 元素计算结构拓扑签名。

        签名描述目标元素与最近邻 k 个元素的空间关系（方位、距离比、类型），
        对 DPI 缩放不变（仅依赖归一化距离比和角度），辅助 anchor_signature
        在跨 DPI 场景下的匹配。

        Returns: 已计算签名的元素数量
        """
        from deskpilot.perception.pixel_locator import compute_structural_signature

        # 构建全局 bbox+类型列表（含所有有效元素）
        all_bboxes: list[tuple[tuple[int, int, int, int], str]] = [
            (el.bounding_rect, el.control_type)
            for el in elements
            if el.bounding_rect != (0, 0, 0, 0)
        ]
        if len(all_bboxes) < 2:
            return 0

        count = 0
        for el in elements:
            if el.bounding_rect == (0, 0, 0, 0):
                continue
            sig = compute_structural_signature(el.bounding_rect, all_bboxes, k)
            if sig:
                el.structural_sig = sig
                count += 1
        if count:
            logger.info("结构拓扑签名: %d 个元素（k=%d）", count, k)
        return count

    def _calibration(self, hwnd: int) -> CalibrationInfo:
        try:
            left, top, right, bot = self.window_manager.get_client_rect(hwnd)
            return CalibrationInfo(window_size=(right - left, bot - top),
                                   dpi=self._detect_dpi(hwnd))
        except Exception:
            return CalibrationInfo(window_size=(0, 0), dpi=self._detect_dpi(hwnd))

    @staticmethod
    def _detect_dpi(hwnd: int) -> int:
        """真实 DPI 采集（修复硬编码 96）：GetDpiForWindow 优先，
        GetDeviceCaps 回退，均不可用时默认 96"""
        try:  # pragma: no cover - 依赖真实系统
            import ctypes

            dpi = ctypes.windll.user32.GetDpiForWindow(hwnd)
            if dpi:
                return int(dpi)
        except Exception:
            pass
        try:  # pragma: no cover
            import ctypes

            user32 = ctypes.windll.user32
            gdi32 = ctypes.windll.gdi32
            hdc = user32.GetDC(hwnd)
            if hdc:
                dpi = gdi32.GetDeviceCaps(hdc, 88)  # LOGPIXELSX
                user32.ReleaseDC(hwnd, hdc)
                if dpi:
                    return int(dpi)
        except Exception:
            pass
        return 96

    # ── 纯逻辑工具（可单测）────────────────────────────────────────

    @staticmethod
    def clean_menu_name(name: str) -> str:
        """清理菜单名：去除加速器后缀、& 助记标记与首尾空白"""
        if not name:
            return ""
        cleaned = _ACCEL_SUFFIX_RE.sub("", name).replace("&", "")
        return cleaned.strip()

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

    # ── v1.3 探查可信扩展（PTrade 整改批次）────────────────────

    @staticmethod
    def _settings():
        from deskpilot.config import get_settings

        return get_settings()

    @staticmethod
    def compute_content_density(elements: list[UIAElement],
                                window_size: tuple[int, int],
                                px_per_element: int = 80000
                                ) -> tuple[int, float]:
        """内容区元素密度（P-01）：剔除外壳层后的元素数 / 标准面积单元。

        内容区口径与 _cluster_regions 一致：semantic_tag 谱系优先，
        Y 轴比例兜底（0.15~0.92 之间非顶栏类控件）。返回 (content_count, density)，
        density < 1.0 即判为密度不足（每 px_per_element px² 应≥1 个元素）。
        """
        win_w, win_h = window_size
        if win_w <= 0 or win_h <= 0:
            win_w, win_h = 2560, 1440  # 尺寸不可得时用常见分辨率兜底
        height = max(1, win_h)
        content = 0
        for el in elements:
            _x, y, _w, _h = el.bounding_rect
            ratio = y / height
            tag_region = el.semantic_tag.split("/")[0] if el.semantic_tag else ""
            if tag_region == "content":
                content += 1
            elif tag_region in ("menubar", "toolbar", "statusbar"):
                continue
            elif el.control_type in ("MenuBar", "MenuItem") and ratio < 0.15:
                continue
            elif ratio < 0.15 and el.control_type in (
                    "Button", "ToggleButton", "SplitButton", "ComboBox", "TabItem"):
                continue
            elif ratio > 0.92:
                continue
            else:
                content += 1
        # 内容区面积近似：客户区 × 0.7（0.15~0.92 带）
        content_area = win_w * win_h * 0.7
        units = max(1.0, content_area / max(1, px_per_element))
        return content, content / units

    @staticmethod
    def compute_completeness_breakdown(menu_count: int, shortcut_count: int,
                                        element_count: int, content_density: float,
                                        has_menubar: bool = True) -> dict[str, float]:
        """C08 维度分解（P-04）：无菜单栏布局时 menu 维不参与加权（权重重归一），
        避免现代布局应用机械性失分；弱项由调用方按阈值提取。"""
        menu_score = min(1.0, menu_count / 10)
        shortcut_score = min(1.0, shortcut_count / 5)
        density_score = min(1.0, element_count / 30)
        content_score = min(1.0, max(0.0, content_density))
        if has_menubar:
            weighted = (0.4 * menu_score + 0.3 * shortcut_score
                        + 0.2 * density_score + 0.1 * content_score)
        else:
            # 无菜单栏：menu 权重重归一到 shortcut/density/content
            weighted = (0.45 * shortcut_score + 0.35 * density_score
                        + 0.20 * content_score)
            menu_score = -1.0  # 标记 not_applicable（调用方序列化时转文案）
        return {"menu": round(menu_score, 3), "shortcut": round(shortcut_score, 3),
                "density": round(density_score, 3), "content": round(content_score, 3),
                "weighted": round(weighted, 3)}

    @staticmethod
    def detect_anonymous_tabs(elements: list[UIAElement]) -> list[dict]:
        """匿名标签页提报（P-03）：名称为空/类名（含点号命名空间）的 TabItem。

        返回 [{index, name, bbox}]，供 inspection_hint 引导宿主标定/标注回填。
        """
        tabs = [el for el in elements if el.control_type == "TabItem"]
        if len(tabs) < 2:
            return []
        anonymous: list[dict] = []
        for i, el in enumerate(tabs):
            name = (el.name or "").strip()
            is_anon = (not name) or ("." in name and " " not in name)
            if is_anon:
                anonymous.append({"index": i, "name": name,
                                  "bbox": list(el.bounding_rect)})
        # 全部同名（懒加载插件批量重名）也视为匿名
        if not anonymous and len({(el.name or "") for el in tabs}) == 1:
            anonymous = [{"index": i, "name": (el.name or ""),
                          "bbox": list(el.bounding_rect)}
                         for i, el in enumerate(tabs)]
        return anonymous

    # ── v1.3 受控多页探查（P-05，运行于工作线程）────────────────

    def _deep_pages(self, hwnd: int, base_elements: list[UIAElement],
                    settle: float = 0.4, max_pages: int = 8) -> list[dict]:
        """逐页快照：仅对带 SelectionItem Pattern 的 TabItem 白名单选中+扫描。

        安全闸：不 Click 任何动作按钮；C04 同源弹窗检测（新增顶层窗口即中止）；
        结束恢复初始选中页；任何异常静默降级返回已采集部分。
        返回 [{index, name, bbox, element_count, new_names}]，不存截图本体。
        """
        try:
            import uiautomation as auto
        except ImportError:  # pragma: no cover
            return []
        try:
            if not self._window_alive(hwnd):
                return []
            root = auto.ControlFromHandle(hwnd)
            tab_control = root.Control(ControlType=auto.ControlType.TabControl,
                                       searchDepth=6)
            if not tab_control.Exists(1, 0.1):
                return []
            items = [c for c in tab_control.GetChildren()
                     if self._ct(c) == "TabItem"][:max_pages]
            if len(items) < 2:
                return []
            # 弹窗检测基线（C04 同源）
            pid = self._process_id_of(hwnd)
            windows_before = self._process_window_set(pid)
            popup_interrupts = 0
            # 记录初始选中页用于恢复
            initial_idx = None
            for i, item in enumerate(items):
                try:
                    sel = item.GetPattern(auto.PatternId.SelectionItemPattern)
                    if sel is not None and sel.CurrentIsSelected:
                        initial_idx = i
                        break
                except Exception:
                    continue
            base_names = {(el.name or "") for el in base_elements}
            snapshots: list[dict] = []
            for i, item in enumerate(items):
                pattern = None
                try:
                    pattern = item.GetPattern(auto.PatternId.SelectionItemPattern)
                except Exception:
                    continue
                if pattern is None:
                    continue  # 白名单：无 SelectionItem Pattern 的页不碰
                try:
                    pattern.Select()
                    self._sleep(settle)
                    if self._has_new_process_window(pid, windows_before):
                        popup_interrupts += 1
                        logger.warning("deep 探查检测到意外弹窗（C04），中止")
                        break
                    if popup_interrupts >= MAX_POPUP_INTERRUPTS:
                        break
                    page_els, _ = self._scan_sync(hwnd)
                    new_names = sorted({(e.name or "") for e in page_els
                                        if e.name and e.name not in base_names})[:20]
                    try:
                        rect = item.BoundingRectangle
                        bbox = [rect.left, rect.top,
                                rect.right - rect.left, rect.bottom - rect.top]
                    except Exception:
                        bbox = [0, 0, 0, 0]
                    snapshots.append({"index": i, "name": item.Name or "",
                                      "bbox": bbox,
                                      "element_count": len(page_els),
                                      "new_names": new_names})
                except Exception as e:
                    logger.debug("deep 探查第 %d 页异常（跳过）: %s", i, e)
            # 恢复初始选中页
            if initial_idx is not None and initial_idx < len(items):
                try:
                    sel = items[initial_idx].GetPattern(
                        auto.PatternId.SelectionItemPattern)
                    if sel is not None:
                        sel.Select()
                        self._sleep(0.2)
                except Exception:
                    pass
            logger.info("deep 探查完成：%d 页快照", len(snapshots))
            return snapshots
        except Exception as e:
            logger.warning("deep 探查整体异常降级: %s", e)
            return []

    # ── v1.6 增强探查（PTrade 完整探查方案）──────────────────────

    def _scroll_explore(self, hwnd: int,
                        base_elements: list[UIAElement]) -> tuple[list[UIAElement], bool]:
        """滚动探查：对可滚动区域执行滚轮操作，发现新元素后合并。

        策略：发送 PageDown 键滚动内容区，每次滚动后重新扫描，
        将新出现的元素名合并到结果中。最多滚动 scroll_explore_steps 步。
        结束后恢复初始滚动位置（Ctrl+Home）。
        Returns: (新增元素列表, 是否已执行)
        """
        settings = self._settings()
        if not settings.scroll_explore_enabled:
            return [], False
        try:
            import uiautomation as auto
        except ImportError:
            return [], False
        if not self._window_alive(hwnd):
            return [], False
        max_steps = settings.scroll_explore_steps
        settle = settings.scroll_explore_settle
        base_names = {(el.name or "") for el in base_elements if el.name}
        new_elements: list[UIAElement] = []
        seen_names: set[str] = set(base_names)
        try:
            for step in range(max_steps):
                # 发送 PageDown 滚动内容区
                auto.SendKeys("{PageDown}")
                self._sleep(settle)
                if not self._window_alive(hwnd):
                    break
                page_els, _ = self._scan_sync(hwnd)
                step_new = 0
                for el in page_els:
                    name = el.name or ""
                    if name and name not in seen_names:
                        seen_names.add(name)
                        new_elements.append(el)
                        step_new += 1
                logger.debug("滚动探查第 %d 步：新增 %d 个元素", step + 1, step_new)
                # 连续两步无新元素 → 已到底部，提前结束
                if step_new == 0 and step >= 1:
                    break
            # 恢复初始滚动位置
            auto.SendKeys("^{Home}")
            self._sleep(settle)
            logger.info("滚动探查完成：新增 %d 个元素（%d 步）",
                        len(new_elements), max_steps)
        except Exception as e:
            logger.warning("滚动探查异常降级: %s", e)
        return new_elements, True

    def _context_menu_explore(self, hwnd: int,
                               base_elements: list[UIAElement]) -> tuple[list[ContextMenuItem], bool]:
        """右键菜单探查：对关键元素区域发送右键，采集弹出菜单项。

        v1.7 增强：
        - 内容感知：优先选取有实际内容的区域（非纯背景），避免空区域右键无菜单
        - OCR 兜底：UIA 无法检测菜单时，记录视觉检测到的菜单弹出区域
        Returns: (右键菜单项列表, 是否已执行)
        """
        settings = self._settings()
        if not settings.context_menu_explore_enabled:
            return [], False
        try:
            import uiautomation as auto
            import win32api
            import win32gui
        except ImportError:
            return [], False
        if not self._window_alive(hwnd):
            return [], False
        max_targets = settings.context_menu_max_targets
        # 选取右键探查目标：Button/ListItem/DataItem 等非外壳层元素
        target_types = {"Button", "ListItem", "DataItem", "Edit",
                        "ToggleButton", "MenuItem"}
        candidates = [el for el in base_elements
                      if el.control_type in target_types
                      and el.bounding_rect != (0, 0, 0, 0)]
        # ─ v1.7 经验 #7：内容感知排序 ──
        # 优先内容区（y 在 60~1100 之间，x > 50），按 Y 排序
        content_candidates = [
            el for el in candidates
            if 60 < el.bounding_rect[1] < 1100 and el.bounding_rect[0] > 50
        ]
        content_candidates.sort(key=lambda e: e.bounding_rect[1])
        # 补充非内容区目标（工具栏等）
        other_candidates = [el for el in candidates if el not in content_candidates]
        candidates = (content_candidates + other_candidates)[:max_targets]
        if not candidates:
            return [], False
        menus: list[ContextMenuItem] = []
        seen_labels: set[str] = set()
        # 获取客户区左上角屏幕坐标（用于坐标换算）
        try:
            left, top = win32gui.ClientToScreen(hwnd, (0, 0))
        except Exception:
            left, top = 0, 0
        for el in candidates:
            if not self._window_alive(hwnd):
                break
            cx, cy, cw, ch = el.bounding_rect
            # 客户区坐标 → 屏幕坐标
            sx, sy = left + cx + cw // 2, top + cy + ch // 2
            trigger_name = el.name or el.fallback_id
            try:
                # 发送右键点击
                win32api.SetCursorPos((sx, sy))
                self._sleep(0.1)
                win32api.mouse_event(0x0008, sx, sy, 0, 0)  # RIGHTDOWN
                self._sleep(0.05)
                win32api.mouse_event(0x0010, sx, sy, 0, 0)  # RIGHTUP
                self._sleep(0.5)  # 增加等待时间，给自绘菜单更多渲染时间
                # 采集弹出菜单
                root = auto.GetRootControl()
                menu_found = False
                for popup in self._find_menus_in(root, auto, deep=False):
                    menu_found = True
                    try:
                        for child in popup.GetChildren():
                            if self._ct(child) == "MenuItem":
                                label = (child.Name or "").strip()
                                if not label or label in seen_labels:
                                    continue
                                seen_labels.add(label)
                                accel = ""
                                try:
                                    accel = child.AcceleratorKey or ""
                                except Exception:
                                    pass
                                shortcut = self.parse_shortcut(accel) or \
                                    self.parse_shortcut_from_name(label)
                                menus.append(ContextMenuItem(
                                    label=self.clean_menu_name(label),
                                    shortcut=shortcut,
                                    path=[trigger_name,
                                          self.clean_menu_name(label)],
                                    trigger_element=trigger_name,
                                    source="uia",
                                ))
                    except Exception:
                        continue
                # ── v1.7 经验 #8：OCR 兜底 ──
                # UIA 未找到菜单，但记录为视觉检测到的菜单区域
                if not menu_found:
                    # 记录为未解析菜单（供后续 OCR 或人工标定）
                    menus.append(ContextMenuItem(
                        label=f"[未解析菜单]",
                        path=[trigger_name],
                        trigger_element=trigger_name,
                        source="ocr",
                        ocr_confidence=0.0,
                        menu_bbox=(cx, cy, cw, ch),
                    ))
                # 关闭右键菜单
                auto.SendKeys("{Esc}")
                self._sleep(0.2)
            except Exception as e:
                logger.debug("右键探查 [%s] 异常: %s", trigger_name, e)
                try:
                    auto.SendKeys("{Esc}")
                except Exception:
                    pass
                self._sleep(0.1)
        # 过滤掉纯占位的未解析菜单（仅保留有实际菜单项的）
        # 但保留 menu_bbox 记录供后续 OCR 处理
        logger.info("右键菜单探查完成：%d 个菜单项（%d 个目标）",
                    len([m for m in menus if m.source == "uia"]), len(candidates))
        return menus, True

    def _dialog_explore(self, hwnd: int,
                        base_elements: list[UIAElement]) -> tuple[list[DialogElement], bool]:
        """对话框探查：点击可能触发对话框的按钮，采集对话框内元素后关闭。

        策略：选取名称含「设置/导入/导出/新建/关于/选项/配置」等的 Button，
        点击后检测是否新增顶层窗口（C04 同源），若有则扫描其元素，
        然后关闭对话框（Alt+F4 或关闭按钮）。最多探查 dialog_explore_max_triggers 个。
        Returns: (对话框元素列表, 是否已执行)
        """
        settings = self._settings()
        if not settings.dialog_explore_enabled:
            return [], False
        try:
            import uiautomation as auto
            import win32api
            import win32gui
            import win32con
        except ImportError:
            return [], False
        if not self._window_alive(hwnd):
            return [], False
        max_triggers = settings.dialog_explore_max_triggers
        timeout = settings.dialog_explore_timeout
        # 筛选可能触发对话框的按钮
        dialog_keywords = {"设置", "导入", "导出", "新建", "关于", "选项",
                           "配置", "属性", "首选项", "偏好", "管理", "模板",
                           "查找", "替换", "打开", "另存", "打印", "连接"}
        candidates = [el for el in base_elements
                      if el.control_type in ("Button", "MenuItem")
                      and el.name
                      and any(kw in el.name for kw in dialog_keywords)]
        candidates = candidates[:max_triggers]
        if not candidates:
            return [], False
        dialog_els: list[DialogElement] = []
        pid = self._process_id_of(hwnd)
        # 获取客户区坐标换算参数
        try:
            left, top = win32gui.ClientToScreen(hwnd, (0, 0))
        except Exception:
            left, top = 0, 0
        for el in candidates:
            if not self._window_alive(hwnd):
                break
            trigger_name = el.name or ""
            windows_before = self._process_window_set(pid)
            cx, cy, cw, ch = el.bounding_rect
            sx, sy = left + cx + cw // 2, top + cy + ch // 2
            try:
                # 点击按钮
                win32api.SetCursorPos((sx, sy))
                self._sleep(0.1)
                win32api.mouse_event(0x0002, sx, sy, 0, 0)  # LEFTDOWN
                self._sleep(0.05)
                win32api.mouse_event(0x0004, sx, sy, 0, 0)  # LEFTUP
                self._sleep(timeout)
                # 检测是否新增窗口
                windows_after = self._process_window_set(pid)
                new_hwnds = windows_after - windows_before
                if new_hwnds:
                    for new_h in new_hwnds:
                        try:
                            title = win32gui.GetWindowText(new_h)
                            # 扫描对话框元素
                            root = auto.ControlFromHandle(new_h)
                            for child in root.GetChildren():
                                self._collect_dialog_elements(
                                    child, title, trigger_name, dialog_els, depth=0)
                        except Exception:
                            continue
                        # 关闭对话框
                        try:
                            win32gui.PostMessage(new_h, win32con.WM_CLOSE, 0, 0)
                        except Exception:
                            auto.SendKeys("{Esc}")
                        self._sleep(0.3)
                else:
                    # 未检测到新窗口，可能是在窗口内的面板展开
                    # 尝试 Esc 关闭
                    auto.SendKeys("{Esc}")
                    self._sleep(0.2)
            except Exception as e:
                logger.debug("对话框探查 [%s] 异常: %s", trigger_name, e)
                try:
                    auto.SendKeys("{Esc}")
                except Exception:
                    pass
                self._sleep(0.2)
        logger.info("对话框探查完成：%d 个元素（%d 个触发按钮）",
                    len(dialog_els), len(candidates))
        return dialog_els, True

    def _collect_dialog_elements(self, control, dialog_title: str,
                                 trigger_button: str,
                                 result: list[DialogElement],
                                 depth: int) -> None:
        """递归采集对话框内的交互元素"""
        if depth > 6:
            return
        try:
            import uiautomation as auto

            ct = self._ct(control)
            name = control.Name or ""
            # 只采集有交互意义的控件类型
            interactive_types = {"Button", "Edit", "ComboBox", "CheckBox",
                                 "RadioButton", "TabItem", "ListItem",
                                 "Spinner", "Slider"}
            if ct in interactive_types and name:
                try:
                    rect = control.BoundingRectangle
                    bbox = (rect.left, rect.top,
                            rect.right - rect.left, rect.bottom - rect.top)
                except Exception:
                    bbox = (0, 0, 0, 0)
                result.append(DialogElement(
                    dialog_title=dialog_title,
                    element_name=name,
                    control_type=ct,
                    bounding_rect=bbox,
                    trigger_button=trigger_button,
                ))
            for child in control.GetChildren():
                self._collect_dialog_elements(
                    child, dialog_title, trigger_button, result, depth + 1)
        except Exception:
            pass

    def _multi_state_inspect(self, hwnd: int,
                             base_elements: list[UIAElement]) -> list[StateVariant]:
        """多状态探查：在 deep 探查基础上，对每个标签页尝试触发状态变化并记录。

        策略：对每个标签页，记录初始元素集，然后尝试点击页内按钮触发状态变化，
        再次扫描记录新增元素，最后恢复初始状态。
        当前实现为记录 deep 探查的页快照信息作为状态变体。
        Returns: 状态变体列表
        """
        settings = self._settings()
        if not settings.multi_state_inspect_enabled:
            return []
        # 多状态探查依赖 deep 探查的页快照数据
        # 此处将 page_snapshots 转化为 StateVariant 格式
        variants: list[StateVariant] = []
        try:
            import uiautomation as auto
        except ImportError:
            return variants
        if not self._window_alive(hwnd):
            return variants
        try:
            root = auto.ControlFromHandle(hwnd)
            tab_control = root.Control(
                ControlType=auto.ControlType.TabControl, searchDepth=6)
            if not tab_control.Exists(1, 0.1):
                return variants
            items = [c for c in tab_control.GetChildren()
                     if self._ct(c) == "TabItem"][:8]
            if len(items) < 2:
                return variants
            base_names = {(el.name or "") for el in base_elements if el.name}
            for i, item in enumerate(items):
                pattern = None
                try:
                    pattern = item.GetPattern(
                        auto.PatternId.SelectionItemPattern)
                except Exception:
                    continue
                if pattern is None:
                    continue
                try:
                    pattern.Select()
                    self._sleep(0.5)
                    if not self._window_alive(hwnd):
                        break
                    page_els, _ = self._scan_sync(hwnd)
                    new_names = sorted(
                        {(e.name or "") for e in page_els
                         if e.name and e.name not in base_names})[:30]
                    tab_name = item.Name or f"Tab_{i}"
                    # 类名标签页提取语义名
                    if "." in tab_name and " " not in tab_name:
                        tab_name = f"Page_{i}"
                    variants.append(StateVariant(
                        state_name=f"{tab_name}-default",
                        page_context=tab_name,
                        new_element_names=new_names,
                        element_count=len(page_els),
                    ))
                except Exception as e:
                    logger.debug("多状态探查第 %d 页异常: %s", i, e)
            logger.info("多状态探查完成：%d 个状态变体", len(variants))
        except Exception as e:
            logger.warning("多状态探查整体异常降级: %s", e)
        return variants

    def _auxiliary_window_inspect(self, main_hwnd: int,
                                  auxiliary: list[dict]
                                  ) -> tuple[list[UIAElement], bool]:
        """辅助窗口增量探查：对同进程的辅助窗口做完整 UIA 扫描。

        对 auxiliary_windows 中记录的每个辅助窗口，尝试定位句柄并扫描，
        将新元素合并到主 Profile。跳过 WinUI 视觉桥（SiteBridge/PopupWindow）。
        Returns: (新增元素列表, 是否已执行)
        """
        settings = self._settings()
        if not settings.auxiliary_window_inspect_enabled:
            return [], False
        if not auxiliary:
            return [], False
        try:
            import win32gui
            import win32process
        except ImportError:
            return [], False
        main_pid = self._process_id_of(main_hwnd)
        if not main_pid:
            return [], False
        new_elements: list[UIAElement] = []
        # 枚举同进程的所有可见顶层窗口
        aux_hwnds: list[int] = []
        try:
            def cb(hwnd: int, _extra) -> bool:
                if hwnd != main_hwnd and win32gui.IsWindowVisible(hwnd):
                    cls = win32gui.GetClassName(hwnd)
                    if "SiteBridge" not in cls and "PopupWindow" not in cls:
                        _, w_pid = win32process.GetWindowThreadProcessId(hwnd)
                        if w_pid == main_pid:
                            aux_hwnds.append(hwnd)
                return True
            win32gui.EnumWindows(cb, None)
        except Exception:
            pass
        for aux_h in aux_hwnds:
            try:
                els, _ = self._scan_sync(aux_h)
                if els:
                    # 为辅助窗口元素添加来源标记
                    for el in els:
                        el.source = "uia"
                        if not el.page_context:
                            try:
                                title = win32gui.GetWindowText(aux_h)
                                el.page_context = f"aux:{title[:20]}" if title else "aux"
                            except Exception:
                                el.page_context = "aux"
                    new_elements.extend(els)
                    logger.info("辅助窗口探查: %s → %d 个元素",
                                win32gui.GetWindowText(aux_h)[:30], len(els))
            except Exception as e:
                logger.debug("辅助窗口探查异常: %s", e)
        logger.info("辅助窗口增量探查完成：%d 个新元素（%d 个窗口）",
                    len(new_elements), len(aux_hwnds))
        return new_elements, True

    def _scan_sync(self, hwnd: int) -> tuple[list[UIAElement], list[dict]]:
        """同步扫描包装（工作线程内避免嵌套事件循环）：scan_with_meta 是协程，
        此处用新建事件循环运行；失败返回空。"""
        try:
            loop = asyncio.new_event_loop()
            try:
                return loop.run_until_complete(
                    self.uia_scanner.scan_with_meta(hwnd))
            finally:
                loop.close()
        except Exception as e:
            logger.debug("deep 探查同步扫描失败: %s", e)
            return [], []

    @staticmethod
    def _window_alive(hwnd: int) -> bool:
        """窗口存活前置拦截（C 层崩溃防护，双通道批次同源）"""
        try:  # pragma: no cover - 依赖真实系统
            import ctypes

            return bool(ctypes.windll.user32.IsWindow(hwnd))
        except Exception:
            return True

    @staticmethod
    def _derive_app_name(process_name: str, title: str) -> str:
        """从进程名派生应用名（notepad.exe → Notepad）"""
        if process_name:
            base = process_name.split(".")[0]
            return base.capitalize() if base else (title or "Unknown")
        return title or "Unknown"

    def _auxiliary_windows(self, hwnd: int) -> list[dict]:
        """辅助窗口枚举：同进程其他可见顶层窗口元数据（title/class，不存易变 hwnd），
        供多窗口软件 JIT 增量探查定位"""
        pid = self._process_id_of(hwnd)
        if not pid:
            return []
        aux: list[dict] = []
        try:  # pragma: no cover - 依赖真实系统
            import win32gui
            import win32process

            def cb(h: int, _extra) -> bool:
                if h != hwnd and win32gui.IsWindowVisible(h):
                    cls = win32gui.GetClassName(h)
                    if "SiteBridge" not in cls and "PopupWindow" not in cls:
                        _, w_pid = win32process.GetWindowThreadProcessId(h)
                        if w_pid == pid:
                            aux.append({"title": win32gui.GetWindowText(h),
                                        "class_name": cls})
                return True

            win32gui.EnumWindows(cb, None)
        except Exception:
            pass
        return aux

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

    # ── v1.7 经验落地（PTrade 实操）────────────────────────────────

    @staticmethod
    def _detect_render_tier(uia_count: int, content_count: int,
                            content_density: float) -> str:
        """v1.7 经验 #1：根据 UIA 元素数自动判定 UI 渲染层级。

        判定逻辑：
        - uia_rich：UIA 元素充足（≥50），标准 Win32/WPF/WinUI 应用
        - hybrid：UIA 元素中等（10~49），混合 UI（部分自绘）
        - self_drawn：UIA 元素稀少（<10），纯自绘 GUI（Qt/Electron/CEF）
        """
        if uia_count >= 50:
            return "uia_rich"
        elif uia_count >= 10:
            return "hybrid"
        else:
            return "self_drawn"

    @staticmethod
    def _auto_semantic_tag(el: UIAElement) -> str:
        """v1.7 经验 #4：基于元素名 + bbox 位置 + 控件类型自动生成语义标签。

        规则引擎（无需 LLM），格式：区域/类型
        区域：顶栏/底栏/左侧栏/内容区
        类型：Tab/按钮/输入框/下拉框/开关/文本/列表项/菜单项
        """
        name = el.name or ""
        ct = el.control_type or ""
        bbox = el.bounding_rect
        x, y = bbox[0], bbox[1] if len(bbox) >= 2 else 0

        # 位置区域推断
        if y < 60:
            zone = "顶栏"
        elif y > 1100:
            zone = "底栏"
        elif x < 50:
            zone = "左侧栏"
        else:
            zone = "内容区"

        # 控件类型中文映射
        type_map = {
            "Tab": "Tab", "TabItem": "Tab",
            "Button": "按钮", "ToggleButton": "开关",
            "TextBox": "输入框", "Edit": "输入框",
            "ComboBox": "下拉框", "RadioButton": "单选",
            "Text": "文本", "ListItem": "列表项",
            "DataItem": "数据项", "MenuItem": "菜单项",
        }
        type_cn = type_map.get(ct, ct)

        return f"{zone}/{type_cn}"
