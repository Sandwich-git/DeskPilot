"""DeskPilot 共享数据契约 - models.py

跨模块共享的数据模型（契约文件，冻结后仅 Coordinator 可修改）。
设计依据：总纲 §5 数据模型、docs/01 §2、docs/03 §3.6、docs/04 §2.6。

约定（docs/09 §2.2 文件所有权铁律）：
- 本文件与 exceptions.py / profile/models.py 为契约文件，SubAgent 只读
- 新增字段必须向后兼容（提供默认值），major 变更需 Coordinator 仲裁
"""
from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any, Optional, Union

from pydantic import BaseModel, ConfigDict, Field

# ── 枚举 ──────────────────────────────────────────────────────────────

class RiskLevel(str, Enum):
    """风险等级（docs/04 §2.6），str 混入保证 JSON 序列化友好"""
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"

    def __ge__(self, other: "RiskLevel") -> bool:  # type: ignore[override]
        order = [RiskLevel.LOW, RiskLevel.MEDIUM, RiskLevel.HIGH, RiskLevel.CRITICAL]
        return order.index(self) >= order.index(other)

    def __gt__(self, other: "RiskLevel") -> bool:  # type: ignore[override]
        order = [RiskLevel.LOW, RiskLevel.MEDIUM, RiskLevel.HIGH, RiskLevel.CRITICAL]
        return order.index(self) > order.index(other)

    def __le__(self, other: "RiskLevel") -> bool:  # type: ignore[override]
        order = [RiskLevel.LOW, RiskLevel.MEDIUM, RiskLevel.HIGH, RiskLevel.CRITICAL]
        return order.index(self) <= order.index(other)

    def __lt__(self, other: "RiskLevel") -> bool:  # type: ignore[override]
        order = [RiskLevel.LOW, RiskLevel.MEDIUM, RiskLevel.HIGH, RiskLevel.CRITICAL]
        return order.index(self) < order.index(other)


class ActionType(str, Enum):
    """动作类型（docs/02 §3 ActionMethodResolver 的输出域）"""
    CLICK = "click"                       # UIA 元素点击（Invoke Pattern 优先）
    CLICK_XY = "click_xy"                 # 坐标点击（vision 元素兜底）
    RIGHT_CLICK = "right_click"
    DOUBLE_CLICK = "double_click"
    TYPE_TEXT = "type_text"               # 文本输入（Value Pattern 优先）
    PRESS_SHORTCUT = "press_shortcut"     # 快捷键（如 "Ctrl+S"；params.keys_seq 支持助记符链 P0-4）
    CLICK_MENU = "click_menu"             # 菜单路径（path 列表）
    CLIPBOARD_WRITE = "clipboard_write"   # 剪贴板写入+粘贴（P0-3 免元素定位内容通道，带备份恢复）
    SELECT = "select"                     # 选择项（SelectionItem Pattern）
    TOGGLE = "toggle"                     # 切换（Toggle Pattern）
    EXPAND = "expand"                     # 展开（ExpandCollapse Pattern）
    SCROLL = "scroll"
    DRAG = "drag"
    WAIT = "wait"
    TASK_COMPLETE = "task_complete"       # LLM 判定任务完成
    TASK_FAILED = "task_failed"           # LLM 判定任务失败


class TaskNodeType(str, Enum):
    """任务节点类型（docs/03 §3.6）"""
    INSPECT = "INSPECT"
    OPERATE = "OPERATE"
    VERIFY = "VERIFY"


class TaskStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


# ── 动作与结果 ────────────────────────────────────────────────────────

class Action(BaseModel):
    """原子动作 - SafetyGuard/Executor/Verifier 的共享输入（docs/04 §2.1）"""
    model_config = ConfigDict(extra="forbid")

    type: ActionType
    target: str = ""                                   # 目标描述（元素名/意图）
    target_element_name: Optional[str] = None          # 被操作元素文本（语义风险判定用）
    target_control_type: Optional[str] = None          # 控件类型
    target_automation_id: Optional[str] = None         # 稳定标识（stale 重定位用，C10）
    params: dict[str, Any] = Field(default_factory=dict)  # text/keys/path/xy 等
    window_title: str = ""                             # 当前窗口标题（敏感场景判定用）
    task_summary: str = ""                             # 用户原始任务意图
    expected_element: Optional[str] = None             # 预期出现的元素（验证用）
    source_path: Optional[list[str]] = None            # 菜单路径（CLICK_MENU）
    shortcut: Optional[str] = None                     # 快捷键（PRESS_SHORTCUT）
    # ── v1.3 执行闭环扩展（PTrade 整改批次；可选，旧调用方不传无影响）──
    expected_effect: Optional[dict[str, Any]] = None   # 动作效果验证声明（{"type": "tab_active"/"region_changed", ...}）
    risk_level: RiskLevel = RiskLevel.LOW              # 执行前由 SafetyGuard 回填


class ActionResult(BaseModel):
    """动作执行结果"""
    success: bool
    method_used: str = ""        # "uia_pattern" | "click_xy" | "shortcut" | ...
    duration_ms: int = 0
    error: Optional[str] = None


class StepRecord(BaseModel):
    """单步执行记录（审计与 history 的共享单元，docs/03 §3.6）"""
    step: int
    action: dict[str, Any]
    observation: Optional[dict[str, Any]] = None
    success: bool = False
    error: Optional[str] = None
    duration_ms: int = 0
    timestamp: datetime = Field(default_factory=datetime.now)


