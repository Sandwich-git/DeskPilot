"""WindowManager：目标窗口定位 / 应用拉起 / 焦点控制。

黄金链路入口模块（docs/09 §2.1 SA-B 组；对应功能点 a 与 P16 跨应用焦点切换）。

三键匹配策略（C06 口径，docs/09 §2.1）：
1. 进程名（process_name）精确/包含匹配 —— 主键
2. 窗口标题 title_pattern（fnmatch 通配，动态段已被探查端正则化为 *）
3. 窗口类名（window_class）

UIA/COM 无关：本模块仅用 Win32 API（EnumWindows 等），不触碰 UIA 线程约定。
"""
from __future__ import annotations

import fnmatch
import logging
import subprocess
import time
from dataclasses import dataclass
from typing import Callable, Optional

from deskpilot.config import get_settings
from deskpilot.exceptions import AppLaunchError, FocusError, WindowNotFound

logger = logging.getLogger(__name__)


@dataclass
class WindowInfo:
    """窗口候选信息（枚举结果单元）"""
    hwnd: int
    title: str
    class_name: str
    process_name: str
    visible: bool = True
    rect: tuple[int, int, int, int] = (0, 0, 0, 0)  # (left, top, right, bottom)

    @property
    def area(self) -> int:
        return max(0, self.rect[2] - self.rect[0]) * max(0, self.rect[3] - self.rect[1])


# 可注入的 Win32 底层函数（单元测试用 mock 替换，生产走 pywin32）
EnumerateFn = Callable[[], list[WindowInfo]]


