"""Màu, chữ và các nút của SENSE.

Mọi hình đều được vẽ bằng NumPy (hàm khoảng cách, có khử răng cưa) rồi đưa vào Tk dưới dạng ảnh,
nên không cần thêm thư viện nào.
"""

from __future__ import annotations

import ctypes
import math
from pathlib import Path
import struct
import sys
import tkinter as tk
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
import zlib

import numpy as np

IS_WINDOWS = sys.platform.startswith("win")

# Giấy màu cắt dán: nền xanh men nhạt, mực xanh rêu đậm, một màu nắng để chỉ "đang chọn".
INK = "#14302a"
MUTED = "#456159"
PAPER = "#e2ede8"
CARD = "#ffffff"
LINE = "#8aa39a"
GREEN = "#1f6b57"
GREEN_DOWN = "#164f40"
CORAL = "#bc3720"
CORAL_DOWN = "#9c2d1a"
SUN = "#f6b93b"
SUN_PALE = "#fce9bd"
WHITE = "#ffffff"

_FONT_FAMILY = "Sense Chu"
_FALLBACK_FAMILY = "Segoe UI"
_fonts_loaded: Optional[bool] = None


def load_fonts() -> bool:
    """Nạp phông chữ đi kèm cho riêng tiến trình này (không cài vào Windows)."""
    global _fonts_loaded
    if _fonts_loaded is not None:
        return _fonts_loaded
    _fonts_loaded = False
    if IS_WINDOWS:
        folder = Path(__file__).resolve().parent / "data" / "fonts"
        try:
            add = ctypes.windll.gdi32.AddFontResourceExW
            count = sum(add(str(p), 0x10, None) for p in sorted(folder.glob("*.ttf")))
            _fonts_loaded = count > 0
        except Exception:
            _fonts_loaded = False
    return _fonts_loaded


def ui_scale(widget: tk.Misc) -> float:
    try:
        return max(1.0, min(2.5, widget.winfo_fpixels("1i") / 96.0))
    except Exception:
        return 1.0


def font(widget: tk.Misc, px: float, bold: bool = False) -> Tuple[str, int, str]:
    """Phông theo số điểm ảnh ở mức 100%, tự nhân theo DPI."""
    family = _FONT_FAMILY if load_fonts() else _FALLBACK_FAMILY
    return (family, -int(round(px * ui_scale(widget))), "bold" if bold else "normal")


def rgb(color: str) -> np.ndarray:
    c = color.lstrip("#")
    return np.array([int(c[i : i + 2], 16) for i in (0, 2, 4)], dtype=np.float32)


def mix(a: str, b: str, t: float) -> str:
    v = rgb(a) * (1.0 - t) + rgb(b) * t
    return "#%02x%02x%02x" % tuple(int(round(float(x))) for x in v)


def contrast(a: str, b: str) -> float:
    """Tỷ lệ tương phản WCAG."""

    def lum(c: str) -> float:
        v = rgb(c) / 255.0
        v = np.where(v <= 0.04045, v / 12.92, ((v + 0.055) / 1.055) ** 2.4)
        return float(0.2126 * v[0] + 0.7152 * v[1] + 0.0722 * v[2])

    x, y = lum(a), lum(b)
    return (max(x, y) + 0.05) / (min(x, y) + 0.05)


