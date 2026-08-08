"""CoordMapper：DPI 感知坐标换算（docs/01 §3.6，修正版）。

修正说明（可行性审查 Q03）：原 PTrade 专属的 LEFT_CHROME 分区锚定对通用软件无效，
已降级为「纯视觉兜底场景的等比缩放器」。UIA 路径直接使用元素自身 BoundingRectangle，
不经过本模块；本模块仅服务 vision 元素坐标在不同分辨率/DPI 间的换算。
"""
from __future__ import annotations


class CoordMapper:
    """DPI 等比坐标换算器（签名依据 docs/01 §3.6 修正口径）"""

    def __init__(self, calibration_size: tuple[int, int] = (1920, 1080)):
        self.cal_w, self.cal_h = calibration_size

    def scale(self, current_size: tuple[int, int]) -> tuple[float, float]:
        """返回 (sx, sy) 缩放因子"""
        cw, ch = current_size
        return (cw / self.cal_w if self.cal_w else 1.0,
                ch / self.cal_h if self.cal_h else 1.0)

    def ax(self, x: int, current_w: int) -> int:
        """x 坐标等比换算"""
        sx, _ = self.scale((current_w, self.cal_h))
        return int(round(x * sx))

    def ay(self, y: int, current_h: int) -> int:
        """y 坐标等比换算"""
        _, sy = self.scale((self.cal_w, current_h))
        return int(round(y * sy))

    def apt(self, cal_point: tuple[int, int], current_size: tuple[int, int]) -> tuple[int, int]:
        """单点坐标换算"""
        x, y = cal_point
        cw, ch = current_size
        return (self.ax(x, cw), self.ay(y, ch))

    def rect(
        self, cal_rect: tuple[int, int, int, int], current_size: tuple[int, int]
    ) -> tuple[int, int, int, int]:
        """(x, y, w, h) 矩形换算（宽高同比例缩放）"""
        x, y, w, h = cal_rect
        sx, sy = self.scale(current_size)
        return (int(round(x * sx)), int(round(y * sy)), int(round(w * sx)), int(round(h * sy)))


# ── v1.5 归一化比例坐标（docs/17 §3.2）───────────────────────────


def to_ratio(xy: tuple[int, int], cal_size: tuple[int, int]) -> tuple[float, float]:
    """绝对坐标 → 归一化比例坐标 [0.0, 1.0]（标定时刻调用）"""
    cw, ch = cal_size
    return (round(xy[0] / cw, 5) if cw else 0.0,
            round(xy[1] / ch, 5) if ch else 0.0)


def from_ratio(ratio: tuple[float, float],
               current_size: tuple[int, int]) -> tuple[int, int]:
    """归一化比例坐标 → 绝对坐标（运行时按当前窗口尺寸换算）"""
    cw, ch = current_size
    return (int(round(ratio[0] * cw)), int(round(ratio[1] * ch)))


def rect_to_ratio(bbox: tuple[int, int, int, int],
                  cal_size: tuple[int, int]) -> tuple[float, float, float, float]:
    """bbox (x,y,w,h) → 归一化比例形态"""
    cw, ch = cal_size
    if not cw or not ch:
        return (0.0, 0.0, 0.0, 0.0)
    return (round(bbox[0] / cw, 5), round(bbox[1] / ch, 5),
            round(bbox[2] / cw, 5), round(bbox[3] / ch, 5))


def rect_from_ratio(ratio_bbox: tuple[float, float, float, float],
                    current_size: tuple[int, int]) -> tuple[int, int, int, int]:
    """归一化比例 bbox → 绝对 bbox"""
    cw, ch = current_size
    return (int(round(ratio_bbox[0] * cw)), int(round(ratio_bbox[1] * ch)),
            int(round(ratio_bbox[2] * cw)), int(round(ratio_bbox[3] * ch)))


def get_system_dpi() -> int:
    """获取系统主显示器 DPI（失败返回 96；惰性导入保证非 Windows 可 import）"""
    try:  # pragma: no cover - 依赖真实系统
        import ctypes

        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # Per-Monitor v2
        return ctypes.windll.user32.GetDpiForSystem()
    except Exception:
        return 96
