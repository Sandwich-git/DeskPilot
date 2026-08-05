"""弹窗检测数据模型（docs/10 §2.1）。

契约冻结约束说明：models.py 为冻结契约，本文件为新增文件承载弹窗数据模型，
不修改冻结契约。StepRecord/TaskResult 的 popup_events 注入通过 observation/error
的 dict/str 扩展字段实现（向后兼容，无需契约变更）。
"""
from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field


class PopupType(str, Enum):
    """弹窗分类（四类 + 未知模态）"""
    ERROR = "error"                # 错误提示（含"错误/失败/无法/无效/不能包含"等）
    CONFIRMATION = "confirmation"  # 确认框（是否/替换/覆盖，需应答）
    NOTIFICATION = "notification"  # 非模态通知（可忽略）
    FORM = "form"                  # 需填写的表单对话框（MVP 上报人工）
    UNKNOWN_MODAL = "unknown"      # 未知模态（UIA 不可达/无法分类）


class ButtonInfo(BaseModel):
    """弹窗按钮"""
    model_config = ConfigDict(extra="ignore")

    name: str                                  # 确定/取消/重试/是/否
    automation_id: Optional[str] = None
    control_type: str = "Button"


class DialogResult(BaseModel):
    """结构化弹窗内容（DialogExtractor 输出）"""
    model_config = ConfigDict(extra="ignore")

    popup_type: PopupType
    title: str = ""                            # 窗口标题
    body: str = ""                             # 正文文本（Text/Static 拼接）
    buttons: list[ButtonInfo] = Field(default_factory=list)
    hwnd: int = 0
    window_class: str = ""
    process_name: str = ""
    ui_accessible: bool = True                 # False=检测到存在但内容不可解析（WinUI 弹层）
    detected_at: datetime = Field(default_factory=datetime.now)


class PopupEvent(BaseModel):
    """弹窗事件（回传单元）= DialogResult + 触发上下文"""
    model_config = ConfigDict(extra="ignore")

    dialog: DialogResult
    trigger_action: dict = Field(default_factory=dict)  # 触发弹窗的 Action
    step: int = 0
    handled: bool = False
    handling: str = ""                         # auto_dismissed/auto_confirmed/escalated/timeout/unresponsive
    recovery_hint: str = ""                    # PopupRecoveryPlanner 的修正建议


class PopupBaseline(BaseModel):
    """弹窗检测基线（执行前顶层窗口快照）"""
    model_config = ConfigDict(extra="ignore")

    window_hwnds: list[int] = Field(default_factory=list)
    pid: int = 0
    taken_at: datetime = Field(default_factory=datetime.now)
