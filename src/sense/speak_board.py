"""Bảng Nói hộ: chọn một câu bằng đầu hoặc mắt, SENSE hiện chữ thật to và đọc lên thành tiếng."""

from __future__ import annotations

import tkinter as tk
from typing import Callable, Dict, List, Optional, Tuple

from .floating import FloatingPanel
from .look import CARD, INK, MUTED, PAPER, SUN_PALE, Board, Nut, font, ui_scale

GROUPS: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    (
        "Cần giúp",
        (
            "Giúp tôi với",
            "Tôi khát nước",
            "Tôi đói rồi",
            "Tôi muốn đi vệ sinh",
            "Đổi tư thế giúp tôi",
            "Tôi thấy lạnh",
            "Tôi thấy nóng",
            "Bật đèn giúp tôi",
            "Tôi muốn nằm nghỉ",
        ),
    ),
    (
        "Sức khỏe",
        (
            "Tôi bị đau",
            "Tôi khó thở",
            "Tôi chóng mặt",
            "Tôi buồn nôn",
            "Đến giờ uống thuốc rồi",
            "Tôi mỏi cổ",
            "Tôi bị ngứa",
            "Gọi bác sĩ giúp tôi",
            "Tôi đỡ hơn rồi",
        ),
    ),
    (
        "Trò chuyện",
        (
            "Có",
            "Không",
            "Chờ tôi một chút",
            "Nói lại giúp tôi",
            "Cảm ơn nhiều nhé",
            "Hôm nay bạn thế nào?",
            "Tôi rất vui",
            "Tôi muốn ở một mình",
            "Tôi thương bạn",
        ),
    ),
)
OWN = "Câu của bạn"
MAX_OWN = 9