class VerificationResult(BaseModel):
    """验证结果（docs/02 ResultVerifier 输出；信号缺失归一化见 C11）"""
    passed: Optional[bool]                       # None = 信号全缺失，待复核
    confidence: float = 0.0
    checks: list[dict[str, Any]] = Field(default_factory=list)
    failure_reason: Optional[str] = None


# ── 任务 ─────────────────────────────────────────────────────────────

class Task(BaseModel):
    """单任务（OperatorAgent 的输入，docs/03 §3.2）"""
    model_config = ConfigDict(extra="forbid")

    id: str
    description: str
    target_app: str = ""
    current_goal: str = ""
    target_window: Optional[int] = None          # hwnd（WindowManager 定位后回填）
    max_steps: int = 50
    mode: str = "auto"                           # auto / dry_run / confirm
    context: dict[str, Any] = Field(default_factory=dict)


class TaskNode(BaseModel):
    """任务 DAG 节点（docs/03 §3.6）"""
    id: str
    type: TaskNodeType = TaskNodeType.OPERATE
    target_app: str = ""
    current_goal: str = ""
    target_window: Optional[int] = None
    max_steps: int = 50
    use_profile: bool = False
    action_space: Optional[dict[str, Any]] = None    # ActionSpaceSummary 摘要（profile 包外不引类型）
    status: TaskStatus = TaskStatus.PENDING


class TaskDAG(BaseModel):
    """任务有向无环图（docs/03 §3.6）"""
    nodes: list[TaskNode] = Field(default_factory=list)
    edges: list[tuple[str, str]] = Field(default_factory=list)  # (from_id, to_id)

    def is_complete(self) -> bool:
        return all(
            n.status in (TaskStatus.COMPLETED, TaskStatus.FAILED) for n in self.nodes
        ) and len(self.nodes) > 0

    def insert_before(self, target: TaskNode, new_node: TaskNode) -> None:
        """在 target 之前插入 new_node，并将 target 的入边重定向到 new_node"""
        idx = self.nodes.index(target)
        self.nodes.insert(idx, new_node)
        self.edges = [
            (f, new_node.id) if t == target.id else (f, t) for (f, t) in self.edges
        ]
        self.edges.append((new_node.id, target.id))


class TaskResult(BaseModel):
    """任务结果（docs/03 §3.6）"""
    success: bool
    total_steps: int = 0
    failed_steps: int = 0
    duration_ms: int = 0
    history: list[StepRecord] = Field(default_factory=list)
    profile_used: Optional[str] = None
    audit_entries: list[dict[str, Any]] = Field(default_factory=list)
    error: Optional[str] = None

    @classmethod
    def completed(cls, history: list[StepRecord], **kwargs: Any) -> "TaskResult":
        return cls(success=True, total_steps=len(history), history=history, **kwargs)

    @classmethod
    def failed(cls, reason: str, history: Optional[list[StepRecord]] = None, **kwargs: Any) -> "TaskResult":
        history = history or []
        return cls(
            success=False, total_steps=len(history), failed_steps=1,
            history=history, error=reason, **kwargs,
        )


class StepResult(BaseModel):
    """OperatorAgent.execute_task 的返回（对齐 docs/03 §3.2）"""
    success: bool
    history: list[StepRecord] = Field(default_factory=list)
    error: Optional[str] = None

    @classmethod
    def completed(cls, history: list[StepRecord]) -> "StepResult":
        return cls(success=True, history=history)

    @classmethod
    def failed(cls, reason: str) -> "StepResult":
        return cls(success=False, error=reason)


class ProgressUpdate(BaseModel):
    """进度上报（OrchestrationBackend.report_progress 的载荷，docs/03 §2.4）"""
    task_id: str
    percent: float = 0.0
    message: str = ""
    status: TaskStatus = TaskStatus.RUNNING


# ── 决策输出（LLM 决策的特殊 Action 形态）───────────────────────────

class TaskComplete(BaseModel):
    """LLM 判定任务完成（OperatorAgent 循环的退出信号）"""
    reason: str = ""


class TaskFailed(BaseModel):
    """LLM 判定任务失败"""
    reason: str = ""


DecisionOutput = Union[Action, TaskComplete, TaskFailed]


# ── 感知层共享结构（Observation 引用 profile/models.UIAElement）──────
# 为避免契约文件间循环导入，Observation 的 elements 用 dict 承载序列化后的 UIAElement；
# 感知层内部使用 profile.models.UIAElement 强类型对象。

class Observation(BaseModel):
    """感知引擎输出（docs/01 §2.2；元素为 UIAElement 的 dict 序列化）

    elements=None 表示 UIA 信号缺失（C11 归一化口径，验证器按缺失处理）；
    默认仍为空列表，本字段放宽为 Optional 属向后兼容变更。
    """
    layer: str = "L0"                            # L0 / L1 / L2 / L2+L3
    elements: Optional[list[dict[str, Any]]] = Field(default_factory=list)
    screenshot: Optional[bytes] = None
    semantic_summary: Optional[str] = None
    action_plan: Optional[dict[str, Any]] = None
    latency_ms: int = 0
    hwnd: int = 0
    window_title: str = ""
    timestamp: datetime = Field(default_factory=datetime.now)