class WindowManager:
    """目标窗口定位 / 拉起 / 焦点控制（接口骨架见 docs/07 §2.1 core/window_manager.py）"""

    def __init__(
        self,
        enumerate_fn: Optional[EnumerateFn] = None,
        launch_timeout: Optional[float] = None,
    ):
        settings = get_settings()
        self._enumerate = enumerate_fn or _enumerate_windows
        self._launch_timeout = launch_timeout or settings.window_launch_timeout

    # ── 定位 ─────────────────────────────────────────────────────────

    def find_window(
        self,
        app_name: str = "",
        process_name: str = "",
        title_pattern: str = "",
        window_class: str = "",
    ) -> Optional[int]:
        """三键匹配定位窗口，返回 hwnd；未命中返回 None（调用方决定拉起或报错）。

        匹配优先级：进程名 > title_pattern > 窗口类名；
        同键多命中时按「标题匹配度 + 窗口面积」评分取主窗口
        （避免取到同进程的教学提示/设置等附属窗口）。
        真实枚举路径经 IsWindow 有效性过滤，避免返回已销毁窗口的残留 hwnd。
        """
        candidates = [w for w in self._enumerate()
                      if w.visible and self._hwnd_ok(w.hwnd)]
        matched = self._match_candidates(candidates, app_name, process_name, title_pattern, window_class)
        if not matched:
            return None
        return self._best_candidate(matched, title_pattern, window_class).hwnd

    def find_all(
        self,
        app_name: str = "",
        process_name: str = "",
        title_pattern: str = "",
        window_class: str = "",
    ) -> list[WindowInfo]:
        """返回全部匹配窗口（调试/多候选消歧用）"""
        candidates = [w for w in self._enumerate()
                      if w.visible and self._hwnd_ok(w.hwnd)]
        return self._match_candidates(candidates, app_name, process_name, title_pattern, window_class)

    def _hwnd_ok(self, hwnd: int) -> bool:
        """句柄有效性校验（防残留 hwnd）；注入枚举函数的单测路径不过滤。"""
        if self._enumerate is not _enumerate_windows:
            return True
        try:  # pragma: no cover - 依赖真实系统
            import win32gui

            return bool(win32gui.IsWindow(hwnd))
        except Exception:
            return True  # Win32 不可用时不过滤（降级不阻塞）

    @staticmethod
    def _match_candidates(
        candidates: list[WindowInfo],
        app_name: str,
        process_name: str,
        title_pattern: str,
        window_class: str,
    ) -> list[WindowInfo]:
        """纯逻辑匹配（可单测，不依赖 Win32）"""
        key_process = (process_name or app_name).lower()
        results: list[WindowInfo] = []

        # 键 1：进程名（含 .exe 后缀无关匹配，兼容 UWP 应用 psutil 返回差异）
        if key_process:
            stem_key = key_process[:-4] if key_process.endswith(".exe") else key_process
            for w in candidates:
                pname = w.process_name.lower()
                if pname == key_process or pname.startswith(key_process) or key_process in pname:
                    results.append(w)
            # 后缀无关降级：CalculatorApp.exe 匹配 CalculatorApp（psutil 可能省略后缀）
            if not results and stem_key:
                for w in candidates:
                    pname = w.process_name.lower()
                    stem_pname = pname[:-4] if pname.endswith(".exe") else pname
                    if stem_pname and stem_pname == stem_key:
                        results.append(w)
            if results:
                return results

        # 键 2：标题模式（fnmatch 通配；无通配符时做子串匹配）
        if title_pattern:
            for w in candidates:
                if "*" in title_pattern or "?" in title_pattern:
                    if fnmatch.fnmatch(w.title, title_pattern):
                        results.append(w)
                elif title_pattern.lower() in w.title.lower():
                    results.append(w)
            if results:
                return results

        # 键 3：窗口类名
        if window_class:
            results = [w for w in candidates if w.class_name == window_class]
        return results

    @staticmethod
    def _best_candidate(windows: list[WindowInfo], title_pattern: str = "",
                        window_class: str = "") -> WindowInfo:
        """多候选评分：标题匹配度 > 类名匹配 > 窗口面积（取主窗口）"""

        def score(w: WindowInfo) -> tuple[int, int]:
            s = 0
            if title_pattern:
                if "*" in title_pattern or "?" in title_pattern:
                    if fnmatch.fnmatch(w.title, title_pattern):
                        s += 4
                elif title_pattern.lower() in w.title.lower():
                    s += 4
            if window_class and w.class_name == window_class:
                s += 2
            return (s, w.area)

        return max(windows, key=score)

    # ── 拉起 ─────────────────────────────────────────────────────────

    def launch_and_wait(
        self,
        command: str,
        process_name: str = "",
        title_pattern: str = "",
        window_class: str = "",
    ) -> int:
        """拉起应用并等待窗口出现（docs/09 功能点 a：应用未启动分支）。

        Returns: hwnd
        Raises: AppLaunchError（拉起失败或等待超时）
        """
        try:
            subprocess.Popen(command, shell=True)  # noqa: S602 - command 来自 Profile.launch_method
        except OSError as e:
            raise AppLaunchError(f"拉起失败: {command}", context={"error": str(e)}) from e

        deadline = time.monotonic() + self._launch_timeout
        while time.monotonic() < deadline:
            hwnd = self.find_window(
                process_name=process_name, title_pattern=title_pattern, window_class=window_class
            )
            if hwnd:
                self._ensure_normal_state(hwnd)
                return hwnd
            time.sleep(0.5)
        raise AppLaunchError(
            f"等待窗口超时（{self._launch_timeout}s）: {command}",
            context={"process_name": process_name, "title_pattern": title_pattern},
        )

    @staticmethod
    def _ensure_normal_state(hwnd: int) -> None:
        """保障窗口处于正常显示状态（非最小化/非最大化）。

        非交互会话拉起的应用可能以最小尺寸开窗，导致控件出可视区
        （C09 检查失败）；SW_SHOWNORMAL 恢复默认尺寸。
        """
        try:  # pragma: no cover - 依赖真实系统
            import win32gui

            if win32gui.IsIconic(hwnd) or win32gui.IsZoomed(hwnd):
                win32gui.ShowWindow(hwnd, 9 if win32gui.IsIconic(hwnd) else 1)
                time.sleep(0.3)
        except Exception:
            pass

    # ── 焦点 ─────────────────────────────────────────────────────────

    def ensure_focus(self, hwnd: int) -> bool:
        """确保窗口获得焦点（docs/03 B3/P16）。

        策略链（递进）：
        1. 最小化则先恢复（SW_RESTORE）
        2. Alt 键技巧 + SetForegroundWindow（快路径）
        3. AttachThreadInput 挂接前台线程后再 SetForegroundWindow
           （后台进程无前台权限时的标准解法）
        4. 无前台窗口（非交互会话/桌面未激活，GetForegroundWindow=0）：
           SetForegroundWindow 会被拒绝（ERROR_ACCESS_DENIED）——降级为
           BringWindowToTop 置顶后放行（键盘输入仍可达顶层窗口），不抛异常。
        """
        try:  # pragma: no cover - 依赖真实系统
            import ctypes

            import win32gui

            user32 = ctypes.windll.user32

            if win32gui.GetForegroundWindow() == hwnd:
                return True
            if win32gui.IsIconic(hwnd):
                win32gui.ShowWindow(hwnd, 9)  # SW_RESTORE
                time.sleep(0.3)

            # 无前台窗口（非交互会话）：跳过前台权限策略，置顶即降级成功
            fg_hwnd = win32gui.GetForegroundWindow()
            if not fg_hwnd:
                win32gui.BringWindowToTop(hwnd)
                logger.warning("无前台窗口（非交互会话），降级置顶处理: hwnd=%s", hwnd)
                return True

            # 快路径：Alt 键技巧绕过前台锁定
            VK_MENU = 0x12
            user32.keybd_event(VK_MENU, 0, 0, 0)
            user32.keybd_event(VK_MENU, 0, 2, 0)
            win32gui.SetForegroundWindow(hwnd)
            time.sleep(0.3)
            if win32gui.GetForegroundWindow() == hwnd:
                return True

            # 强路径：挂接前台线程取得前台权限
            fg_tid = user32.GetWindowThreadProcessId(fg_hwnd, None)
            our_tid = user32.GetWindowThreadProcessId(hwnd, None)
            attached = False
            try:
                if fg_tid and our_tid and fg_tid != our_tid:
                    attached = bool(user32.AttachThreadInput(our_tid, fg_tid, True))
                win32gui.BringWindowToTop(hwnd)
                win32gui.SetForegroundWindow(hwnd)
                time.sleep(0.3)
            finally:
                if attached:
                    user32.AttachThreadInput(our_tid, fg_tid, False)

            ok = win32gui.GetForegroundWindow() == hwnd
            if not ok:
                raise FocusError("焦点切换后前台窗口不匹配", context={"hwnd": hwnd})
            return True
        except FocusError:
            raise
        except Exception as e:  # pragma: no cover
            raise FocusError(f"焦点切换失败: {e}", context={"hwnd": hwnd}) from e

    def get_foreground_hwnd(self) -> int:
        """获取当前前台窗口句柄（任务未指定目标时的兑底）"""
        try:  # pragma: no cover
            import win32gui

            return win32gui.GetForegroundWindow()
        except Exception as e:
            raise WindowNotFound(f"获取前台窗口失败: {e}") from e

    def get_client_rect(self, hwnd: int) -> tuple[int, int, int, int]:
        """获取客户区屏幕坐标 (left, top, right, bottom)"""
        try:  # pragma: no cover
            import win32gui

            rect = win32gui.GetClientRect(hwnd)
            origin = win32gui.ClientToScreen(hwnd, (0, 0))
            return (origin[0], origin[1], origin[0] + rect[2], origin[1] + rect[3])
        except Exception as e:
            raise WindowNotFound(f"获取客户区失败: {e}", context={"hwnd": hwnd}) from e

    def get_window_meta(self, hwnd: int) -> WindowInfo:
        """获取窗口元数据（InspectorAgent 探查入口用）"""
        try:  # pragma: no cover
            import win32gui
            import win32process

            title = win32gui.GetWindowText(hwnd)
            class_name = win32gui.GetClassName(hwnd)
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            try:
                import psutil

                process_name = _process_name_of(pid, psutil)
            except ImportError:
                process_name = ""
            return WindowInfo(hwnd=hwnd, title=title, class_name=class_name,
                              process_name=process_name,
                              visible=win32gui.IsWindowVisible(hwnd))
        except Exception as e:
            raise WindowNotFound(f"获取窗口元数据失败: {e}", context={"hwnd": hwnd}) from e


