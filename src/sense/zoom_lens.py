"""Kính lúp tròn: phóng to vùng quanh con trỏ để ngắm những nút nhỏ.

Ảnh màn hình lấy bằng GDI và phóng bằng NumPy. Cửa sổ kính lúp được loại khỏi ảnh chụp (Windows 10 2004
trở lên) nên không bao giờ tự soi chính mình, và luôn đứng lệch sang một bên để không che chỗ đang ngắm.
"""

from __future__ import annotations

import ctypes
from dataclasses import dataclass
import sys
import tkinter as tk
from typing import Optional, Tuple

import numpy as np

from .look import CORAL, INK, WHITE

IS_WINDOWS = sys.platform.startswith("win")
WIN32_BOOL = ctypes.c_int
_SRCCOPY = 0x00CC0020
_BI_RGB = 0
_DIB_RGB_COLORS = 0
_WDA_EXCLUDEFROMCAPTURE = 0x00000011


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", ctypes.c_uint32),
        ("biWidth", ctypes.c_long),
        ("biHeight", ctypes.c_long),
        ("biPlanes", ctypes.c_uint16),
        ("biBitCount", ctypes.c_uint16),
        ("biCompression", ctypes.c_uint32),
        ("biSizeImage", ctypes.c_uint32),
        ("biXPelsPerMeter", ctypes.c_long),
        ("biYPelsPerMeter", ctypes.c_long),
        ("biClrUsed", ctypes.c_uint32),
        ("biClrImportant", ctypes.c_uint32),
    ]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [
        ("bmiHeader", _BITMAPINFOHEADER),
        ("bmiColors", ctypes.c_uint32 * 3),
    ]


@dataclass(frozen=True)
class ZoomLensGeometry:
    """Mô tả thuần hình học vùng chụp nguồn & vị trí cửa sổ kính lúp (tách khỏi Win32/Tk để dễ test)."""

    src_left: int
    src_top: int
    src_size: int
    win_left: int
    win_top: int
    win_size: int
    zoom_factor: float


