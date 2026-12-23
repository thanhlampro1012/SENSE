"""Vòng tròn bám theo con trỏ thật, cho biết đã giữ yên được bao lâu và SENSE đang ở chế độ nào.

Cửa sổ trong suốt, cú nhấp đi xuyên qua, không cướp focus. Vị trí cập nhật theo từng khung hình, còn
thứ tự cửa sổ chỉ khẳng định lại mỗi 2 giây để không làm nháy menu và bộ gõ.
"""

from __future__ import annotations

import ctypes
from dataclasses import dataclass
import sys
import time
import tkinter as tk
from tkinter import font as tkfont
from typing import Any, Dict, Optional, Tuple

from .config import OverlayConfig
from .look import CORAL, GREEN, INK, MUTED, SUN_PALE, WHITE, Board, font

IS_WINDOWS = sys.platform.startswith("win")
WIN32_BOOL = ctypes.c_int

TRANSPARENT_KEY = "#010203"

GWL_EXSTYLE = -20
GA_ROOT = 2
SW_SHOWNOACTIVATE = 4

WS_EX_TOPMOST = 0x00000008
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000

CLICK_THROUGH_EXSTYLE_FLAGS = (
    WS_EX_LAYERED
    | WS_EX_TRANSPARENT
    | WS_EX_TOPMOST
    | WS_EX_TOOLWINDOW
    | WS_EX_NOACTIVATE
)

HWND_TOPMOST = -1
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020

_USER32_CACHE: Any = None


def _get_user32() -> Any:
    global _USER32_CACHE
    if _USER32_CACHE is not None:
        return _USER32_CACHE
    u32 = ctypes.WinDLL("user32", use_last_error=True)
    is_64 = ctypes.sizeof(ctypes.c_void_p) == 8
    ptr_type = ctypes.c_ssize_t

    if is_64 and hasattr(u32, "GetWindowLongPtrW") and hasattr(u32, "SetWindowLongPtrW"):
        u32._get_long = u32.GetWindowLongPtrW
        u32._set_long = u32.SetWindowLongPtrW
    else:
        u32._get_long = u32.GetWindowLongW
        u32._set_long = u32.SetWindowLongW

    u32._get_long.argtypes = [ctypes.c_void_p, ctypes.c_int]
    u32._get_long.restype = ptr_type
    u32._set_long.argtypes = [ctypes.c_void_p, ctypes.c_int, ptr_type]
    u32._set_long.restype = ptr_type

    u32.GetAncestor.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    u32.GetAncestor.restype = ctypes.c_void_p
    u32.GetParent.argtypes = [ctypes.c_void_p]
    u32.GetParent.restype = ctypes.c_void_p
    u32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
    u32.ShowWindow.restype = WIN32_BOOL
    u32.SetWindowPos.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_uint,
    ]
    u32.SetWindowPos.restype = WIN32_BOOL
    _USER32_CACHE = u32
    return u32


def hex_to_win32_colorref(hex_color: str) -> int:
    """Chuyển chuỗi màu #RRGGBB sang định dạng Win32 COLORREF (0x00BBGGRR)."""
    clean = hex_color.lstrip("#")
    if len(clean) != 6:
        raise ValueError(f"Màu hex không hợp lệ: {hex_color}")
    r = int(clean[0:2], 16)
    g = int(clean[2:4], 16)
    b = int(clean[4:6], 16)
    return (b << 16) | (g << 8) | r


def resolve_toplevel_hwnd(widget_hwnd: int) -> int:
    """Lấy HWND cửa sổ gốc (GA_ROOT) trên Windows để gắn đúng style Layered/Click-through."""
    if not IS_WINDOWS or not widget_hwnd:
        return int(widget_hwnd)
    u32 = _get_user32()
    root = u32.GetAncestor(ctypes.c_void_p(int(widget_hwnd)), GA_ROOT)
    if root:
        return int(root)
    parent = u32.GetParent(ctypes.c_void_p(int(widget_hwnd)))
    return int(parent) if parent else int(widget_hwnd)


