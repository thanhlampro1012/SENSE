"""Hái quả: bài tập giữ con trỏ yên, đồng thời đo xem mức giữ nào hợp với bạn."""

from __future__ import annotations

from dataclasses import dataclass, field
import math
import random
import tkinter as tk
from typing import Callable, Dict, List, Optional, Tuple

from .floating import FloatingPanel
from .look import INK, PAPER, Board, Nut, font, seconds, sprite, ui_scale

FRUITS = ("cam", "xoai", "mang_cut", "khe", "thanh_long", "oi")
ROUND = 10
WIDE, TALL = 820.0, 540.0

# Chỗ treo quả trên tán cây.
SPOTS: Tuple[Tuple[float, float], ...] = (
    (150, 150), (262, 82), (392, 58), (528, 80), (664, 128), (214, 238), (338, 174), (470, 166),
    (600, 210), (300, 292), (430, 282), (556, 312), (708, 236), (120, 252),
)  # fmt: skip


def paint_fruit(b: Board, name: str, c: float, r: float) -> None:
    """Vẽ một quả tâm `(c, c)`, bán kính `r`; mỗi loại một dáng."""
    leaf = "#4f9a5b"
    if name == "cam":
        b.circle(c, c, r, "#ef8a2c")
        b.ellipse(c - r * 0.3, c - r * 0.36, r * 0.3, r * 0.2, "#f7b163", turn=-0.6)
        b.stroke([(c, c - r * 0.92), (c + r * 0.05, c - r * 1.16)], r * 0.12, INK)
        b.ellipse(c + r * 0.34, c - r * 1.02, r * 0.34, r * 0.15, leaf, turn=-0.35)
    elif name == "xoai":
        b.ellipse(c, c + r * 0.04, r * 1.05, r * 0.82, "#f2c230", turn=0.62)
        b.ellipse(c + r * 0.24, c + r * 0.3, r * 0.62, r * 0.42, "#ee9a33", turn=0.62)
        b.ellipse(c - r * 0.34, c - r * 0.34, r * 0.26, r * 0.15, "#fae08a", turn=0.62)
        b.stroke([(c - r * 0.55, c - r * 0.72), (c - r * 0.5, c - r * 1.02)], r * 0.12, INK)
        b.ellipse(c - r * 0.18, c - r * 0.98, r * 0.34, r * 0.14, leaf, turn=0.2)
    elif name == "mang_cut":
        b.circle(c, c + r * 0.06, r * 0.96, "#5d2a45")
        b.ellipse(c - r * 0.32, c + r * 0.0, r * 0.2, r * 0.32, "#86486a", turn=0.5)
        for i in range(4):
            a = (i - 1.5) * 0.72
            b.ellipse(c + math.sin(a) * r * 0.46, c - r * 0.76 + abs(a) * r * 0.1, r * 0.32, r * 0.2, "#93b66a", turn=a)
        b.stroke([(c, c - r * 0.84), (c, c - r * 1.12)], r * 0.16, "#6c8a4a")
    elif name == "khe":
        star = [
            (c + math.sin(i * math.pi / 5) * r * (1.06 if i % 2 == 0 else 0.56),
             c - math.cos(i * math.pi / 5) * r * (1.06 if i % 2 == 0 else 0.56))
            for i in range(10)
        ]  # fmt: skip
        b.polygon(star, "#e3c62f")
        b.polygon([(c + (x - c) * 0.62, c + (y - c) * 0.62) for x, y in star], "#f4e27c")
        for i in range(5):
            a = i * math.pi * 0.4
            b.ellipse(c + math.sin(a) * r * 0.24, c - math.cos(a) * r * 0.24, r * 0.05, r * 0.11, "#9a6b1d", turn=a)
    elif name == "thanh_long":
        for x, y, a in ((-0.82, -0.34, -0.9), (0.82, -0.3, 0.9), (-0.86, 0.3, -1.2), (0.86, 0.34, 1.2), (0, -1.0, 0)):
            b.ellipse(c + x * r, c + y * r, r * 0.13, r * 0.32, leaf, turn=a)
        b.ellipse(c, c, r * 0.84, r * 0.98, "#d83f7a")
        for x, y in ((-0.34, -0.42), (0.32, -0.3), (-0.4, 0.22), (0.3, 0.34), (0, 0.68), (0, -0.06)):
            b.ellipse(c + x * r, c + y * r, r * 0.17, r * 0.08, "#8fbf62", turn=0.4 if x >= 0 else -0.4)
    else:
        b.ellipse(c, c + r * 0.16, r * 0.9, r * 0.86, "#a9c653")
        b.ellipse(c, c - r * 0.36, r * 0.58, r * 0.6, "#a9c653")
        b.ellipse(c - r * 0.3, c - r * 0.16, r * 0.17, r * 0.32, "#cfe08d", turn=0.4)
        b.stroke([(c, c - r * 0.9), (c + r * 0.03, c - r * 1.14)], r * 0.12, INK)
        b.ellipse(c + r * 0.32, c - r * 1.0, r * 0.32, r * 0.14, leaf, turn=-0.3)