class Board:
    """Tờ giấy điểm ảnh: mỗi hình là một hàm khoảng cách, chỉ tính trong khung bao của nó."""

    def __init__(self, width: int, height: int, background: str) -> None:
        self.w = max(1, int(width))
        self.h = max(1, int(height))
        self.a = np.empty((self.h, self.w, 3), dtype=np.float32)
        self.a[:] = rgb(background)

    def _window(self, x0: float, y0: float, x1: float, y1: float) -> Optional[Tuple[Any, ...]]:
        ix0, iy0 = max(0, int(math.floor(x0 - 1.5))), max(0, int(math.floor(y0 - 1.5)))
        ix1, iy1 = min(self.w, int(math.ceil(x1 + 1.5))), min(self.h, int(math.ceil(y1 + 1.5)))
        if ix1 <= ix0 or iy1 <= iy0:
            return None
        xs = np.arange(ix0, ix1, dtype=np.float32)[None, :] + 0.5
        ys = np.arange(iy0, iy1, dtype=np.float32)[:, None] + 0.5
        return self.a[iy0:iy1, ix0:ix1], xs, ys

    @staticmethod
    def _paint(area: np.ndarray, dist: np.ndarray, color: str, alpha: float = 1.0) -> None:
        # Chỉ những điểm nằm trong hình mới phải pha màu.
        hit = dist < 0.5
        cover = np.minimum(0.5 - dist[hit], 1.0)[:, None] * np.float32(alpha)
        old = area[hit]
        area[hit] = old + (rgb(color) - old) * cover

    def ellipse(
        self,
        cx: float,
        cy: float,
        rx: float,
        ry: float,
        color: str,
        turn: float = 0.0,
        alpha: float = 1.0,
        inside: Optional[Tuple[float, float, float]] = None,
    ) -> None:
        """Hình bầu dục; `inside` = (x, y, bán kính) của hình tròn mà nó không được tràn ra ngoài."""
        c, s = math.cos(turn), math.sin(turn)
        bx, by = math.hypot(rx * c, ry * s), math.hypot(rx * s, ry * c)
        x0, y0, x1, y1 = cx - bx, cy - by, cx + bx, cy + by
        if inside is not None:
            ox, oy, r = inside
            x0, y0, x1, y1 = max(x0, ox - r), max(y0, oy - r), min(x1, ox + r), min(y1, oy + r)
        win = self._window(x0, y0, x1, y1) if min(rx, ry) >= 0.2 else None
        if win is None:
            return
        area, xs, ys = win
        dist = ellipse_distance(xs, ys, cx, cy, rx, ry, turn)
        if inside is not None:
            dist = np.maximum(dist, np.sqrt((xs - ox) ** 2 + (ys - oy) ** 2) - r)
        self._paint(area, dist, color, alpha)

    def circle(self, cx: float, cy: float, r: float, color: str, alpha: float = 1.0) -> None:
        win = self._window(cx - r, cy - r, cx + r, cy + r)
        if win is not None:
            area, xs, ys = win
            self._paint(area, np.hypot(xs - cx, ys - cy) - r, color, alpha)

    def ring(self, cx: float, cy: float, r: float, width: float, color: str, sweep: float = 1.0) -> None:
        """Vòng tròn, hoặc cung bắt đầu từ 12 giờ theo chiều kim đồng hồ dài `sweep` vòng."""
        if sweep <= 0.0:
            return
        out = r + width * 0.5
        win = self._window(cx - out, cy - out, cx + out, cy + out)
        if win is None:
            return
        area, xs, ys = win
        dx, dy = xs - cx, ys - cy
        dist = np.abs(np.hypot(dx, dy) - r) - width * 0.5
        if sweep < 1.0:
            angle = np.mod(np.arctan2(dx, -dy), 2.0 * math.pi)
            end = sweep * 2.0 * math.pi
            ex, ey = cx + r * math.sin(end), cy - r * math.cos(end)
            caps = np.minimum(np.hypot(dx, ys - (cy - r)), np.hypot(xs - ex, ys - ey)) - width * 0.5
            dist = np.where(angle <= end, dist, caps)
        self._paint(area, dist, color)

    def round_rect(self, x0: float, y0: float, x1: float, y1: float, r: float, color: str, alpha: float = 1.0) -> None:
        win = self._window(x0, y0, x1, y1)
        if win is None:
            return
        area, xs, ys = win
        r = min(r, (x1 - x0) * 0.5, (y1 - y0) * 0.5)
        qx = np.abs(xs - (x0 + x1) * 0.5) - (x1 - x0) * 0.5 + r
        qy = np.abs(ys - (y0 + y1) * 0.5) - (y1 - y0) * 0.5 + r
        dist = np.hypot(np.maximum(qx, 0.0), np.maximum(qy, 0.0)) + np.minimum(np.maximum(qx, qy), 0.0) - r
        self._paint(area, dist, color, alpha)

    def stroke(self, pts: Sequence[Tuple[float, float]], width: float, color: str, alpha: float = 1.0) -> None:
        """Nét bút đầu tròn đi qua các điểm."""
        if len(pts) < 2:
            return
        half = width * 0.5
        px = [p[0] for p in pts]
        py = [p[1] for p in pts]
        win = self._window(min(px) - half, min(py) - half, max(px) + half, max(py) + half)
        if win is None:
            return
        area, xs, ys = win
        best: Optional[np.ndarray] = None
        for (ax, ay), (bx, by) in zip(pts, pts[1:]):
            vx, vy = bx - ax, by - ay
            t = np.clip(((xs - ax) * vx + (ys - ay) * vy) / max(1e-6, vx * vx + vy * vy), 0.0, 1.0)
            d = np.hypot(xs - ax - t * vx, ys - ay - t * vy)
            best = d if best is None else np.minimum(best, d)
        self._paint(area, best - half, color, alpha)

    def polygon(self, pts: Sequence[Tuple[float, float]], color: str, alpha: float = 1.0) -> None:
        win = self._window(
            min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts)
        )
        if win is not None:
            area, xs, ys = win
            self._paint(area, polygon_distance(xs, ys, pts), color, alpha)

    def sector(
        self, cx: float, cy: float, r_in: float, r_out: float, a0: float, a1: float, gap: float, r: float, color: str
    ) -> None:
        """Miếng quạt bo góc: góc tính bằng độ từ 12 giờ, `gap` là khe hở (điểm ảnh) hai bên."""
        win = self._window(cx - r_out, cy - r_out, cx + r_out, cy + r_out)
        if win is None:
            return
        area, xs, ys = win
        dx, dy = xs - cx, ys - cy
        rho = np.hypot(dx, dy)
        half = math.radians((a1 - a0) * 0.5)
        mid = math.radians((a0 + a1) * 0.5)
        ca, sa = math.cos(mid), math.sin(mid)
        along = dx * sa - dy * ca
        side = np.abs(dx * ca + dy * sa)
        edge = side * math.cos(half) - along * math.sin(half) + gap * 0.5
        q1 = np.maximum(edge, np.maximum(rho - r_out, r_in - rho)) + r
        q2 = np.maximum(rho - r_out, r_in - rho) + r
        q3 = edge + r
        dist = np.where((q2 > 0) & (q3 > 0), np.hypot(np.maximum(q2, 0), np.maximum(q3, 0)), q1) - r
        self._paint(area, dist, color)

    def ppm(self) -> bytes:
        body = np.clip(self.a + 0.5, 0, 255).astype(np.uint8).tobytes()
        return b"P6 %d %d 255\n" % (self.w, self.h) + body

    def photo(self, master: tk.Misc) -> tk.PhotoImage:
        return tk.PhotoImage(master=master, data=self.ppm(), format="PPM")