class SpeakBoard(FloatingPanel):
    def __init__(
        self,
        master: tk.Misc,
        on_say: Callable[[str], None],
        dwell_hold_sec: float = 0.8,
        phrases: Optional[List[str]] = None,
        on_phrases: Optional[Callable[[List[str]], None]] = None,
        on_compose: Optional[Callable[[bool], None]] = None,
        on_close: Optional[Callable[[], None]] = None,
    ) -> None:
        super().__init__(master, dwell_hold_sec)
        self._on_say = on_say
        self._on_phrases = on_phrases
        self._on_compose = on_compose
        self._on_close = on_close
        self.own: List[str] = list(phrases or [])[:MAX_OWN]
        self.group = 0
        self.text = ""
        self.composing = False
        self.erasing = False
        self._bubble: Optional[tk.Label] = None
        self._bubble_image: Dict[str, tk.PhotoImage] = {}
        self._note: Optional[tk.Label] = None

    # ---- dữ liệu --------------------------------------------------------------
    @property
    def titles(self) -> List[str]:
        return [name for name, _ in GROUPS] + [OWN]

    def current(self) -> List[str]:
        return list(GROUPS[self.group][1]) if self.group < len(GROUPS) else list(self.own)

    # ---- dựng hình --------------------------------------------------------------
    def _fill(self, body: tk.Frame) -> None:
        k = ui_scale(body)
        width = min(940.0, self._bounds[2] / k - 60.0)
        roomy = self._bounds[3] / k > 760.0
        cell = 74.0 if roomy else 60.0
        inner = tk.Frame(body, bg=PAPER)
        inner.pack(padx=int(14 * k), pady=int(12 * k))

        self._bubble_px = (int(width * k), int((150 if roomy else 112) * k))
        self._bubble = tk.Label(
            inner,
            compound="center",
            bg=PAPER,
            fg=INK,
            bd=0,
            wraplength=int((width - 60) * k),
            justify="center",
        )
        self._bubble.pack()

        # Hai hàng này được cất đi lúc tự gõ câu, nhường chỗ cho bàn phím nổi.
        row = tk.Frame(inner, bg=PAPER)
        tab_w = (width - 8 * 3) / 4
        for i, name in enumerate(self.titles):
            nut = Nut(row, name, lambda j=i: self._press(f"tab:{j}"), tab_w, 50, self._kind(f"tab:{i}"), size=17, takefocus=0)
            nut.pack(side="left", padx=(0 if i == 0 else int(8 * k), 0))
            self._nuts[f"tab:{i}"] = nut

        grid = tk.Frame(inner, bg=PAPER)
        self._pages = ((row, {"fill": "x", "pady": (int(8 * k), int(4 * k))}), (grid, {"pady": int(4 * k)}))
        cell_w = (width - 16) / 3
        for i in range(9):
            nut = Nut(grid, "", lambda j=i: self._press(f"say:{j}"), cell_w, cell, "plain", size=20, takefocus=0)
            nut.grid(
                row=i // 3,
                column=i % 3,
                padx=(0 if i % 3 == 0 else int(8 * k), 0),
                pady=int(4 * k),
            )
            self._nuts[f"say:{i}"] = nut

        row = self._foot = tk.Frame(inner, bg=PAPER)
        row.pack(fill="x", pady=(int(4 * k), 0))
        foot_w = (width - 8 * 3) / 4
        for i, name in enumerate(("write", "again", "keep", "close")):
            nut = Nut(row, "", lambda n=name: self._press(n), foot_w, 52, "plain", size=17, takefocus=0)
            nut.pack(side="left", padx=(0 if i == 0 else int(8 * k), 0))
            self._nuts[name] = nut
        self._note = tk.Label(inner, bg=PAPER, fg=MUTED, font=font(body, 15), bd=0)
        self._note.pack(pady=(int(6 * k), 0))
        self._lay_out()
        self._show_words()

    def _lay_out(self) -> None:
        for frame, how in self._pages:
            if self.composing:
                frame.pack_forget()
            else:
                frame.pack(before=self._foot, **how)

    def _bubble_picture(self, color: str) -> tk.PhotoImage:
        image = self._bubble_image.get(color)
        if image is None and self._bubble is not None:
            k = ui_scale(self._bubble)
            w, h = self._bubble_px
            tail = 20 * k
            board = Board(w, h, PAPER)
            for grow, fill in ((0.0, INK), (2.0 * k, color)):
                board.round_rect(grow, grow, w - grow, h - tail - grow, 26 * k - grow, fill)
                board.polygon(
                    [
                        (56 * k + grow * 1.6, h - tail - 3 * k),
                        (52 * k + grow * 1.3, h - grow * 1.9),
                        (92 * k - grow * 1.6, h - tail - 3 * k),
                    ],
                    fill,
                )
            image = board.photo(self._bubble)
            self._bubble_image[color] = image
        return image  # type: ignore[return-value]

    def _show_words(self, note: str = "") -> None:
        if self._bubble is None:
            return
        shown = self.text + ("|" if self.composing else "")
        room = self._bubble_px[0] / ui_scale(self._bubble)
        size = 58.0
        while size > 24 and len(shown) * size * 0.52 > (room - 60) * (1 if size > 44 else 2):
            size -= 2
        empty = not self.text and not self.composing
        self._bubble.configure(
            image=self._bubble_picture(CARD if empty or self.composing else SUN_PALE),
            text="Chọn một câu để nói" if empty else shown,
            fg=MUTED if empty else INK,
            font=font(self._bubble, 26 if empty else size, True),
        )
        phrases = self.current()
        for i in range(9):
            nut = self._nuts[f"say:{i}"]
            has = i < len(phrases)
            nut.configure(text=phrases[i] if has else "")
        own = self.group == len(GROUPS)
        self._nuts["write"].configure(text="Xóa hết" if self.composing else "Tự gõ câu")
        self._nuts["again"].configure(text="Nói câu này" if self.composing else "Nói lại")
        self._nuts["keep"].configure(
            text="Cất câu này" if self.composing or not own else ("Xong" if self.erasing else "Bỏ bớt câu")
        )
        self._nuts["close"].configure(text="Đóng")
        if self._note is not None:
            if not note and own and not self.own:
                note = "Chưa có câu nào. Chọn Tự gõ câu, gõ xong thì bấm Cất câu này."
            elif not note and self.erasing:
                note = "Chọn câu muốn bỏ."
            self._note.configure(text=note)
        self.refresh()

    def _kind(self, key: str) -> str:
        if key.startswith("tab:"):
            return "on" if int(key[4:]) == self.group else "quiet"
        if key.startswith("say:"):
            has = int(key[4:]) < len(self.current())
            return ("stop" if self.erasing else "plain") if has else "quiet"
        if key == "again":
            return "main" if self.text else "quiet"
        if key == "close":
            return "stop" if not self.erasing else "plain"
        return "plain"

    # ---- hành động ---------------------------------------------------------------
    def _press(self, key: str) -> None:
        note = ""
        if key.startswith("tab:"):
            self.group = int(key[4:])
            self.erasing = False
        elif key.startswith("say:"):
            phrases = self.current()
            i = int(key[4:])
            if i >= len(phrases):
                return
            if self.erasing:
                note = f"Đã bỏ câu: {self.own.pop(i)}"
                self.erasing = bool(self.own)
                self._saved()
            else:
                self._compose(False)
                self.text = phrases[i]
                self._on_say(self.text)
        elif key == "write":
            self.text = ""
            self._compose(True)
        elif key == "again":
            if not self.text.strip():
                return
            self._compose(False)
            self._on_say(self.text.strip())
        elif key == "keep":
            note = self._keep()
        elif key == "close":
            self.hide()
            if self._on_close is not None:
                self._on_close()
            return
        self._show_words(note)

    def _keep(self) -> str:
        own = self.group == len(GROUPS)
        if own and not self.composing:
            self.erasing = bool(self.own) and not self.erasing
            return "" if self.own else "Chưa có câu nào để bỏ."
        text = " ".join(self.text.split())
        if not text:
            return "Chưa có câu nào để cất."
        if text in self.own:
            return "Câu này đã có rồi."
        if len(self.own) >= MAX_OWN:
            return "Đã đủ chín câu. Bỏ bớt một câu rồi cất thêm."
        self._compose(False)
        self.own.append(text)
        self.group = len(GROUPS)
        self._saved()
        return "Đã cất câu của bạn."

    def _saved(self) -> None:
        if self._on_phrases is not None:
            self._on_phrases(list(self.own))

    def _compose(self, on: bool) -> None:
        if on != self.composing:
            self.composing = on
            if self._win is not None:
                self._lay_out()
                self._show_words()
                self.refit()
            if self._on_compose is not None:
                self._on_compose(on)

    def set_phrases(self, phrases: List[str]) -> None:
        self.own = list(phrases)[:MAX_OWN]
        self._show_words()

    def note(self, text: str) -> None:
        self._show_words(text)

    # ---- nhận chữ từ bàn phím nổi --------------------------------------------------
    def type_text(self, text: str) -> None:
        self.text = (self.text + text)[:120]
        self._show_words()

    def erase(self, count: int) -> None:
        self.text = self.text[: max(0, len(self.text) - count)] if count > 0 else self.text
        self._show_words()

    def erase_word(self) -> None:
        self.text = self.text.rstrip().rpartition(" ")[0]
        if self.text:
            self.text += " "
        self._show_words()

    def _place(self, width: int, height: int) -> Tuple[int, int]:
        # Sát mép trên để bàn phím nổi còn chỗ ở dưới.
        ox, oy, sw, _sh = self._bounds
        return ox + max(8, (sw - width) // 2), oy + 16

    def hide(self) -> None:
        self._compose(False)
        self.erasing = False
        super().hide()
