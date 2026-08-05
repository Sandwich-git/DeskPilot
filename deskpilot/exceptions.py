"""DeskPilot 异常体系（契约文件，冻结后仅 Coordinator 可修改）。

约定（docs/08 §6.4 审查要点）：
- 所有业务异常必须继承 DeskPilotError
- 禁止裸 except 吞异常；stale 元素重定位恰好一次（C10）
- 异常必须携带可审计上下文（元素定位信息等）
"""
from __future__ import annotations

from typing import Any, Optional


class DeskPilotError(Exception):
    """所有 DeskPilot 业务异常的基类"""

    def __init__(self, message: str, context: Optional[dict[str, Any]] = None):
        super().__init__(message)
        self.context = context or {}


# ── Profile 相关 ─────────────────────────────────────────────────────

class ProfileNotFoundException(DeskPilotError):
    """目标软件没有已探查的 SoftwareProfile（触发 InspectorAgent，docs/03 §3.1）"""


class ProfileInvalidError(DeskPilotError):
    """Profile 失效（schema_version 不兼容 / TTL 过期 / 关键元素抽查失败，docs/02 §9）"""


# ── UIA 相关 ─────────────────────────────────────────────────────────

class UIAError(DeskPilotError):
    """UIA 操作通用异常"""


class UIANotAvailable(UIAError):
    """UIA 不可用（权限/进程隔离 UIPI，docs/01 B7）"""


class ElementNotFound(UIAError):
    """元素定位失败（携带定位上下文：automation_id/name/bbox）"""


class StaleElementError(UIAError):
    """元素句柄过期（UI 刷新后 COM 引用失效，C10；executor 恰好重定位一次）"""


class UIATimeoutError(UIAError):
    """UIA 扫描/操作超时（L1 超时降级，docs/01 §6.4）"""


# ── 窗口定位相关 ─────────────────────────────────────────────────────

class WindowNotFound(DeskPilotError):
    """三键匹配（进程名/title_pattern/窗口类名）均未命中目标窗口"""


class AppLaunchError(DeskPilotError):
    """应用拉起失败（launch_method.command 执行错误或窗口等待超时）"""


class FocusError(DeskPilotError):
    """窗口焦点切换失败（docs/03 B3/P16）"""


# ── LLM 相关 ─────────────────────────────────────────────────────────

class LLMUnavailableError(DeskPilotError):
    """LLM 不可用（宿主无视觉能力且未配置自带 Key，docs/05 §6.2）"""


class LLMTimeoutError(DeskPilotError):
    """LLM 调用超时"""


class LLMResponseInvalid(DeskPilotError):
    """LLM 返回格式非法（无法解析为 Action/TaskComplete/TaskFailed）"""


# ── 执行相关 ─────────────────────────────────────────────────────────

class ExecutionError(DeskPilotError):
    """动作执行失败（Pattern 调用异常等）"""


class ElementNotVisible(ExecutionError):
    """元素不在可视区（触发 ScrollIntoView，C09）"""


# ── 安全相关 ─────────────────────────────────────────────────────────

class SafetyRejectedError(DeskPilotError):
    """操作被 SafetyGuard 拒绝（HIGH/CRITICAL 未获批准）"""


# ── 感知相关 ─────────────────────────────────────────────────────────

class ScreenshotError(DeskPilotError):
    """截图失败（PrintWindow 黑屏回退 mss 后仍失败，docs/01 B6）"""
