"""Ghi & Phát lại Xác định (Deterministic Telemetry Recorder & Replay Harness) cho NCKH & tinh chỉnh thuật toán.

Lưu trữ dòng `FaceTelemetry` ra tệp JSONL UTF-8 nhẹ, cho phép phát lại y hệt từng khung hình qua toàn bộ pipeline
(`HeadPoseMapper -> CursorSmoother2D -> BlinkGestureDetector -> DwellClickDetector`) không cần webcam thật.
"""

from __future__ import annotations

from dataclasses import asdict
import json
import math
from pathlib import Path
import time
from typing import Any, Dict, List, Optional

from .config import SenseProfile
from .filters import CursorSmoother2D
from .gestures import BlinkGestureDetector, DwellClickDetector, HeadPoseMapper
from .vision_tracker import BaseVisionTracker, FaceTelemetry


class TelemetryRecorder:
    """Ghi từng khung `FaceTelemetry` ra JSONL UTF-8 an toàn."""

    def __init__(self, output_path: Path) -> None:
        self.output_path = Path(output_path)
        self.output_path.parent.mkdir(parents=True, exist_ok=True)
        self._handle = self.output_path.open("w", encoding="utf-8")
        self.frames_written: int = 0

    def record(self, tel: FaceTelemetry) -> None:
        if self._handle.closed:
            return
        payload = asdict(tel)
        self._handle.write(json.dumps(payload, ensure_ascii=False) + "\n")
        self.frames_written += 1

    def close(self) -> None:
        if not self._handle.closed:
            try:
                self._handle.flush()
            finally:
                self._handle.close()


def load_telemetry_jsonl(path: Path) -> List[FaceTelemetry]:
    """Đọc danh sách `FaceTelemetry` từ file JSONL đã ghi."""
    frames: List[FaceTelemetry] = []
    with Path(path).open("r", encoding="utf-8-sig") as f:
        for line in f:
            raw = line.strip()
            if not raw:
                continue
            try:
                data = json.loads(raw)
                if not isinstance(data, dict):
                    continue
                frames.append(
                    FaceTelemetry(
                        timestamp=float(data.get("timestamp", 0.0)),
                        head_x=float(data.get("head_x", 0.5)),
                        head_y=float(data.get("head_y", 0.5)),
                        left_ear=float(data.get("left_ear", 0.3)),
                        right_ear=float(data.get("right_ear", 0.3)),
                        mouth_mar=float(data.get("mouth_mar", 0.08)),
                        face_detected=bool(data.get("face_detected", False)),
                        source=str(data.get("source", "replay")),
                        yaw_deg=(None if data.get("yaw_deg") is None else float(data["yaw_deg"])),
                        pitch_deg=(None if data.get("pitch_deg") is None else float(data["pitch_deg"])),
                        roll_deg=(None if data.get("roll_deg") is None else float(data["roll_deg"])),
                        tx_mm=float(data.get("tx_mm", 0.0)),
                        ty_mm=float(data.get("ty_mm", 0.0)),
                        tz_mm=float(data.get("tz_mm", 0.0)),
                        pose_valid=bool(data.get("pose_valid", False)),
                        pose_solver=str(data.get("pose_solver", "replay")),
                        reprojection_error_px=float(data.get("reprojection_error_px", 0.0)),
                        iris_offset_x=(None if data.get("iris_offset_x") is None else float(data["iris_offset_x"])),
                        iris_offset_y=(None if data.get("iris_offset_y") is None else float(data["iris_offset_y"])),
                        fps=float(data.get("fps", 30.0)),
                        tracking_quality=str(data.get("tracking_quality", "ok")),
                        quality_score=int(data.get("quality_score", 100)),
                        quality_hint=str(data.get("quality_hint", "")),
                    )
                )
            except (TypeError, ValueError, json.JSONDecodeError):
                continue
    return frames