def paint_garden(b: Board, k: float) -> None:
    """Khu vườn: đồi, thân cây, tán lá nhiều mảng và cái giỏ."""
    w, h = b.w, b.h
    b.a[:] = (207, 230, 232)
    b.circle(730 * k, 70 * k, 40 * k, "#fbe7a8")
    b.ellipse(180 * k, 560 * k, 420 * k, 130 * k, "#a8cfa2")
    b.ellipse(690 * k, 580 * k, 380 * k, 150 * k, "#8fc095")
    trunk = "#7a5237"
    b.polygon([(382 * k, 330 * k), (446 * k, 330 * k), (470 * k, 500 * k), (356 * k, 500 * k)], trunk)
    b.ellipse(413 * k, 500 * k, 78 * k, 15 * k, trunk)
    b.stroke([(410 * k, 390 * k), (330 * k, 300 * k)], 24 * k, trunk)
    b.stroke([(420 * k, 380 * k), (530 * k, 290 * k)], 22 * k, trunk)
    for x, y, r, tone in (
        (150, 206, 104, 0), (690, 196, 106, 0), (290, 262, 100, 0), (560, 272, 102, 0), (240, 118, 104, 1),
        (600, 116, 108, 1), (415, 92, 118, 1), (414, 236, 128, 1), (150, 182, 76, 2), (330, 130, 82, 2),
        (510, 150, 86, 2), (690, 166, 78, 2), (420, 262, 74, 2),
    ):  # fmt: skip
        b.circle(x * k, y * k, r * k, ("#3f7f5a", "#4c9167", "#5ba275")[tone])
    # Giỏ tre.
    b.ellipse(706 * k, 442 * k, 84 * k, 17 * k, "#8b5e34")


def paint_basket(b: Board, k: float) -> None:
    """Thành giỏ phía trước, che bớt chân những quả đã hái."""
    w, h = b.w, b.h
    b.polygon([(2 * k, 6 * k), (w - 2 * k, 6 * k), (w - 20 * k, h - 3 * k), (20 * k, h - 3 * k)], "#c08a4e")
    for row in range(3):
        y = (20 + row * 17) * k
        inset = (6 + row * 5) * k
        b.stroke([(inset, y), (w - inset, y)], 3 * k, "#9b6a37")
    for i in range(7):
        x = w * (0.12 + i * 0.127)
        b.stroke([(x, 10 * k), (w * 0.5 + (x - w * 0.5) * 0.8, h - 6 * k)], 3 * k, "#d9a868")
    b.round_rect(0, 0, w, 10 * k, 5 * k, "#8b5e34")


@dataclass
class Fruit:
    """Một quả đang treo trên cây."""

    name: str
    x: float
    y: float
    radius: float
    item: int = 0