def get_window_exstyle(hwnd: int) -> int:
    """Đọc cờ GWL_EXSTYLE hiện tại của cửa sổ Win32."""
    if not IS_WINDOWS or not hwnd:
        return 0
    u32 = _get_user32()
    return int(u32._get_long(ctypes.c_void_p(int(hwnd)), GWL_EXSTYLE))


def apply_win32_click_through(hwnd: int, flags: int = CLICK_THROUGH_EXSTYLE_FLAGS) -> int:
    """Áp dụng cờ Win32 Layered + Click-through + NoActivate + ToolWindow + Topmost cho HWND."""
    if not IS_WINDOWS or not hwnd:
        return 0
    u32 = _get_user32()
    c_hwnd = ctypes.c_void_p(int(hwnd))
    current = int(u32._get_long(c_hwnd, GWL_EXSTYLE))
    updated = current | int(flags)
    u32._set_long(c_hwnd, GWL_EXSTYLE, updated)
    u32.SetWindowPos(
        c_hwnd,
        ctypes.c_void_p(HWND_TOPMOST),
        0,
        0,
        0,
        0,
        SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_FRAMECHANGED,
    )
    return int(u32._get_long(c_hwnd, GWL_EXSTYLE))


def format_tk_geometry(width: int, height: int, left: int, top: int) -> str:
    """Định dạng chuỗi geometry chuẩn Tcl/Tk luôn an toàn với tọa độ âm đa màn hình (`+-1900` thay vì `-1900`)."""
    return f"{max(1, int(width))}x{max(1, int(height))}+{int(left)}+{int(top)}"


def move_win32_rect(
    hwnd: int,
    left: int,
    top: int,
    width: int,
    height: int,
    *,
    update_zorder: bool = False,
    size_changed: bool = False,
) -> bool:
    """Đặt vị trí & kích thước cửa sổ hình chữ nhật bất kỳ qua SetWindowPos (an toàn tọa độ âm đa màn hình)."""
    if not IS_WINDOWS or not hwnd:
        return False
    u32 = _get_user32()
    flags = SWP_NOACTIVATE
    if not update_zorder:
        flags |= SWP_NOZORDER
    if not size_changed and not update_zorder:
        flags |= SWP_NOSIZE
    z_after = ctypes.c_void_p(HWND_TOPMOST) if update_zorder else ctypes.c_void_p(0)
    return bool(
        u32.SetWindowPos(
            ctypes.c_void_p(int(hwnd)),
            z_after,
            int(left),
            int(top),
            max(1, int(width)),
            max(1, int(height)),
            flags,
        )
    )


def move_win32_overlay(
    hwnd: int,
    left: int,
    top: int,
    size: int,
    *,
    update_zorder: bool = False,
    size_changed: bool = False,
) -> bool:
    """Đặt vị trí overlay qua SetWindowPos (tọa độ âm đa màn hình, không spam Z-order khi chỉ di chuyển)."""
    return move_win32_rect(
        hwnd,
        left,
        top,
        size,
        size,
        update_zorder=update_zorder,
        size_changed=size_changed,
    )


@dataclass
class OverlayRenderSpec:
    """Mô tả thuần hình học & màu sắc cho 1 frame của Dwell Overlay (tách khỏi Tkinter để dễ test)."""

    visible: bool
    window_size: int
    left: int
    top: int
    center: int
    radius_px: int
    ring_width_px: int
    arc_extent_deg: float
    ring_color: str
    track_color: str
    show_track: bool
    show_crosshair: bool
    crosshair_half_px: int
    flash_radius_px: int
    show_flash: bool
    badge_text: str
    badge_color: str
    badge_offset_y: int


