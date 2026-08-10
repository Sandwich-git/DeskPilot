"""SoftwareProfile 数据模型（契约文件，冻结后仅 Coordinator 可修改）。

设计依据：docs/01 §2.3、docs/02 §9（记事本完整案例为统一口径）。
schema_version 兼容策略（C07）：
- minor 差异（1.1→1.2）：缺失字段取默认值，容忍加载
- major 差异（1.x→2.0）：标记失效，触发重新探查

v1.1（经验沉淀层，docs/12）：Shortcut 新增 source/success_count/fail_count/
last_used_at/risk_level；SoftwareProfile 新增 vision_calibrated/vision_stale。
均为可选字段，旧 1.0 文件加载取默认值。

v1.2（动作域结构化补全草案）：
- DRAG/SCROLL 结构化描述：DragDescriptor（拖拽起终点）/ ScrollDescriptor
  （可滚动容器+方向+触达方式）；SoftwareProfile 新增 drag_descriptors /
  scroll_descriptors。
- 设值类 Pattern：UIAElement.value_capability（RangeValue/Value 设值域）。
- 语义检索铺垫：SoftwareProfile.semantic_tags（大型软件分片检索预埋，
  v2.0 分片存储的过渡字段）。
均为可选字段，旧 1.0/1.1 文件经 migrate_legacy 归一化后容忍加载。

v1.3（PTrade 整改批次，探查可信+锚点可信+执行闭环）：
- 探查可信：SoftwareProfile 新增 completeness_breakdown（维度分解）/
  coverage_weakness（弱项清单）/ content_density（内容区元素密度）/
  anonymous_tabs（匿名标签页提报）。
- 锚点可信：UIAElement 新增 anchor_signature（区域像素特征签名，relocate 用）/
  page_context（多页标定页上下文，"研究页"等）。
- 执行闭环：TaskPath（经验路径）+ SoftwareProfile.task_paths /
  action_preconditions（动作前置条件）/ page_snapshots（deep 探查页快照）。
均为可选字段，旧 1.0/1.1/1.2 文件容忍加载。

v1.5（坐标换算+感知融合+截图加速，docs/17）：
- SoftwareProfile 新增 render_tier（UI 渲染层级分类）/
  state_fingerprints（基线指纹缓存）。
- UIAElement 新增 ratio_rect（归一化比例 bbox）/ offset_from（锚点偏移坐标）。
均为可选字段，旧 1.0/1.1/1.2/1.3 文件容忍加载。

v1.7（PTrade 实操经验落地）：
- ContextMenuItem 新增 source/ocr_confidence/menu_bbox（OCR 兜底来源标记）。
- SoftwareProfile.render_tier 自动填充（探查期根据 UIA 元素数判定）。
- 视觉元素自动标注 semantic_tag（规则引擎，无需 LLM）。
- 右键菜单内容感知触发（优先内容区元素）。
均为可选字段，旧文件容忍加载。

v1.8（跨机器可移植性改进）：
- UIAElement 新增 structural_sig（结构拓扑签名，DPI 不变的辅助匹配通道）。
- 探查阶段为 UIA 元素补算 ratio_rect / offset_from（改进 A）。
- relocate 支持 DPI 感知搜索（改进 B）。
均为可选字段，旧文件容忍加载。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

SCHEMA_VERSION = "1.8"
# 下一次 major 演进预留：注意分片存储/语义检索走独立的 layout_version（docs/14 §3 R1），
# 不触发 schema major bump；此处预留的是字段契约级的破坏性变更位
_NEXT_MAJOR_SCHEMA_VERSION = "2.0"


class UIAElement(BaseModel):
    """UIA 元素的简化表示，Agent 可直接使用（docs/01 §2.1）"""
    model_config = ConfigDict(extra="ignore")

    name: Optional[str] = None                   # 元素名称（如 "确定"、"文件名"）
    control_type: str = ""                       # 控件类型（Button/Edit/ComboBox...）
    automation_id: Optional[str] = None          # AutomationId（稳定标识，C10 重定位用）
    class_name: Optional[str] = None             # 窗口类名
    bounding_rect: tuple[int, int, int, int] = (0, 0, 0, 0)  # (x, y, w, h) 客户区坐标
    is_enabled: bool = True
    supported_patterns: list[str] = Field(default_factory=list)
    accelerator_key: Optional[str] = None        # 快捷键（如 "Ctrl+S"）
    help_text: Optional[str] = None
    source: str = "uia"                          # "uia" | "vision" | "fused"
    confidence: float = 1.0
    semantic_tag: str = ""                       # v1.2：语义标注（"图层面板/混合模式"），检索用
    value_capability: Optional[ValueCapability] = None  # v1.2：Slider/Spin 设值域
    # ── v1.3 锚点可信扩展（PTrade 整改批次；可选，旧文件取默认值）──
    anchor_signature: Optional[list[float]] = None  # 区域像素特征签名（标定期采集，relocate 匹配用）
    page_context: str = ""                       # 多页标定页上下文（"研究页"等，跨页误点防护）
    # ── v1.5 坐标换算扩展（docs/17 §3.2/§4.1；可选，旧文件取默认值）──
    ratio_rect: Optional[list[float]] = None     # 归一化比例 bbox [rx, ry, rw, rh]（标定窗口尺寸归一化）
    offset_from: Optional[dict[str, Any]] = None  # v1.5.1 X/Y 轴分离锚点偏移：
    #   新格式（per-axis）: {"x": {"ref": "锚点名", "dx": 偏移}, "y": {"ref": "锚点名", "dy": 偏移}}
    #   旧格式（兼容）:    {"ref": "锚点名", "dx": x偏移, "dy": y偏移}
    #   X/Y 轴可使用不同参照锚点（如文件面板宽度变化时，X 参照面板边界锚点，Y 参照工具栏锚点）
    # ── v1.5.2 探查预选参照锚点（inspector 阶段标记，标定阶段消费）──
    is_ref_anchor: bool = False              # 探查预选为参照锚点（S1/S2 级稳定）
    ref_stability: str = ""                  # "S1"（结构固定）| "S2"（半稳定）| ""（非参照）
    # ── v1.8 结构拓扑签名（DPI 不变辅助匹配，docs/20 §9.5）──
    structural_sig: Optional[dict[str, Any]] = None  # 结构拓扑签名（方位角+距离比+类型编码）

    @property
    def fallback_id(self) -> str:
        """空名元素兜底标识（C05）：AutomationId+ClassName+bbox"""
        return f"{self.automation_id or '?'}|{self.class_name or '?'}|{self.bounding_rect}"


class MenuPath(BaseModel):
    """菜单路径（docs/01 §2.3）"""
    path: list[str]                              # ["文件", "打开"]
    shortcut: Optional[str] = None               # "Ctrl+O"
    uia_auto_id: Optional[str] = None
    # Alt 助记符链（P0-4）：逐级助记字符（不含 Alt 前缀），如 ["F", "O"]；
    # UIA AccessKey 缺失时为 None（该路径不可用，planner 自动跳过）
    mnemonics: Optional[list[str]] = None
    confidence: float = 1.0


class Shortcut(BaseModel):
    """快捷键条目"""
    key: str                                     # "Ctrl+S"
    action: str                                  # "保存"
    uia_auto_id: Optional[str] = None
    is_available: bool = True
    # ── v1.1 经验沉淀层扩展（docs/12 §3.2；可选，旧文件取默认值）──
    source: str = "inspection"      # inspection 探查 | learned 执行沉淀
                                    # | candidate 宿主代答待验证 | manual 人工导入
    success_count: int = 0          # 复用且验证通过次数
    fail_count: int = 0             # 复用且验证失败次数
    last_used_at: Optional[datetime] = None
    risk_level: str = "LOW"         # 沉淀时静态分级（仅审计展示，执行时护栏实时判定）

    @property
    def experience_confidence(self) -> float:
        """经验置信度（拉普拉斯平滑，docs/12 §5.2）；无经验数据时为 0.5"""
        return (self.success_count + 1) / (self.success_count + self.fail_count + 2)


class ValueCapability(BaseModel):
    """设值能力（v1.2）：Slider/Spin/Editable 等 RangeValue/Value Pattern 域

    探查端采集时回填；Executor 据此走 RangeValue.SetValue 直设，
    而非方向键逐步逼近（省步数且可审计目标值）。
    """
    model_config = ConfigDict(extra="ignore")

    pattern: str = "RangeValue"              # "RangeValue" | "Value"
    min_value: Optional[float] = None        # Slider 下限
    max_value: Optional[float] = None        # Slider 上限
    current_value: Optional[float] = None    # 探查快照值（会过期，仅规划参考）
    small_change: Optional[float] = None     # 单步增量（方向键一次的变化量）
    is_read_only: bool = False               # True 时禁止生成设值动作
    value_format: str = ""                   # 文本型控件的格式约束（如 "HH:mm:ss"）


class DragEndpoint(BaseModel):
    """拖拽端点（v1.2）：element 引用 / xy 坐标 / region 功能区，三选一"""
    model_config = ConfigDict(extra="ignore")

    kind: str = "element"                    # "element" | "xy" | "region"
    element_name: Optional[str] = None       # kind=element：按名称定位
    automation_id: Optional[str] = None      # kind=element：稳定标识优先
    xy: Optional[tuple[int, int]] = None     # kind=xy：客户区坐标
    region_name: Optional[str] = None        # kind=region：functional_regions 键


class DragDescriptor(BaseModel):
    """拖拽操作结构化描述（v1.2）：意图名 + 起终点 + 触达约束

    经验字段沿用 Shortcut 同款沉淀口径（docs/12 §3.2），供
    连续失败降级/清除机制复用。
    """
    model_config = ConfigDict(extra="ignore")

    name: str                                # 语义意图名（如 "图层下移一层"）
    intent: str = ""                         # 意图同义词描述（语义检索用）
    start: DragEndpoint = Field(default_factory=DragEndpoint)
    end: DragEndpoint = Field(default_factory=DragEndpoint)
    modifier_key: Optional[str] = None       # 拖拽过程需按住的修饰键（如 "Alt"）
    # ── 经验沉淀字段（与 Shortcut 对齐）──
    source: str = "inspection"               # inspection | learned | manual
    success_count: int = 0
    fail_count: int = 0
    last_used_at: Optional[datetime] = None
    confidence: float = 1.0


class ScrollDescriptor(BaseModel):
    """可滚动容器结构化描述（v1.2）：容器引用 + 方向 + 触达方式"""
    model_config = ConfigDict(extra="ignore")

    container_name: Optional[str] = None
    automation_id: Optional[str] = None
    control_type: str = ""                   # DataGrid / List / Pane / Document...
    directions: list[str] = Field(default_factory=lambda: ["vertical"])
                                             # "vertical" | "horizontal"
    method: str = "uia_pattern"              # "uia_pattern"（Scroll Pattern）
                                             # | "wheel"（滚轮模拟）| "scrollbar"（拖滚动条）
    content_kind: str = ""                   # 内容语义（"画布"/"图层列表"...，检索与规划用）
    has_virtualization: bool = False         # 与 ContainerInfo 联动：子项需运行时探查


class TaskPath(BaseModel):
    """经验路径（v1.3）：成功任务的动作序列沉淀，可重放

    steps 为 Action 的 dict 序列化（click_xy 已替换为命名锚点引用，
    params.anchor_ref）；经验字段沿用 Shortcut 同款沉淀口径（docs/12 §3.2）。
    """
    model_config = ConfigDict(extra="ignore")

    intent: str                                  # 任务意图（模糊匹配键）
    steps: list[dict[str, Any]] = Field(default_factory=list)
    source: str = "learned"                      # learned 执行沉淀 | manual 人工导入
    success_count: int = 0                       # 重放成功次数
    fail_count: int = 0                          # 重放失败次数
    last_used_at: Optional[datetime] = None

    @property
    def experience_confidence(self) -> float:
        """经验置信度（拉普拉斯平滑，与 Shortcut 同口径）"""
        return (self.success_count + 1) / (self.success_count + self.fail_count + 2)


class Region(BaseModel):
    """功能区划分"""
    name: str                                    # "toolbar" | "content" | "statusbar" | "dialog" | "menubar"
    bounding_rect: tuple[int, int, int, int] = (0, 0, 0, 0)
    elements: list[str] = Field(default_factory=list)  # 该区域内元素的标识列表


class ContextMenuItem(BaseModel):
    """右键菜单项（v1.6 增强探查 + v1.7 OCR 兜底）：触发区域的右键上下文菜单条目"""
    label: str                                   # 菜单项文本（如 "重命名"、"删除"）
    shortcut: Optional[str] = None               # 关联快捷键（如 "F2"）
    path: list[str] = Field(default_factory=list)  # 完整路径（如 ["文件列表", "重命名"]）
    trigger_element: str = ""                    # 触发右键的元素名/区域名
    # ── v1.7 来源与 OCR 扩展（PTrade 实操；可选，旧文件取默认值）──
    source: str = "uia"                          # "uia" | "ocr" | "manual"
    ocr_confidence: float = 0.0                  # OCR 置信度（0~1，source=ocr 时有效）
    menu_bbox: Optional[tuple[int, int, int, int]] = None  # 菜单弹出区域的 bbox


class StateVariant(BaseModel):
    """页面状态变体（v1.6 增强探查）：同一页面在不同状态下的元素快照

    如研究页「无文件打开」vs「打开文本文件后」vs「打开代码文件后」，
    不同状态下可见/可用的交互元素不同，逐状态标定可提升覆盖率。
    """
    state_name: str                              # 状态名（如 "研究页-编辑器打开"）
    page_context: str = ""                       # 所属页面上下文
    new_element_names: list[str] = Field(default_factory=list)  # 该状态新增的元素名
    element_count: int = 0                       # 该状态可见元素总数


class DialogElement(BaseModel):
    """对话框/弹窗元素（v1.6 增强探查）：由按钮触发的对话框内交互元素"""
    dialog_title: str = ""                       # 对话框标题
    element_name: str = ""                       # 元素名
    control_type: str = ""                       # 控件类型
    bounding_rect: tuple[int, int, int, int] = (0, 0, 0, 0)
    trigger_button: str = ""                     # 触发该对话框的按钮名


class LaunchMethod(BaseModel):
    """应用拉起方式"""
    command: Optional[str] = None                # 如 "notepad.exe"
    window_class: Optional[str] = None
    title_pattern: Optional[str] = None


class CalibrationInfo(BaseModel):
    """坐标标定信息"""
    window_size: tuple[int, int] = (0, 0)
    dpi: int = 96
    coord_mapper_version: str = "1.0"


class ContainerInfo(BaseModel):
    """虚拟化容器元数据（C03）：只记容器不枚举子项"""
    control_type: str = ""                       # DataGrid / List / Tree
    automation_id: Optional[str] = None
    name: Optional[str] = None
    bounding_rect: tuple[int, int, int, int] = (0, 0, 0, 0)
    has_scroll: bool = False


class SoftwareProfile(BaseModel):
    """软件运行时画像 - 由 InspectorAgent 自动生成（docs/01 §2.3 / 总纲 §5.1）"""
    model_config = ConfigDict(extra="ignore")

    schema_version: str = SCHEMA_VERSION         # 前向兼容判定依据（C07）
    app_name: str
    process_name: str = ""                       # 主键（C06：进程名优先，标题正则辅助）
    window_class: str = ""
    title_pattern: str = ""                      # 动态段通配，如 "* - 记事本"（C06 规则）
    launch_method: LaunchMethod = Field(default_factory=LaunchMethod)
    interactive_elements: list[UIAElement] = Field(default_factory=list)
    menu_structure: list[MenuPath] = Field(default_factory=list)
    known_shortcuts: list[Shortcut] = Field(default_factory=list)
    functional_regions: dict[str, Region] = Field(default_factory=dict)
    virtualized_containers: list[ContainerInfo] = Field(default_factory=list)  # C03
    calibration_info: CalibrationInfo = Field(default_factory=CalibrationInfo)
    completeness: float = 0.0                    # 探查端全局覆盖度评分（C08：0.4×菜单+0.3×快捷键+0.3×密度）
    coverage: str = "full"                       # "full" | "partial"（C01 静态采集降级标记）
    uia_coverage: str = "high"                   # "high" | "low"（C02 自绘软件标记）
    app_family: str = ""                         # 应用族（P0-2：editor/browser/chat...，常识快捷键兜底依据）
    vision_calibrated: bool = False              # v1.1：是否完成过视觉标定（docs/12 §3.3）
    vision_stale: bool = False                   # v1.1：标定已失效（缩放点击验证失败后置位）
    vision_fallback_used: bool = False           # 双通道补全：本次探查已做视觉补全（探查期自动检测；
                                                 # 与 vision_calibrated 语义不同：后者是宿主主动确认）
    drag_descriptors: list[DragDescriptor] = Field(default_factory=list)    # v1.2
    scroll_descriptors: list[ScrollDescriptor] = Field(default_factory=list)  # v1.2
    semantic_tags: list[str] = Field(default_factory=list)  # v1.2：Profile 级语义标签（分片检索预埋）
    shard_domains: list[str] = Field(default_factory=list)  # docs/14：分片域清单（layout 2.0 时回填，minor 兼容）
    auxiliary_windows: list[dict] = Field(default_factory=list)  # 探测修复批次：同进程辅助窗口元数据（title/class_name）
    inspection_hint: str = ""                            # 探测修复批次：探查后行动指引（如 uia_coverage=low 时的标定通道引导）
    # ── v1.3 探查可信扩展（PTrade 整改批次；可选，旧文件取默认值）──
    completeness_breakdown: dict[str, float] = Field(default_factory=dict)  # C08 维度分解（menu/shortcut/density/content/vision）
    coverage_weakness: list[str] = Field(default_factory=list)              # 弱项清单（如 ["content_density"]）
    content_density: float = 0.0                     # 内容区元素密度（元素数/标准面积单元）
    anonymous_tabs: list[dict] = Field(default_factory=list)  # 匿名标签页提报（[{index, name, bbox}]）
    # ── v1.3 执行闭环扩展 ──
    task_paths: list[TaskPath] = Field(default_factory=list)                # 经验路径（成功任务序列沉淀）
    action_preconditions: dict[str, list[str]] = Field(default_factory=dict)  # 动作前置条件（{"rename_file": ["filebrowser_focus"]}）
    page_snapshots: list[dict] = Field(default_factory=list)                # deep 探查页快照摘要（不存截图本体）
    inspected_at: datetime = Field(default_factory=datetime.now)
    source: str = "runtime_inspection"
    # ── v1.5 坐标换算+感知融合+截图加速（docs/17；可选，旧文件取默认值）──
    render_tier: str = ""                        # UI 渲染层级："uia_rich" | "hybrid" | "self_drawn"
    state_fingerprints: dict[str, dict[str, Any]] = Field(default_factory=dict)  # 基线指纹缓存
    # ── v1.5.2 探查预选参照锚点（inspector 识别，标定阶段消费）──
    ref_anchor_names: list[str] = Field(default_factory=list)  # 预选参照锚点名清单
    # ── v1.6 增强探查（PTrade 完整探查方案：滚动/右键/对话框/多状态/辅助窗口）──
    context_menus: list[ContextMenuItem] = Field(default_factory=list)    # 右键菜单探查结果
    state_variants: list[StateVariant] = Field(default_factory=list)      # 多状态页面变体
    dialog_elements: list[DialogElement] = Field(default_factory=list)    # 对话框元素探查
    scroll_explored: bool = False                # 是否已执行滚动探查
    context_menu_explored: bool = False          # 是否已执行右键菜单探查
    dialog_explored: bool = False                # 是否已执行对话框探查
    auxiliary_inspected: bool = False            # 是否已执行辅助窗口增量探查

    @model_validator(mode="before")
    @classmethod
    def migrate_legacy(cls, data: Any) -> Any:
        """旧版本反序列化归一化（v1.2 草案）

        pydantic 默认值已可兜底缺字段的 minor 加载，此处仅做显式归一：
        - 显式给出空值 schema_version → "1.0"（最早口径），避免误判为当前版本；
          键缺失时不动，交由字段默认值（当前版本）生效
        - minor 旧版（1.0/1.1）保持原版本号加载，不静默改写历史标记；
          保存时由调用方决定是否升级（store.save 原样回写）
        - major 不兼容版本不改写，交由 is_schema_compatible 判定失效
        """
        if isinstance(data, dict) and "schema_version" in data and not data["schema_version"]:
            data["schema_version"] = "1.0"
        return data

    @property
    def is_schema_compatible(self) -> bool:
        """major 版本一致即兼容（minor 差异容忍加载）"""
        try:
            return self.schema_version.split(".")[0] == SCHEMA_VERSION.split(".")[0]
        except (AttributeError, IndexError):
            return False

    @property
    def has_experience_entries(self) -> bool:
        """是否含经验沉淀条目（learned/candidate；TTL 豁免判定用，docs/12 §5.4）

        docs/14 审查修复：v1.2 DragDescriptor.source 引入后，扫描范围
        需覆盖 known_shortcuts 与 drag_descriptors 两类经验条目。
        v1.3：扫描范围扩展至 task_paths（经验路径同为沉淀资产）。
        """
        if any(sc.source in ("learned", "candidate")
               for sc in self.known_shortcuts):
            return True
        if any(dd.source in ("learned", "candidate")
               for dd in self.drag_descriptors):
            return True
        return any(tp.source in ("learned", "candidate")
                   for tp in self.task_paths)
