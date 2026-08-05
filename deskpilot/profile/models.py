"""SoftwareProfile 数据模型（契约文件，冻结后仅 Coordinator 可修改）。

设计依据：docs/01 §2.3、docs/02 §9（记事本完整案例为统一口径）。
schema_version 兼容策略（C07）：
- minor 差异（1.0→1.1）：缺失字段取默认值，容忍加载
- major 差异（1.x→2.0）：标记失效，触发重新探查
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field

SCHEMA_VERSION = "1.0"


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

    @property
    def fallback_id(self) -> str:
        """空名元素兜底标识（C05）：AutomationId+ClassName+bbox"""
        return f"{self.automation_id or '?'}|{self.class_name or '?'}|{self.bounding_rect}"


class MenuPath(BaseModel):
    """菜单路径（docs/01 §2.3）"""
    path: list[str]                              # ["文件", "打开"]
    shortcut: Optional[str] = None               # "Ctrl+O"
    uia_auto_id: Optional[str] = None
    confidence: float = 1.0


class Shortcut(BaseModel):
    """快捷键条目"""
    key: str                                     # "Ctrl+S"
    action: str                                  # "保存"
    uia_auto_id: Optional[str] = None
    is_available: bool = True


class Region(BaseModel):
    """功能区划分"""
    name: str                                    # "toolbar" | "content" | "statusbar" | "dialog" | "menubar"
    bounding_rect: tuple[int, int, int, int] = (0, 0, 0, 0)
    elements: list[str] = Field(default_factory=list)  # 该区域内元素的标识列表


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
    inspected_at: datetime = Field(default_factory=datetime.now)
    source: str = "runtime_inspection"

    @property
    def is_schema_compatible(self) -> bool:
        """major 版本一致即兼容（minor 差异容忍加载）"""
        try:
            return self.schema_version.split(".")[0] == SCHEMA_VERSION.split(".")[0]
        except (AttributeError, IndexError):
            return False