def compute_overlay_render_spec(
    cursor_x: float,
    cursor_y: float,
    dwell_progress: float,
    cfg: OverlayConfig,
    *,
    paused: bool = False,
    away_paused: bool = False,
    dictation_mode: bool = False,
    dry_run: bool = False,
    dragging: bool = False,
    precision_mode: bool = False,
    scroll_mode: bool = False,
    override_active: bool = False,
    uipi_blocked: bool = False,
    flash_intensity: float = 0.0,
    dpi_scale: float = 1.0,
    work_area_bottom: Optional[int] = None,
    hot_corner_progress: float = 0.0,
    hot_corner_label: str = "",
) -> OverlayRenderSpec:
    """Tính vị trí (tọa độ âm đa màn hình + mixed-DPI + tự lật badge khỏi Taskbar), cung tiến độ và màu trạng thái."""
    scale = max(1.0, min(3.0, float(dpi_scale)))
    radius = max(14, int(round(int(cfg.radius_px) * scale)))
    ring_w = max(2, int(round(int(cfg.ring_width_px) * scale)))
    cross_half = max(6, int(round(6 * scale)))

    # Tự lật badge lên PHÍA TRÊN vòng tròn khi con trỏ nằm sát Taskbar / cạnh đáy màn hình
    raw_offset_y = radius + int(round(16 * scale))
    badge_offset_y = raw_offset_y
    if work_area_bottom is not None:
        if (float(cursor_y) + raw_offset_y + int(round(14 * scale))) > float(work_area_bottom):
            badge_offset_y = -raw_offset_y

    min_half_for_badge = max(int(round(62 * scale)), abs(badge_offset_y) + int(round(18 * scale)))
    half = max(radius + max(26, radius), min_half_for_badge)
    size = half * 2
    center = half
    left = int(round(cursor_x)) - center
    top = int(round(cursor_y)) - center

    visible = bool(cfg.enabled and (not dry_run or cfg.show_in_dry_run))
    suppressed = paused or away_paused or override_active or scroll_mode
    hc_prog = 0.0 if suppressed else max(0.0, min(1.0, float(hot_corner_progress)))
    prog = 0.0 if suppressed else max(0.0, min(1.0, float(dwell_progress)))
    eff_prog = hc_prog if hc_prog > 0.02 else prog
    flash = 0.0 if suppressed else max(0.0, min(1.0, float(flash_intensity)))

    arc_extent = -359.5 * eff_prog if eff_prog > 0.01 else 0.0

    ring_color, badge_text = CORAL, "Gõ chữ" if dictation_mode else ("Đang tập" if dry_run else "")
    if paused:
        ring_color, badge_text = MUTED, "Đang nghỉ"
    elif away_paused:
        ring_color, badge_text = MUTED, "Không thấy bạn"
    elif override_active:
        ring_color, badge_text = INK, "Nhường chuột"
    elif uipi_blocked:
        ring_color, badge_text = CORAL, "Windows chặn"
    elif scroll_mode:
        ring_color, badge_text = GREEN, "Đang cuộn"
    elif hc_prog > 0.02:
        ring_color, badge_text = GREEN, hot_corner_label or "Góc màn hình"
    elif dragging:
        ring_color, badge_text = CORAL, "Đang giữ"
    elif flash > 0.01:
        ring_color = GREEN
    elif precision_mode:
        ring_color, badge_text = GREEN, "Ngắm chậm"
    track_color = SUN_PALE
    badge_color = WHITE

    show_track = (
        paused
        or away_paused
        or override_active
        or uipi_blocked
        or dragging
        or precision_mode
        or scroll_mode
        or eff_prog > 0.03
        or dry_run
        or dictation_mode
    )
    show_crosshair = (dry_run or precision_mode) and not paused and not away_paused and not override_active
    flash_radius = radius + int(round((1.0 - flash) * 10 * scale))

    return OverlayRenderSpec(
        visible=visible,
        window_size=size,
        left=left,
        top=top,
        center=center,
        radius_px=radius,
        ring_width_px=ring_w + (1 if dragging else 0),
        arc_extent_deg=arc_extent,
        ring_color=ring_color,
        track_color=track_color,
        show_track=show_track,
        show_crosshair=show_crosshair,
        crosshair_half_px=cross_half,
        flash_radius_px=flash_radius,
        show_flash=flash > 0.01,
        badge_text=badge_text,
        badge_color=badge_color,
        badge_offset_y=badge_offset_y,
    )