@dataclass
class Score:
    """Số đo của một lượt hái."""

    times: List[float] = field(default_factory=list)
    slips: List[int] = field(default_factory=list)

    @property
    def mean(self) -> float:
        return sum(self.times) / len(self.times) if self.times else 0.0

    @property
    def slipped(self) -> int:
        return sum(self.slips)


def advise(score: Score, hold: float) -> Tuple[str, Optional[float], bool]:
    """Lời khuyên sau một lượt: `(câu nói, mức giữ mới hoặc None, có nên đổi sang kiểu Đầu hay rung)`."""
    picks = max(1, len(score.times))
    slip_rate = score.slipped / picks
    if slip_rate >= 1.2:
        return (
            f"Con trỏ trượt ra ngoài {score.slipped} lần. Kiểu Đầu hay rung sẽ giữ con trỏ êm hơn.",
            None,
            True,
        )
    if slip_rate >= 0.5:
        less = max(0.4, round((hold - 0.15) * 20) / 20)
        if less < hold - 0.04:
            return (
                f"Bạn trượt ra vài lần trước khi kịp hái. Giữ {seconds(less)} giây có thể đỡ mỏi hơn.",
                less,
                False,
            )
    if score.slipped == 0 and hold > 0.65:
        less = round((hold - 0.1) * 20) / 20
        return f"Không trượt lần nào. Bạn có thể nhấp nhanh hơn, chỉ giữ {seconds(less)} giây.", less, False
    return "Mức giữ hiện tại đang hợp với bạn, cứ để vậy.", None, False