def compute_zoom_lens_geometry(
    cursor_x: float,
    cursor_y: float,
    screen_bounds: Tuple[int, int, int, int],
    *,
    win_size: int = 210,
    zoom_factor: float = 2.5,
    offset_px: int = 42,
) -> ZoomLensGeometry:
    """Tính tọa độ vùng chụp & đặt cửa sổ kính lúp né con trỏ, tự lật sang trái/trên nếu chạm mép màn hình."""
    ox, oy, sw, sh = screen_bounds
    zf = max(1.5, min(5.0, float(zoom_factor)))
    ws = max(120, min(360, int(win_size)))
    src_sz = max(32, int(round(ws / zf)))
    cx = int(round(cursor_x))
    cy = int(round(cursor_y))

    src_left = max(ox, min(ox + sw - src_sz, cx - src_sz // 2))
    src_top = max(oy, min(oy + sh - src_sz, cy - src_sz // 2))

    # Ưu tiên đặt góc dưới-phải của con trỏ; nếu vượt mép phải/đáy màn hình thì lật sang trái/trên
    win_left = cx + offset_px
    if win_left + ws > ox + sw - 6:
        win_left = cx - offset_px - ws
    win_left = max(ox + 4, min(ox + sw - ws - 4, win_left))

    win_top = cy + offset_px
    if win_top + ws > oy + sh - 6:
        win_top = cy - offset_px - ws
    win_top = max(oy + 4, min(oy + sh - ws - 4, win_top))

    return ZoomLensGeometry(
        src_left=src_left,
        src_top=src_top,
        src_size=src_sz,
        win_left=win_left,
        win_top=win_top,
        win_size=ws,
        zoom_factor=zf,
    )


def rgb_array_to_ppm_bytes(rgb: np.ndarray) -> bytes:
    """Chuyển mảng NumPy RGB (H, W, 3) uint8 sang PPM P6 bytes trong RAM cho `tk.PhotoImage(data=...)`."""
    arr = np.ascontiguousarray(rgb, dtype=np.uint8)
    h, w = arr.shape[:2]
    header = f"P6 {w} {h} 255\n".encode("ascii")
    return header + arr.tobytes()


def zoom_rgb_nearest(rgb: np.ndarray, target_size: int) -> np.ndarray:
    """Phóng đại nhanh mảng RGB vuông sang `(target_size, target_size, 3)` bằng chỉ số NumPy vectorized."""
    h, w = rgb.shape[:2]
    if h <= 0 or w <= 0 or target_size <= 0:
        return np.zeros((max(1, target_size), max(1, target_size), 3), dtype=np.uint8)
    ys = np.clip((np.arange(target_size) * h) // target_size, 0, h - 1)
    xs = np.clip((np.arange(target_size) * w) // target_size, 0, w - 1)
    return rgb[np.ix_(ys, xs)]


_GDI_CACHE: Optional[Tuple[object, object]] = None


def _get_gdi_apis() -> Tuple[object, object]:
    """Cache user32 + gdi32 + prototypes 1 lần ở cấp module (loại bỏ 54.000 LoadLibrary/giờ ở 15 FPS)."""
    global _GDI_CACHE
    if _GDI_CACHE is not None:
        return _GDI_CACHE
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

    user32.GetDC.argtypes = [ctypes.c_void_p]
    user32.GetDC.restype = ctypes.c_void_p
    user32.ReleaseDC.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    user32.ReleaseDC.restype = ctypes.c_int

    gdi32.CreateCompatibleDC.argtypes = [ctypes.c_void_p]
    gdi32.CreateCompatibleDC.restype = ctypes.c_void_p
    gdi32.CreateCompatibleBitmap.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
    gdi32.CreateCompatibleBitmap.restype = ctypes.c_void_p
    gdi32.SelectObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    gdi32.SelectObject.restype = ctypes.c_void_p
    gdi32.BitBlt.argtypes = [
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_uint32,
    ]
    gdi32.BitBlt.restype = WIN32_BOOL
    gdi32.GetDIBits.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.POINTER(_BITMAPINFO),
        ctypes.c_uint32,
    ]
    gdi32.GetDIBits.restype = ctypes.c_int
    gdi32.DeleteObject.argtypes = [ctypes.c_void_p]
    gdi32.DeleteObject.restype = WIN32_BOOL
    gdi32.DeleteDC.argtypes = [ctypes.c_void_p]
    gdi32.DeleteDC.restype = WIN32_BOOL
    if hasattr(user32, "SetLayeredWindowAttributes"):
        user32.SetLayeredWindowAttributes.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_ubyte, ctypes.c_uint32]
        user32.SetLayeredWindowAttributes.restype = WIN32_BOOL
    if hasattr(user32, "SetWindowDisplayAffinity"):
        user32.SetWindowDisplayAffinity.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        user32.SetWindowDisplayAffinity.restype = WIN32_BOOL
    _GDI_CACHE = (user32, gdi32)
    return _GDI_CACHE


def capture_screen_region_rgb(left: int, top: int, width: int, height: int) -> Optional[np.ndarray]:
    """Chụp 1 vùng màn hình Windows thành mảng RGB (H, W, 3) chuẩn Win32 GDI (deselect bitmap trước GetDIBits)."""
    if not IS_WINDOWS or width <= 0 or height <= 0:
        return None
    user32, gdi32 = _get_gdi_apis()  # type: ignore[misc]

    hdc_screen = None
    hdc_mem = None
    hbitmap = None
    old_obj = None
    try:
        hdc_screen = user32.GetDC(None)  # type: ignore[attr-defined]
        if not hdc_screen:
            return None
        hdc_mem = gdi32.CreateCompatibleDC(hdc_screen)  # type: ignore[attr-defined]
        if not hdc_mem:
            return None
        hbitmap = gdi32.CreateCompatibleBitmap(hdc_screen, int(width), int(height))  # type: ignore[attr-defined]
        if not hbitmap:
            return None
        old_obj = gdi32.SelectObject(hdc_mem, hbitmap)  # type: ignore[attr-defined]
        if not gdi32.BitBlt(hdc_mem, 0, 0, int(width), int(height), hdc_screen, int(left), int(top), _SRCCOPY):  # type: ignore[attr-defined]
            return None

        # Theo chuẩn Microsoft Win32 Docs: deselect hbitmap khỏi hdc_mem TRƯỚC khi gọi GetDIBits!
        if old_obj:
            gdi32.SelectObject(hdc_mem, old_obj)  # type: ignore[attr-defined]
            old_obj = None

        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = int(width)
        bmi.bmiHeader.biHeight = -int(height)  # top-down DIB
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = _BI_RGB

        buf = (ctypes.c_ubyte * (int(width) * int(height) * 4))()
        lines = gdi32.GetDIBits(hdc_screen, hbitmap, 0, int(height), buf, ctypes.byref(bmi), _DIB_RGB_COLORS)  # type: ignore[attr-defined]
        if lines <= 0:
            return None
        bgra = np.frombuffer(buf, dtype=np.uint8).reshape((int(height), int(width), 4))
        return bgra[:, :, [2, 1, 0]].copy()
    except Exception:
        return None
    finally:
        if hdc_mem and old_obj:
            try:
                gdi32.SelectObject(hdc_mem, old_obj)  # type: ignore[attr-defined]
            except Exception:
                pass
        if hbitmap:
            try:
                gdi32.DeleteObject(hbitmap)  # type: ignore[attr-defined]
            except Exception:
                pass
        if hdc_mem:
            try:
                gdi32.DeleteDC(hdc_mem)  # type: ignore[attr-defined]
            except Exception:
                pass
        if hdc_screen:
            try:
                user32.ReleaseDC(None, hdc_screen)  # type: ignore[attr-defined]
            except Exception:
                pass


class AssistiveZoomLens:
    """Cửa sổ Kính lúp Ngắm tinh click-through phóng đại 2.5x vùng quanh con trỏ."""

    def __init__(
        self,
        master: tk.Misc,
        *,
        win_size: int = 210,
        zoom_factor: float = 2.5,
    ) -> None:
        self._master = master
        self.win_size = max(120, min(360, int(win_size)))
        self.zoom_factor = max(1.5, min(5.0, float(zoom_factor)))
        self.is_visible: bool = False

        self._win: Optional[tk.Toplevel] = None
        self._canvas: Optional[tk.Canvas] = None
        self._photo: Optional[tk.PhotoImage] = None
        self._img_id: Optional[int] = None
        self._cross_ids: Tuple[int, int, int, int] = (0, 0, 0, 0)
        self._hwnd: int = 0
        self._last_capture_ts: float = -10.0

    def _build_window(self) -> None:
        if self._win is not None:
            return
        win = tk.Toplevel(self._master)
        win.withdraw()
        win.overrideredirect(True)
        win.configure(bg=INK)
        win.attributes("-topmost", True)
        # BẮT BUỘC gọi -alpha trước khi gắn WS_EX_LAYERED để Windows DWM render cửa sổ (sửa lỗi W3-01 vô hình!)
        try:
            win.wm_attributes("-alpha", 0.98)
        except tk.TclError:
            pass

        s = self.win_size
        canvas = tk.Canvas(win, width=s, height=s, bg=INK, highlightthickness=0, bd=0)
        canvas.pack()
        self._img_id = canvas.create_image(0, 0, anchor="nw")
        half = s // 2
        # Lưu 4 line ID chữ thập để cập nhật chính xác theo vị trí con trỏ khi sát mép/góc màn hình (W3-09)
        ch_bg = canvas.create_line(half - 16, half, half + 16, half, fill=WHITE, width=5)
        cv_bg = canvas.create_line(half, half - 16, half, half + 16, fill=WHITE, width=5)
        ch_fg = canvas.create_line(half - 14, half, half + 14, half, fill=CORAL, width=2)
        cv_fg = canvas.create_line(half, half - 14, half, half + 14, fill=CORAL, width=2)
        self._cross_ids = (ch_bg, cv_bg, ch_fg, cv_fg)
        rim = max(5, s // 34)
        canvas.create_oval(rim // 2, rim // 2, s - rim // 2 - 1, s - rim // 2 - 1, outline=INK, width=rim)
        self._win = win
        self._canvas = canvas

    def _apply_win32_styles(self) -> None:
        if not IS_WINDOWS or self._win is None:
            return
        try:
            from .overlay import (
                CLICK_THROUGH_EXSTYLE_FLAGS,
                apply_win32_click_through,
                resolve_toplevel_hwnd,
            )

            self._hwnd = resolve_toplevel_hwnd(self._win.winfo_id())
            apply_win32_click_through(self._hwnd, CLICK_THROUGH_EXSTYLE_FLAGS)
            u32, _ = _get_gdi_apis()  # type: ignore[misc]
            # Đảm bảo Layered Window Attributes alpha=250 (LWA_ALPHA=0x02) luôn được thiết lập cho DWM
            if hasattr(u32, "SetLayeredWindowAttributes"):
                u32.SetLayeredWindowAttributes(ctypes.c_void_p(self._hwnd), 0, 250, 0x02)  # type: ignore[attr-defined]
            if hasattr(u32, "SetWindowDisplayAffinity"):
                u32.SetWindowDisplayAffinity(ctypes.c_void_p(self._hwnd), _WDA_EXCLUDEFROMCAPTURE)  # type: ignore[attr-defined]
        except Exception:
            pass
        try:
            # Cắt cửa sổ thành hình tròn; Windows giữ vùng này nên không phải giải phóng.
            region = ctypes.windll.gdi32.CreateEllipticRgn
            region.restype = ctypes.c_void_p
            shape = ctypes.c_void_p(region(0, 0, self.win_size + 1, self.win_size + 1))
            ctypes.windll.user32.SetWindowRgn(ctypes.c_void_p(self._hwnd), shape, True)
        except Exception:
            pass

    def hide(self) -> None:
        self.is_visible = False
        if self._win is not None:
            try:
                self._win.withdraw()
            except Exception:
                pass

    def update(
        self,
        cursor_x: float,
        cursor_y: float,
        screen_bounds: Tuple[int, int, int, int],
        now: float,
    ) -> ZoomLensGeometry:
        geom = compute_zoom_lens_geometry(
            cursor_x,
            cursor_y,
            screen_bounds,
            win_size=self.win_size,
            zoom_factor=self.zoom_factor,
        )
        self._build_window()
        if self._win is None or self._canvas is None:
            return geom

        if not self.is_visible:
            self._win.update_idletasks()
            self._apply_win32_styles()
            if IS_WINDOWS and self._hwnd:
                try:
                    from .overlay import SW_SHOWNOACTIVATE, _get_user32, move_win32_overlay

                    move_win32_overlay(self._hwnd, geom.win_left, geom.win_top, geom.win_size, update_zorder=True, size_changed=True)
                    _get_user32().ShowWindow(ctypes.c_void_p(self._hwnd), SW_SHOWNOACTIVATE)
                except Exception:
                    from .overlay import format_tk_geometry

                    self._win.geometry(format_tk_geometry(geom.win_size, geom.win_size, geom.win_left, geom.win_top))
                    self._win.deiconify()
            else:
                from .overlay import format_tk_geometry

                self._win.geometry(format_tk_geometry(geom.win_size, geom.win_size, geom.win_left, geom.win_top))
                self._win.deiconify()
            self.is_visible = True
        else:
            if IS_WINDOWS and self._hwnd:
                try:
                    from .overlay import move_win32_overlay

                    move_win32_overlay(self._hwnd, geom.win_left, geom.win_top, geom.win_size, update_zorder=False)
                except Exception:
                    from .overlay import format_tk_geometry

                    self._win.geometry(format_tk_geometry(geom.win_size, geom.win_size, geom.win_left, geom.win_top))
            else:
                from .overlay import format_tk_geometry

                self._win.geometry(format_tk_geometry(geom.win_size, geom.win_size, geom.win_left, geom.win_top))

        # Cập nhật tâm chữ thập chính xác theo tọa độ pixel thật khi sát mép/góc màn hình (W3-09)
        hx = max(6, min(geom.win_size - 6, int(round((float(cursor_x) - geom.src_left) * geom.win_size / max(1, geom.src_size)))))
        hy = max(6, min(geom.win_size - 6, int(round((float(cursor_y) - geom.src_top) * geom.win_size / max(1, geom.src_size)))))
        ch_bg, cv_bg, ch_fg, cv_fg = self._cross_ids
        if ch_bg:
            try:
                self._canvas.coords(ch_bg, hx - 16, hy, hx + 16, hy)
                self._canvas.coords(cv_bg, hx, hy - 16, hx, hy + 16)
                self._canvas.coords(ch_fg, hx - 14, hy, hx + 14, hy)
                self._canvas.coords(cv_fg, hx, hy - 14, hx, hy + 14)
            except Exception:
                pass

        # Giới hạn tần suất chụp màn hình ~15 FPS để giữ CPU siêu nhẹ
        if (now - self._last_capture_ts) >= 0.066:
            self._last_capture_ts = float(now)
            raw = capture_screen_region_rgb(geom.src_left, geom.src_top, geom.src_size, geom.src_size)
            if raw is not None and self._img_id is not None:
                zoomed = zoom_rgb_nearest(raw, geom.win_size)
                ppm = rgb_array_to_ppm_bytes(zoomed)
                try:
                    self._photo = tk.PhotoImage(data=ppm)
                    self._canvas.itemconfigure(self._img_id, image=self._photo)
                except Exception:
                    pass
        return geom

    def destroy(self) -> None:
        self.hide()
        if self._win is not None:
            try:
                self._win.destroy()
            except Exception:
                pass
            self._win = None
            self._canvas = None
            self._photo = None
            self._img_id = None