class DwellOverlayWindow:
    """Cửa sổ Tkinter Toplevel trong suốt chống nháy, DPI-aware, không spam Z-order."""

    def __init__(self, master: tk.Misc, cfg: OverlayConfig) -> None:
        self.cfg = cfg
        self._master = master
        self._destroyed = False
        self._hidden = True
        self._click_flash_until = 0.0
        self._flash_duration_sec = 0.28
        self._last_pos: Optional[Tuple[int, int, int]] = None
        self._last_visual_key: Optional[Tuple[Any, ...]] = None
        self._last_badge_key: Optional[Tuple[Any, ...]] = None
        self._last_topmost_refresh = 0.0
        self.hwnd: int = 0
        self.applied_exstyle: int = 0

        try:
            self._dpi_scale = max(1.0, min(3.0, float(master.winfo_fpixels("1i")) / 96.0))
        except Exception:
            self._dpi_scale = 1.0

        init_spec = compute_overlay_render_spec(0, 0, 0.0, cfg, dpi_scale=self._dpi_scale)
        self._size = init_spec.window_size

        self.win = tk.Toplevel(master)
        self.win.withdraw()
        self.win.overrideredirect(True)
        self.win.configure(bg=TRANSPARENT_KEY)
        self.win.attributes("-topmost", True)

        if IS_WINDOWS:
            try:
                self.win.wm_attributes("-transparentcolor", TRANSPARENT_KEY)
            except tk.TclError:
                pass
        try:
            alpha = max(0.25, min(1.0, float(cfg.alpha)))
            self.win.wm_attributes("-alpha", alpha)
        except tk.TclError:
            pass

        self.canvas = tk.Canvas(
            self.win,
            width=self._size,
            height=self._size,
            bg=TRANSPARENT_KEY,
            highlightthickness=0,
            bd=0,
        )
        self.canvas.pack()

        c = self._size // 2
        self._pics: Dict[Tuple[Any, ...], tk.PhotoImage] = {}
        self._ring_id = self.canvas.create_image(c, c, state="hidden")
        self._badge_bg_id = self.canvas.create_image(c, c, state="hidden")
        self._badge_id = self.canvas.create_text(c, c + init_spec.badge_offset_y, text="", fill=WHITE)

        self.win.update_idletasks()
        self._apply_native_styles()

    def _apply_native_styles(self) -> None:
        if not IS_WINDOWS or self._destroyed:
            return
        try:
            self.hwnd = resolve_toplevel_hwnd(self.win.winfo_id())
            self.applied_exstyle = apply_win32_click_through(self.hwnd)
        except Exception:
            self.applied_exstyle = 0

    def is_click_through_active(self) -> bool:
        if not IS_WINDOWS or not self.hwnd:
            return False
        style = get_window_exstyle(self.hwnd)
        return bool((style & WS_EX_LAYERED) and (style & WS_EX_TRANSPARENT) and (style & WS_EX_NOACTIVATE))

    def hide(self) -> None:
        if not self._destroyed and not self._hidden:
            self.win.withdraw()
            self._hidden = True
            self._last_pos = None

    def show(self, left: Optional[int] = None, top: Optional[int] = None, size: Optional[int] = None) -> None:
        if self._destroyed:
            return
        if left is not None and top is not None and size is not None:
            self._place_window(left, top, size, update_zorder=True, size_changed=True)
        if self._hidden:
            self._apply_native_styles()
            if IS_WINDOWS and self.hwnd:
                try:
                    _get_user32().ShowWindow(ctypes.c_void_p(self.hwnd), SW_SHOWNOACTIVATE)
                except Exception:
                    self.win.deiconify()
            else:
                self.win.deiconify()
            self._hidden = False
            self._apply_native_styles()

    def _place_window(
        self,
        left: int,
        top: int,
        size: int,
        *,
        update_zorder: bool = False,
        size_changed: bool = False,
    ) -> None:
        if IS_WINDOWS and self.hwnd:
            move_win32_overlay(
                self.hwnd,
                left,
                top,
                size,
                update_zorder=update_zorder,
                size_changed=size_changed,
            )
        else:
            self.win.geometry(format_tk_geometry(size, size, left, top))

    def set_dpi_scale(self, dpi_scale: float) -> None:
        new_scale = max(1.0, min(3.0, float(dpi_scale)))
        if abs(new_scale - self._dpi_scale) >= 0.05:
            self._dpi_scale = new_scale
            self._last_visual_key = None
            self._last_badge_key = None

    def set_enabled(self, enabled: bool) -> None:
        self.cfg.enabled = bool(enabled)
        if not self.cfg.enabled:
            self.hide()

    def update(
        self,
        cursor_x: float,
        cursor_y: float,
        dwell_progress: float,
        *,
        triggered: bool = False,
        paused: bool = False,
        away_paused: bool = False,
        dictation_mode: bool = False,
        dry_run: bool = False,
        dragging: bool = False,
        precision_mode: bool = False,
        scroll_mode: bool = False,
        override_active: bool = False,
        uipi_blocked: bool = False,
        work_area_bottom: Optional[int] = None,
        hot_corner_progress: float = 0.0,
        hot_corner_label: str = "",
        now: Optional[float] = None,
    ) -> OverlayRenderSpec:
        ts = time.perf_counter() if now is None else float(now)
        if triggered and not (paused or away_paused or override_active):
            self._click_flash_until = ts + self._flash_duration_sec
        elif paused or away_paused or override_active:
            self._click_flash_until = 0.0

        flash_intensity = 0.0
        if ts < self._click_flash_until:
            flash_intensity = (self._click_flash_until - ts) / self._flash_duration_sec

        spec = compute_overlay_render_spec(
            cursor_x=cursor_x,
            cursor_y=cursor_y,
            dwell_progress=dwell_progress,
            cfg=self.cfg,
            paused=paused,
            away_paused=away_paused,
            dictation_mode=dictation_mode,
            dry_run=dry_run,
            dragging=dragging,
            precision_mode=precision_mode,
            scroll_mode=scroll_mode,
            override_active=override_active,
            uipi_blocked=uipi_blocked,
            flash_intensity=flash_intensity,
            dpi_scale=self._dpi_scale,
            work_area_bottom=work_area_bottom,
            hot_corner_progress=hot_corner_progress,
            hot_corner_label=hot_corner_label,
        )

        if self._destroyed:
            return spec

        if not spec.visible:
            self.hide()
            return spec

        # Hỗ trợ đổi cfg.radius_px hoặc DPI màn hình phụ lúc runtime
        size_changed = spec.window_size != self._size
        if size_changed:
            self._size = spec.window_size
            self.canvas.configure(width=self._size, height=self._size)
            self._last_visual_key = None
            self._last_badge_key = None

        pos_key = (spec.left, spec.top, spec.window_size)
        need_zorder = (ts - self._last_topmost_refresh) >= 2.0
        if self._hidden:
            self.show(spec.left, spec.top, spec.window_size)
            self._last_pos = pos_key
            self._last_topmost_refresh = ts
        elif pos_key != self._last_pos or need_zorder or size_changed:
            if need_zorder and IS_WINDOWS and self.hwnd and not self.is_click_through_active():
                self._apply_native_styles()
            self._place_window(
                spec.left,
                spec.top,
                spec.window_size,
                update_zorder=need_zorder,
                size_changed=size_changed,
            )
            self._last_pos = pos_key
            if need_zorder:
                self._last_topmost_refresh = ts

        visual_key = (
            spec.window_size,
            spec.radius_px,
            spec.show_track,
            spec.track_color,
            round(spec.arc_extent_deg, 1),
            spec.ring_color,
            spec.ring_width_px,
            spec.show_flash,
            spec.flash_radius_px,
            spec.show_crosshair,
            spec.crosshair_half_px,
            spec.badge_text,
            spec.badge_color,
            spec.badge_offset_y,
        )
        if visual_key == self._last_visual_key:
            return spec

        c = spec.center
        drawn = spec.show_track or abs(spec.arc_extent_deg) > 0.5 or spec.show_flash
        if drawn:
            self.canvas.coords(self._ring_id, c, c)
            self.canvas.itemconfigure(self._ring_id, image=self._ring_picture(spec), state="normal")
        else:
            self.canvas.itemconfigure(self._ring_id, state="hidden")

        badge_key = (spec.badge_text, c, spec.badge_offset_y, self._dpi_scale)
        if badge_key != self._last_badge_key:
            self._last_badge_key = badge_key
            by = c + spec.badge_offset_y
            shown = "normal" if spec.badge_text else "hidden"
            if spec.badge_text:
                image, words = self._badge_picture(spec.badge_text)
                self.canvas.coords(self._badge_bg_id, c, by)
                self.canvas.itemconfigure(self._badge_bg_id, image=image)
                self.canvas.coords(self._badge_id, c, by)
                self.canvas.itemconfigure(self._badge_id, text=spec.badge_text, font=words)
            self.canvas.itemconfigure(self._badge_bg_id, state=shown)
            self.canvas.itemconfigure(self._badge_id, state=shown)

        self._last_visual_key = visual_key
        return spec

    def _ring_picture(self, spec: OverlayRenderSpec) -> tk.PhotoImage:
        """Vòng quanh con trỏ: viền trắng, lòng vàng nhạt, phần đã giữ được tô màu."""
        step = 48
        done = int(round(abs(spec.arc_extent_deg) / 360.0 * step))
        flash = spec.flash_radius_px if spec.show_flash else 0
        key = (
            spec.radius_px,
            spec.ring_width_px,
            spec.ring_color,
            done,
            flash,
            spec.show_crosshair,
            spec.show_track,
        )
        image = self._pics.get(key)
        if image is None:
            r, w = float(spec.radius_px), float(spec.ring_width_px)
            half = int(max(r, flash) + w + 3)
            board = Board(half * 2, half * 2, TRANSPARENT_KEY)
            if flash:
                board.ring(half, half, flash, w + 2, WHITE)
                board.ring(half, half, flash, w, spec.ring_color)
            else:
                board.ring(half, half, r, w + 4, INK)
                board.ring(half, half, r, w + 2, WHITE)
                board.ring(half, half, r, w, spec.track_color if done or spec.ring_color == CORAL else spec.ring_color)
                if done:
                    board.ring(half, half, r, w, spec.ring_color, sweep=done / step)
            if spec.show_crosshair:
                board.circle(half, half, max(2.5, w * 0.7), INK)
                board.circle(half, half, max(1.5, w * 0.7 - 1.2), WHITE)
            if len(self._pics) > 400:
                self._pics.clear()
            image = board.photo(self.canvas)
            self._pics[key] = image
        return image

    def _badge_picture(self, text: str) -> Tuple[tk.PhotoImage, Tuple[str, int, str]]:
        px = max(12, int(round(14 * self._dpi_scale)))
        words = (font(self.canvas, 14)[0], -px, "bold")
        key = ("the", text, px)
        image = self._pics.get(key)
        if image is None:
            width = tkfont.Font(root=self.canvas, font=words).measure(text) + int(px * 1.1)
            height = int(px * 1.75)
            board = Board(width, height, TRANSPARENT_KEY)
            board.round_rect(0, 0, width, height, height * 0.32, INK)
            image = board.photo(self.canvas)
            self._pics[key] = image
        return image, words

    def destroy(self) -> None:
        if not self._destroyed:
            self._destroyed = True
            try:
                self.win.destroy()
            except Exception:
                pass