def ellipse_distance(
    xs: np.ndarray, ys: np.ndarray, cx: float, cy: float, rx: float, ry: float, turn: float = 0.0
) -> np.ndarray:
    dx, dy = xs - cx, ys - cy
    if turn:
        c, s = math.cos(turn), math.sin(turn)
        dx, dy = dx * c + dy * s, dy * c - dx * s
    ux, uy = dx / rx, dy / ry
    k = np.sqrt(ux * ux + uy * uy)
    ux, uy = ux / rx, uy / ry
    g = np.sqrt(ux * ux + uy * uy)
    return np.where(k > 1e-6, k * (k - 1.0) / np.maximum(g, 1e-6), -min(rx, ry))


def polygon_distance(xs: np.ndarray, ys: np.ndarray, pts: Sequence[Tuple[float, float]]) -> np.ndarray:
    shape = np.broadcast(xs, ys).shape
    best = np.full(shape, 1e9, dtype=np.float32)
    inside = np.zeros(shape, dtype=bool)
    n = len(pts)
    for i in range(n):
        (ax, ay), (bx, by) = pts[i], pts[(i + 1) % n]
        vx, vy = bx - ax, by - ay
        t = np.clip(((xs - ax) * vx + (ys - ay) * vy) / max(1e-6, vx * vx + vy * vy), 0.0, 1.0)
        best = np.minimum(best, np.hypot(xs - ax - t * vx, ys - ay - t * vy))
        if ay != by:
            crosses = (ys >= min(ay, by)) & (ys < max(ay, by))
            inside ^= crosses & (xs < ax + (ys - ay) * vx / vy)
    return np.where(inside, -best, best)


def curve(p0: Tuple[float, float], p1: Tuple[float, float], p2: Tuple[float, float], n: int = 8) -> List[Tuple[float, float]]:
    """Đường cong bậc hai chia thành `n` đoạn."""
    out = []
    for i in range(n + 1):
        t = i / n
        u = 1.0 - t
        out.append(
            (u * u * p0[0] + 2 * u * t * p1[0] + t * t * p2[0], u * u * p0[1] + 2 * u * t * p1[1] + t * t * p2[1])
        )
    return out


