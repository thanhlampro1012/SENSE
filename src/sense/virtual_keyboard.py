"""Bàn phím tiếng Việt nổi trên màn hình, gõ được bằng cách giữ con trỏ yên trên phím.

Bàn phím có sẵn của Windows (`osk.exe`) chạy với quyền cao hơn nên không nhận cú nhấp từ SENSE;
bàn phím này là cửa sổ của chính SENSE nên luôn dùng được, và không cướp focus của ô đang gõ.
Hàng trên cùng gợi ý từ: gõ "khong" là thấy "không".
"""

from __future__ import annotations

import tkinter as tk
from typing import Callable, Dict, List, Optional, Tuple
import unicodedata

from .floating import FloatingPanel
from .look import Nut, ui_scale
from .words import WordGuess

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


# Năm phím á à ả ã ạ đặt dấu thanh cho chữ vừa gõ.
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
        ("á", "tone:sac", 1),
        ("à", "tone:huyen", 1),
        ("ả", "tone:hoi", 1),
        ("ã", "tone:nga", 1),
        ("ạ", "tone:nang", 1),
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
        ("Xóa", "act:backspace", 2),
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
        ("Xuống dòng", "act:enter", 2),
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
        ("Chữ hoa", "mod:shift", 2),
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


class AssistiveVirtualKeyboard(FloatingPanel):
    """Bàn phím nổi có dấu tiếng Việt và hàng gợi ý từ."""

    REARM_SEC = 0.35
    GUESSES = 5

    def __init__(
        self,
        master: tk.Misc,
        on_type_text: Callable[[str], None],
        on_action: Callable[[str], None],
        dwell_hold_sec: float = 0.65,
        on_replace: Optional[Callable[[int, str], None]] = None,
    ) -> None:
        super().__init__(master, dwell_hold_sec)
        self._on_type_text = on_type_text
        self._on_action = on_action
        self._on_replace = on_replace
        self.shift_active: bool = False
        self._last_typed_char: str = ""
        self.word: str = ""
        self.words = WordGuess()
        self.guesses: List[str] = []

    @staticmethod
    def row_lengths() -> List[int]:
        return [len(r) for r in KEYBOARD_ROWS]

    @staticmethod
    def _uid(row: int, col: int) -> str:
        return f"{row}:{col}:{KEYBOARD_ROWS[row][col][1]}"

    def _fill(self, body: tk.Frame) -> None:
        k = ui_scale(body)
        ground = body.cget("bg")
        inner = tk.Frame(body, bg=ground)
        inner.pack(padx=int(8 * k), pady=int(6 * k))
        total = min(1010.0, self._bounds[2] / k - 44.0)
        gap = 4.0
        key_h = min(54.0, max(42.0, self._bounds[3] / k * 0.062))

        row_frame = tk.Frame(inner, bg=ground)
        row_frame.pack(fill="x", pady=int(gap / 2 * k))
        width = total / self.GUESSES - gap
        for i in range(self.GUESSES):
            nut = Nut(row_frame, "", lambda j=i: self._press(f"guess:{j}"), width, key_h, "quiet", size=19, takefocus=0)
            nut.pack(side="left", padx=int(gap / 2 * k))
            self._nuts[f"guess:{i}"] = nut

        for r, row in enumerate(KEYBOARD_ROWS):
            row_frame = tk.Frame(inner, bg=ground)
            row_frame.pack(fill="x", pady=int(gap / 2 * k))
            unit = total / sum(item[2] for item in row)
            for c, (label, code, weight) in enumerate(row):
                uid = self._uid(r, c)
                big = code.startswith(("char:", "tone:")) and code != "char: "
                nut = Nut(
                    row_frame,
                    label,
                    lambda key=uid: self._press(key),
                    unit * weight - gap,
                    key_h,
                    self._kind(uid),
                    size=22 if big else 15,
                    radius=11,
                    takefocus=0,
                )
                nut.pack(side="left", padx=int(gap / 2 * k))
                self._nuts[uid] = nut
        self._guess_words()

    def _place(self, width: int, height: int) -> Tuple[int, int]:
        ox, oy, sw, sh = self._bounds
        return ox + max(8, (sw - width) // 2), oy + max(16, sh - height - 56)

    def _kind(self, key: str) -> str:
        if key.startswith("guess:"):
            i = int(key[6:])
            return "tone" if i < len(self.guesses) else "quiet"
        code = key.split(":", 2)[2]
        if code == "mod:shift":
            return "on" if self.shift_active else "plain"
        if code == "mod:close":
            return "stop"
        if code.startswith("tone:"):
            return "tone"
        return "key" if code.startswith("char:") else "plain"

    def show(self, screen_bounds: Tuple[int, int, int, int]) -> None:
        self.word = ""
        self._last_typed_char = ""
        super().show(screen_bounds)
        self._guess_words()

    def _press(self, key: str) -> None:
        if key.startswith("guess:"):
            self.take_guess(int(key[6:]))
        else:
            self.press_key(key.split(":", 2)[2])

    # ---- gợi ý từ -------------------------------------------------------------
    def _guess_words(self) -> None:
        self.guesses = self.words.suggest(self.word, self.GUESSES)
        for i in range(self.GUESSES):
            nut = self._nuts.get(f"guess:{i}")
            if nut is not None:
                nut.configure(text=self.guesses[i] if i < len(self.guesses) else "")
        for i in range(self.GUESSES):
            if self._hovered != f"guess:{i}":
                self._dress(f"guess:{i}")

    def take_guess(self, index: int) -> str:
        """Thay phần đang gõ bằng từ gợi ý kèm dấu cách."""
        if not 0 <= index < len(self.guesses):
            return ""
        word = self.guesses[index]
        typed = len(self.word)
        if self._on_replace is not None:
            self._on_replace(typed, word + " ")
        else:
            for _ in range(typed):
                self._on_action("backspace")
            self._on_type_text(word + " ")
        self.words.learn(word)
        self.word = ""
        self._last_typed_char = " "
        self._guess_words()
        return word

    # ---- phím -------------------------------------------------------------------
    def press_key(self, code: str) -> str:
        """Chạy một phím và trả về chữ hoặc tên việc đã làm."""
        if code == "mod:close":
            self.hide()
            return "close"
        if code == "mod:shift":
            self.shift_active = not self.shift_active
            self._case()
            return "shift"
        if code.startswith("tone:"):
            composed = compose_vietnamese_tone(self._last_typed_char, code[5:])
            if composed is None or composed == self._last_typed_char:
                return ""
            self._on_action("backspace")
            self._on_type_text(composed)
            self._last_typed_char = composed
            self.word = self.word[:-1] + composed
            self._guess_words()
            return composed
        if code.startswith("char:"):
            out = code[5:].upper() if self.shift_active else code[5:]
            if self.shift_active:
                self.shift_active = False
                self._case()
            self._on_type_text(out)
            self._last_typed_char = out
            if out.isalpha():
                self.word += out
            else:
                self.words.learn(self.word)
                self.word = ""
            self._guess_words()
            return out
        if code.startswith("act:"):
            act = code[4:]
            self.word = self.word[:-1] if act == "backspace" else ""
            self._last_typed_char = self.word[-1:]
            self._on_action(act)
            self._guess_words()
            return act
        return ""

    def _case(self) -> None:
        for uid, nut in self._nuts.items():
            code = uid.split(":", 2)[-1]
            if code.startswith("char:") and len(code) == 6 and code[5].isalpha():
                nut.configure(text=code[5].upper() if self.shift_active else code[5])
            elif code == "mod:shift":
                self._dress(uid)

    # ---- hình học và quét -------------------------------------------------------
    def _guess(self, x: float, y: float) -> Optional[str]:
        x0, y0, x1, y1 = self._rect
        rows = len(KEYBOARD_ROWS) + 1
        line = int(max(0.0, min(0.9999, (float(y) - y0) / max(1.0, float(y1 - y0)))) * rows)
        part = max(0.0, min(0.9999, (float(x) - x0) / max(1.0, float(x1 - x0))))
        if line == 0:
            return f"guess:{int(part * self.GUESSES)}"
        row = KEYBOARD_ROWS[line - 1]
        reach = part * sum(item[2] for item in row)
        for c, (_, _code, weight) in enumerate(row):
            reach -= weight
            if reach <= 0 or c == len(row) - 1:
                return self._uid(line - 1, c)
        return None

    def set_scan_highlight(self, phase: str, row_index: int, col_index: int) -> None:
        """Tô sáng cả hàng (`scan_row`) hoặc một phím (`scan_col`) khi quét bằng công tắc."""
        keys: List[str] = []
        if 0 <= row_index < len(KEYBOARD_ROWS):
            size = len(KEYBOARD_ROWS[row_index])
            if phase == "scan_row":
                keys = [self._uid(row_index, c) for c in range(size)]
            elif phase == "scan_col" and 0 <= col_index < size:
                keys = [self._uid(row_index, col_index)]
        self._mark(keys)

    def activate_scan_cell(self, row_index: int, col_index: int) -> str:
        """Chạy phím vừa được chọn khi quét bằng công tắc."""
        if not 0 <= row_index < len(KEYBOARD_ROWS) or not 0 <= col_index < len(KEYBOARD_ROWS[row_index]):
            return ""
        return self.press_key(KEYBOARD_ROWS[row_index][col_index][1])