# ── Win32 底层枚举（生产实现；惰性导入保证非 Windows 环境可 import）──

def _enumerate_windows() -> list[WindowInfo]:
    """EnumWindows 全量枚举（可见窗口）"""
    try:
        import win32gui
        import win32process
    except ImportError as e:  # pragma: no cover
        raise WindowNotFound("pywin32 未安装，无法枚举窗口", context={"hint": "pip install pywin32"}) from e

    import psutil  # 惰性导入（进程名解析）

    results: list[WindowInfo] = []

    def _callback(hwnd: int, _extra: list[WindowInfo]) -> bool:
        if not win32gui.IsWindowVisible(hwnd):
            return True
        title = win32gui.GetWindowText(hwnd)
        if not title:
            return True
        class_name = win32gui.GetClassName(hwnd)
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        process_name = _process_name_of(pid, psutil)
        try:
            rect = win32gui.GetWindowRect(hwnd)
        except Exception:
            rect = (0, 0, 0, 0)
        results.append(WindowInfo(hwnd=hwnd, title=title, class_name=class_name,
                                  process_name=process_name, rect=rect))
        return True

    win32gui.EnumWindows(_callback, results)
    return results


def _process_name_of(pid: int, psutil_module) -> str:  # pragma: no cover - 依赖真实进程
    try:
        return psutil_module.Process(pid).name()
    except Exception:
        return ""