# (nền, nền khi trỏ, nền khi nhấn, viền, chữ)
KINDS: Dict[str, Tuple[str, str, str, str, str]] = {
    "plain": (CARD, SUN_PALE, SUN, LINE, INK),
    "on": (SUN, mix(SUN, WHITE, 0.25), mix(SUN, INK, 0.12), INK, INK),
    "main": (GREEN, mix(GREEN, INK, 0.3), GREEN_DOWN, GREEN, WHITE),
    "stop": (CORAL, mix(CORAL, INK, 0.2), CORAL_DOWN, CORAL, WHITE),
    "quiet": (PAPER, mix(PAPER, INK, 0.08), mix(PAPER, INK, 0.16), PAPER, INK),
    "key": (CARD, SUN_PALE, SUN, CARD, INK),
    "tone": (SUN_PALE, mix(SUN_PALE, SUN, 0.5), SUN, SUN_PALE, INK),
    "scan": (SUN, SUN, SUN, INK, INK),
    "aim": (SUN_PALE, SUN_PALE, SUN, GREEN, INK),
}


class Nut(tk.Button):
    """Nút bo góc. Đổi kiểu bằng `dress`, màu trỏ, nhấn và viền bàn phím tự lo."""

    _cache: Dict[Tuple[Any, ...], tk.PhotoImage] = {}

    def __init__(
        self,
        parent: tk.Misc,
        text: str,
        command: Optional[Callable[[], Any]],
        width: float,
        height: float = 52,
        kind: str = "plain",
        size: float = 17,
        bold: bool = True,
        ground: str = PAPER,
        radius: float = 14,
        **extra: Any,
    ) -> None:
        self._k = ui_scale(parent)
        self._px = (int(round(width * self._k)), int(round(height * self._k)))
        self._radius = radius * self._k
        self._ground = ground
        self.kind = kind
        self._hot = False
        self._down = False
        self._focus = False
        super().__init__(
            parent,
            text=text,
            command=command,
            compound="center",
            relief="flat",
            overrelief="flat",
            bd=0,
            highlightthickness=0,
            padx=0,
            pady=0,
            width=self._px[0],
            height=self._px[1],
            bg=ground,
            activebackground=ground,
            font=font(parent, size, bold),
            wraplength=max(20, self._px[0] - int(12 * self._k)),
            cursor="hand2" if IS_WINDOWS else "",
            **extra,
        )
        self.bind("<Enter>", lambda _e: self._state(hot=True), add="+")
        self.bind("<Leave>", lambda _e: self._state(hot=False, down=False), add="+")
        self.bind("<ButtonPress-1>", lambda _e: self._state(down=True), add="+")
        self.bind("<ButtonRelease-1>", lambda _e: self._state(down=False), add="+")
        self.bind("<FocusIn>", lambda _e: self._state(focus=True), add="+")
        self.bind("<FocusOut>", lambda _e: self._state(focus=False), add="+")
        self._draw()

    def _state(self, hot: Optional[bool] = None, down: Optional[bool] = None, focus: Optional[bool] = None) -> None:
        if hot is not None:
            self._hot = hot
        if down is not None:
            self._down = down
        if focus is not None:
            self._focus = focus
        self._draw()

    def dress(self, kind: str, text: Optional[str] = None) -> None:
        if text is not None and self.cget("text") != text:
            self.configure(text=text)
        if kind != self.kind:
            self.kind = kind
            self._draw()

    def _draw(self) -> None:
        base, hover, press, line, ink = KINDS[self.kind]
        fill = press if self._down else hover if self._hot else base
        key = (id(self._root()), self._px, self._radius, self._ground, fill, line, self._focus)
        image = Nut._cache.get(key)
        if image is None:
            w, h = self._px
            k = self._k
            board = Board(w, h, self._ground)
            if self._focus:
                board.round_rect(0, 0, w, h, self._radius, INK)
                board.round_rect(3 * k, 3 * k, w - 3 * k, h - 3 * k, self._radius - 3 * k, fill)
            else:
                m = 1.0 * k
                board.round_rect(m, m, w - m, h - m, self._radius, line)
                m += 1.5 * k
                board.round_rect(m, m, w - m, h - m, self._radius - 1.5 * k, fill)
            image = board.photo(self._root())
            Nut._cache[key] = image
        try:
            self.configure(image=image, fg=ink, activeforeground=ink, disabledforeground=mix(ink, self._ground, 0.45))
        except tk.TclError:
            pass

    @classmethod
    def forget(cls, root: tk.Misc) -> None:
        """Bỏ ảnh của cửa sổ gốc sắp đóng."""
        for key in [k for k in cls._cache if k[0] == id(root)]:
            cls._cache.pop(key, None)


