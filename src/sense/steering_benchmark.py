"""Đo & Phân tích Thực nghiệm Steering Law (Accot & Zhai, CHI 1997) cho đường hầm điều hướng / kéo thanh trượt.

Mô hình chuẩn Accot-Zhai cho đường hầm tuyến tính dài `A` px, rộng `W` px:
    ID_steer = A / W
    MT = a + b · (A / W)
    IP_steer = 1 / b  (Index of Performance, đơn vị: s^-1)
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
import math
from pathlib import Path
import time
import tkinter as tk
from typing import Dict, List, Optional, Sequence, Tuple

from .look import CARD, GREEN, INK, LINE, PAPER, SUN, font


@dataclass
class SteeringTrial:
    trial_index: int
    length_px: float
    width_px: float
    id_steer: float
    movement_time_sec: float
    out_of_bounds_count: int = 0
    mean_abs_offset_px: float = 0.0
    condition: str = "default"
    participant: str = "P01"
    session: int = 1


@dataclass
class SteeringRegression:
    condition: str
    n_trials: int
    mean_mt_sec: float
    mean_id_steer: float
    intercept_a: float
    slope_b: float
    r_squared: float
    ip_per_sec: float
    out_of_bounds_rate: float
    mean_abs_offset_px: float


def compute_steering_id(length_px: float, width_px: float) -> float:
    return float(length_px) / max(1.0, float(width_px))


def compute_steering_regression(
    trials: Sequence[SteeringTrial],
    condition: str = "",
) -> SteeringRegression:
    """Tính hồi quy tuyến tính Accot-Zhai MT = a + b·(A/W), R² và IP = 1/b."""
    label = condition or (trials[0].condition if trials else "default")
    if not trials:
        return SteeringRegression(label, 0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
    n = len(trials)
    xs = [float(t.id_steer) for t in trials]
    ys = [float(t.movement_time_sec) for t in trials]
    mx = sum(xs) / n
    my = sum(ys) / n
    ss_xx = sum((x - mx) ** 2 for x in xs)
    ss_yy = sum((y - my) ** 2 for y in ys)
    ss_xy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    if ss_xx <= 1e-12:
        a, b, r2 = my, 0.0, 0.0
    else:
        b = ss_xy / ss_xx
        a = my - b * mx
        if ss_yy <= 1e-12:
            r2 = 0.0
        else:
            ss_res = sum((y - (a + b * x)) ** 2 for x, y in zip(xs, ys))
            r2 = max(0.0, min(1.0, 1.0 - ss_res / ss_yy))
    ip = (1.0 / b) if b > 1e-6 else 0.0
    oob_rate = sum(1 for t in trials if t.out_of_bounds_count > 0) / float(n)
    mean_off = sum(float(t.mean_abs_offset_px) for t in trials) / float(n)
    return SteeringRegression(
        condition=label,
        n_trials=n,
        mean_mt_sec=round(my, 4),
        mean_id_steer=round(mx, 3),
        intercept_a=round(a, 4),
        slope_b=round(b, 4),
        r_squared=round(r2, 4),
        ip_per_sec=round(ip, 3),
        out_of_bounds_rate=round(oob_rate, 4),
        mean_abs_offset_px=round(mean_off, 2),
    )


def save_steering_csv(trials: Sequence[SteeringTrial], path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(
            [
                "trial",
                "condition",
                "participant",
                "session",
                "length_px",
                "width_px",
                "id_steer",
                "movement_time_sec",
                "out_of_bounds_count",
                "mean_abs_offset_px",
            ]
        )
        for t in trials:
            w.writerow(
                [
                    t.trial_index,
                    t.condition,
                    t.participant,
                    t.session,
                    round(t.length_px, 2),
                    round(t.width_px, 2),
                    round(t.id_steer, 4),
                    round(t.movement_time_sec, 4),
                    int(t.out_of_bounds_count),
                    round(t.mean_abs_offset_px, 2),
                ]
            )
    return path


def load_steering_csv(path: Path, default_condition: Optional[str] = None) -> List[SteeringTrial]:
    fallback = default_condition or path.stem
    out: List[SteeringTrial] = []
    required = {"length_px", "width_px", "movement_time_sec"}
    with path.open("r", newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        if not reader.fieldnames or not required.issubset(set(reader.fieldnames)):
            raise ValueError(f"Steering CSV thiếu cột bắt buộc {sorted(required)}: {path}")
        for row in reader:
            try:
                length = float(row["length_px"])
                width = float(row["width_px"])
                mt = float(row["movement_time_sec"])
                id_s = float(row.get("id_steer") or compute_steering_id(length, width))
                oob = max(0, int(float(row.get("out_of_bounds_count") or 0)))
                off = max(0.0, float(row.get("mean_abs_offset_px") or 0.0))
                sess = max(1, int(float(row.get("session") or 1)))
            except (TypeError, ValueError, OverflowError):
                continue
            if not all(math.isfinite(v) for v in (length, width, mt, id_s, off)):
                continue
            if length <= 0.0 or width <= 0.0 or mt <= 0.0:
                continue
            out.append(
                SteeringTrial(
                    trial_index=int(float(row.get("trial") or (len(out) + 1))),
                    length_px=length,
                    width_px=width,
                    id_steer=id_s,
                    movement_time_sec=mt,
                    out_of_bounds_count=oob,
                    mean_abs_offset_px=off,
                    condition=(row.get("condition") or fallback).strip() or fallback,
                    participant=(row.get("participant") or "P01").strip() or "P01",
                    session=sess,
                )
            )
    return out


def generate_steering_markdown_report(
    grouped: Dict[str, Sequence[SteeringTrial]],
    output_md: Optional[Path] = None,
) -> str:
    lines = [
        "# Báo cáo đo Steering Law (Accot & Zhai, CHI 1997)",
        "",
        "| Cấu hình | N | MT TB (s) | ID TB (A/W) | Hồi quy `MT = a + b·(A/W)` | IP (s⁻¹) | R² | Tỷ lệ chạm biên | Lệch trục TB (px) |",
        "| :--- | ---: | ---: | ---: | :--- | ---: | ---: | ---: | ---: |",
    ]
    for cond, items in grouped.items():
        if not items:
            continue
        reg = compute_steering_regression(items, condition=cond)
        safe_c = str(cond).replace("|", r"\|")
        lines.append(
            f"| {safe_c} | {reg.n_trials} | {reg.mean_mt_sec:.3f} | {reg.mean_id_steer:.2f} | "
            f"`MT = {reg.intercept_a:+.3f} + {reg.slope_b:.3f}·ID` | **{reg.ip_per_sec:.3f}** | "
            f"{reg.r_squared:.3f} | {reg.out_of_bounds_rate * 100:.1f}% | {reg.mean_abs_offset_px:.2f} |"
        )
    text = "\n".join(lines) + "\n"
    if output_md is not None:
        output_md.parent.mkdir(parents=True, exist_ok=True)
        output_md.write_text(text, encoding="utf-8")
    return text


class SteeringBenchmarkApp:
    """Ứng dụng đo Steering Law (Accot-Zhai 1997) với 4 mức đường hầm ngang."""

    DEFAULT_TUNNELS: List[Tuple[float, float]] = [
        (360.0, 72.0),
        (420.0, 56.0),
        (480.0, 44.0),
        (520.0, 34.0),
    ]

    def __init__(
        self,
        output_csv: Path,
        *,
        condition: str = "sense_adaptive",
        participant: str = "P01",
        session: int = 1,
        repeats_per_level: int = 3,
    ) -> None:
        self.output_csv = output_csv
        self.condition = condition
        self.participant = participant
        self.session = max(1, int(session))
        self.tasks: List[Tuple[float, float]] = [
            spec for spec in self.DEFAULT_TUNNELS for _ in range(max(1, int(repeats_per_level)))
        ]
        self.idx = 0
        self.trials: List[SteeringTrial] = []
        self._active = False
        self._start_ts = 0.0
        self._oob_count = 0
        self._was_oob = False
        self._offsets: List[float] = []

        self.root = tk.Tk()
        self.root.title(f"Bài đo Steering Law: {condition}, {participant}")
        self.root.configure(bg=PAPER)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

        self.lbl = tk.Label(
            self.root,
            text="Đưa con trỏ vào vạch xanh bên trái, rồi đi trong ống tới vạch vàng bên phải.",
            fg=INK,
            bg=PAPER,
            font=font(self.root, 17, True),
            pady=8,
            wraplength=700,
        )
        self.lbl.pack()
        self.canvas = tk.Canvas(self.root, width=760, height=340, bg=CARD, highlightthickness=0)
        self.canvas.pack(padx=12, pady=(0, 12))
        self.canvas.bind("<Motion>", self._on_motion)
        self._draw_tunnel()

    def _tunnel_rect(self) -> Tuple[float, float, float, float]:
        length, width = self.tasks[self.idx]
        x0 = (760.0 - length) * 0.5
        y0 = (340.0 - width) * 0.5
        return x0, y0, x0 + length, y0 + width

    def _draw_tunnel(self) -> None:
        self.canvas.delete("all")
        if self.idx >= len(self.tasks):
            save_steering_csv(self.trials, self.output_csv)
            reg = compute_steering_regression(self.trials, condition=self.condition)
            self.lbl.configure(
                text=f"Xong rồi. IP={reg.ip_per_sec:.3f}/s, R²={reg.r_squared:.3f}, ra ngoài ống {reg.out_of_bounds_rate*100:.1f}%.",
                fg=GREEN,
            )
            return
        if self.idx == 0:
            self._draw_tube()
            return
        length, width = self.tasks[self.idx]
        id_s = compute_steering_id(length, width)
        self.lbl.configure(
            text=f"{self.condition}, {self.participant}. Lượt {self.idx + 1}/{len(self.tasks)} (A={length:.0f}, W={width:.0f}, ID={id_s:.2f})",
            fg=INK,
        )
        self._draw_tube()

    def _draw_tube(self) -> None:
        x0, y0, x1, y1 = self._tunnel_rect()
        self.canvas.create_rectangle(x0, y0, x1, y1, fill=PAPER, outline=INK, width=2)
        self.canvas.create_line(x0, (y0 + y1) * 0.5, x1, (y0 + y1) * 0.5, fill=LINE, dash=(4, 4))
        self.canvas.create_rectangle(x0 - 12, y0, x0, y1, fill=GREEN, outline="")
        self.canvas.create_rectangle(x1, y0, x1 + 12, y1, fill=SUN, outline="")

    def _on_motion(self, event: tk.Event) -> None:  # type: ignore[type-arg]
        if self.idx >= len(self.tasks):
            return
        x, y = float(event.x), float(event.y)
        x0, y0, x1, y1 = self._tunnel_rect()
        cy = (y0 + y1) * 0.5
        if not self._active:
            if (x0 - 14) <= x <= (x0 + 4) and y0 <= y <= y1:
                self._active = True
                self._start_ts = time.perf_counter()
                self._oob_count = 0
                self._was_oob = False
                self._offsets = []
            return
        is_oob = (y < y0) or (y > y1)
        if is_oob and not self._was_oob:
            self._oob_count += 1
        self._was_oob = is_oob
        self._offsets.append(abs(y - cy))
        if x >= x1:
            mt = max(0.05, time.perf_counter() - self._start_ts)
            length, width = self.tasks[self.idx]
            mean_off = sum(self._offsets) / max(1, len(self._offsets))
            self.trials.append(
                SteeringTrial(
                    trial_index=len(self.trials) + 1,
                    length_px=length,
                    width_px=width,
                    id_steer=round(compute_steering_id(length, width), 4),
                    movement_time_sec=round(mt, 4),
                    out_of_bounds_count=self._oob_count,
                    mean_abs_offset_px=round(mean_off, 2),
                    condition=self.condition,
                    participant=self.participant,
                    session=self.session,
                )
            )
            self._active = False
            self.idx += 1
            save_steering_csv(self.trials, self.output_csv)
            self._draw_tunnel()

    def _on_close(self) -> None:
        if self.trials:
            try:
                save_steering_csv(self.trials, self.output_csv)
            except OSError:
                pass
        try:
            self.root.destroy()
        except tk.TclError:
            pass

    def run(self) -> None:
        self.root.mainloop()
