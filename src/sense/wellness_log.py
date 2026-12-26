"""Nhật ký & Tổng hợp Sức khỏe Công thái học Lâm sàng (Personal Wellness & Clinical Session Dashboard).

Thuần Python (0 Tkinter):
- Thu thập số liệu theo phiên: nhịp chớp mắt/phút, góc cúi cổ trung bình/cực đại, thời gian mỏi cổ,
  số thao tác Dwell & Voice, điểm chất lượng tín hiệu và chỉ số thoải mái công thái học (0–100).
- Lưu bền vững vào tệp JSONL cục bộ (`%APPDATA%\\SENSE\\wellness_sessions.jsonl`).
- Tổng hợp theo ngày & xuất CSV 1 chạm (UTF-8 with BOM tương thích Excel và phân tích NCKH HCI).
"""

from __future__ import annotations

import csv
from dataclasses import asdict, dataclass
import datetime as dt
import json
import math
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from .config import _dir_is_writable, user_profiles_dir
from .wellness import WellnessSnapshot


@dataclass(frozen=True)
class WellnessSessionRecord:
    """Bản ghi tóm tắt một phiên làm việc SENSE cho theo dõi sức khỏe & NCKH HCI."""

    date: str
    started_at: str
    ended_at: str
    duration_sec: float
    blinks_per_min: float
    total_blinks: int
    avg_neck_pitch_deg: float
    max_abs_pitch_deg: float
    neck_strain_sec: float
    too_close_sec: float
    dwell_clicks: int
    voice_commands: int
    voice_dictations: int
    avg_quality_score: float
    breaks_due: int
    dry_eye_warnings: int

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: Dict[str, Any]) -> Optional["WellnessSessionRecord"]:
        if not isinstance(raw, dict):
            return None
        try:
            return cls(
                date=str(raw.get("date") or ""),
                started_at=str(raw.get("started_at") or ""),
                ended_at=str(raw.get("ended_at") or ""),
                duration_sec=max(0.0, float(raw.get("duration_sec", 0.0))),
                blinks_per_min=max(0.0, float(raw.get("blinks_per_min", 0.0))),
                total_blinks=max(0, int(raw.get("total_blinks", 0))),
                avg_neck_pitch_deg=float(raw.get("avg_neck_pitch_deg", 0.0)),
                max_abs_pitch_deg=max(0.0, float(raw.get("max_abs_pitch_deg", 0.0))),
                neck_strain_sec=max(0.0, float(raw.get("neck_strain_sec", 0.0))),
                too_close_sec=max(0.0, float(raw.get("too_close_sec", 0.0))),
                dwell_clicks=max(0, int(raw.get("dwell_clicks", 0))),
                voice_commands=max(0, int(raw.get("voice_commands", 0))),
                voice_dictations=max(0, int(raw.get("voice_dictations", 0))),
                avg_quality_score=max(0.0, min(100.0, float(raw.get("avg_quality_score", 0.0)))),
                breaks_due=max(0, int(raw.get("breaks_due", 0))),
                dry_eye_warnings=max(0, int(raw.get("dry_eye_warnings", 0))),
            )
        except (TypeError, ValueError):
            return None


@dataclass(frozen=True)
class DailyWellnessAggregate:
    """Tổng hợp công thái học theo từng ngày."""

    date: str
    session_count: int
    total_duration_min: float
    mean_blinks_per_min: float
    mean_neck_pitch_deg: float
    total_neck_strain_sec: float
    total_dwell_clicks: int
    total_voice_actions: int
    mean_quality_score: float
    comfort_score: float

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def compute_comfort_score(
    *,
    blinks_per_min: float,
    neck_strain_ratio: float,
    avg_quality_score: float,
) -> float:
    """Tính chỉ số thoải mái công thái học (0–100) kết hợp sức khỏe mắt, tư thế cổ và độ ổn định tín hiệu."""
    # Nhịp chớp mắt tự nhiên khỏe mạnh khoảng 12–20 lần/phút
    if blinks_per_min <= 0.0:
        blink_component = 75.0
    elif blinks_per_min >= 12.0:
        blink_component = 100.0
    else:
        blink_component = max(20.0, (blinks_per_min / 12.0) * 100.0)

    strain_clamped = max(0.0, min(1.0, float(neck_strain_ratio)))
    neck_component = max(0.0, (1.0 - strain_clamped * 1.6) * 100.0)

    q_component = max(0.0, min(100.0, float(avg_quality_score))) if avg_quality_score > 0 else 80.0
    score = 0.40 * blink_component + 0.40 * neck_component + 0.20 * q_component
    return round(max(0.0, min(100.0, score)), 1)


