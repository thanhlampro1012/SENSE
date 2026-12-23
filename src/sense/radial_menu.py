"""Menu tròn tám ô, chọn bằng cách nghiêng đầu về phía ô muốn dùng.

Hướng tính theo độ lệch của đầu kể từ lúc mở menu, nên mở ở mép hay góc màn hình vẫn với tới đủ tám ô.
Về lại giữa và giữ yên là hủy. Trang đầu tiên tự đổi theo ứng dụng đang mở; hồ sơ có thể thêm trang riêng.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
import sys
import time
import tkinter as tk
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from .look import CORAL, INK, PAPER, SUN, SUN_PALE, WHITE, Board, font

IS_WINDOWS = sys.platform.startswith("win")
KEY = "#010203"  # màu được Windows coi là trong suốt

PAGE_NAMES: Dict[str, str] = {
    "general": "Chung",
    "browser": "Trình duyệt",
    "editor": "Soạn thảo",
    "spreadsheet": "Bảng tính",
    "media": "Nghe nhìn",
    "window": "Cửa sổ",
}


@dataclass(frozen=True)
class RadialActionItem:
    action_id: str
    label: str


DEFAULT_RADIAL_ITEMS: Tuple[RadialActionItem, ...] = (
    RadialActionItem("right_click", "Chuột phải"),
    RadialActionItem("double_click", "Nhấp đúp"),
    RadialActionItem("toggle_drag", "Kéo thả"),
    RadialActionItem("scroll_mode_toggle", "Cuộn"),
    RadialActionItem("precision_toggle", "Ngắm chậm"),
    RadialActionItem("virtual_keyboard", "Bàn phím"),
    RadialActionItem("copy", "Sao chép"),
    RadialActionItem("next_page", "Trang sau"),
)

CONTEXT_RADIAL_PAGES: Dict[str, Tuple[RadialActionItem, ...]] = {
    "general": DEFAULT_RADIAL_ITEMS,
    "browser": (
        RadialActionItem("back", "Quay lại"),
        RadialActionItem("browser_forward", "Đi tới"),
        RadialActionItem("new_tab", "Tab mới"),
        RadialActionItem("close_tab", "Đóng tab"),
        RadialActionItem("scroll_mode_toggle", "Cuộn"),
        RadialActionItem("precision_toggle", "Ngắm chậm"),
        RadialActionItem("virtual_keyboard", "Bàn phím"),
        RadialActionItem("next_page", "Trang sau"),
    ),
    "editor": (
        RadialActionItem("copy", "Sao chép"),
        RadialActionItem("paste", "Dán"),
        RadialActionItem("undo", "Hoàn tác"),
        RadialActionItem("redo", "Làm lại"),
        RadialActionItem("save", "Lưu"),
        RadialActionItem("select_all", "Chọn hết"),
        RadialActionItem("virtual_keyboard", "Bàn phím"),
        RadialActionItem("next_page", "Trang sau"),
    ),
    "window": (
        RadialActionItem("switch_window", "Đổi cửa sổ"),
        RadialActionItem("monitor_warp", "Màn hình kế"),
        RadialActionItem("win_snap_left", "Ghim trái"),
        RadialActionItem("win_snap_right", "Ghim phải"),
        RadialActionItem("volume_up", "Tăng tiếng"),
        RadialActionItem("volume_down", "Giảm tiếng"),
        RadialActionItem("speak_board", "Nói hộ"),
        RadialActionItem("next_page", "Trang sau"),
    ),
    "spreadsheet": (
        RadialActionItem("copy", "Sao chép"),
        RadialActionItem("paste", "Dán"),
        RadialActionItem("undo", "Hoàn tác"),
        RadialActionItem("save", "Lưu"),
        RadialActionItem("tab", "Ô sau"),
        RadialActionItem("shift_tab", "Ô trước"),
        RadialActionItem("precision_toggle", "Ngắm chậm"),
        RadialActionItem("next_page", "Trang sau"),
    ),
    "media": (
        RadialActionItem("media_play_pause", "Phát hoặc dừng"),
        RadialActionItem("media_next", "Bài sau"),
        RadialActionItem("media_prev", "Bài trước"),
        RadialActionItem("volume_up", "Tăng tiếng"),
        RadialActionItem("volume_down", "Giảm tiếng"),
        RadialActionItem("volume_mute", "Tắt tiếng"),
        RadialActionItem("scroll_mode_toggle", "Cuộn"),
        RadialActionItem("next_page", "Trang sau"),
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
    """Cửa sổ menu tròn; nhận vị trí con trỏ qua `update` và trả về việc đã chọn."""

    def __init__(
        self,
        master: tk.Misc,
        on_select: Callable[[str], None],
        items: Sequence[RadialActionItem] = DEFAULT_RADIAL_ITEMS,
        inner_radius: int = 50,
        outer_radius: int = 176,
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
        self._wheel_id: Optional[int] = None
        self._center_label_id: Optional[int] = None
        self._page_label_id: Optional[int] = None
        self._aim_line_id: Optional[int] = None
        self._aim_dot_id: Optional[int] = None
        self._base: Optional[Tuple[Tuple[int, int], Board]] = None
        self._wheels: Dict[Tuple[int, int, int, int, bool], tk.PhotoImage] = {}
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
            win.configure(bg=KEY)
            win.attributes("-topmost", True)
            if IS_WINDOWS:
                try:
                    win.wm_attributes("-transparentcolor", KEY)
                except tk.TclError:
                    pass
            canvas = tk.Canvas(win, width=size, height=size, bg=KEY, highlightthickness=0, bd=0)
            canvas.pack()
            self._win = win
            self._canvas = canvas
            self._canvas_size = size
        elif self._canvas_size != size:
            self._canvas.configure(width=size, height=size)
            self._canvas_size = size

        canvas = self._canvas
        canvas.delete("all")
        n = max(1, len(self.items))
        self._wheel_id = canvas.create_image(half, half, image=self._wheel(None, 0, False))
        r_mid = self.inner_radius + (self.outer_radius - self.inner_radius) * 0.56
        family = font(canvas, 16)[0]
        big, small = -int(round(16 * scale)), -int(round(14 * scale))
        for i, item in enumerate(self.items):
            angle = math.radians(i * 360.0 / n)
            canvas.create_text(
                half + r_mid * math.sin(angle),
                half - r_mid * math.cos(angle),
                text=item.label,
                fill=INK,
                width=int(84 * scale),
                justify="center",
                font=(family, big, "bold"),
            )
        self._aim_line_id = canvas.create_line(half, half, half, half, fill=INK, width=max(2, int(3 * scale)), capstyle="round")
        dot = int(round(7 * scale))
        self._aim_dot_id = canvas.create_oval(
            half - dot, half - dot, half + dot, half + dot, fill=CORAL, outline=WHITE, width=max(2, int(2 * scale))
        )
        self._center_label_id = canvas.create_text(
            half,
            half - int(9 * scale),
            text="Hủy",
            fill=WHITE,
            width=int(80 * scale),
            justify="center",
            font=(family, big, "bold"),
        )
        page = PAGE_NAMES.get(self.current_page, self.current_page)
        self._page_label_id = canvas.create_text(
            half, half + int(13 * scale), text=page, fill=SUN_PALE, font=(family, small, "normal")
        )
        self._last_render_key = None
        self._last_pointer_key = None

    def _wheel(self, lit: Optional[int], progress: int, cancelling: bool) -> tk.PhotoImage:
        """Ảnh bánh xe: `lit` là ô đang chỉ vào, `progress` từ 0 đến 20."""
        n = max(1, len(self.items))
        key = (self._canvas_size, n, -1 if lit is None else lit, progress, cancelling)
        image = self._wheels.get(key)
        if image is None:
            size, k = self._canvas_size, self._dpi_scale
            c = size / 2.0
            board = self._plate(size, n)
            if lit is not None:
                step = 360.0 / n
                board.sector(
                    c, c, self.inner_radius + 7 * k, self.outer_radius, (lit - 0.5) * step, (lit + 0.5) * step,
                    5 * k, 9 * k, SUN,
                )  # fmt: skip
            if progress > 0:
                r = self.inner_radius - 5 * k
                board.ring(c, c, r, 7 * k, CORAL if cancelling else SUN, sweep=progress / 20.0)
            image = board.photo(self._canvas)  # type: ignore[arg-type]
            if len(self._wheels) > 220:
                self._wheels.clear()
            self._wheels[key] = image
        return image

    def _plate(self, size: int, n: int) -> Board:
        """Bánh xe chưa chọn ô nào; vẽ một lần rồi chép lại."""
        if self._base is None or self._base[0] != (size, n):
            k = self._dpi_scale
            c = size / 2.0
            board = Board(size, size, KEY)
            board.circle(c, c, self.outer_radius + 5 * k, INK)
            step = 360.0 / n
            for i in range(n):
                board.sector(
                    c, c, self.inner_radius + 7 * k, self.outer_radius, (i - 0.5) * step, (i + 0.5) * step,
                    5 * k, 9 * k, PAPER,
                )  # fmt: skip
            self._base = ((size, n), board)
        plate = self._base[1]
        copy = Board(1, 1, KEY)
        copy.w, copy.h, copy.a = plate.w, plate.h, plate.a.copy()
        return copy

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
        """Mở menu quanh điểm neo và chọn trang hợp với ứng dụng đang dùng."""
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
        """Trả về việc vừa chọn, `"next_page"`, `"cancel"` hoặc None."""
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
                dot = int(round(7 * self._dpi_scale))
                if self._aim_line_id is not None:
                    away = max(1.0, math.hypot(pt_key[0] - half, pt_key[1] - half))
                    start = min(1.0, (self.inner_radius + 2.0) / away)
                    self._canvas.coords(
                        self._aim_line_id,
                        half + (pt_key[0] - half) * start,
                        half + (pt_key[1] - half) * start,
                        pt_key[0],
                        pt_key[1],
                    )
                if self._aim_dot_id is not None:
                    self._canvas.coords(
                        self._aim_dot_id, pt_key[0] - dot, pt_key[1] - dot, pt_key[0] + dot, pt_key[1] + dot
                    )

            # Chỉ đổi ảnh khi có gì khác khung trước.
            render_key = (idx, int(progress * 20), cancelling, self.current_page)
            if render_key != self._last_render_key and self._wheel_id is not None:
                self._last_render_key = render_key
                self._canvas.itemconfigure(self._wheel_id, image=self._wheel(idx, int(progress * 20), cancelling))
                label = self.items[idx].label if idx is not None else ("Đang hủy" if cancelling else "Hủy")
                if self._center_label_id is not None and self._page_label_id is not None:
                    self._canvas.itemconfigure(self._center_label_id, text=label)
                    self._canvas.coords(
                        self._center_label_id, half, half if idx is not None else half - int(9 * self._dpi_scale)
                    )
                    self._canvas.itemconfigure(self._page_label_id, state="hidden" if idx is not None else "normal")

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
            self._wheels.clear()
            self._base = None
            self._wheel_id = None
            self._center_label_id = None
            self._page_label_id = None
            self._aim_line_id = None
            self._aim_dot_id = None
