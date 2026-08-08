"""ScreenCapture：截图引擎（docs/01 §3.3）。

策略：PrintWindow 后台截取（窗口被遮挡也能截）→ 黑屏检测 → 回退 mss 区域截取（B6）。
DPI：进程级 Per-Monitor v2 感知（SetProcessDpiAwareness(2)）。
截图格式：PNG bytes。
"""
from __future__ import annotations

import ctypes
import io
import logging

from deskpilot.exceptions import ScreenshotError

logger = logging.getLogger(__name__)

_dpi_initialized = False


def _ensure_dpi_awareness() -> None:
    """设置 Per-Monitor v2 DPI 感知（进程级，仅一次）"""
    global _dpi_initialized
    if _dpi_initialized:
        return
    try:  # pragma: no cover - 依赖真实系统
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            logger.warning("DPI 感知设置失败，坐标可能受缩放影响")
    _dpi_initialized = True


class ScreenCapture:
    """截图引擎（签名依据 docs/01 §3.3）"""

    def __init__(self, use_print_window: bool = True, client_area_only: bool = True):
        self.use_print_window = use_print_window
        self.client_area_only = client_area_only
        _ensure_dpi_awareness()

    # ── 公开接口 ─────────────────────────────────────────────────────

    def capture_client(self, hwnd: int) -> bytes:
        """截取窗口客户区（PNG bytes）。PrintWindow 失败/黑屏时回退 mss。"""
        rect = self._client_rect_screen(hwnd)  # (left, top, right, bottom) 屏幕坐标
        if self.use_print_window:
            img = self._print_window(hwnd)
            if img is not None and not self._is_black(img):
                return self._to_png(img)
            logger.warning("PrintWindow 失败或黑屏，回退 mss 区域截取（hwnd=%s）", hwnd)
        return self._mss_region(rect)

    def capture_fullscreen(self) -> bytes:
        """截取全屏（PNG bytes，mss）"""
        try:
            import mss
            from PIL import Image
        except ImportError as e:  # pragma: no cover
            raise ScreenshotError("mss/Pillow 未安装", context={"hint": "pip install mss Pillow"}) from e

        mss_factory = getattr(mss, "MSS", None) or mss.mss  # mss>=9 新 API，旧版回退
        with mss_factory() as sct:  # pragma: no cover - 依赖真实屏幕
            shot = sct.grab(sct.monitors[1])
            img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
            return self._to_png(img)

    def capture_region(self, hwnd: int, bbox: tuple[int, int, int, int]) -> bytes:
        """截取客户区内指定区域（PNG bytes，docs/17 §4.3）。

        bbox 为客户区坐标 (x, y, w, h)，越界自动收敛。
        内部仍 PrintWindow 全图 → 内存裁剪（省分析开销，不省截图本身）。
        """
        from PIL import Image

        full_png = self.capture_client(hwnd)
        # 解码 → 裁剪 → 重编码
        full_img = Image.open(io.BytesIO(full_png))
        fw, fh = full_img.size
        rx, ry, rw, rh = bbox
        # 越界收敛
        rx = max(0, min(rx, fw))
        ry = max(0, min(ry, fh))
        rw = min(rw, fw - rx)
        rh = min(rh, fh - ry)
        if rw <= 0 or rh <= 0:
            return full_png  # 无效 bbox 回退全图
        cropped = full_img.crop((rx, ry, rx + rw, ry + rh))
        return self._to_png(cropped)

    # ── 内部实现 ─────────────────────────────────────────────────────

    def _client_rect_screen(self, hwnd: int) -> tuple[int, int, int, int]:
        """客户区屏幕坐标 (left, top, right, bottom)"""
        import win32gui

        rect = win32gui.GetClientRect(hwnd)          # (0, 0, w, h)
        origin = win32gui.ClientToScreen(hwnd, (0, 0))
        return (origin[0], origin[1], origin[0] + rect[2], origin[1] + rect[3])

    def _print_window(self, hwnd: int):  # pragma: no cover - 依赖真实窗口
        """PrintWindow 截取，返回 PIL.Image 或 None"""
        try:
            import win32gui
            import win32ui
            from PIL import Image

            left, top, right, bot = self._client_rect_screen(hwnd)
            w, h = right - left, bot - top
            if w <= 0 or h <= 0:
                return None

            hwnd_dc = win32gui.GetWindowDC(hwnd)
            mfc_dc = win32ui.CreateDCFromHandle(hwnd_dc)
            save_dc = mfc_dc.CreateCompatibleDC()
            bitmap = win32ui.CreateBitmap()
            bitmap.CreateCompatibleBitmap(mfc_dc, w, h)
            save_dc.SelectObject(bitmap)

            flags = 1 if self.client_area_only else 0  # PW_CLIENTONLY
            result = ctypes.windll.user32.PrintWindow(hwnd, save_dc.GetSafeHdc(), flags)

            bmpstr = bitmap.GetBitmapBits(True)
            img = Image.frombuffer("RGB", (w, h), bmpstr, "raw", "BGRX", 0, 1)

            win32gui.DeleteObject(bitmap.GetHandle())
            save_dc.DeleteDC()
            mfc_dc.DeleteDC()
            win32gui.ReleaseDC(hwnd, hwnd_dc)

            if result == 0:
                return None
            return img
        except Exception as e:
            logger.warning("PrintWindow 异常: %s", e)
            return None

    def _mss_region(self, rect: tuple[int, int, int, int]) -> bytes:  # pragma: no cover
        """mss 区域截取（PrintWindow 回退路径）"""
        try:
            import mss
            from PIL import Image

            left, top, right, bot = rect
            monitor = {"left": left, "top": top, "width": right - left, "height": bot - top}
            mss_factory = getattr(mss, "MSS", None) or mss.mss  # mss>=9 新 API，旧版回退
            with mss_factory() as sct:
                shot = sct.grab(monitor)
                img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
            return self._to_png(img)
        except Exception as e:
            raise ScreenshotError("截图失败（PrintWindow 与 mss 均不可用）",
                                  context={"rect": rect, "error": str(e)}) from e

    @staticmethod
    def _is_black(img, sample_threshold: int = 2) -> bool:
        """黑屏检测（B6）：全图最大像素值低于阈值判为黑屏"""
        try:
            extrema = img.convert("L").getextrema()
            return extrema[1] <= sample_threshold
        except Exception:
            return False

    @staticmethod
    def _to_png(img) -> bytes:
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()