def default_wellness_log_path(base_dir: Optional[Path] = None) -> Path:
    """Tệp JSONL mặc định lưu nhật ký sức khỏe theo phiên."""
    if base_dir is not None:
        return Path(base_dir) / "wellness_sessions.jsonl"
    preferred = user_profiles_dir().parent
    if _dir_is_writable(preferred):
        return preferred / "wellness_sessions.jsonl"
    return Path.cwd() / "wellness_sessions.jsonl"


class WellnessSessionTracker:
    """Thu thập số liệu thời gian thực O(1) cho phiên hiện tại (không tốn bộ nhớ theo thời gian)."""

    def __init__(self, *, started_at: Optional[dt.datetime] = None) -> None:
        self._started_dt: dt.datetime = started_at or dt.datetime.now()
        self._pitch_sum: float = 0.0
        self._pitch_count: int = 0
        self._max_abs_pitch: float = 0.0
        self._quality_sum: float = 0.0
        self._quality_count: int = 0
        self.dwell_clicks: int = 0
        self.voice_commands: int = 0
        self.voice_dictations: int = 0
        self.breaks_due_count: int = 0
        self.dry_eye_warnings_count: int = 0
        self._prev_break_due: bool = False
        self._prev_dry_eye: bool = False

    def reset(self, *, started_at: Optional[dt.datetime] = None) -> None:
        self._started_dt = started_at or dt.datetime.now()
        self._pitch_sum = 0.0
        self._pitch_count = 0
        self._max_abs_pitch = 0.0
        self._quality_sum = 0.0
        self._quality_count = 0
        self.dwell_clicks = 0
        self.voice_commands = 0
        self.voice_dictations = 0
        self.breaks_due_count = 0
        self.dry_eye_warnings_count = 0
        self._prev_break_due = False
        self._prev_dry_eye = False

    def record_frame(
        self,
        *,
        pitch_deg: Optional[float] = None,
        quality_score: Optional[float] = None,
        wellness_snap: Optional[WellnessSnapshot] = None,
    ) -> None:
        if pitch_deg is not None and math.isfinite(pitch_deg):
            p = float(pitch_deg)
            self._pitch_sum += p
            self._pitch_count += 1
            if abs(p) > self._max_abs_pitch:
                self._max_abs_pitch = abs(p)
        if quality_score is not None and math.isfinite(quality_score):
            self._quality_sum += max(0.0, min(100.0, float(quality_score)))
            self._quality_count += 1
        if wellness_snap is not None:
            if wellness_snap.break_due and not self._prev_break_due:
                self.breaks_due_count += 1
            if wellness_snap.dry_eye_warning and not self._prev_dry_eye:
                self.dry_eye_warnings_count += 1
            self._prev_break_due = bool(wellness_snap.break_due)
            self._prev_dry_eye = bool(wellness_snap.dry_eye_warning)

    def record_dwell_click(self) -> None:
        self.dwell_clicks += 1

    def record_voice_action(self, *, is_dictation: bool = False) -> None:
        if is_dictation:
            self.voice_dictations += 1
        else:
            self.voice_commands += 1

    @property
    def avg_neck_pitch_deg(self) -> float:
        return round(self._pitch_sum / self._pitch_count, 2) if self._pitch_count > 0 else 0.0

    @property
    def avg_quality_score(self) -> float:
        return round(self._quality_sum / self._quality_count, 1) if self._quality_count > 0 else 0.0

    def build_record(
        self,
        wellness_snap: WellnessSnapshot,
        *,
        ended_at: Optional[dt.datetime] = None,
    ) -> WellnessSessionRecord:
        end_dt = ended_at or dt.datetime.now()
        return WellnessSessionRecord(
            date=self._started_dt.date().isoformat(),
            started_at=self._started_dt.isoformat(timespec="seconds"),
            ended_at=end_dt.isoformat(timespec="seconds"),
            duration_sec=round(max(0.0, float(wellness_snap.session_duration_sec)), 1),
            blinks_per_min=round(max(0.0, float(wellness_snap.blinks_per_min)), 2),
            total_blinks=max(0, int(wellness_snap.total_blinks)),
            avg_neck_pitch_deg=self.avg_neck_pitch_deg,
            max_abs_pitch_deg=round(self._max_abs_pitch, 2),
            neck_strain_sec=round(max(0.0, float(wellness_snap.neck_strain_sec)), 1),
            too_close_sec=round(max(0.0, float(wellness_snap.too_close_sec)), 1),
            dwell_clicks=self.dwell_clicks,
            voice_commands=self.voice_commands,
            voice_dictations=self.voice_dictations,
            avg_quality_score=self.avg_quality_score,
            breaks_due=self.breaks_due_count,
            dry_eye_warnings=self.dry_eye_warnings_count,
        )


