"""Radial Menu 2.0 — Đa trang, Tự thích ứng theo App đang focus (Context-Aware), Tia chỉ hướng & Chống hủy sớm.

Cải tiến Wave 3:
- Điều khiển theo độ lệch đầu tương đối từ lúc mở `(cursor - open_cursor)` -> không chọn nhầm tức thì ở mép/góc màn hình!
- Vẽ trực tiếp tia laser & chấm chỉ hướng trên Canvas để người dùng luôn thấy chính xác hướng ngắm đầu.
- Sửa lỗi tự hủy sau 1.10s: Dwell-to-Cancel ở tâm chỉ kích hoạt SAU KHI rời tâm quay lại hoặc qua 2.2s đọc nhãn.
- Đa trang & Context-Aware: tự nạp bộ lệnh phù hợp (`general`, `browser`, `editor`, `window`) + hỗ trợ trang tùy biến JSON.
- Tái sử dụng 1 cửa sổ `Toplevel`, dirty-check `itemconfigure` (giảm >90% Tcl calls), scale bán kính theo DPI & guard stale-frame.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
import sys
import time
import tkinter as tk
from typing import Callable, Dict, List, Optional, Sequence, Tuple

IS_WINDOWS = sys.platform.startswith("win")


@dataclass(frozen=True)
class RadialActionItem:
    action_id: str
    label: str
    color: str


DEFAULT_RADIAL_ITEMS: Tuple[RadialActionItem, ...] = (
    RadialActionItem("right_click", "Chuột phải", "#0369a1"),
    RadialActionItem("double_click", "Nhấp đúp", "#1d4ed8"),
    RadialActionItem("toggle_drag", "Kéo thả", "#c2410c"),
    RadialActionItem("scroll_mode_toggle", "Cuộn đầu", "#0f766e"),
    RadialActionItem("precision_toggle", "Ngắm tinh", "#6d28d9"),
    RadialActionItem("virtual_keyboard", "Phím ảo", "#475569"),
    RadialActionItem("copy", "Sao chép", "#15803d"),
    RadialActionItem("next_page", "Trang kế ↻", "#334155"),
)

CONTEXT_RADIAL_PAGES: Dict[str, Tuple[RadialActionItem, ...]] = {
    "general": DEFAULT_RADIAL_ITEMS,
    "browser": (
        RadialActionItem("back", "Quay lại", "#0369a1"),
        RadialActionItem("browser_forward", "Tiến tới", "#0284c7"),
        RadialActionItem("new_tab", "Tab mới", "#15803d"),
        RadialActionItem("close_tab", "Đóng tab", "#b91c1c"),
        RadialActionItem("scroll_mode_toggle", "Cuộn đầu", "#0f766e"),
        RadialActionItem("precision_toggle", "Ngắm tinh", "#6d28d9"),
        RadialActionItem("virtual_keyboard", "Phím ảo", "#475569"),
        RadialActionItem("next_page", "Trang kế ↻", "#334155"),
    ),
    "editor": (
        RadialActionItem("copy", "Sao chép", "#15803d"),
        RadialActionItem("paste", "Dán", "#047857"),
        RadialActionItem("undo", "Hoàn tác", "#b45309"),
        RadialActionItem("redo", "Làm lại", "#c2410c"),
        RadialActionItem("save", "Lưu tệp", "#1d4ed8"),
        RadialActionItem("select_all", "Chọn hết", "#6d28d9"),
        RadialActionItem("virtual_keyboard", "Phím ảo", "#475569"),
        RadialActionItem("next_page", "Trang kế ↻", "#334155"),
    ),
    "window": (
        RadialActionItem("switch_window", "Đổi cửa sổ", "#1d4ed8"),
        RadialActionItem("monitor_warp", "Đổi màn", "#0369a1"),
        RadialActionItem("win_snap_left", "Ghim trái", "#0f766e"),
        RadialActionItem("win_snap_right", "Ghim phải", "#0f766e"),
        RadialActionItem("volume_up", "Âm lượng +", "#15803d"),
        RadialActionItem("volume_down", "Âm lượng -", "#b45309"),
        RadialActionItem("mini_dock_toggle", "Thanh nổi", "#6d28d9"),
        RadialActionItem("next_page", "Trang kế ↻", "#334155"),
    ),
    "spreadsheet": (
        RadialActionItem("copy", "Sao chép", "#15803d"),
        RadialActionItem("paste", "Dán", "#047857"),
        RadialActionItem("undo", "Hoàn tác", "#b45309"),
        RadialActionItem("save", "Lưu tệp", "#1d4ed8"),
        RadialActionItem("tab", "Ô kế", "#0369a1"),
        RadialActionItem("shift_tab", "Ô trước", "#0284c7"),
        RadialActionItem("precision_toggle", "Ngắm tinh", "#6d28d9"),
        RadialActionItem("next_page", "Trang kế ↻", "#334155"),
    ),
    "media": (
        RadialActionItem("media_play_pause", "Phát / Dừng", "#15803d"),
        RadialActionItem("media_next", "Bài kế", "#0369a1"),
        RadialActionItem("media_prev", "Bài trước", "#0284c7"),
        RadialActionItem("volume_up", "Âm lượng +", "#0f766e"),
        RadialActionItem("volume_down", "Âm lượng -", "#b45309"),
        RadialActionItem("volume_mute", "Tắt tiếng", "#b91c1c"),
        RadialActionItem("scroll_mode_toggle", "Cuộn đầu", "#6d28d9"),
        RadialActionItem("next_page", "Trang kế ↻", "#334155"),
    ),
}

_PAGE_ORDER: Tuple[str, ...] = ("general", "browser", "editor", "spreadsheet", "media", "window")


def build_radial_pages(
    custom_pages: Optional[Dict[str, List[Dict[str, str]]]] = None,
) -> Dict[str, List[RadialActionItem]]:
    """Hợp nhất các trang Radial mặc định với trang tùy biến JSON từ SenseProfile."""
    pages: Dict[str, List[RadialActionItem]] = {k: list(v) for k, v in CONTEXT_RADIAL_PAGES.items()}
    if custom_pages:
        for pname, raw_items in custom_pages.items():
            built = [
                RadialActionItem(
                    action_id=str(it["action"]).strip(),
                    label=str(it["label"]).strip(),
                    color=str(it.get("color", "#0369a1")).strip() or "#0369a1",
                )
                for it in raw_items[:8]
                if isinstance(it, dict) and it.get("action") and it.get("label")
            ]
            if built:
                pages[str(pname).strip()] = built
    return pages


def resolve_radial_sector(
    center_x: float,
    center_y: float,
    cursor_x: float,
    cursor_y: float,
    inner_radius: float,
    outer_radius: float,
    num_items: int,
) -> Optional[int]:
    """Xác định chỉ số ô hình quạt [0..num_items-1] từ tọa độ con trỏ; trả None nếu ở tâm hủy hoặc quá xa."""
    if num_items <= 0:
        return None
    dx = float(cursor_x) - float(center_x)
    dy = float(cursor_y) - float(center_y)
    dist = math.hypot(dx, dy)
    if dist < float(inner_radius) or dist > float(outer_radius) * 1.65:
        return None
    # Góc 0 ở phía trên (12 giờ) tăng dần theo chiều kim đồng hồ
    angle_deg = (math.degrees(math.atan2(dy, dx)) + 90.0) % 360.0
    step = 360.0 / float(num_items)
    idx = int(((angle_deg + step * 0.5) % 360.0) // step)
    return max(0, min(num_items - 1, idx))


def clamp_radial_center(
    anchor_x: float,
    anchor_y: float,
    outer_radius: int,
    screen_bounds: Tuple[int, int, int, int],
) -> Tuple[int, int]:
    """Kẹp tâm menu hình quạt vào trong hình chữ nhật màn hình hiện tại để không bị cắt mất ô ở mép."""
    ox, oy, sw, sh = screen_bounds
    margin = int(outer_radius) + 14
    min_x = ox + margin
    max_x = max(min_x, ox + sw - margin)
    min_y = oy + margin
    max_y = max(min_y, oy + sh - margin)
    cx = int(max(min_x, min(max_x, round(anchor_x))))
    cy = int(max(min_y, min(max_y, round(anchor_y))))
    return cx, cy


class RadialQuickMenu:
    """Menu hình quạt 8 ô không chạm thế hệ 2: tương đối theo đầu, tia chỉ hướng, đa trang Context-Aware & DPI-aware."""

    def __init__(
        self,
        master: tk.Misc,
        on_select: Callable[[str], None],
        items: Sequence[RadialActionItem] = DEFAULT_RADIAL_ITEMS,
        inner_radius: int = 38,
        outer_radius: int = 128,
        select_hold_sec: float = 0.55,
        custom_pages: Optional[Dict[str, List[Dict[str, str]]]] = None,
    ) -> None:
        self._master = master
        self._on_select = on_select
        self._base_inner_radius = max(24, int(inner_radius))
        self._base_outer_radius = max(self._base_inner_radius + 48, int(outer_radius))
        self.inner_radius = self._base_inner_radius
        self.outer_radius = self._base_outer_radius
        self.select_hold_sec = max(0.2, float(select_hold_sec))
        self.cancel_hold_sec = 0.85
        self.initial_read_grace_sec = 2.2
        self.timeout_sec = 9.0

        self._pages: Dict[str, List[RadialActionItem]] = build_radial_pages(custom_pages)
        if list(items) != list(DEFAULT_RADIAL_ITEMS):
            self._pages["general"] = list(items)
        self.current_page: str = "general"
        self.items: List[RadialActionItem] = list(self._pages["general"])

        self.is_open: bool = False
        self.anchor_x: float = 0.0
        self.anchor_y: float = 0.0
        self.open_cursor_x: float = 0.0
        self.open_cursor_y: float = 0.0
        self.center_x: int = 0
        self.center_y: int = 0
        self._dpi_scale: float = 1.0
        self._hovered_idx: Optional[int] = None
        self._hover_start_ts: float = 0.0
        self._has_left_center: bool = False
        self._cancel_start_ts: Optional[float] = None
        self._opened_ts: float = 0.0
        self._last_render_key: Optional[Tuple[object, ...]] = None
        self._last_pointer_key: Optional[Tuple[int, int]] = None

        self._win: Optional[tk.Toplevel] = None
        self._canvas: Optional[tk.Canvas] = None
        self._canvas_size: int = 0
        self._sector_ids: List[int] = []
        self._label_ids: List[int] = []
        self._progress_arc_id: Optional[int] = None
        self._center_label_id: Optional[int] = None
        self._page_label_id: Optional[int] = None
        self._aim_line_id: Optional[int] = None
        self._aim_dot_id: Optional[int] = None
        self._hwnd: int = 0

    def set_custom_pages(self, custom_pages: Optional[Dict[str, List[Dict[str, str]]]]) -> None:
        self._pages = build_radial_pages(custom_pages)
        if self.current_page not in self._pages:
            self.current_page = "general"
        self.items = list(self._pages[self.current_page])

    def _select_page(self, page_name: str) -> None:
        key = page_name if page_name in self._pages else "general"
        self.current_page = key
        self.items = list(self._pages[key])

    def _next_page_name(self) -> str:
        order = [p for p in _PAGE_ORDER if p in self._pages]
        for extra in self._pages:
            if extra not in order:
                order.append(extra)
        if not order:
            return "general"
        try:
            idx = order.index(self.current_page)
            return order[(idx + 1) % len(order)]
        except ValueError:
            return order[0]

    def _ensure_window_and_draw_items(self) -> None:
        scale = self._dpi_scale
        self.inner_radius = max(28, int(round(self._base_inner_radius * scale)))
        self.outer_radius = max(self.inner_radius + 54, int(round(self._base_outer_radius * scale)))
        size = (self.outer_radius + int(round(14 * scale))) * 2
        half = size // 2

        if self._win is None or self._canvas is None:
            win = tk.Toplevel(self._master)
            win.withdraw()
            win.overrideredirect(True)
            win.configure(bg="#010203")
            win.attributes("-topmost", True)
            if IS_WINDOWS:
                try:
                    win.wm_attributes("-transparentcolor", "#010203")
                    win.wm_attributes("-alpha", 0.94)
                except tk.TclError:
                    pass
            canvas = tk.Canvas(win, width=size, height=size, bg="#010203", highlightthickness=0, bd=0)
            canvas.pack()
            self._win = win
            self._canvas = canvas
            self._canvas_size = size
        elif self._canvas_size != size:
            self._canvas.configure(width=size, height=size)
            self._canvas_size = size

        canvas = self._canvas
        canvas.delete("all")
        self._sector_ids.clear()
        self._label_ids.clear()

        n = len(self.items)
        step = 360.0 / max(1, n)
        r_out = self.outer_radius
        r_in = self.inner_radius
        r_mid = (r_out + r_in) * 0.54
        font_sz = max(8, int(round(8 * min(1.25, scale))))

        for i, item in enumerate(self.items):
            center_cw = i * step
            start_tk = 90.0 - (center_cw + step * 0.5)
            arc_id = canvas.create_arc(
                half - r_out,
                half - r_out,
                half + r_out,
                half + r_out,
                start=start_tk,
                extent=step - 1.5,
                style="pieslice",
                fill="#0f172a",
                outline="#334155",
                width=2,
            )
            self._sector_ids.append(arc_id)
            rad = math.radians(center_cw - 90.0)
            lx = half + r_mid * math.cos(rad)
            ly = half + r_mid * math.sin(rad)
            lbl_id = canvas.create_text(
                lx,
                ly,
                text=item.label,
                fill="#f8fafc",
                font=("Segoe UI", font_sz, "bold"),
            )
            self._label_ids.append(lbl_id)

        # Tia laser & chấm phản hồi hướng đầu trực tiếp trên Radial Menu
        self._aim_line_id = canvas.create_line(half, half, half, half, fill="#38bdf8", width=2, dash=(4, 2))
        self._aim_dot_id = canvas.create_oval(
            half - 5, half - 5, half + 5, half + 5, fill="#38bdf8", outline="#f8fafc", width=2
        )

        # Vòng tròn tâm HỦY + tiến độ
        canvas.create_oval(
            half - r_in,
            half - r_in,
            half + r_in,
            half + r_in,
            fill="#1e293b",
            outline="#64748b",
            width=2,
        )
        self._progress_arc_id = canvas.create_arc(
            half - r_in + 4,
            half - r_in + 4,
            half + r_in - 4,
            half + r_in - 4,
            start=90,
            extent=0,
            style="arc",
            outline="#38bdf8",
            width=4,
        )
        self._center_label_id = canvas.create_text(
            half,
            half - 5,
            text="HỦY",
            fill="#e2e8f0",
            font=("Segoe UI", font_sz, "bold"),
        )
        page_vi = {
            "general": "Chung",
            "browser": "Web",
            "editor": "Soạn thảo",
            "spreadsheet": "Bảng tính",
            "media": "Giải trí",
            "window": "Cửa sổ",
        }.get(self.current_page, self.current_page)
        self._page_label_id = canvas.create_text(
            half,
            half + 10,
            text=page_vi,
            fill="#94a3b8",
            font=("Segoe UI", max(7, font_sz - 1)),
        )
        self._last_render_key = None
        self._last_pointer_key = None

    def open(
        self,
        anchor_x: float,
        anchor_y: float,
        screen_bounds: Tuple[int, int, int, int],
        now: Optional[float] = None,
        *,
        app_category: str = "general",
        dpi_scale: float = 1.0,
        open_cursor_pos: Optional[Tuple[float, float]] = None,
    ) -> None:
        """Mở Radial Menu 2.0 tại mục tiêu; tự chọn trang ngữ cảnh & tái sử dụng cửa sổ Toplevel."""
        self._dpi_scale = max(1.0, min(2.5, float(dpi_scale)))
        self._select_page(app_category if app_category in self._pages else "general")

        self.anchor_x = float(anchor_x)
        self.anchor_y = float(anchor_y)
        if open_cursor_pos is not None:
            self.open_cursor_x, self.open_cursor_y = float(open_cursor_pos[0]), float(open_cursor_pos[1])
        else:
            self.open_cursor_x, self.open_cursor_y = float(anchor_x), float(anchor_y)

        self._ensure_window_and_draw_items()
        cx, cy = clamp_radial_center(anchor_x, anchor_y, self.outer_radius, screen_bounds)
        self.center_x = cx
        self.center_y = cy
        self._hovered_idx = None
        self._hover_start_ts = 0.0
        self._has_left_center = False
        self._cancel_start_ts = None
        self._opened_ts = float(now) if now is not None else time.perf_counter()
        self.is_open = True

        size = self._canvas_size
        half = size // 2
        left = cx - half
        top = cy - half

        win = self._win
        if win is None:
            return
        win.update_idletasks()
        if IS_WINDOWS:
            try:
                from .overlay import (
                    SW_SHOWNOACTIVATE,
                    WS_EX_LAYERED,
                    WS_EX_NOACTIVATE,
                    WS_EX_TOOLWINDOW,
                    WS_EX_TOPMOST,
                    WS_EX_TRANSPARENT,
                    _get_user32,
                    apply_win32_click_through,
                    move_win32_overlay,
                    resolve_toplevel_hwnd,
                )
                import ctypes

                self._hwnd = resolve_toplevel_hwnd(win.winfo_id())
                apply_win32_click_through(
                    self._hwnd,
                    WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE,
                )
                move_win32_overlay(self._hwnd, left, top, size, update_zorder=True, size_changed=True)
                _get_user32().ShowWindow(ctypes.c_void_p(self._hwnd), SW_SHOWNOACTIVATE)
            except Exception:
                from .overlay import format_tk_geometry

                win.geometry(format_tk_geometry(size, size, left, top))
                win.deiconify()
        else:
            from .overlay import format_tk_geometry

            win.geometry(format_tk_geometry(size, size, left, top))
            win.deiconify()

    def update(
        self,
        cursor_x: float,
        cursor_y: float,
        now: float,
        confirm_now: bool = False,
        *,
        frame_age_sec: float = 0.0,
    ) -> Optional[str]:
        """Cập nhật ô theo độ lệch đầu tương đối + tia chỉ hướng; chống tự hủy sớm & chặn stale-frame."""
        if not self.is_open:
            return None
        if math.isfinite(frame_age_sec) and frame_age_sec > 0.35:
            return None

        ts = float(now)
        if self._opened_ts > 0.0 and (ts - self._opened_ts) >= self.timeout_sec:
            self.close()
            return "cancel"

        # Tính tọa độ tương đối từ vị trí đầu lúc mở -> kẹp menu ở mép/góc KHÔNG bao giờ chọn nhầm tức thì!
        dx = float(cursor_x) - self.open_cursor_x
        dy = float(cursor_y) - self.open_cursor_y
        eff_x = self.center_x + dx
        eff_y = self.center_y + dy

        idx = resolve_radial_sector(
            self.center_x,
            self.center_y,
            eff_x,
            eff_y,
            self.inner_radius,
            self.outer_radius,
            len(self.items),
        )
        if idx is not None:
            self._has_left_center = True

        if idx != self._hovered_idx:
            self._hovered_idx = idx
            self._hover_start_ts = ts

        progress = 0.0
        selected_action: Optional[str] = None
        cancelling = False

        if idx is not None:
            self._cancel_start_ts = None
            elapsed = max(0.0, ts - self._hover_start_ts)
            progress = min(1.0, elapsed / self.select_hold_sec)
            if confirm_now or progress >= 1.0:
                selected_action = self.items[idx].action_id
        else:
            if confirm_now:
                self.close()
                return "cancel"
            # Chỉ kích hoạt Dwell-to-Cancel ở tâm SAU KHI đã rời tâm quay lại hoặc qua thời gian đọc nhãn (2.2s)
            open_age = max(0.0, ts - self._opened_ts)
            if self._has_left_center or open_age >= self.initial_read_grace_sec:
                if self._cancel_start_ts is None:
                    self._cancel_start_ts = ts
                else:
                    cancel_elapsed = max(0.0, ts - self._cancel_start_ts)
                    if cancel_elapsed > 0.25:
                        cancelling = True
                        progress = min(1.0, (cancel_elapsed - 0.25) / max(0.2, self.cancel_hold_sec))
                        if progress >= 1.0:
                            self.close()
                            return "cancel"

        # Cập nhật tia laser & chấm chỉ hướng (chỉ gọi Tcl khi di chuyển >=2px)
        if self._canvas is not None and self._canvas_size > 0:
            half = self._canvas_size // 2
            max_aim = float(self.outer_radius) - 4.0
            dist_raw = math.hypot(dx, dy)
            if dist_raw > max_aim and dist_raw > 1e-6:
                px_local = half + dx * (max_aim / dist_raw)
                py_local = half + dy * (max_aim / dist_raw)
            else:
                px_local = half + dx
                py_local = half + dy
            pt_key = (int(round(px_local)), int(round(py_local)))
            if pt_key != self._last_pointer_key:
                self._last_pointer_key = pt_key
                if self._aim_line_id is not None:
                    self._canvas.coords(self._aim_line_id, half, half, pt_key[0], pt_key[1])
                if self._aim_dot_id is not None:
                    self._canvas.coords(
                        self._aim_dot_id,
                        pt_key[0] - 5,
                        pt_key[1] - 5,
                        pt_key[0] + 5,
                        pt_key[1] + 5,
                    )

            # Dirty-check giao diện ô & vòng tiến độ (tránh spam 240 Tcl calls/giây)
            prog_bucket = int(round(progress * 40))
            render_key = (idx, prog_bucket, cancelling, self.current_page)
            if render_key != self._last_render_key:
                self._last_render_key = render_key
                for i, arc_id in enumerate(self._sector_ids):
                    item = self.items[i]
                    if i == idx:
                        self._canvas.itemconfigure(arc_id, fill=item.color, outline="#f8fafc", width=3)
                    else:
                        self._canvas.itemconfigure(arc_id, fill="#0f172a", outline="#334155", width=2)
                if self._progress_arc_id is not None:
                    ext = -359.5 * progress if progress > 0.02 else 0.0
                    arc_color = "#f87171" if cancelling else "#38bdf8"
                    self._canvas.itemconfigure(self._progress_arc_id, extent=ext, outline=arc_color)
                if self._center_label_id is not None:
                    lbl = self.items[idx].label if idx is not None else ("HỦY..." if cancelling else "HỦY")
                    self._canvas.itemconfigure(self._center_label_id, text=lbl)

        if selected_action is not None:
            if selected_action == "next_page":
                # Lật sang trang kế tiếp ngay trong lúc menu đang mở (reset _has_left_center để giữ đủ 2.2s đọc nhãn)
                self._select_page(self._next_page_name())
                self._ensure_window_and_draw_items()
                self._hovered_idx = None
                self._has_left_center = False
                self._hover_start_ts = ts
                self._cancel_start_ts = None
                self._opened_ts = ts
                self.open_cursor_x = float(cursor_x)
                self.open_cursor_y = float(cursor_y)
                return "next_page"
            self.close()
            self._on_select(selected_action)
            return selected_action
        return None

    def close(self) -> None:
        self.is_open = False
        self._hovered_idx = None
        self._has_left_center = False
        self._cancel_start_ts = None
        self._last_render_key = None
        self._last_pointer_key = None
        if self._win is not None:
            try:
                self._win.withdraw()
            except Exception:
                pass

    def destroy(self) -> None:
        self.close()
        if self._win is not None:
            try:
                self._win.destroy()
            except Exception:
                pass
            self._win = None
            self._canvas = None
            self._sector_ids.clear()
            self._label_ids.clear()
            self._progress_arc_id = None
            self._center_label_id = None
            self._page_label_id = None
            self._aim_line_id = None
            self._aim_dot_id = None