class FruitGame(FloatingPanel):
    def __init__(
        self,
        master: tk.Misc,
        dwell_hold_sec: float = 0.95,
        on_pick: Optional[Callable[[], None]] = None,
        on_finish: Optional[Callable[[], None]] = None,
        on_hold: Optional[Callable[[float], None]] = None,
        on_steady: Optional[Callable[[], None]] = None,
        on_close: Optional[Callable[[], None]] = None,
        seed: Optional[int] = None,
    ) -> None:
        super().__init__(master, 0.8)
        self.pick_hold = float(dwell_hold_sec)
        self._on_pick = on_pick
        self._on_finish = on_finish
        self._on_hold = on_hold
        self._on_steady = on_steady
        self._on_close = on_close
        self._rng = random.Random(seed)
        self.phase = "ready"
        self.score = Score()
        self.fruits: List[Fruit] = []
        self.target: Optional[Fruit] = None
        self._since_pick = 0.0
        self._inside_since = 0.0
        self._slips = 0
        self._advice: Tuple[str, Optional[float], bool] = ("", None, False)
        self._canvas: Optional[tk.Canvas] = None
        self._pics: Dict[Tuple[str, int], tk.PhotoImage] = {}
        self._falling: List[Tuple[int, float, float, float, float, float]] = []
        self._title: Optional[tk.Label] = None
        self._scale = 1.0

    # ---- dựng hình -----------------------------------------------------------------
    def _fill(self, body: tk.Frame) -> None:
        k = ui_scale(body)
        room = min(self._bounds[2] - 40 * k, (self._bounds[3] - 190 * k) * WIDE / TALL)
        self._scale = s = max(0.7 * k, min(1.12 * k, room / WIDE))
        head = tk.Frame(body, bg=PAPER)
        head.pack(fill="x", padx=int(16 * k), pady=(int(12 * k), int(8 * k)))
        self._title = tk.Label(
            head, bg=PAPER, fg=INK, font=font(body, 21, True), anchor="w", justify="left", wraplength=int(WIDE * s - 20 * k)
        )
        self._title.pack(side="left", fill="x", expand=True)

        canvas = tk.Canvas(body, width=int(WIDE * s), height=int(TALL * s), highlightthickness=0, bd=0, bg="#cfe6e8")
        canvas.pack()
        self._canvas = canvas
        garden = Board(int(WIDE * s), int(TALL * s), "#cfe6e8")
        paint_garden(garden, s)
        self._pics[("vuon", 0)] = garden.photo(canvas)
        canvas.create_image(0, 0, image=self._pics[("vuon", 0)], anchor="nw")
        self._pics[("gio", 0)] = sprite(canvas, int(168 * s), int(76 * s), lambda b: paint_basket(b, s))
        self._basket = canvas.create_image(int(706 * s), int(442 * s), image=self._pics[("gio", 0)], anchor="n")

        foot = tk.Frame(body, bg=PAPER)
        foot.pack(fill="x", padx=int(16 * k), pady=int(10 * k))
        for name, width in (("start", 240), ("use", 300), ("close", 150)):
            nut = Nut(foot, "", lambda n=name: self._press(n), width, 54, "plain", size=18, takefocus=0)
            self._nuts[name] = nut
        self._nuts["start"].pack(side="left")
        self._nuts["close"].pack(side="right")
        self._nuts["close"].configure(text="Đóng")
        self._show_words()

    def _picture(self, name: str, radius: float) -> tk.PhotoImage:
        r = max(6, int(round(radius * self._scale)))
        image = self._pics.get((name, r))
        if image is None:
            half = int(r * 1.3) + 1
            image = sprite(self._canvas, half * 2, half * 2, lambda b: paint_fruit(b, name, half, r))  # type: ignore[arg-type]
            self._pics[(name, r)] = image
        return image

    def _show_words(self) -> None:
        if self._title is None:
            return
        use = self._nuts["use"]
        advice, hold, steady = self._advice
        if self.phase == "ready":
            words = f"Đưa con trỏ tới một quả rồi giữ yên cho đến khi nó rụng vào giỏ."
            self._nuts["start"].configure(text="Bắt đầu hái")
        elif self.phase == "play":
            left = len(self.fruits)
            words = "Hái quả nào trước cũng được." if left == ROUND else f"Còn {left} quả trên cây."
            self._nuts["start"].configure(text="Hái lại từ đầu")
        else:
            words = f"Đầy giỏ rồi, trung bình {seconds(self.score.mean, 1)} giây một quả. {advice}"
            self._nuts["start"].configure(text="Hái lượt nữa")
        self._title.configure(text=words)
        if self.phase == "done" and (hold is not None or steady):
            use.configure(text="Dùng kiểu Đầu hay rung" if steady else f"Giữ {seconds(hold or 0.0)} giây")
            use.pack(side="left", padx=int(10 * ui_scale(use)))
        else:
            use.pack_forget()
        self.refresh()

    def _kind(self, key: str) -> str:
        if key == "start":
            return "plain" if self.phase == "play" else "main"
        return "on" if key == "use" else "plain"

    # ---- chơi -----------------------------------------------------------------------
    def _press(self, key: str) -> None:
        if key == "start":
            self.begin()
        elif key == "use":
            _, hold, steady = self._advice
            if steady and self._on_steady is not None:
                self._on_steady()
            elif hold is not None and self._on_hold is not None:
                self._on_hold(hold)
                self.pick_hold = hold
            self._advice = ("Đã đổi. Hái thêm một lượt xem có dễ hơn không nhé.", None, False)
            self._show_words()
        elif key == "close":
            self.hide()
            if self._on_close is not None:
                self._on_close()

    def begin(self) -> None:
        self.score = Score()
        self._advice = ("", None, False)
        self.phase = "play"
        self._falling.clear()
        self.target = None
        self._since_pick = 0.0
        self._slips = 0
        self._hang()
        self._show_words()

    def _hang(self) -> None:
        """Treo mười quả, từ to tới nhỏ, ở những chỗ ngẫu nhiên trên tán cây."""
        if self._canvas is not None:
            self._canvas.delete("qua")
        self.fruits = []
        for i, (x, y) in enumerate(self._rng.sample(SPOTS, ROUND)):
            name = FRUITS[(i + self._rng.randrange(2)) % len(FRUITS)]
            fruit = Fruit(name, x, y, 44.0 - i * 1.7)
            if self._canvas is not None:
                s = self._scale
                fruit.item = self._canvas.create_image(
                    int(x * s), int(y * s), image=self._picture(name, fruit.radius), tags=("qua",)
                )
            self.fruits.append(fruit)

    def _pick(self, fruit: Fruit, now: float) -> None:
        self.score.times.append(max(0.0, now - self._since_pick))
        self.score.slips.append(self._slips)
        self._since_pick = now
        self._slips = 0
        self.fruits.remove(fruit)
        self.target = None
        if self._canvas is not None:
            n = len(self.score.times) - 1
            goal = (660.0 + (n % 5) * 23 + (n // 5) * 9, 436.0 - (n // 5) * 24)
            self._falling.append((fruit.item, fruit.x, fruit.y, goal[0], goal[1], now))
            self._canvas.itemconfigure(fruit.item, image=self._picture(fruit.name, 21.0))
            self._canvas.tag_raise(fruit.item)
            self._canvas.tag_raise(self._basket)
        if self._on_pick is not None:
            self._on_pick()
        if not self.fruits:
            self.phase = "done"
            self._advice = advise(self.score, self.pick_hold)
            if self._on_finish is not None:
                self._on_finish()
        self._show_words()

    def _animate(self, now: float) -> None:
        if self._canvas is None:
            return
        s = self._scale
        rest = []
        for item in self._falling:
            ident, x0, y0, x1, y1, start = item
            t = min(1.0, max(0.0, (now - start) / 0.55))
            x = x0 + (x1 - x0) * t
            y = y0 + (y1 - y0) * t * t - math.sin(t * math.pi) * 34.0
            self._canvas.coords(ident, int(x * s), int(y * s))
            if t < 1.0:
                rest.append(item)
        self._falling = rest

    def _canvas_point(self, x: float, y: float) -> Optional[Tuple[float, float]]:
        canvas = self._canvas
        if canvas is None:
            return None
        try:
            if canvas.winfo_ismapped() and canvas.winfo_width() > 1:
                return (x - canvas.winfo_rootx()) / self._scale, (y - canvas.winfo_rooty()) / self._scale
        except tk.TclError:
            return None
        return None

    def update_cursor(self, cursor_x: float, cursor_y: float, now: float) -> Tuple[Optional[str], float]:
        self._animate(now)
        fired, progress = super().update_cursor(cursor_x, cursor_y, now)
        if self.phase != "play" or fired is not None or progress > 0.0:
            return fired, progress
        point = self._canvas_point(cursor_x, cursor_y)
        return None, self.aim(point[0], point[1], now) if point is not None else 0.0

    def aim(self, x: float, y: float, now: float) -> float:
        """Con trỏ ở `(x, y)` trong vườn; trả tiến độ hái quả hiện tại."""
        if self._since_pick <= 0.0:
            self._since_pick = now
        near = next((f for f in self.fruits if math.dist((x, y), (f.x, f.y)) <= f.radius * 1.12), None)
        if near is not self.target:
            if self.target is not None:
                self._slips += 1
                self._sway(self.target, 0.0, now)
            self.target = near
            self._inside_since = now
        if near is None:
            return 0.0
        progress = min(1.0, (now - self._inside_since) / max(0.2, self.pick_hold))
        self._sway(near, progress, now)
        if progress >= 1.0:
            self._pick(near, now)
        return progress

    def _sway(self, fruit: Fruit, progress: float, now: float) -> None:
        """Quả rung nhẹ khi sắp rụng."""
        if self._canvas is not None and fruit.item:
            shift = math.sin(now * 26.0) * 5.0 * progress
            self._canvas.coords(fruit.item, int((fruit.x + shift) * self._scale), int(fruit.y * self._scale))