class WellnessLogStore:
    """Kho lưu trữ cục bộ JSONL + bộ tổng hợp hàng ngày & xuất CSV công thái học."""

    def __init__(self, log_path: Optional[Path] = None) -> None:
        self.log_path: Path = Path(log_path) if log_path is not None else default_wellness_log_path()

    def append_record(self, record: WellnessSessionRecord) -> Path:
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(record.to_dict(), ensure_ascii=False, allow_nan=False)
        with self.log_path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
        return self.log_path

    def load_records(self, *, days: Optional[int] = None) -> List[WellnessSessionRecord]:
        if not self.log_path.is_file():
            return []
        cutoff_iso: Optional[str] = None
        if days is not None and int(days) > 0:
            cutoff_iso = (dt.date.today() - dt.timedelta(days=int(days) - 1)).isoformat()

        records: List[WellnessSessionRecord] = []
        try:
            with self.log_path.open("r", encoding="utf-8-sig") as fh:
                for line in fh:
                    s = line.strip()
                    if not s:
                        continue
                    try:
                        obj = json.loads(s)
                    except json.JSONDecodeError:
                        continue
                    rec = WellnessSessionRecord.from_dict(obj)
                    if rec is None or not rec.date:
                        continue
                    if cutoff_iso is not None and rec.date < cutoff_iso:
                        continue
                    records.append(rec)
        except OSError:
            return []
        return records

    def aggregate_daily(
        self,
        records: Optional[Sequence[WellnessSessionRecord]] = None,
    ) -> List[DailyWellnessAggregate]:
        items = list(records) if records is not None else self.load_records()
        grouped: Dict[str, List[WellnessSessionRecord]] = {}
        for rec in items:
            grouped.setdefault(rec.date, []).append(rec)

        result: List[DailyWellnessAggregate] = []
        for day in sorted(grouped.keys(), reverse=True):
            day_recs = grouped[day]
            n = len(day_recs)
            tot_dur_sec = sum(r.duration_sec for r in day_recs)
            tot_strain = sum(r.neck_strain_sec for r in day_recs)
            mean_bpm = sum(r.blinks_per_min for r in day_recs) / n
            mean_pitch = sum(r.avg_neck_pitch_deg for r in day_recs) / n
            mean_q = sum(r.avg_quality_score for r in day_recs) / n
            tot_dwell = sum(r.dwell_clicks for r in day_recs)
            tot_voice = sum(r.voice_commands + r.voice_dictations for r in day_recs)
            strain_ratio = tot_strain / max(1.0, tot_dur_sec)
            comfort = compute_comfort_score(
                blinks_per_min=mean_bpm,
                neck_strain_ratio=strain_ratio,
                avg_quality_score=mean_q,
            )
            result.append(
                DailyWellnessAggregate(
                    date=day,
                    session_count=n,
                    total_duration_min=round(tot_dur_sec / 60.0, 2),
                    mean_blinks_per_min=round(mean_bpm, 2),
                    mean_neck_pitch_deg=round(mean_pitch, 2),
                    total_neck_strain_sec=round(tot_strain, 1),
                    total_dwell_clicks=tot_dwell,
                    total_voice_actions=tot_voice,
                    mean_quality_score=round(mean_q, 1),
                    comfort_score=comfort,
                )
            )
        return result

    def overall_summary(
        self,
        records: Optional[Sequence[WellnessSessionRecord]] = None,
    ) -> Dict[str, Any]:
        items = list(records) if records is not None else self.load_records()
        if not items:
            return {
                "total_sessions": 0,
                "total_days": 0,
                "total_duration_min": 0.0,
                "mean_blinks_per_min": 0.0,
                "mean_neck_pitch_deg": 0.0,
                "total_neck_strain_sec": 0.0,
                "total_dwell_clicks": 0,
                "total_voice_actions": 0,
                "mean_quality_score": 0.0,
                "comfort_score": 0.0,
            }
        n = len(items)
        tot_dur_sec = sum(r.duration_sec for r in items)
        tot_strain = sum(r.neck_strain_sec for r in items)
        mean_bpm = sum(r.blinks_per_min for r in items) / n
        mean_pitch = sum(r.avg_neck_pitch_deg for r in items) / n
        mean_q = sum(r.avg_quality_score for r in items) / n
        tot_dwell = sum(r.dwell_clicks for r in items)
        tot_voice = sum(r.voice_commands + r.voice_dictations for r in items)
        comfort = compute_comfort_score(
            blinks_per_min=mean_bpm,
            neck_strain_ratio=tot_strain / max(1.0, tot_dur_sec),
            avg_quality_score=mean_q,
        )
        return {
            "total_sessions": n,
            "total_days": len({r.date for r in items}),
            "total_duration_min": round(tot_dur_sec / 60.0, 2),
            "mean_blinks_per_min": round(mean_bpm, 2),
            "mean_neck_pitch_deg": round(mean_pitch, 2),
            "total_neck_strain_sec": round(tot_strain, 1),
            "total_dwell_clicks": tot_dwell,
            "total_voice_actions": tot_voice,
            "mean_quality_score": round(mean_q, 1),
            "comfort_score": comfort,
        }

    def export_daily_csv(
        self,
        output_path: Path,
        records: Optional[Sequence[WellnessSessionRecord]] = None,
    ) -> Path:
        """Xuất báo cáo tổng hợp từng ngày ra CSV (UTF-8-SIG tương thích Excel & R/Python)."""
        rows = self.aggregate_daily(records)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        fieldnames = [
            "date",
            "session_count",
            "total_duration_min",
            "mean_blinks_per_min",
            "mean_neck_pitch_deg",
            "total_neck_strain_sec",
            "total_dwell_clicks",
            "total_voice_actions",
            "mean_quality_score",
            "comfort_score",
        ]
        with output_path.open("w", encoding="utf-8-sig", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=fieldnames)
            writer.writeheader()
            for row in rows:
                writer.writerow(row.to_dict())
        return output_path

    def export_sessions_csv(
        self,
        output_path: Path,
        records: Optional[Sequence[WellnessSessionRecord]] = None,
    ) -> Path:
        """Xuất chi tiết mọi phiên ra CSV cho phân tích định lượng HCI."""
        items = list(records) if records is not None else self.load_records()
        output_path.parent.mkdir(parents=True, exist_ok=True)
        fieldnames = [
            "date",
            "started_at",
            "ended_at",
            "duration_sec",
            "blinks_per_min",
            "total_blinks",
            "avg_neck_pitch_deg",
            "max_abs_pitch_deg",
            "neck_strain_sec",
            "too_close_sec",
            "dwell_clicks",
            "voice_commands",
            "voice_dictations",
            "avg_quality_score",
            "breaks_due",
            "dry_eye_warnings",
        ]
        with output_path.open("w", encoding="utf-8-sig", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=fieldnames)
            writer.writeheader()
            for rec in items:
                writer.writerow(rec.to_dict())
        return output_path
