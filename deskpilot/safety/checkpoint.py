"""CheckpointManager：状态记录 + 有限撤销（docs/04 §2.3）。

MVP：状态记录（截图引用 + 窗口列表快照）；有限撤销/智能重试为 Day 8+ 可选。
GUI 操作无事务语义，不做通用回滚。

弹窗检测集成（docs/10 §4）：`window_list` 字段兼作 PopupDetector 的执行前
顶层窗口基线，避免重复枚举。
"""
from __future__ import annotations

from typing import Any

from deskpilot.models import Action, Observation


class CheckpointManager:
    """Checkpoint 管理器（签名依据 docs/04 §2.3）"""

    def __init__(self, storage_dir: str = "~/.deskpilot/checkpoints"):
        self.storage_dir = storage_dir

    async def save(self, step: int, observation: Observation, action: Action) -> dict[str, Any]:
        """保存检查点（MVP 状态记录：步骤+动作+窗口列表快照）。

        window_list 兼作弹窗检测基线（docs/10 §4）。截图不持久化，
        仅保留 observation 引用供当步回溯。
        """
        state: dict[str, Any] = {
            "step": step,
            "action": action.model_dump(mode="json"),
            "window_list": self._get_window_list(),
            "layer": observation.layer,
            "element_count": len(observation.elements or []),
        }
        return state

    def _get_window_list(self) -> list[dict[str, Any]]:
        """枚举当前可见顶层窗口快照 [{hwnd, title, class, pid}]"""
        try:  # pragma: no cover - 依赖真实系统
            import win32gui
            import win32process

            windows: list[dict[str, Any]] = []

            def cb(hwnd: int, _extra) -> bool:
                if win32gui.IsWindowVisible(hwnd):
                    try:
                        _, pid = win32process.GetWindowThreadProcessId(hwnd)
                        windows.append({
                            "hwnd": hwnd,
                            "title": win32gui.GetWindowText(hwnd),
                            "class": win32gui.GetClassName(hwnd),
                            "pid": pid,
                        })
                    except Exception:
                        pass
                return True

            win32gui.EnumWindows(cb, None)
            return windows
        except Exception:
            return []

    async def undo(self, checkpoint: dict[str, Any]) -> bool:
        """有限撤销（仅可逆操作：type_text→Ctrl+Z / 拖拽还原）。"""
        raise NotImplementedError("Day 8+ 可选增强")

    async def restore_and_retry(self, checkpoint: dict[str, Any], alternative: Action) -> bool:
        """智能重试：恢复窗口状态，换备选动作。"""
        raise NotImplementedError("Day 8+ 可选增强")
