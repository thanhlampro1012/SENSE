"""Chiếc gương: một chân dung cắt giấy quay đầu, chớp mắt và há miệng theo người dùng.

Nhìn vào gương là biết máy có đang thấy mình không, mắt có được nhận không và sắp nhấp hay chưa,
thay cho những con số góc quay và độ mở mắt.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import math
import tkinter as tk
from typing import List, Optional, Tuple

import numpy as np

from .look import CORAL, GREEN, INK, LINE, PAPER, SUN, WHITE, Board, curve, ellipse_distance, mix, ui_scale

HAIR = "#1c4a3e"
GREY = "#7d8f88"
SKIN = "#fffdf8"
SHADE = "#f3d9c4"

# Kiểu chân dung: (tên, kiểu tóc, màu tóc, màu áo). Bấm vào gương để đổi.
STYLES: Tuple[Tuple[str, str, str, str], ...] = (
    ("Tóc ngang vai", "bob", HAIR, CORAL),
    ("Tóc ngắn", "short", HAIR, "#2f5f8a"),
    ("Tóc búi", "bun", HAIR, "#2f5f8a"),
    ("Tóc bạc", "short", GREY, GREEN),
    ("Tóc bạc búi", "bun", GREY, CORAL),
    ("Không tóc", "bald", GREY, CORAL),
)


@dataclass
class Look:
    """Tư thế cần vẽ. Góc tính bằng độ, mắt và miệng từ 0 (nhắm) đến 1 (mở)."""

    seen: float = 1.0
    turn: float = 0.0
    nod: float = 0.0
    tilt: float = 0.0
    left_eye: float = 1.0
    right_eye: float = 1.0
    mouth: float = 0.0
    dwell: float = 0.0
    resting: bool = False
    flash: float = 0.0
    style: int = 0

    def key(self) -> Tuple[int, ...]:
        """Hai tư thế cùng khóa thì khung hình giống nhau, khỏi vẽ lại."""
        return (
            int(self.seen * 12),
            int(self.turn * 1.6),
            int(self.nod * 1.6),
            int(self.tilt * 1.6),
            int(self.left_eye * 8),
            int(self.right_eye * 8),
            int(self.mouth * 10),
            int(self.dwell * 60),
            int(self.resting),
            int(self.flash * 10),
            self.style,
        )


def eye_openness(ear: float, threshold: float) -> float:
    """Độ mở mắt 0..1: dưới ngưỡng nhấp thì coi như nhắm hẳn."""
    if not math.isfinite(ear) or threshold <= 0.0:
        return 1.0
    return max(0.0, min(1.0, (ear - threshold * 0.92) / (threshold * 0.42)))


@lru_cache(maxsize=24)
def _plate(size: int, wall: str, rim_color: str, ground: str) -> np.ndarray:
    """Phần đứng yên của gương: mặt gương và vành."""
    b = Board(size, size, ground)
    c, rim, r = _geometry(size)
    b.circle(c, c, r, wall)
    b.ring(c, c, r, rim, rim_color)
    return b.a


@lru_cache(maxsize=4)
def _rim_field(size: int) -> Tuple[np.ndarray, np.ndarray]:
    """Khoảng cách tới vành và góc từ 12 giờ của từng điểm ảnh."""
    c, rim, r = _geometry(size)
    ys, xs = np.ogrid[0:size, 0:size]
    dx, dy = (xs + 0.5 - c).astype(np.float32), (ys + 0.5 - c).astype(np.float32)
    return np.abs(np.hypot(dx, dy) - r) - rim * 0.5, np.mod(np.arctan2(dx, -dy), 2 * math.pi)


def _geometry(size: int) -> Tuple[float, float, float]:
    rim = size * 0.045
    return size * 0.5, rim, size * 0.5 - rim * 0.5 - 1.0


def draw_mirror(size: int, look: Look, ground: str = PAPER) -> Board:
    """Vẽ gương vào hình vuông `size` điểm ảnh."""
    c, rim, r = _geometry(size)
    wall = SUN if not look.resting else mix(SUN, PAPER, 0.72)
    if look.seen < 1.0:
        wall = mix(mix(GREEN, PAPER, 0.8), wall, round(max(0.0, look.seen) * 8) / 8)
    b = Board(1, 1, ground)
    b.w = b.h = size
    b.a = _plate(size, wall, GREEN if look.seen > 0.5 and not look.resting else LINE, ground).copy()
    if look.seen > 0.02:
        _portrait(b, c, r, rim, look)
    if look.dwell > 0.01 or look.flash > 0.0:
        dist, angle = _rim_field(size)
        if look.flash <= 0.0:
            dist = np.where(angle <= look.dwell * 2.0 * math.pi, dist, 9.0)
        b._paint(b.a, dist, CORAL)
    # Một vệt sáng trên mặt gương.
    a0 = math.radians(-58)
    shine = [
        (c + (r - rim * 1.9) * math.sin(a0 + i * 0.09), c - (r - rim * 1.9) * math.cos(a0 + i * 0.09)) for i in range(6)
    ]
    b.stroke(shine, max(2.0, size * 0.016), WHITE, 0.75)
    return b


def _portrait(b: Board, c: float, r: float, rim: float, look: Look) -> None:
    seen = max(0.0, min(1.0, look.seen))
    _, cut, hair, shirt = STYLES[look.style % len(STYLES)]
    room = (c, c, r - rim * 0.5 + 0.5)
    yaw = math.radians(max(-27.0, min(27.0, look.turn)))
    pitch = math.radians(max(-22.0, min(22.0, look.nod)))
    roll = math.radians(max(-30.0, min(30.0, look.tilt)))
    cr, sr = math.cos(roll), math.sin(roll)
    rx, ry = r * 0.43, r * 0.55
    # Khi chưa thấy mặt, chân dung thụt xuống dưới khung.
    drop = (1.0 - seen) * r * 1.7
    hx = c + math.sin(yaw) * r * 0.13
    hy = c - r * 0.06 + math.sin(pitch) * r * 0.08 + drop
    neck = (c, c + r * 0.62 + drop)

    def at(x: float, y: float) -> Tuple[float, float]:
        """Điểm trong hệ của đầu -> điểm ảnh, xoay quanh cổ khi nghiêng đầu."""
        px, py = hx + x - neck[0], hy + y - neck[1]
        return neck[0] + px * cr - py * sr, neck[1] + px * sr + py * cr

    def on_face(u: float, v: float) -> Tuple[float, float]:
        """Vị trí trên mặt (độ sang ngang, độ xuống dưới) khi đầu đã quay."""
        uu, vv = math.radians(u) + yaw, math.radians(v) + pitch
        return at(math.sin(uu) * rx * math.cos(vv * 0.5), math.sin(vv) * ry)

    pen = max(2.0, r * 0.038)
    k = -math.sin(yaw)

    # Tóc phía sau, vai áo, cổ.
    if cut == "bob":
        b.ellipse(*at(k * rx * 0.22, -ry * 0.02), rx * 1.3, ry * 1.12, hair, roll, inside=room)
        b.ellipse(*at(k * rx * 0.3, ry * 0.62), rx * 1.16, ry * 0.52, hair, roll, inside=room)
    elif cut == "bun":
        b.ellipse(*at(k * rx * 0.55, -ry * 1.12), rx * 0.42, ry * 0.3, hair, roll, inside=room)
        b.ellipse(*at(k * rx * 0.16, -ry * 0.14), rx * 1.13, ry * 1.0, hair, roll, inside=room)
    elif cut == "short":
        b.ellipse(*at(k * rx * 0.14, -ry * 0.2), rx * 1.12, ry * 0.94, hair, roll, inside=room)
    b.ellipse(c, c + r * 1.22 + drop, r * 0.86, r * 0.54, shirt, inside=room)
    if drop < r * 0.4:
        b.round_rect(c - rx * 0.36, c + r * 0.3 + drop, c + rx * 0.36, c + r * 0.86 + drop, rx * 0.34, SHADE)
    if cut != "bob":
        for side in (-1, 1):
            b.ellipse(*at(side * rx * 0.99 + k * rx * 0.12, ry * 0.06), rx * 0.15, ry * 0.17, SHADE, roll, inside=room)
    collar = curve((c - rx * 0.62, c + r * 0.72 + drop), (c, c + r * 1.04 + drop), (c + rx * 0.62, c + r * 0.72 + drop))
    if drop < r * 0.1:
        b.stroke(collar, pen * 1.5, WHITE)

    # Khuôn mặt.
    fx, fy = at(0.0, 0.0)
    b.ellipse(fx, fy, rx, ry, SKIN, roll, inside=room)
    blush = [on_face(-34, 22), on_face(34, 22)]
    for (px, py), side in zip(blush, (-1, 1)):
        if py > c + r * 0.8:
            continue
        w = max(0.25, math.cos(math.radians(34) * side + yaw))
        b.ellipse(px, py, rx * 0.17 * w, rx * 0.11, SHADE, roll, 0.85)

    if cut == "bob":
        _fringe(b, fx, fy, rx, ry, roll, yaw, pitch, hair, room, (-0.22, 0.70, 0.40, 0.62))
    elif cut == "bun":
        _fringe(b, fx, fy, rx, ry, roll, yaw, pitch, hair, room, (0.0, 0.72, 0.34, 0.34))
    elif cut == "short":
        _fringe(b, fx, fy, rx, ry, roll, yaw, pitch, hair, room, (0.35, 0.60, 0.26, 0.10))
    if drop > r * 0.55:
        return

    # Mắt, mày.
    for side, opened in ((-1, look.left_eye), (1, look.right_eye)):
        if look.resting:
            opened = 0.0
        ex, ey = on_face(26 * side, -3)
        w = rx * 0.25 * max(0.35, math.cos(math.radians(26) * side + yaw))
        h = rx * 0.19 * opened
        left, right = (ex - w * cr, ey - w * sr), (ex + w * cr, ey + w * sr)
        up = (ex + h * 2.0 * sr, ey - h * 2.0 * cr)
        low = (ex - h * 1.5 * sr, ey + h * 1.5 * cr)
        if opened > 0.12:
            lid, under = curve(left, up, right, 7), curve(right, low, left, 7)
            iris = min(h * 0.98, rx * 0.135)
            gx = ex + math.sin(yaw) * w * 0.42
            gy = ey + math.sin(pitch) * h * 0.4
            b.ellipse(gx, gy, iris, iris, INK)
            b.circle(gx + iris * 0.32, gy - iris * 0.36, iris * 0.28, WHITE)
            b.stroke(lid, pen, INK)
            b.stroke(under, pen * 0.55, INK, 0.7)
        else:
            sag = rx * 0.11
            b.stroke(curve(left, (ex - sag * sr, ey + sag * cr), right, 7), pen, INK)
        lift = 1.0 + 0.10 * opened
        bx, by = on_face(26 * side, -24 * lift)
        bw = w * 1.18
        b.stroke(
            curve((bx - bw * cr, by - bw * sr), (bx + rx * 0.14 * sr, by - rx * 0.14 * cr), (bx + bw * cr, by + bw * sr), 6),
            pen * 1.15,
            hair,
        )

    # Mũi: một nét, cánh mũi quay về phía đang nhìn.
    way = 1.0 if yaw >= 0 else -1.0
    b.stroke(
        curve(on_face(3 * way, -8), on_face(13 * way, 12), on_face(9 * way, 17), 6)
        + curve(on_face(9 * way, 17), on_face(3 * way, 21), on_face(-3 * way, 18), 4)[1:],
        pen * 0.8,
        INK,
    )

    # Miệng.
    mx, my = on_face(0, 35)
    ml, mr = on_face(-16, 33), on_face(16, 33)
    gape = look.mouth * ry * 0.26
    if gape > r * 0.02:
        top = curve(ml, (mx + gape * 0.5 * sr, my - gape * 0.5 * cr), mr, 7)
        b.polygon(top + curve(mr, (mx - gape * 2.1 * sr, my + gape * 2.1 * cr), ml, 7)[1:-1], CORAL)
        b.stroke(top, pen * 0.8, INK)
    else:
        smile = ry * 0.09
        b.stroke(curve(ml, (mx - smile * sr, my + smile * cr), mr, 7), pen * 1.1, CORAL)


def _fringe(
    b: Board,
    fx: float,
    fy: float,
    rx: float,
    ry: float,
    roll: float,
    yaw: float,
    pitch: float,
    color: str,
    room: Tuple[float, float, float],
    shape: Tuple[float, float, float, float],
) -> None:
    """Mái tóc: phần đầu nằm trên đường chân tóc. `shape` = (đường rẽ, độ cao, độ rủ phải, độ rủ trái)."""
    at, high, right, left = shape
    big = ry * 1.1
    ox, oy, r = room
    win = b._window(max(fx - big, ox - r), max(fy - big, oy - r), min(fx + big, ox + r), min(fy + ry * 0.4, oy + r))
    if win is None:
        return
    area, xs, ys = win
    dx, dy = xs - fx, ys - fy
    cr, sr = math.cos(roll), math.sin(roll)
    lx, ly = dx * cr + dy * sr, dy * cr - dx * sr
    head = ellipse_distance(xs, ys, fx, fy, rx * 1.05, ry * 1.04, roll)
    part = rx * (at + math.sin(yaw) * 0.9)
    line = -ry * high + math.sin(pitch) * ry * 0.75
    t = (lx - part) / rx
    away = np.abs(t)
    hairline = line + ry * away * np.sqrt(away) * np.where(t > 0, np.float32(right), np.float32(left))
    dist = np.maximum(head, (ly - hairline) * 0.85)
    b._paint(area, np.maximum(dist, np.sqrt((xs - ox) ** 2 + (ys - oy) ** 2) - r), color)


class Mirror(tk.Label):
    """Chiếc gương trong cửa sổ: nhận tư thế, tự làm mượt và chỉ vẽ lại khi có gì đổi."""

    def __init__(self, parent: tk.Misc, size: float = 210, ground: str = PAPER) -> None:
        self._size = int(round(size * ui_scale(parent)))
        self._ground = ground
        self._now = Look(seen=0.0)
        self._goal = Look(seen=0.0)
        self._key: Optional[Tuple[int, ...]] = None
        self._photo = tk.PhotoImage(master=parent, width=self._size, height=self._size)
        super().__init__(parent, image=self._photo, bg=ground, bd=0, highlightthickness=0)
        self.redraw()

    @property
    def look(self) -> Look:
        return self._now

    def aim(self, goal: Look) -> None:
        self._goal = goal

    def click(self) -> None:
        self._now.flash = 1.0

    def step(self, dt: float) -> bool:
        """Tiến một bước về tư thế cần đến; trả `True` nếu có vẽ lại."""
        n, g = self._now, self._goal
        soft = 1.0 - math.exp(-max(0.0, dt) * 14.0)
        quick = 1.0 - math.exp(-max(0.0, dt) * 34.0)
        for name in ("turn", "nod", "tilt", "seen", "mouth"):
            v = getattr(n, name)
            setattr(n, name, v + (getattr(g, name) - v) * soft)
        for name in ("left_eye", "right_eye"):
            v = getattr(n, name)
            setattr(n, name, v + (getattr(g, name) - v) * quick)
        n.dwell = g.dwell
        n.resting = g.resting
        n.style = g.style
        n.flash = max(0.0, n.flash - dt * 4.0)
        return self.redraw()

    def redraw(self) -> bool:
        key = self._now.key()
        if key == self._key:
            return False
        self._key = key
        try:
            self._photo.configure(data=draw_mirror(self._size, self._now, self._ground).ppm(), format="PPM")
        except tk.TclError:
            return False
        return True


def sample_looks() -> List[Tuple[str, Look]]:
    """Vài tư thế để xem hình và kiểm thử."""
    return [
        ("nhin_thang", Look()),
        ("quay_phai", Look(turn=26, nod=-4, dwell=0.6)),
        ("quay_trai", Look(turn=-28, nod=10, tilt=-8)),
        ("nhay_mat", Look(turn=8, left_eye=0.0)),
        ("ha_mieng", Look(nod=-14, mouth=1.0)),
        ("nghieng", Look(tilt=18, turn=-6)),
        ("nghi", Look(resting=True, nod=8)),
        ("vang", Look(seen=0.0)),
        ("tro_lai", Look(seen=0.62)),
        ("ngan", Look(style=1, turn=20)),
        ("bui", Look(style=2, turn=-14, tilt=5)),
        ("bac", Look(style=3)),
        ("bac_bui", Look(style=4, turn=12)),
        ("khong_toc", Look(style=5, turn=-20, nod=-8)),
    ]
