"""用 DeskPilot ActionExecutor 在画图（mspaint）中画一只兔子简笔画。

依赖 executor 新增的 DRAG 动作（窗口客户区坐标拖拽）。
流程：定位/启动画图 → 聚焦窗口 → 清空画板 → 选择铅笔工具 → 按笔画序列拖拽绘制。

用法：python scripts/draw_rabbit.py
"""
from __future__ import annotations

import math
import subprocess
import sys
import time

import win32gui

from deskpilot.agents.executor import ActionExecutor
from deskpilot.models import Action, ActionType


def find_paint_hwnd() -> int:
    """查找画图主窗口句柄（按类名 MSPaintApp 匹配）"""
    found: list[int] = []

    def _enum(hwnd: int, _: object) -> bool:
        if win32gui.IsWindowVisible(hwnd) and win32gui.GetClassName(hwnd) == "MSPaintApp":
            found.append(hwnd)
        return True

    win32gui.EnumWindows(_enum, None)
    return found[0] if found else 0


def ensure_paint() -> int:
    hwnd = find_paint_hwnd()
    if hwnd:
        return hwnd
    subprocess.Popen("mspaint.exe")
    for _ in range(20):
        time.sleep(0.5)
        hwnd = find_paint_hwnd()
        if hwnd:
            return hwnd
    raise SystemExit("画图启动超时")


def focus(hwnd: int) -> None:
    try:
        win32gui.ShowWindow(hwnd, 9)  # SW_RESTORE
        win32gui.SetForegroundWindow(hwnd)
    except Exception as e:  # 前台抢占失败不阻塞
        print(f"聚焦警告: {e}")
    time.sleep(0.5)


def clear_canvas(executor: ActionExecutor, hwnd: int) -> None:
    """清空画板：全选（Ctrl+A）→ 删除（Delete）→ 取消选择（Esc）"""
    for keys in ("Ctrl+A", "Delete", "Esc"):
        result = executor.execute(
            Action(type=ActionType.PRESS_SHORTCUT, params={"keys": keys}), hwnd=hwnd)
        if not result.success:
            raise SystemExit(f"清空画板失败（{keys}）: {result.error}")
        time.sleep(0.3)
    print("画板已清空")


def select_pencil(executor: ActionExecutor, hwnd: int) -> None:
    """点击工具栏铅笔按钮（UIA Name 定位，中文系统为「铅笔」）"""
    for name in ("铅笔", "Pencil"):
        result = executor.execute(
            Action(type=ActionType.CLICK, target=name), hwnd=hwnd)
        if result.success:
            print(f"已选择铅笔工具（{name}，method={result.method_used}）")
            time.sleep(0.4)
            return
    raise SystemExit("未找到铅笔按钮，请手动选择铅笔后重试")


def canvas_rect(hwnd: int) -> tuple[int, int, int, int]:
    """画布客户区矩形 (left, top, right, bottom)，优先 UIA「画布」控件，失败回退客户区估算"""
    try:
        import uiautomation as auto

        root = auto.ControlFromHandle(hwnd)
        ctrl = root.Control(Name="画布", searchDepth=10)
        if ctrl.Exists(2, 0.2):
            r = ctrl.BoundingRectangle
            origin = win32gui.ClientToScreen(hwnd, (0, 0))
            return (r.left - origin[0], r.top - origin[1],
                    r.right - origin[0], r.bottom - origin[1])
    except Exception as e:
        print(f"画布控件定位失败，使用客户区估算: {e}")
    client = win32gui.GetClientRect(hwnd)
    return (20, 200, client[2] - 30, client[3] - 40)  # 回退：避开功能区


# ── 兔子笔画定义（归一化坐标 0..1，相对画布）─────────────────────


def ellipse(cx: float, cy: float, rx: float, ry: float,
            tilt_deg: float = 0.0, n: int = 32) -> list[tuple[float, float]]:
    """生成闭合椭圆折线（含轻微倾斜），用于头/身/耳/尾"""
    tilt = math.radians(tilt_deg)
    pts: list[tuple[float, float]] = []
    for i in range(n + 1):
        a = 2 * math.pi * i / n
        x, y = rx * math.cos(a), ry * math.sin(a)
        xr = x * math.cos(tilt) - y * math.sin(tilt)
        yr = x * math.sin(tilt) + y * math.cos(tilt)
        pts.append((cx + xr, cy + yr))
    return pts


def rabbit_strokes() -> list[list[tuple[float, float]]]:
    """简笔画兔子（正面）：大头长耳，笔画尽量少"""
    strokes: list[list[tuple[float, float]]] = []
    strokes.append(ellipse(0.50, 0.42, 0.18, 0.17))            # 头
    strokes.append(ellipse(0.43, 0.15, 0.04, 0.14, -8))        # 左耳
    strokes.append(ellipse(0.57, 0.15, 0.04, 0.14, 8))         # 右耳
    strokes.append(ellipse(0.50, 0.74, 0.15, 0.13))            # 身体
    strokes.append(ellipse(0.43, 0.86, 0.05, 0.025, n=16))     # 左脚
    strokes.append(ellipse(0.57, 0.86, 0.05, 0.025, n=16))     # 右脚
    for ex in (0.44, 0.56):                                     # 眼睛（小菱形点）
        strokes.append([(ex, 0.39), (ex + 0.012, 0.405), (ex, 0.42),
                        (ex - 0.012, 0.405), (ex, 0.39)])
    strokes.append([(0.50, 0.46), (0.515, 0.475), (0.485, 0.475),
                    (0.50, 0.46)])                              # 鼻子（小三角）
    strokes.append([(0.50, 0.475), (0.50, 0.50)])               # 人中
    strokes.append(ellipse(0.50, 0.49, 0.03, 0.018, n=16))      # 嘴巴（微笑小弧）
    for dy in (-0.015, 0.015):                                  # 胡须（左右各两根）
        strokes.append([(0.36, 0.47 + dy), (0.29, 0.45 + dy * 2)])
        strokes.append([(0.64, 0.47 + dy), (0.71, 0.45 + dy * 2)])
    return strokes


def draw(executor: ActionExecutor, hwnd: int,
         rect: tuple[int, int, int, int]) -> int:
    left, top, right, bottom = rect
    w, h = right - left, bottom - top
    total = 0
    for stroke in rabbit_strokes():
        pts = [(left + int(px * w), top + int(py * h)) for px, py in stroke]
        for a, b in zip(pts, pts[1:]):
            result = executor.execute(
                Action(type=ActionType.DRAG,
                       params={"xy": a, "to": b, "duration": 0.06}),
                hwnd=hwnd)
            if not result.success:
                raise SystemExit(f"拖拽失败: {result.error}")
            total += 1
        time.sleep(0.1)  # 笔画间停顿，避免连笔
    return total


def main() -> None:
    hwnd = ensure_paint()
    print(f"画图窗口: hwnd={hwnd} title={win32gui.GetWindowText(hwnd)!r}")
    focus(hwnd)
    executor = ActionExecutor(action_interval_ms=0)
    clear_canvas(executor, hwnd)
    select_pencil(executor, hwnd)
    rect = canvas_rect(hwnd)
    print(f"画布客户区: {rect}")
    n = draw(executor, hwnd, rect)
    print(f"[OK] 兔子绘制完成，共 {n} 段拖拽笔画")


if __name__ == "__main__":
    sys.exit(main())