class CongTac(tk.Checkbutton):
    """Công tắc gạt có nhãn; `variable` và `command` như Checkbutton thường."""

    def __init__(
        self,
        parent: tk.Misc,
        text: str,
        variable: tk.BooleanVar,
        command: Optional[Callable[[], Any]] = None,
        ground: str = PAPER,
        size: float = 16,
        wrap: float = 340,
    ) -> None:
        k = ui_scale(parent)
        self._pics = [self._pic(parent, on, k, ground, focus) for focus in (False, True) for on in (False, True)]
        super().__init__(
            parent,
            text="  " + text,
            variable=variable,
            command=command,
            indicatoron=False,
            image=self._pics[0],
            selectimage=self._pics[1],
            compound="left",
            relief="flat",
            offrelief="flat",
            overrelief="flat",
            bd=0,
            highlightthickness=0,
            padx=0,
            pady=int(4 * k),
            anchor="w",
            justify="left",
            wraplength=int(wrap * k),
            fg=INK,
            bg=ground,
            selectcolor=ground,
            activebackground=ground,
            activeforeground=INK,
            font=font(parent, size),
            cursor="hand2" if IS_WINDOWS else "",
        )
        self.bind("<FocusIn>", lambda _e: self._ring(True), add="+")
        self.bind("<FocusOut>", lambda _e: self._ring(False), add="+")

    def _ring(self, on: bool) -> None:
        i = 2 if on else 0
        try:
            self.configure(image=self._pics[i], selectimage=self._pics[i + 1])
        except tk.TclError:
            pass

    @staticmethod
    def _pic(master: tk.Misc, on: bool, k: float, ground: str, focus: bool) -> tk.PhotoImage:
        w, h = 56 * k, 34 * k
        b = Board(int(w), int(h), ground)
        w, h = b.w, b.h
        if focus:
            b.round_rect(0, 0, w, h, h / 2, INK)
            b.round_rect(2 * k, 2 * k, w - 2 * k, h - 2 * k, h / 2, ground)
        m = 4 * k
        b.round_rect(m, m, w - m, h - m, h / 2, GREEN if on else LINE)
        if not on:
            b.round_rect(m + 1.5 * k, m + 1.5 * k, w - m - 1.5 * k, h - m - 1.5 * k, h / 2, CARD)
        r = h / 2 - m - 4 * k
        b.circle(w - h / 2 if on else h / 2, h / 2, r, WHITE if on else MUTED)
        return b.photo(master)


def png(rgba: np.ndarray) -> bytes:
    """Mã hóa mảng RGBA thành PNG (Tk đọc được độ trong suốt của PNG)."""
    h, w = rgba.shape[:2]

    def chunk(tag: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + tag + body + struct.pack(">I", zlib.crc32(tag + body))

    rows = np.zeros((h, w * 4 + 1), dtype=np.uint8)
    rows[:, 1:] = rgba.reshape(h, w * 4)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(rows.tobytes(), 6))
        + chunk(b"IEND", b"")
    )


def sprite(master: tk.Misc, width: int, height: int, paint: Callable[[Board], None]) -> tk.PhotoImage:
    """Hình rời có nền trong suốt: vẽ một lần trên nền đen, một lần trên nền trắng rồi suy ra độ phủ."""
    dark, light = Board(width, height, "#000000"), Board(width, height, "#ffffff")
    paint(dark)
    paint(light)
    cover = np.clip(1.0 - (light.a - dark.a).mean(axis=2) / 255.0, 0.0, 1.0)
    color = dark.a / np.maximum(cover, 1e-3)[..., None]
    rgba = np.dstack([np.clip(color, 0, 255), cover * 255.0])
    return tk.PhotoImage(master=master, data=png((rgba + 0.5).astype(np.uint8)), format="PNG")


def seconds(value: float, digits: int = 2) -> str:
    """Số giây viết theo kiểu Việt Nam: 0,95 hoặc 1,2."""
    text = f"{value:.{digits}f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text.replace(".", ",")


def round_corners(hwnd: int) -> None:
    """Bo góc cửa sổ không viền trên Windows 11 (bản cũ hơn thì giữ góc vuông)."""
    if not IS_WINDOWS or not hwnd:
        return
    try:
        value = ctypes.c_int(2)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(ctypes.c_void_p(hwnd), 33, ctypes.byref(value), 4)
    except Exception:
        pass