class TelemetryReplayTracker(BaseVisionTracker):
    """Tracker phát lại dữ liệu JSONL theo đúng giao diện `BaseVisionTracker`."""

    def __init__(self, jsonl_path: Path, *, loop: bool = True, realtime: bool = False) -> None:
        self.jsonl_path = Path(jsonl_path)
        self.loop = bool(loop)
        self.realtime = bool(realtime)
        self._frames: List[FaceTelemetry] = []
        self._idx: int = 0
        self._start_wall: float = 0.0
        self._base_ts: float = 0.0

    def start(self) -> None:
        self._frames = load_telemetry_jsonl(self.jsonl_path)
        self._idx = 0
        self._start_wall = time.perf_counter()
        self._base_ts = self._frames[0].timestamp if self._frames else 0.0

    def read(self) -> FaceTelemetry:
        if not self._frames:
            return FaceTelemetry(time.perf_counter(), 0.5, 0.5, 0.3, 0.3, 0.08, False, "replay-empty")
        if self._idx >= len(self._frames):
            if self.loop:
                self._idx = 0
                self._start_wall = time.perf_counter()
            else:
                last = self._frames[-1]
                return FaceTelemetry(**{**asdict(last), "source": "replay-eof"})
        tel = self._frames[self._idx]
        if self.realtime and self._idx > 0:
            target_dt = max(0.0, tel.timestamp - self._base_ts)
            elapsed = time.perf_counter() - self._start_wall
            if target_dt > elapsed:
                time.sleep(min(0.1, target_dt - elapsed))
        self._idx += 1
        return tel

    def close(self) -> None:
        return None


def evaluate_replay_session(
    jsonl_path: Path,
    profile: Optional[SenseProfile] = None,
    *,
    screen_width: int = 1920,
    screen_height: int = 1080,
) -> Dict[str, Any]:
    """Chạy replay toàn bộ pipeline xác định và trả báo cáo định lượng (jitter RMS, blink/dwell count, pose valid rate)."""
    prof = (profile or SenseProfile()).validate()
    frames = load_telemetry_jsonl(jsonl_path)
    if not frames:
        return {"n_frames": 0, "face_detected_rate": 0.0, "pose_valid_rate": 0.0, "jitter_rms_px": 0.0, "dwell_clicks": 0, "blink_actions": {}}

    mapper = HeadPoseMapper(prof.head_mapping, screen_width, screen_height)
    smoother = CursorSmoother2D(
        min_cutoff=prof.filter.min_cutoff,
        beta=prof.filter.beta,
        d_cutoff=prof.filter.d_cutoff,
        deadzone_px=prof.filter.deadzone_px,
        max_spike_px=prof.filter.max_spike_px,
        edge_relax_px=prof.filter.edge_relax_px,
    )
    smoother.set_screen_bounds(0, 0, screen_width, screen_height)
    blink = BlinkGestureDetector(prof.blink)
    dwell = DwellClickDetector(prof.dwell)

    face_cnt = 0
    pose_cnt = 0
    dwell_clicks = 0
    blink_actions: Dict[str, int] = {}
    steps: List[float] = []
    prev_xy: Optional[tuple[float, float]] = None

    for tel in frames:
        if not tel.face_detected:
            dwell.reset()
            blink.reset()
            continue
        face_cnt += 1
        if tel.pose_valid:
            pose_cnt += 1
        rx, ry = mapper.map_telemetry(tel)
        sx, sy = smoother.update(rx, ry, tel.timestamp)
        if prev_xy is not None:
            steps.append(math.hypot(sx - prev_xy[0], sy - prev_xy[1]))
        prev_xy = (sx, sy)
        dw = dwell.update(sx, sy, tel.timestamp, frame_age_sec=0.0)
        if dw.triggered:
            dwell_clicks += 1
        ba = blink.update(tel.left_ear, tel.right_ear, tel.timestamp, pitch_deg=tel.pitch_deg, yaw_deg=tel.yaw_deg)
        if ba:
            blink_actions[ba] = blink_actions.get(ba, 0) + 1

    # Jitter RMS tính từ sai phân bậc 2 của bước di chuyển
    jitter_rms = 0.0
    if len(steps) >= 2:
        diffs = [steps[i] - steps[i - 1] for i in range(1, len(steps))]
        jitter_rms = math.sqrt(sum(d * d for d in diffs) / float(len(diffs)))

    n = len(frames)
    return {
        "n_frames": n,
        "face_detected_rate": round(face_cnt / float(n), 4),
        "pose_valid_rate": round(pose_cnt / float(n), 4),
        "jitter_rms_px": round(jitter_rms, 3),
        "dwell_clicks": dwell_clicks,
        "blink_actions": blink_actions,
    }
