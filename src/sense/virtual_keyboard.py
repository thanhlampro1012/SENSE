"""Bàn phím ảo nội bộ (Assistive Virtual Keyboard — WS_EX_NOACTIVATE, miễn nhiễm 100% UIPI Windows).

Khắc phục hoàn toàn lỗi `osk.exe` bị Windows UIPI chặn 100% thao tác SendInput từ tiến trình không có quyền Admin:
- Cửa sổ Tkinter `WS_EX_NOACTIVATE` không bao giờ cướp focus của trình duyệt / Word / Notepad.
- Gửi thẳng ký tự tiếng Việt (kèm hàng nguyên âm/dấu nhanh) qua `SafeOSController.type_text()` & phím tắt.
- Hỗ trợ đồng thời click chuột lẫn Dwell-hover trực tiếp (`update_cursor`) cho người dùng chỉ dùng đầu/mắt.
"""

from __future__ import annotations

import ctypes
import sys
import tkinter as tk
from typing import Callable, Dict, List, Optional, Tuple
import unicodedata

IS_WINDOWS = sys.platform.startswith("win")

# Tổ hợp 5 thanh tiếng Việt (Unicode combining marks) + xóa thanh (clear)
_VI_TONE_COMBINING: Dict[str, str] = {
    "sac": "\u0301",    # Sắc
    "huyen": "\u0300",  # Huyền
    "hoi": "\u0309",    # Hỏi
    "nga": "\u0303",    # Ngã
    "nang": "\u0323",   # Nặng
}
_VI_TONE_MARKS_SET = frozenset(_VI_TONE_COMBINING.values())
_VI_BASE_VOWELS = frozenset("aăâeêioôơuưyAĂÂEÊIOÔƠUƯY")


def compose_vietnamese_tone(char: str, tone: str) -> Optional[str]:
    """Tổ hợp dấu thanh tiếng Việt cho MỌI nguyên âm (12 nguyên âm × thường/HOA × 5 thanh + clear -> NFC).

    Trả về `None` nếu ký tự gốc không phải nguyên âm tiếng Việt hoặc mã thanh không hợp lệ.
    """
    if not char or len(char) != 1:
        return None
    tone_key = str(tone or "").strip().lower()
    if tone_key != "clear" and tone_key not in _VI_TONE_COMBINING:
        return None

    # Tách riêng dấu mũ/móc (0302, 0306, 031B) khỏi dấu thanh (0300, 0301, 0303, 0309, 0323)
    decomposed = unicodedata.normalize("NFD", char)
    kept = "".join(ch for ch in decomposed if ch not in _VI_TONE_MARKS_SET)
    base_nfc = unicodedata.normalize("NFC", kept)
    if base_nfc not in _VI_BASE_VOWELS:
        return None

    if tone_key == "clear":
        return base_nfc
    return unicodedata.normalize("NFC", base_nfc + _VI_TONE_COMBINING[tone_key])


# Bố cục tối ưu tiếng Việt (đủ 100% nguyên âm có dấu qua 5 phím dấu thanh thông minh) + phím chức năng
KEYBOARD_ROWS: Tuple[Tuple[Tuple[str, str, int], ...], ...] = (
    # (label, payload/key_id, weight)
    (
        ("ă", "char:ă", 1),
        ("â", "char:â", 1),
        ("đ", "char:đ", 1),
        ("ê", "char:ê", 1),
        ("ô", "char:ô", 1),
        ("ơ", "char:ơ", 1),
        ("ư", "char:ư", 1),
        ("´ Sắc", "tone:sac", 1),
        ("` Huyền", "tone:huyen", 1),
        ("̉ Hỏi", "tone:hoi", 1),
        ("~ Ngã", "tone:nga", 1),
        (". Nặng", "tone:nang", 1),
        ("Xóa từ", "act:delete_word", 2),
    ),
    (
        ("1", "char:1", 1),
        ("2", "char:2", 1),
        ("3", "char:3", 1),
        ("4", "char:4", 1),
        ("5", "char:5", 1),
        ("6", "char:6", 1),
        ("7", "char:7", 1),
        ("8", "char:8", 1),
        ("9", "char:9", 1),
        ("0", "char:0", 1),
        (",", "char:,", 1),
        (".", "char:.", 1),
        ("⌫ Xóa", "act:backspace", 2),
    ),
    (
        ("q", "char:q", 1),
        ("w", "char:w", 1),
        ("e", "char:e", 1),
        ("r", "char:r", 1),
        ("t", "char:t", 1),
        ("y", "char:y", 1),
        ("u", "char:u", 1),
        ("i", "char:i", 1),
        ("o", "char:o", 1),
        ("p", "char:p", 1),
        ("?", "char:?", 1),
        ("!", "char:!", 1),
        ("↵ Enter", "act:enter", 2),
    ),
    (
        ("a", "char:a", 1),
        ("s", "char:s", 1),
        ("d", "char:d", 1),
        ("f", "char:f", 1),
        ("g", "char:g", 1),
        ("h", "char:h", 1),
        ("j", "char:j", 1),
        ("k", "char:k", 1),
        ("l", "char:l", 1),
        ("-", "char:-", 1),
        (":", "char::", 1),
        ("@", "char:@", 1),
        ("Bỏ dấu", "tone:clear", 2),
    ),
    (
        ("⇧ Hoa", "mod:shift", 2),
        ("z", "char:z", 1),
        ("x", "char:x", 1),
        ("c", "char:c", 1),
        ("v", "char:v", 1),
        ("b", "char:b", 1),
        ("n", "char:n", 1),
        ("m", "char:m", 1),
        ("Dấu cách", "char: ", 4),
        ("Đóng", "mod:close", 2),
    ),
)


