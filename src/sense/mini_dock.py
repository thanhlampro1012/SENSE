"""Floating Always-Accessible Mini-Dock (`WS_EX_NOACTIVATE`) hỗ trợ Dwell hover không bao giờ cướp focus app đích.

Cho phép thu gọn cửa sổ HUD lớn xuống thanh công cụ gọn gàng ở mép màn hình:
Pause/Resume, Menu nhanh, Ngắm tinh, Cuộn đầu, Kéo thả, Định tâm, Phím ảo nội bộ, Đổi màn hình và Mở lại HUD.
"""

from __future__ import annotations

import ctypes
from dataclasses import dataclass
import sys
import tkinter as tk
from typing import Callable, Dict, List, Optional, Tuple

IS_WINDOWS = sys.platform.startswith("win")


@dataclass(frozen=True)
class MiniDockButtonSpec:
    action_id: str
    label: str
    color: str
    active_color: str = "#0284c7"


DEFAULT_DOCK_BUTTONS: Tuple[MiniDockButtonSpec, ...] = (
    MiniDockButtonSpec("toggle_pause", "Tạm dừng", "#b91c1c", "#15803d"),
    MiniDockButtonSpec("radial_menu", "Menu nhanh", "#0369a1"),
    MiniDockButtonSpec("precision_toggle", "Ngắm tinh", "#6d28d9", "#9333ea"),
    MiniDockButtonSpec("scroll_mode_toggle", "Cuộn đầu", "#0f766e", "#14b8a6"),
    MiniDockButtonSpec("toggle_drag", "Kéo thả", "#c2410c", "#ea580c"),
    MiniDockButtonSpec("recenter_pose", "Định tâm", "#334155"),
    MiniDockButtonSpec("virtual_keyboard", "Phím ảo", "#475569", "#0284c7"),
    MiniDockButtonSpec("monitor_warp", "Đổi màn", "#1d4ed8"),
    MiniDockButtonSpec("expand_hud", "Mở HUD", "#1e293b"),
)


