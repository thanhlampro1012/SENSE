"""Nền chung của các bảng nổi: thanh nổi, bàn phím, bảng Nói hộ và trò Hái quả.

Bảng nổi không cướp focus của ứng dụng đang dùng (WS_EX_NOACTIVATE), nhận cả cú nhấp chuột thật
lẫn việc giữ con trỏ yên trên nút.
"""

from __future__ import annotations

import ctypes
import sys
import tkinter as tk
from typing import Dict, List, Optional, Tuple

from .look import INK, PAPER, Nut, round_corners, ui_scale

IS_WINDOWS = sys.platform.startswith("win")

Bounds = Tuple[int, int, int, int]


class FloatingPanel:
    """Lớp cha: con chỉ cần dựng nút trong `_fill` và xử lý trong `_press`."""

    REARM_SEC = 0.7

    def __init__(self, master: tk.Misc, dwell_hold_sec: float = 0.65) -> None:
        self._master = master
        self.dwell_hold_sec = max(0.25, float(dwell_hold_sec))
        self.is_visible: bool = False
        self._win: Optional[tk.Toplevel] = None
        self._hwnd: int = 0
        self._rect: Bounds = (0, 0, 0, 0)
        self._bounds: Bounds = (0, 0, 1920, 1080)
        self._nuts: Dict[str, Nut] = {}
        self._hovered: Optional[str] = None
        self._hover_since: float = 0.0
        self._armed: Optional[str] = None
        self._last_fire: float = -10.0
        self._scanned: List[str] = []

    # ---- phần con phải viết -------------------------------------------------
    def _fill(self, body: tk.Frame) -> None:
        raise NotImplementedError

    def _press(self, key: str) -> None:
        raise NotImplementedError

    def _kind(self, key: str) -> str:
        """Kiểu nút lúc bình thường."""
        return "plain"

    def _place(self, width: int, height: int) -> Tuple[int, int]:
        """Góc trên bên trái của bảng trong màn hình `self._bounds`."""
        ox, oy, sw, sh = self._bounds
        return ox + max(8, (sw - width) // 2), oy + max(16, (sh - height) // 2)

    def _guess(self, x: float, y: float) -> Optional[str]:
        """Đoán nút theo hình học khi cửa sổ chưa được vẽ (chạy không màn hình)."""
        return None

    # ---- cửa sổ ---------------------------------------------------------------
    def _build(self) -> None:
        if self._win is not None:
            return
        win = tk.Toplevel(self._master)
        win.withdraw()
        win.overrideredirect(True)
        win.configure(bg=INK)
        win.attributes("-topmost", True)
        body = tk.Frame(win, bg=PAPER)
        edge = max(1, int(round(1.5 * ui_scale(win))))
        body.pack(fill="both", expand=True, padx=edge, pady=edge)
        self._win = win
        self._nuts.clear()
        self._fill(body)

    def _native(self) -> None:
        if not IS_WINDOWS or self._win is None:
            return
        try:
            from .overlay import (
                WS_EX_NOACTIVATE,
                WS_EX_TOOLWINDOW,
                WS_EX_TOPMOST,
                apply_win32_click_through,
                resolve_toplevel_hwnd,
            )

            self._hwnd = resolve_toplevel_hwnd(self._win.winfo_id())
            # Không đặt WS_EX_TRANSPARENT: bảng vẫn phải nhận được cú nhấp.
            apply_win32_click_through(self._hwnd, WS_EX_NOACTIVATE | WS_EX_TOPMOST | WS_EX_TOOLWINDOW)
            round_corners(self._hwnd)
        except Exception:
            pass

    def show(self, screen_bounds: Bounds) -> None:
        self._bounds = screen_bounds
        self._build()
        win = self._win
        if win is None:
            return
        win.update_idletasks()
        w, h = win.winfo_reqwidth(), win.winfo_reqheight()
        left, top = self._place(w, h)
        self._rect = (left, top, left + w, top + h)
        self._native()
        from .overlay import format_tk_geometry

        shown = False
        if IS_WINDOWS and self._hwnd:
            try:
                from .overlay import SW_SHOWNOACTIVATE, _get_user32, move_win32_rect

                move_win32_rect(self._hwnd, left, top, w, h, update_zorder=True, size_changed=True)
                _get_user32().ShowWindow(ctypes.c_void_p(self._hwnd), SW_SHOWNOACTIVATE)
                shown = True
            except Exception:
                shown = False
        if not shown:
            win.geometry(format_tk_geometry(w, h, left, top))
            win.deiconify()
        self.is_visible = True
        self._hovered = None
        self._armed = None

    def refit(self) -> None:
        """Tính lại cỡ và chỗ đứng sau khi thêm bớt hàng nút."""
        if self.is_visible:
            self.show(self._bounds)

    def hide(self) -> None:
        self.is_visible = False
        self.clear_hover()
        if self._win is not None:
            try:
                self._win.withdraw()
            except Exception:
                pass

    def destroy(self) -> None:
        self.hide()
        if self._win is not None:
            try:
                self._win.destroy()
            except Exception:
                pass
            self._win = None
            self._nuts.clear()

    # ---- con trỏ ----------------------------------------------------------------
    def contains_point(self, x: float, y: float) -> bool:
        x0, y0, x1, y1 = self._rect
        return self.is_visible and x0 <= x <= x1 and y0 <= y <= y1

    def _hit(self, x: float, y: float) -> Optional[str]:
        if not self.contains_point(x, y):
            return None
        drawn = False
        for key, nut in self._nuts.items():
            try:
                if not nut.winfo_ismapped() or nut.winfo_height() <= 1:
                    continue
                drawn = True
                left, top = nut.winfo_rootx(), nut.winfo_rooty()
                if left <= x <= left + nut.winfo_width() and top <= y <= top + nut.winfo_height():
                    return key
            except tk.TclError:
                continue
        return None if drawn else self._guess(x, y)

    def _dress(self, key: Optional[str]) -> None:
        nut = self._nuts.get(key) if key is not None else None
        if nut is not None:
            nut.dress("scan" if key in self._scanned else self._kind(key))

    def refresh(self) -> None:
        for key in self._nuts:
            if key != self._hovered:
                self._dress(key)

    def clear_hover(self) -> None:
        """Con trỏ đã rời bảng: bỏ tô sáng và cho phép nhấp lại từ đầu."""
        left, self._hovered, self._armed = self._hovered, None, None
        self._dress(left)

    def update_cursor(self, cursor_x: float, cursor_y: float, now: float) -> Tuple[Optional[str], float]:
        """Trả `(nút vừa kích hoạt hoặc None, tiến độ giữ yên 0..1)`."""
        if not self.is_visible:
            return None, 0.0
        key = self._hit(cursor_x, cursor_y)
        if key is None:
            self.clear_hover()
            return None, 0.0
        if key == self._armed or (now - self._last_fire) < self.REARM_SEC:
            return None, 0.0
        if key != self._hovered:
            left, self._hovered = self._hovered, key
            self._dress(left)
            self._hover_since = float(now)
            nut = self._nuts.get(key)
            if nut is not None:
                nut.dress("aim")
            return None, 0.0
        progress = min(1.0, max(0.0, float(now) - self._hover_since) / self.dwell_hold_sec)
        if progress < 1.0:
            return None, progress
        self._armed = key
        self._last_fire = float(now)
        self._hovered = None
        self._dress(key)
        self._press(key)
        return key, 1.0

    def _mark(self, keys: List[str]) -> None:
        """Tô sáng nhóm nút đang được quét."""
        old, self._scanned = self._scanned, list(keys)
        for key in set(old) | set(keys):
            self._dress(key)