class AssistiveVirtualKeyboard:
    """Bàn phím ảo Tkinter nội bộ không cướp focus, hỗ trợ Dwell-hover và tiếng Việt có dấu."""

    def __init__(
        self,
        master: tk.Misc,
        on_type_text: Callable[[str], None],
        on_action: Callable[[str], None],
        dwell_hold_sec: float = 0.65,
    ) -> None:
        self._master = master
        self._on_type_text = on_type_text
        self._on_action = on_action
        self.dwell_hold_sec = max(0.25, float(dwell_hold_sec))

        self.is_visible: bool = False
        self.shift_active: bool = False
        self._last_typed_char: str = ""
        self._win: Optional[tk.Toplevel] = None
        self._hwnd: int = 0
        self._rect: Tuple[int, int, int, int] = (0, 0, 0, 0)
        self._key_buttons: Dict[str, tk.Button] = {}
        self._hovered_key: Optional[str] = None
        self._hover_start_ts: float = 0.0
        self._armed_key: Optional[str] = None
        self._last_trigger_ts: float = -10.0
        self._scan_highlighted: List[str] = []

    @staticmethod
    def row_lengths() -> List[int]:
        return [len(r) for r in KEYBOARD_ROWS]

    def _build_window(self) -> None:
        if self._win is not None:
            return
        win = tk.Toplevel(self._master)
        win.withdraw()
        win.overrideredirect(True)
        win.configure(bg="#0f172a")
        win.attributes("-topmost", True)
        try:
            win.wm_attributes("-alpha", 0.95)
        except tk.TclError:
            pass

        outer = tk.Frame(win, bg="#0f172a", padx=6, pady=6, highlightbackground="#38bdf8", highlightthickness=2)
        outer.pack(fill="both", expand=True)

        self._key_buttons.clear()
        for r_idx, row in enumerate(KEYBOARD_ROWS):
            row_fr = tk.Frame(outer, bg="#0f172a")
            row_fr.pack(fill="x", pady=2)
            for c_idx, (label, code, weight) in enumerate(row):
                key_uid = f"{r_idx}:{c_idx}:{code}"
                is_special = code.startswith(("act:", "mod:", "tone:"))
                if code == "mod:close":
                    bg = "#b91c1c"
                elif code.startswith("tone:"):
                    bg = "#6d28d9"
                elif is_special:
                    bg = "#0369a1"
                else:
                    bg = "#1e293b"
                btn = tk.Button(
                    row_fr,
                    text=label,
                    command=lambda cd=code: self.press_key(cd),
                    bg=bg,
                    fg="#f8fafc",
                    activebackground="#0284c7",
                    activeforeground="#ffffff",
                    relief="flat",
                    font=("Segoe UI", 10, "bold"),
                    padx=6,
                    pady=8,
                    width=max(3, weight * 3),
                    takefocus=0,
                )
                btn.pack(side="left", expand=True, fill="both", padx=2)
                self._key_buttons[key_uid] = btn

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
            apply_win32_click_through(self._hwnd, WS_EX_NOACTIVATE | WS_EX_TOPMOST | WS_EX_TOOLWINDOW)
        except Exception:
            pass

    def show(self, screen_bounds: Tuple[int, int, int, int]) -> None:
        self._build_window()
        if self._win is None:
            return
        ox, oy, sw, sh = screen_bounds
        self._win.update_idletasks()
        w = min(sw - 24, max(680, self._win.winfo_reqwidth()))
        h = max(230, self._win.winfo_reqheight())
        left = ox + max(8, (sw - w) // 2)
        top = oy + max(16, sh - h - 52)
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
        self._hovered_key = None
        self._armed_key = None

    def clear_hover(self) -> None:
        """Xóa trạng thái hover/armed khi con trỏ rời Bàn phím ảo (chống kẹt highlight & gõ ảo khi quay lại)."""
        if self._hovered_key is not None:
            self._restore_key_bg(self._hovered_key)
        self._hovered_key = None
        self._armed_key = None

    def hide(self) -> None:
        self.is_visible = False
        self.clear_hover()
        if self._win is not None:
            try:
                self._win.withdraw()
            except Exception:
                pass

    def press_key(self, code: str) -> str:
        """Thực thi 1 phím ảo: gõ ký tự trực tiếp, tổ hợp dấu tiếng Việt thông minh hoặc chạy phím chức năng."""
        if code == "mod:close":
            self.hide()
            return "close"
        if code == "mod:shift":
            self.shift_active = not self.shift_active
            self._refresh_shift_labels()
            return "shift"
        if code.startswith("tone:"):
            tone_name = code[5:]
            composed = compose_vietnamese_tone(self._last_typed_char, tone_name)
            if composed is not None and composed != self._last_typed_char:
                self._on_action("backspace")
                self._on_type_text(composed)
                self._last_typed_char = composed
                return composed
            return ""
        if code.startswith("char:"):
            ch = code[5:]
            out = ch.upper() if self.shift_active else ch
            if self.shift_active:
                self.shift_active = False
                self._refresh_shift_labels()
            self._on_type_text(out)
            self._last_typed_char = out
            return out
        if code.startswith("act:"):
            act = code[4:]
            self._last_typed_char = ""
            self._on_action(act)
            return act
        return ""

    def _refresh_shift_labels(self) -> None:
        for uid, btn in self._key_buttons.items():
            parts = uid.split(":", 2)
            if len(parts) < 3:
                continue
            code = parts[2]
            if code.startswith("char:") and len(code) == 6 and code[5].isalpha():
                try:
                    btn.configure(text=code[5].upper() if self.shift_active else code[5].lower())
                except Exception:
                    pass
            elif code == "mod:shift":
                try:
                    btn.configure(bg="#15803d" if self.shift_active else "#0369a1")
                except Exception:
                    pass

    def contains_point(self, x: float, y: float) -> bool:
        if not self.is_visible:
            return False
        x0, y0, x1, y1 = self._rect
        return x0 <= x <= x1 and y0 <= y <= y1

    def hit_test_key(self, x: float, y: float) -> Optional[Tuple[str, str]]:
        """Xác định `(key_uid, code)` tại tọa độ màn hình `(x, y)` (ưu tiên bbox widget thật, fallback trọng số cột)."""
        if not self.contains_point(x, y):
            return None
        fx, fy = float(x), float(y)
        any_mapped = False
        for uid, btn in self._key_buttons.items():
            try:
                if btn.winfo_ismapped() and btn.winfo_height() > 1:
                    any_mapped = True
                    bx0 = float(btn.winfo_rootx())
                    by0 = float(btn.winfo_rooty())
                    bx1 = bx0 + float(btn.winfo_width())
                    by1 = by0 + float(btn.winfo_height())
                    if bx0 <= fx <= bx1 and by0 <= fy <= by1:
                        parts = uid.split(":", 2)
                        return uid, (parts[2] if len(parts) >= 3 else "")
            except Exception:
                continue
        if any_mapped:
            return None

        x0, y0, x1, y1 = self._rect
        rel_y = max(0.0, min(0.9999, (fy - float(y0)) / max(1.0, float(y1 - y0))))
        r_idx = int(rel_y * len(KEYBOARD_ROWS))
        row = KEYBOARD_ROWS[max(0, min(len(KEYBOARD_ROWS) - 1, r_idx))]
        total_w = float(sum(item[2] for item in row))
        rel_x = max(0.0, min(0.9999, (fx - float(x0)) / max(1.0, float(x1 - x0)))) * total_w
        acc = 0.0
        for c_idx, (_, code, weight) in enumerate(row):
            acc += float(weight)
            if rel_x <= acc or c_idx == len(row) - 1:
                return f"{r_idx}:{c_idx}:{code}", code
        return None

    def set_scan_highlight(self, phase: str, row_index: int, col_index: int) -> None:
        """Tô sáng cả hàng (`scan_row`) hoặc 1 phím (`scan_col`) trong chế độ Switch-Scanning Mode."""
        for uid in self._scan_highlighted:
            self._restore_key_bg(uid)
        self._scan_highlighted.clear()
        if phase == "idle" or not (0 <= row_index < len(KEYBOARD_ROWS)):
            return
        row = KEYBOARD_ROWS[row_index]
        if phase == "scan_row":
            for c_idx, (_, code, _) in enumerate(row):
                uid = f"{row_index}:{c_idx}:{code}"
                btn = self._key_buttons.get(uid)
                if btn is not None:
                    try:
                        btn.configure(bg="#eab308", fg="#0b1120")
                        self._scan_highlighted.append(uid)
                    except Exception:
                        pass
        elif phase == "scan_col" and 0 <= col_index < len(row):
            _, code, _ = row[col_index]
            uid = f"{row_index}:{col_index}:{code}"
            btn = self._key_buttons.get(uid)
            if btn is not None:
                try:
                    btn.configure(bg="#22c55e", fg="#052e16")
                    self._scan_highlighted.append(uid)
                except Exception:
                    pass

    def activate_scan_cell(self, row_index: int, col_index: int) -> str:
        """Kích hoạt phím tại `(row_index, col_index)` khi Switch-Scanning chốt lựa chọn."""
        if not (0 <= row_index < len(KEYBOARD_ROWS)):
            return ""
        row = KEYBOARD_ROWS[row_index]
        if not (0 <= col_index < len(row)):
            return ""
        _, code, _ = row[col_index]
        return self.press_key(code)

    def update_cursor(self, cursor_x: float, cursor_y: float, now: float) -> Tuple[Optional[str], float]:
        """Hỗ trợ gõ từng phím bằng Dwell-hover không cần nhấp chuột OS."""
        if not self.is_visible:
            return None, 0.0
        hit = self.hit_test_key(cursor_x, cursor_y)
        if hit is None:
            if self._hovered_key is not None:
                self._restore_key_bg(self._hovered_key)
            self._hovered_key = None
            self._armed_key = None
            return None, 0.0

        uid, code = hit
        if uid == self._armed_key or (now - self._last_trigger_ts) < 0.35:
            return None, 0.0

        if uid != self._hovered_key:
            if self._hovered_key is not None:
                self._restore_key_bg(self._hovered_key)
            self._hovered_key = uid
            self._hover_start_ts = float(now)
            btn = self._key_buttons.get(uid)
            if btn is not None:
                try:
                    btn.configure(bg="#0284c7")
                except Exception:
                    pass
            return None, 0.0

        prog = min(1.0, max(0.0, float(now) - self._hover_start_ts) / self.dwell_hold_sec)
        if prog >= 1.0:
            self._armed_key = uid
            self._last_trigger_ts = float(now)
            self._restore_key_bg(uid)
            self._hovered_key = None
            res = self.press_key(code)
            return res, 1.0
        return None, prog

    def _restore_key_bg(self, uid: str) -> None:
        btn = self._key_buttons.get(uid)
        if btn is None:
            return
        parts = uid.split(":", 2)
        code = parts[2] if len(parts) >= 3 else ""
        if code == "mod:close":
            bg = "#b91c1c"
        elif code == "mod:shift":
            bg = "#15803d" if self.shift_active else "#0369a1"
        elif code.startswith("tone:"):
            bg = "#6d28d9"
        elif code.startswith("act:") or code.startswith("mod:"):
            bg = "#0369a1"
        else:
            bg = "#1e293b"
        try:
            btn.configure(bg=bg, fg="#f8fafc")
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
            self._key_buttons.clear()
