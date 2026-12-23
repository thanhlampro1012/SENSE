"""Giám sát sức khỏe công thái học cổ & mắt (Ergonomic & Dry-Eye Wellness Telemetry — 0 chi phí ML thêm).

Khai thác trực tiếp dòng 6-DOF (pitch/roll/tz_mm) và EAR có sẵn để:
- Đo tần suất chớp mắt tự nhiên (blinks/min), cảnh báo khô mắt khi < ngưỡng (mặc định 6 lần/phút).
- Theo dõi thời gian cúi/nghiêng cổ quá ngưỡng (|pitch| > 18°, |roll| > 15°) và ngồi quá gần (< 380 mm).
- Nhắc nghỉ mắt theo quy tắc 20-20-20 không cướp focus và hỗ trợ xuất báo cáo phiên JSON/CSV cho NCKH.
"""

from __future__ import annotations

from collections import deque
import csv
from dataclasses import dataclass
import json
import math
from pathlib import Path
from typing import Any, Deque, Dict, Optional


def _minutes(sec: float) -> str:
    minutes = int(sec // 60)
    if minutes < 1:
        return "chưa tới một phút"
    return f"{minutes} phút" if minutes < 60 else f"{minutes // 60} giờ {minutes % 60} phút"


@dataclass
class WellnessSnapshot:
    session_duration_sec: float
    blinks_per_min: float
    total_blinks: int
    dry_eye_warning: bool
    neck_strain_sec: float
    neck_strain_warning: bool
    too_close_sec: float
    too_close_warning: bool
    break_due: bool
    summary_vi: str


class ErgonomicWellnessMonitor:
    """Theo dõi sức khỏe mắt & tư thế cổ nhẹ theo thời gian thực."""

    def __init__(
        self,
        *,
        enabled: bool = True,
        break_interval_min: float = 20.0,
        low_blink_bpm: float = 6.0,
        neck_pitch_limit_deg: float = 18.0,
        neck_roll_limit_deg: float = 15.0,
        min_distance_mm: float = 380.0,
    ) -> None:
        self.enabled = bool(enabled)
        self.break_interval_sec = max(120.0, float(break_interval_min) * 60.0)
        self.low_blink_bpm = max(1.0, float(low_blink_bpm))
        self.neck_pitch_limit_deg = max(8.0, float(neck_pitch_limit_deg))
        self.neck_roll_limit_deg = max(8.0, float(neck_roll_limit_deg))
        self.min_distance_mm = max(220.0, float(min_distance_mm))

        self._start_ts: Optional[float] = None
        self._last_ts: Optional[float] = None
        self._last_break_ts: Optional[float] = None
        self._active_face_sec: float = 0.0
        self._away_streak_sec: float = 0.0
        self._blink_timestamps: Deque[float] = deque()
        self._total_blinks: int = 0
        self._eyes_were_closed: bool = False
        self._neck_strain_total_sec: float = 0.0
        self._neck_strain_streak_sec: float = 0.0
        self._too_close_total_sec: float = 0.0
        self._too_close_streak_sec: float = 0.0
        self._last_snapshot = WellnessSnapshot(0.0, 0.0, 0, False, 0.0, False, 0.0, False, False, "Sức khỏe: Đang theo dõi")

    def reset(self, now: Optional[float] = None) -> None:
        self._start_ts = float(now) if now is not None else None
        self._last_ts = self._start_ts
        self._last_break_ts = self._start_ts
        self._active_face_sec = 0.0
        self._away_streak_sec = 0.0
        self._blink_timestamps.clear()
        self._total_blinks = 0
        self._eyes_were_closed = False
        self._neck_strain_total_sec = 0.0
        self._neck_strain_streak_sec = 0.0
        self._too_close_total_sec = 0.0
        self._too_close_streak_sec = 0.0

    def acknowledge_break(self, now: float) -> None:
        """Ghi nhận người dùng vừa nghỉ mắt 20-20-20 và đặt lại bộ đếm chu kỳ nghỉ."""
        self._last_break_ts = float(now)

    def update(
        self,
        *,
        timestamp: float,
        left_ear: float,
        right_ear: float,
        ear_threshold: float = 0.21,
        pitch_deg: Optional[float] = None,
        roll_deg: Optional[float] = None,
        tz_mm: float = 0.0,
        face_detected: bool = True,
    ) -> WellnessSnapshot:
        if not self.enabled or not math.isfinite(timestamp):
            return self._last_snapshot

        ts = float(timestamp)
        if self._start_ts is None:
            self._start_ts = ts
            self._last_break_ts = ts
            self._last_ts = ts
            return self._last_snapshot

        raw_dt = max(0.0, ts - (self._last_ts or ts))
        dt = min(0.5, raw_dt)
        self._last_ts = ts

        # Phát hiện PC vừa Sleep/Resume hoặc ứng dụng tạm nghỉ >= 20s -> tự ghi nhận nghỉ mắt 20-20-20 & reset chuỗi cảnh báo
        if raw_dt >= 20.0:
            self._last_break_ts = ts
            self._blink_timestamps.clear()
            self._active_face_sec = 0.0
            self._away_streak_sec = 0.0
            self._neck_strain_streak_sec = 0.0
            self._too_close_streak_sec = 0.0
            self._eyes_were_closed = False

        if face_detected and math.isfinite(left_ear) and math.isfinite(right_ear):
            # Nếu người dùng vừa quay lại sau khoảng nghỉ dài (>= 20s rời máy) -> tự ghi nhận nghỉ 20-20-20 & reset cửa sổ chớp
            if self._away_streak_sec >= 20.0:
                self._last_break_ts = ts
                self._blink_timestamps.clear()
                self._active_face_sec = 0.0
            self._away_streak_sec = 0.0
            self._active_face_sec += dt

            both_closed = left_ear < ear_threshold and right_ear < ear_threshold
            if both_closed and not self._eyes_were_closed:
                self._eyes_were_closed = True
            elif not both_closed and self._eyes_were_closed:
                self._eyes_were_closed = False
                self._total_blinks += 1
                self._blink_timestamps.append(ts)

            cutoff = ts - 120.0
            while self._blink_timestamps and self._blink_timestamps[0] < cutoff:
                self._blink_timestamps.popleft()

            strained = False
            if pitch_deg is not None and math.isfinite(pitch_deg) and abs(pitch_deg) > self.neck_pitch_limit_deg:
                strained = True
            if roll_deg is not None and math.isfinite(roll_deg) and abs(roll_deg) > self.neck_roll_limit_deg:
                strained = True
            if strained:
                self._neck_strain_total_sec += dt
                self._neck_strain_streak_sec += dt
            else:
                self._neck_strain_streak_sec = max(0.0, self._neck_strain_streak_sec - dt * 1.5)

            if tz_mm > 150.0 and tz_mm < self.min_distance_mm:
                self._too_close_total_sec += dt
                self._too_close_streak_sec += dt
            else:
                self._too_close_streak_sec = max(0.0, self._too_close_streak_sec - dt * 1.5)
        else:
            # Không thấy khuôn mặt: reset trạng thái nhắm mắt & đếm thời gian rời máy để tránh báo giả khô mắt
            self._eyes_were_closed = False
            self._away_streak_sec += dt

        elapsed = max(0.0, ts - self._start_ts)
        window_sec = min(120.0, max(10.0, self._active_face_sec))
        bpm = (len(self._blink_timestamps) / window_sec) * 60.0 if self._active_face_sec >= 10.0 else 0.0

        # Chỉ cảnh báo khô mắt sau >= 60s quan sát CÓ KHUÔN MẶT thực tế (chống báo giả sau khi đi nghỉ)
        dry_eye = self._active_face_sec >= 60.0 and bpm < self.low_blink_bpm
        neck_warn = self._neck_strain_streak_sec >= 25.0
        close_warn = self._too_close_streak_sec >= 15.0
        break_due = (ts - (self._last_break_ts or self._start_ts)) >= self.break_interval_sec

        if break_due:
            summary = "Mắt làm việc lâu rồi. Nhìn ra xa chừng hai mươi giây nhé."
        elif close_warn:
            summary = "Bạn đang ngồi hơi gần màn hình."
        elif neck_warn:
            summary = "Cổ bạn nghiêng khá lâu rồi. Ngồi lại cho thẳng rồi bấm Lấy giữa."
        elif dry_eye:
            summary = f"Bạn chớp mắt hơi ít, chừng {bpm:.0f} lần mỗi phút."
        elif elapsed >= 15.0:
            summary = f"Bạn đã dùng được {_minutes(elapsed)}, chớp mắt {bpm:.0f} lần mỗi phút."
        else:
            summary = ""

        self._last_snapshot = WellnessSnapshot(
            session_duration_sec=round(elapsed, 1),
            blinks_per_min=round(bpm, 2),
            total_blinks=self._total_blinks,
            dry_eye_warning=dry_eye,
            neck_strain_sec=round(self._neck_strain_total_sec, 1),
            neck_strain_warning=neck_warn,
            too_close_sec=round(self._too_close_total_sec, 1),
            too_close_warning=close_warn,
            break_due=break_due,
            summary_vi=summary,
        )
        return self._last_snapshot

    @property
    def snapshot(self) -> WellnessSnapshot:
        return self._last_snapshot

    def to_dict(self) -> Dict[str, Any]:
        s = self._last_snapshot
        return {
            "session_duration_sec": s.session_duration_sec,
            "blinks_per_min": s.blinks_per_min,
            "total_blinks": s.total_blinks,
            "dry_eye_warning": s.dry_eye_warning,
            "neck_strain_sec": s.neck_strain_sec,
            "neck_strain_warning": s.neck_strain_warning,
            "too_close_sec": s.too_close_sec,
            "too_close_warning": s.too_close_warning,
            "break_due": s.break_due,
            "summary_vi": s.summary_vi,
        }

    def export_session_json(self, path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8")
        return path

    def export_session_csv(self, path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        data = self.to_dict()
        write_header = not path.exists()
        with path.open("a", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(data.keys()))
            if write_header:
                writer.writeheader()
            writer.writerow(data)
        return path