class FloatingMiniDock:
    """Thanh điều khiển nổi luôn khả dụng (WS_EX_NOACTIVATE + Dwell-hover nội bộ, không cướp focus Word/Chrome)."""

    def __init__(
        self,
        master: tk.Misc,
        on_action: Callable[[str], None],
        buttons: Tuple[MiniDockButtonSpec, ...] = DEFAULT_DOCK_BUTTONS,
        dwell_hold_sec: float = 0.65,
    ) -> None:
        self._master = master
        self._on_action = on_action
        self.buttons: List[MiniDockButtonSpec] = list(buttons)
        self.dwell_hold_sec = max(0.25, float(dwell_hold_sec))

        self.is_visible: bool = False
        self._win: Optional[tk.Toplevel] = None
        self._widgets: Dict[str, tk.Button] = {}
        self._active_states: Dict[str, bool] = {}
        self._hovered_action: Optional[str] = None
        self._hover_start_ts: float = 0.0
        self._armed_action: Optional[str] = None
        self._last_trigger_ts: float = -10.0
        self._scan_index: Optional[int] = None
        self._rect: Tuple[int, int, int, int] = (0, 0, 0, 0)  # (x0, y0, x1, y1)
        self._hwnd: int = 0

    def _build_window(self) -> None:
        if self._win is not None:
            return
        win = tk.Toplevel(self._master)
        win.withdraw()
        win.overrideredirect(True)
        win.configure(bg="#0b1220")
        win.attributes("-topmost", True)
        try:
            win.wm_attributes("-alpha", 0.94)
        except tk.TclError:
            pass

        frame = tk.Frame(win, bg="#0b1220", padx=4, pady=4, highlightbackground="#38bdf8", highlightthickness=1)
        frame.pack(fill="both", expand=True)

        self._widgets.clear()
        for spec in self.buttons:
            btn = tk.Button(
                frame,
                text=spec.label,
                command=lambda aid=spec.action_id: self._on_action(aid),
                bg=spec.color,
                fg="#ffffff",
                activebackground="#0284c7",
                activeforeground="#ffffff",
                relief="flat",
                font=("Segoe UI", 9, "bold"),
                padx=8,
                pady=6,
                width=10,
                takefocus=0,
            )
            btn.pack(fill="x", pady=2)
            self._widgets[spec.action_id] = btn
        self._win = win

    def _apply_noactivate_style(self) -> None:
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
            # KHÔNG đặt WS_EX_TRANSPARENT để vẫn nhận click chuột trực tiếp, nhưng giữ WS_EX_NOACTIVATE không cướp focus!
            apply_win32_click_through(self._hwnd, WS_EX_NOACTIVATE | WS_EX_TOPMOST | WS_EX_TOOLWINDOW)
        except Exception:
            pass

    def show(self, screen_bounds: Tuple[int, int, int, int]) -> None:
        self._build_window()
        if self._win is None:
            return
        ox, oy, sw, sh = screen_bounds
        self._win.update_idletasks()
        w = max(110, self._win.winfo_reqwidth())
        h = max(260, self._win.winfo_reqheight())
        left = ox + max(8, sw - w - 10)
        top = oy + max(16, (sh - h) // 2)
        from .overlay import format_tk_geometry, move_win32_rect

        self._rect = (left, top, left + w, top + h)
        self._apply_noactivate_style()
        if IS_WINDOWS and self._hwnd:
            try:
                from .overlay import SW_SHOWNOACTIVATE, _get_user32

                move_win32_rect(self._hwnd, left, top, w, h, update_zorder=True, size_changed=True)
                _get_user32().ShowWindow(ctypes.c_void_p(self._hwnd), SW_SHOWNOACTIVATE)
            except Exception:
                self._win.geometry(format_tk_geometry(w, h, left, top))
                self._win.deiconify()
        else:
            self._win.geometry(format_tk_geometry(w, h, left, top))
            self._win.deiconify()
        self.is_visible = True
        self._hovered_action = None
        self._armed_action = None

    def clear_hover(self) -> None:
        """Xóa trạng thái hover/armed khi con trỏ rời Mini-Dock hoặc hệ thống tạm dừng (chống kẹt màu & bấm ảo)."""
        if self._hovered_action is not None:
            self._restore_button_bg(self._hovered_action)
        self._hovered_action = None
        self._armed_action = None

    def hide(self) -> None:
        self.is_visible = False
        self.clear_hover()
        if self._win is not None:
            try:
                self._win.withdraw()
            except Exception:
                pass

    def set_state_flags(
        self,
        *,
        paused: bool = False,
        precision: bool = False,
        scroll: bool = False,
        dragging: bool = False,
        vk_open: bool = False,
    ) -> None:
        states = {
            "toggle_pause": paused,
            "precision_toggle": precision,
            "scroll_mode_toggle": scroll,
            "toggle_drag": dragging,
            "virtual_keyboard": vk_open,
        }
        if states == self._active_states:
            return
        self._active_states = dict(states)
        for spec in self.buttons:
            btn = self._widgets.get(spec.action_id)
            if btn is None:
                continue
            is_on = states.get(spec.action_id, False)
            if spec.action_id == "toggle_pause":
                btn.configure(text="Tiếp tục" if is_on else "Tạm dừng", bg=spec.active_color if is_on else spec.color)
            else:
                btn.configure(bg=spec.active_color if is_on else spec.color)

    def contains_point(self, x: float, y: float) -> bool:
        if not self.is_visible:
            return False
        x0, y0, x1, y1 = self._rect
        return x0 <= x <= x1 and y0 <= y <= y1

    def hit_test_action(self, x: float, y: float) -> Optional[str]:
        """Tìm nút trên Mini-Dock tại tọa độ màn hình `(x, y)` (ưu tiên bbox widget thật, fallback hình học headless)."""
        if not self.contains_point(x, y) or not self.buttons:
            return None
        fx, fy = float(x), float(y)
        any_mapped = False
        for spec in self.buttons:
            btn = self._widgets.get(spec.action_id)
            if btn is None:
                continue
            try:
                if btn.winfo_ismapped() and btn.winfo_height() > 1:
                    any_mapped = True
                    bx0 = float(btn.winfo_rootx())
                    by0 = float(btn.winfo_rooty())
                    bx1 = bx0 + float(btn.winfo_width())
                    by1 = by0 + float(btn.winfo_height())
                    if bx0 <= fx <= bx1 and by0 <= fy <= by1:
                        return spec.action_id
            except Exception:
                continue
        if any_mapped:
            return None
        x0, y0, x1, y1 = self._rect
        total_h = max(1.0, float(y1 - y0))
        rel = max(0.0, min(0.9999, (fy - float(y0)) / total_h))
        idx = int(rel * len(self.buttons))
        return self.buttons[max(0, min(len(self.buttons) - 1, idx))].action_id

    def set_scan_index(self, index: Optional[int]) -> None:
        """Tô sáng nút đang được quét trong chế độ Switch-Scanning Mode."""
        if self._scan_index is not None and 0 <= self._scan_index < len(self.buttons):
            self._restore_button_bg(self.buttons[self._scan_index].action_id)
        self._scan_index = index
        if index is not None and 0 <= index < len(self.buttons):
            btn = self._widgets.get(self.buttons[index].action_id)
            if btn is not None:
                try:
                    btn.configure(bg="#eab308", fg="#0b1120")
                except Exception:
                    pass

    def activate_scan_index(self, index: int) -> Optional[str]:
        if 0 <= index < len(self.buttons):
            aid = self.buttons[index].action_id
            self._on_action(aid)
            return aid
        return None

    def update_cursor(self, cursor_x: float, cursor_y: float, now: float) -> Tuple[Optional[str], float]:
        """Hỗ trợ kích hoạt nút trên Mini-Dock bằng Dwell hover trực tiếp (an toàn 100% cho Dwell-only).

        Trả về `(triggered_action_or_None, hover_progress_0_to_1)`.
        """
        if not self.is_visible:
            return None, 0.0

        aid = self.hit_test_action(cursor_x, cursor_y)
        if aid is None:
            if self._hovered_action is not None:
                self._restore_button_bg(self._hovered_action)
            self._hovered_action = None
            self._armed_action = None
            return None, 0.0

        if aid == self._armed_action or (now - self._last_trigger_ts) < 0.7:
            return None, 0.0

        if aid != self._hovered_action:
            if self._hovered_action is not None:
                self._restore_button_bg(self._hovered_action)
            self._hovered_action = aid
            self._hover_start_ts = float(now)
            btn = self._widgets.get(aid)
            if btn is not None:
                try:
                    btn.configure(bg="#0284c7")
                except Exception:
                    pass
            return None, 0.0

        prog = min(1.0, max(0.0, float(now) - self._hover_start_ts) / self.dwell_hold_sec)
        if prog >= 1.0:
            self._armed_action = aid
            self._last_trigger_ts = float(now)
            self._restore_button_bg(aid)
            self._hovered_action = None
            self._on_action(aid)
            return aid, 1.0
        return None, prog

    def _restore_button_bg(self, action_id: str) -> None:
        btn = self._widgets.get(action_id)
        if btn is None:
            return
        for spec in self.buttons:
            if spec.action_id == action_id:
                is_on = self._active_states.get(action_id, False)
                try:
                    btn.configure(bg=spec.active_color if is_on else spec.color, fg="#ffffff")
                except Exception:
                    pass
                break

    def destroy(self) -> None:
        self.hide()
        if self._win is not None:
            try:
                self._win.destroy()
            except Exception:
                pass
            self._win = None
            self._widgets.clear()
