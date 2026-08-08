"""uia_events：UIA 事件监听框架（docs/17 §5.3）。

职责：
- UIAEventCollector：临时 UIA 事件收集器，点击前注册，点击后收集
- 支持事件类型：WindowOpened / SelectionChanged / NameChange / StructureChanged

通用性边界：
- uia_rich：✅ 完全可用
- hybrid：⚠️ 部分可用（自绘部分不触发事件）
- self_drawn：❌ 不可用

降级路径：UIA 事件 → 轮询截图
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any, Optional

logger = logging.getLogger(__name__)

# 支持的事件类型
EVENT_WINDOW_OPENED = "WindowOpened"
EVENT_SELECTION_CHANGED = "SelectionChanged"
EVENT_NAME_CHANGED = "NameChanged"
EVENT_STRUCTURE_CHANGED = "StructureChanged"
EVENT_VALUE_CHANGED = "ValueChanged"

SUPPORTED_EVENTS = (
    EVENT_WINDOW_OPENED,
    EVENT_SELECTION_CHANGED,
    EVENT_NAME_CHANGED,
    EVENT_STRUCTURE_CHANGED,
    EVENT_VALUE_CHANGED,
)


class UIAEventCollector:
    """临时 UIA 事件收集器（docs/17 §5.3）。

    使用方式：
        collector = UIAEventCollector()
        collector.start(hwnd, ["StructureChanged", "SelectionChanged"], duration_s=2.0)
        # ... 执行点击操作 ...
        events = collector.collect()
        collector.stop()

    线程安全：内部使用锁保护事件列表。
    """

    def __init__(self):
        self._events: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        self._running = False
        self._handlers: list[Any] = []
        self._hwnd: int = 0
        self._start_time: float = 0.0
        self._duration_s: float = 2.0

    def start(
        self,
        hwnd: int,
        event_types: Optional[list[str]] = None,
        duration_s: float = 2.0,
    ) -> None:
        """注册监听。

        Args:
            hwnd: 目标窗口句柄
            event_types: 监听的事件类型列表，默认全部
            duration_s: 监听持续时长（秒）
        """
        if self._running:
            logger.warning("UIAEventCollector 已在运行中")
            return

        self._hwnd = hwnd
        self._duration_s = duration_s
        self._events.clear()
        self._start_time = time.monotonic()

        if event_types is None:
            event_types = list(SUPPORTED_EVENTS)

        # 验证事件类型
        for et in event_types:
            if et not in SUPPORTED_EVENTS:
                logger.warning("不支持的事件类型: %s，跳过", et)

        try:
            self._register_handlers(hwnd, event_types)
            self._running = True
        except Exception as e:
            logger.warning("UIA 事件注册失败: %s，降级为轮询模式", e)
            self._running = False

    def collect(self) -> list[dict[str, Any]]:
        """返回已收集事件列表。

        Returns:
            [{"type": str, "element_name": str, "timestamp": float}, ...]
        """
        with self._lock:
            return list(self._events)

    def stop(self) -> None:
        """注销监听，释放 COM 资源"""
        if not self._running:
            return
        self._running = False
        self._unregister_handlers()

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def elapsed(self) -> float:
        """已运行时长（秒）"""
        if not self._running:
            return 0.0
        return time.monotonic() - self._start_time

    def _register_handlers(self, hwnd: int, event_types: list[str]) -> None:
        """注册 UIA 事件处理器（惰性导入，非 Windows 可 import）"""
        try:
            import uiautomation as uia
        except ImportError:
            logger.debug("uiautomation 不可用，UIA 事件监听跳过")
            return

        root = uia.ControlFromHandle(hwnd)
        if root is None:
            return

        for et in event_types:
            if et not in SUPPORTED_EVENTS:
                continue
            try:
                handler = self._make_handler(et)
                # uiautomation 事件注册（API 可能因版本而异）
                if hasattr(root, "RegisterEvent"):
                    root.RegisterEvent(et, handler)
                    self._handlers.append((root, et, handler))
            except Exception as e:
                logger.debug("注册 %s 事件失败: %s", et, e)

    def _make_handler(self, event_type: str):
        """创建事件回调闭包"""
        def handler(sender=None, **kwargs):
            if not self._running:
                return
            elapsed = time.monotonic() - self._start_time
            if elapsed > self._duration_s:
                self._running = False
                return
            element_name = ""
            try:
                element_name = sender.Name if sender else ""
            except Exception:
                pass
            with self._lock:
                self._events.append({
                    "type": event_type,
                    "element_name": element_name,
                    "timestamp": elapsed,
                })
        return handler

    def _unregister_handlers(self) -> None:
        """注销所有事件处理器"""
        for root, et, handler in self._handlers:
            try:
                if hasattr(root, "UnregisterEvent"):
                    root.UnregisterEvent(et, handler)
            except Exception:
                pass
        self._handlers.clear()
