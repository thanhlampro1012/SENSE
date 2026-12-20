"""Bộ hiệu chuẩn tự động ngưỡng EAR cá nhân hóa (3s mở mắt + 3 lần nháy tự nhiên).

Cải tiến Wave 2:
- `_robust_open_baseline`: lọc outlier 2 phía (chớp mắt ở dưới lẫn lóa kính ở trên) và KHÔNG kẹp trần
  `robust_std <= 0.045`, giúp phát hiện chính xác tín hiệu nhiễu nặng do ánh sáng xấu.
- Pha 2 chống kẹt `_in_blink=True` vĩnh viễn khi mắt hạ nhẹ (tự reset sau `max_blink_duration_sec`).
- Chống trùng/lùi timestamp và hỗ trợ tốt camera 60 FPS (`min_blink_duration_sec = 0.015s`).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
import math
import statistics
from typing import List, Optional, Sequence, Tuple

from .config import BlinkConfig


class CalibrationPhase(str, Enum):
    IDLE = "idle"
    OPEN_EYES = "open_eyes"
    BLINKS = "blinks"
    COMPLETED = "completed"
    FAILED = "failed"


@dataclass
class BlinkSampleEvent:
    start_ts: float
    end_ts: float
    duration_sec: float
    min_left_ear: float
    min_right_ear: float
    min_avg_ear: float


@dataclass
class EarCalibrationResult:
    success: bool
    reason: str
    ear_threshold: float
    left_ear_threshold: float
    right_ear_threshold: float
    wink_diff_threshold: float
    left_open_ear: float
    right_open_ear: float
    left_closed_ear: float
    right_closed_ear: float
    open_samples: int
    blinks_detected: int
    calibrated_at: str
    hysteresis_margin: float = 0.018
    quality_score: int = 0
    quality_label: str = ""

    def apply_to_config(self, cfg: BlinkConfig) -> bool:
        """Ghi đè ngưỡng cá nhân hóa (kèm hysteresis thích ứng mắt hẹp) vào BlinkConfig nếu hiệu chuẩn thành công."""
        if not self.success:
            return False
        cfg.ear_threshold = self.ear_threshold
        cfg.left_ear_threshold = self.left_ear_threshold
        cfg.right_ear_threshold = self.right_ear_threshold
        cfg.wink_diff_threshold = self.wink_diff_threshold
        cfg.left_open_ear = self.left_open_ear
        cfg.right_open_ear = self.right_open_ear
        cfg.hysteresis_margin = self.hysteresis_margin
        cfg.calibrated_at = self.calibrated_at
        return True


@dataclass
class EarCalibrationStatus:
    phase: CalibrationPhase
    progress: float
    remaining_sec: float
    blinks_detected: int
    blinks_required: int
    message: str
    result: Optional[EarCalibrationResult] = None


def _robust_open_baseline(values: Sequence[float]) -> Tuple[float, float]:
    """Tính baseline mở mắt bền vững (lọc outlier 2 phía, bảo toàn độ lệch chuẩn thật khi tín hiệu nhiễu)."""
    if not values:
        return 0.0, 0.0
    clean = [float(v) for v in values if math.isfinite(v)]
    if not clean:
        return 0.0, 0.0
    raw_med = float(statistics.median(clean))
    raw_mad = float(statistics.median(abs(x - raw_med) for x in clean))
    raw_std = 1.4826 * raw_mad

    # Chỉ lọc các cú chớp mắt ngẫu nhiên (< 78% median) & lóa kính (> median + 3*std) khi nền chưa quá nhiễu
    if raw_std <= 0.055:
        upper_cut = raw_med + max(0.06, 3.0 * raw_std)
        lower_cut = min(raw_med * 0.78, raw_med - max(0.04, 2.5 * raw_std))
        open_only = [v for v in clean if lower_cut <= v <= upper_cut]
        if len(open_only) < max(4, int(len(clean) * 0.6)):
            open_only = clean
    else:
        # Tín hiệu gốc đã dao động mạnh (ánh sáng xấu / rung nặng): giữ nguyên để không che giấu độ nhiễu
        open_only = clean

    med = float(statistics.median(open_only))
    abs_devs = [abs(x - med) for x in open_only]
    mad = float(statistics.median(abs_devs))
    # Không kẹp trần 0.045 để cửa kiểm tra chồng lấn phát hiện được môi trường nhiễu nặng
    robust_std = max(0.004, 1.4826 * mad)
    return med, robust_std


class EarAutoCalibrator:
    """Quy trình tự động hiệu chuẩn EAR cá nhân hóa theo 2 pha:
    - Pha 1 (3.0 giây): Mở mắt bình thường để đo baseline & độ ổn định riêng từng mắt.
    - Pha 2 (3 lần nháy): Nháy CẢ 2 MẮT tự nhiên 3 lần (loại wink 1 mắt, tự giải kẹt nếu nhìn xuống).
    """

    def __init__(
        self,
        open_duration_sec: float = 3.0,
        target_blinks: int = 3,
        max_blink_wait_sec: float = 18.0,
        min_open_samples: int = 15,
        min_blink_duration_sec: float = 0.015,
        max_blink_duration_sec: float = 1.4,
        threshold_ratio: float = 0.42,
        min_amplitude: float = 0.045,
    ) -> None:
        self.open_duration_sec = max(0.5, float(open_duration_sec))
        self.target_blinks = max(1, int(target_blinks))
        self.max_blink_wait_sec = max(3.0, float(max_blink_wait_sec))
        self.min_open_samples = max(5, int(min_open_samples))
        self.min_blink_duration_sec = max(0.01, float(min_blink_duration_sec))
        self.max_blink_duration_sec = max(0.2, float(max_blink_duration_sec))
        self.threshold_ratio = max(0.2, min(0.7, float(threshold_ratio)))
        self.min_amplitude = max(0.02, float(min_amplitude))

        self.phase: CalibrationPhase = CalibrationPhase.IDLE
        self._phase_start_ts: Optional[float] = None
        self._last_ts: Optional[float] = None
        self._open_left: List[float] = []
        self._open_right: List[float] = []

        self._left_open_med: float = 0.0
        self._right_open_med: float = 0.0
        self._left_open_std: float = 0.01
        self._right_open_std: float = 0.01
        self._left_enter_thr: float = 0.20
        self._right_enter_thr: float = 0.20
        self._left_exit_thr: float = 0.24
        self._right_exit_thr: float = 0.24

        self._in_blink: bool = False
        self._stuck_latch: bool = False
        self._blink_start_ts: float = 0.0
        self._cur_min_left: float = 1.0
        self._cur_min_right: float = 1.0
        self._cur_min_avg: float = 1.0
        self._blinks: List[BlinkSampleEvent] = []
        self.last_result: Optional[EarCalibrationResult] = None

    @property
    def active(self) -> bool:
        return self.phase in (CalibrationPhase.OPEN_EYES, CalibrationPhase.BLINKS)

    def start(self, timestamp: float) -> EarCalibrationStatus:
        """Khởi động lại phiên hiệu chuẩn EAR mới."""
        self.phase = CalibrationPhase.OPEN_EYES
        self._phase_start_ts = float(timestamp)
        self._last_ts = None
        self._open_left.clear()
        self._open_right.clear()
        self._blinks.clear()
        self._in_blink = False
        self._stuck_latch = False
        self.last_result = None
        return EarCalibrationStatus(
            phase=self.phase,
            progress=0.0,
            remaining_sec=self.open_duration_sec,
            blinks_detected=0,
            blinks_required=self.target_blinks,
            message=f"Bước 1/2: Giữ mắt mở bình thường ({self.open_duration_sec:.0f}s)...",
        )

    def cancel(self) -> None:
        self.phase = CalibrationPhase.IDLE
        self._in_blink = False
        self._stuck_latch = False
        self._last_ts = None

    def update(self, left_ear: float, right_ear: float, timestamp: float) -> EarCalibrationStatus:
        """Nạp 1 khung hình EAR mới và trả về trạng thái hiện tại của quy trình hiệu chuẩn."""
        if self.phase == CalibrationPhase.IDLE:
            return EarCalibrationStatus(
                phase=CalibrationPhase.IDLE,
                progress=0.0,
                remaining_sec=0.0,
                blinks_detected=0,
                blinks_required=self.target_blinks,
                message="Chưa bắt đầu hiệu chuẩn EAR.",
            )

        if self.phase in (CalibrationPhase.COMPLETED, CalibrationPhase.FAILED):
            return EarCalibrationStatus(
                phase=self.phase,
                progress=1.0 if self.phase == CalibrationPhase.COMPLETED else 0.0,
                remaining_sec=0.0,
                blinks_detected=len(self._blinks),
                blinks_required=self.target_blinks,
                message=self.last_result.reason if self.last_result else "",
                result=self.last_result,
            )

        ts = float(timestamp)
        if not math.isfinite(ts):
            ts = self._last_ts if self._last_ts is not None else (self._phase_start_ts or 0.0)
        if self._phase_start_ts is None:
            self._phase_start_ts = ts

        # Bỏ qua frame trùng hoặc lùi timestamp (tránh đếm lặp từ webcam đa luồng)
        is_duplicate_ts = self._last_ts is not None and ts <= self._last_ts
        if not is_duplicate_ts:
            self._last_ts = ts

        # Ở pha BLINKS cho phép EAR đáy xuống tới 0.001 (không bỏ sót người nhắm chặt mắt)
        min_ear_floor = 0.001 if self.phase == CalibrationPhase.BLINKS else 0.02
        valid_sample = (
            (not is_duplicate_ts)
            and math.isfinite(left_ear)
            and math.isfinite(right_ear)
            and (min_ear_floor <= left_ear <= 0.8)
            and (min_ear_floor <= right_ear <= 0.8)
        )

        if self.phase == CalibrationPhase.OPEN_EYES:
            if valid_sample:
                self._open_left.append(float(left_ear))
                self._open_right.append(float(right_ear))

            elapsed = max(0.0, ts - self._phase_start_ts)
            remaining = max(0.0, self.open_duration_sec - elapsed)
            progress = min(1.0, elapsed / self.open_duration_sec)

            if elapsed >= self.open_duration_sec:
                return self._transition_to_blink_phase(ts)

            return EarCalibrationStatus(
                phase=CalibrationPhase.OPEN_EYES,
                progress=progress,
                remaining_sec=remaining,
                blinks_detected=0,
                blinks_required=self.target_blinks,
                message=f"Bước 1/2: Mở mắt tự nhiên ({remaining:.1f}s)...",
            )

        return self._update_blink_phase(left_ear, right_ear, ts, valid_sample)

    @staticmethod
    def _eye_dynamic_thresholds(open_med: float, open_std: float) -> Tuple[float, float]:
        enter = min(open_med * 0.78, open_med - max(0.030, min(0.08, 2.2 * open_std)))
        enter = max(0.09, enter)
        exit_t = min(open_med * 0.85, open_med - max(0.016, min(0.045, 1.1 * open_std)))
        if exit_t <= enter + 0.010:
            exit_t = min(open_med - 0.005, enter + 0.014)
        return enter, exit_t

    def _transition_to_blink_phase(self, timestamp: float) -> EarCalibrationStatus:
        if len(self._open_left) < self.min_open_samples:
            return self._fail(
                f"Không đủ mẫu mở mắt ({len(self._open_left)}/{self.min_open_samples}). "
                "Kiểm tra ánh sáng và giữ khuôn mặt trong khung hình."
            )

        self._left_open_med, self._left_open_std = _robust_open_baseline(self._open_left)
        self._right_open_med, self._right_open_std = _robust_open_baseline(self._open_right)
        open_avg = 0.5 * (self._left_open_med + self._right_open_med)

        if max(self._left_open_std, self._right_open_std) > 0.085:
            return self._fail(
                f"Tín hiệu mở mắt quá nhiễu (σ_L={self._left_open_std:.3f}, σ_R={self._right_open_std:.3f}). "
                "Cải thiện ánh sáng hoặc tránh lóa kính rồi thử lại."
            )

        if open_avg < 0.14 or min(self._left_open_med, self._right_open_med) < 0.12:
            return self._fail(
                f"Baseline EAR mở mắt quá thấp (Trái={self._left_open_med:.3f}, Phải={self._right_open_med:.3f}). "
                "Hãy mở mắt tự nhiên nhìn thẳng camera."
            )

        self._left_enter_thr, self._left_exit_thr = self._eye_dynamic_thresholds(
            self._left_open_med, self._left_open_std
        )
        self._right_enter_thr, self._right_exit_thr = self._eye_dynamic_thresholds(
            self._right_open_med, self._right_open_std
        )

        self.phase = CalibrationPhase.BLINKS
        self._phase_start_ts = timestamp
        self._in_blink = False
        self._stuck_latch = False
        return EarCalibrationStatus(
            phase=CalibrationPhase.BLINKS,
            progress=0.0,
            remaining_sec=self.max_blink_wait_sec,
            blinks_detected=0,
            blinks_required=self.target_blinks,
            message=f"Bước 2/2: Hãy nháy cả 2 mắt tự nhiên {self.target_blinks} lần (0/{self.target_blinks})...",
        )

    def _update_blink_phase(
        self,
        left_ear: float,
        right_ear: float,
        timestamp: float,
        valid_sample: bool,
    ) -> EarCalibrationStatus:
        elapsed = max(0.0, timestamp - (self._phase_start_ts or timestamp))
        remaining = max(0.0, self.max_blink_wait_sec - elapsed)

        if valid_sample:
            avg_ear = 0.5 * (left_ear + right_ear)
            both_entered = (left_ear < self._left_enter_thr) and (right_ear < self._right_enter_thr)
            # Cho phép thoát sớm nếu cả 2 mắt mở lại quá ngưỡng exit (hoặc thoát 1 nửa nếu đã vượt sâu)
            both_exited = (left_ear >= self._left_exit_thr) and (right_ear >= self._right_exit_thr)

            if not self._in_blink:
                if self._stuck_latch:
                    # Chỉ mở lại nhận diện blink mới sau khi người dùng mở mắt khỏi ngưỡng nhắm
                    if not both_entered:
                        self._stuck_latch = False
                elif both_entered:
                    self._in_blink = True
                    self._blink_start_ts = timestamp
                    self._cur_min_left = left_ear
                    self._cur_min_right = right_ear
                    self._cur_min_avg = avg_ear
            else:
                self._cur_min_left = min(self._cur_min_left, left_ear)
                self._cur_min_right = min(self._cur_min_right, right_ear)
                self._cur_min_avg = min(self._cur_min_avg, avg_ear)
                duration = max(0.0, timestamp - self._blink_start_ts)
                if both_exited:
                    self._in_blink = False
                    depth_l = self._left_open_med - self._cur_min_left
                    depth_r = self._right_open_med - self._cur_min_right
                    if (
                        self.min_blink_duration_sec <= duration <= self.max_blink_duration_sec
                        and depth_l >= 0.032
                        and depth_r >= 0.032
                    ):
                        self._blinks.append(
                            BlinkSampleEvent(
                                start_ts=self._blink_start_ts,
                                end_ts=timestamp,
                                duration_sec=duration,
                                min_left_ear=self._cur_min_left,
                                min_right_ear=self._cur_min_right,
                                min_avg_ear=self._cur_min_avg,
                            )
                        )
                elif duration > self.max_blink_duration_sec:
                    # Tự giải kẹt _in_blink nếu người dùng nhìn xuống hoặc mắt hạ nhẹ quá lâu
                    self._in_blink = False
                    self._stuck_latch = both_entered
                    if left_ear > self._left_enter_thr and right_ear > self._right_enter_thr:
                        self._left_exit_thr = min(self._left_exit_thr, max(self._left_enter_thr + 0.012, left_ear - 0.005))
                        self._right_exit_thr = min(self._right_exit_thr, max(self._right_enter_thr + 0.012, right_ear - 0.005))

        if len(self._blinks) >= self.target_blinks:
            return self._finalize(note="Hiệu chuẩn EAR cá nhân hóa thành công.")

        if elapsed >= self.max_blink_wait_sec:
            if len(self._blinks) >= max(2, self.target_blinks - 1):
                return self._finalize(
                    note=f"Hiệu chuẩn EAR hoàn tất với {len(self._blinks)}/{self.target_blinks} lần nháy."
                )
            return self._fail(
                f"Hết thời gian chờ nháy 2 mắt (mới nhận {len(self._blinks)}/{self.target_blinks} lần). "
                "Hãy thử lại và nháy cả 2 mắt rõ hơn một chút."
            )

        progress = len(self._blinks) / self.target_blinks
        return EarCalibrationStatus(
            phase=CalibrationPhase.BLINKS,
            progress=progress,
            remaining_sec=remaining,
            blinks_detected=len(self._blinks),
            blinks_required=self.target_blinks,
            message=(
                f"Bước 2/2: Nháy cả 2 mắt tự nhiên ({len(self._blinks)}/{self.target_blinks}) "
                f"— còn {remaining:.0f}s"
            ),
        )

    def _finalize(self, note: str) -> EarCalibrationStatus:
        closed_left = float(statistics.median(b.min_left_ear for b in self._blinks))
        closed_right = float(statistics.median(b.min_right_ear for b in self._blinks))

        amp_left = self._left_open_med - closed_left
        amp_right = self._right_open_med - closed_right
        amp_avg = 0.5 * (amp_left + amp_right)

        if amp_avg < self.min_amplitude or min(amp_left, amp_right) < self.min_amplitude * 0.65:
            return self._fail(
                f"Biên độ mở–nhắm quá nhỏ (ΔTrái={amp_left:.3f}, ΔPhải={amp_right:.3f}). "
                "Thử tăng độ sáng khuôn mặt và hiệu chuẩn lại."
            )

        def _calc_eye_threshold(open_med: float, closed_med: float, open_std: float) -> Optional[float]:
            raw = closed_med + self.threshold_ratio * (open_med - closed_med)
            upper_cap = open_med - max(0.025, 2.0 * open_std)
            lower_cap = closed_med + 0.015
            if upper_cap < lower_cap:
                return None
            clamped = max(lower_cap, min(raw, upper_cap))
            return round(max(0.08, min(0.38, clamped)), 4)

        left_thr = _calc_eye_threshold(self._left_open_med, closed_left, self._left_open_std)
        right_thr = _calc_eye_threshold(self._right_open_med, closed_right, self._right_open_std)
        if left_thr is None or right_thr is None:
            return self._fail(
                "Tín hiệu mắt quá nhiễu (mở mắt và nhắm mắt chồng lấn). "
                "Giữ đầu ổn định và đảm bảo đủ ánh sáng rồi thử lại."
            )

        avg_thr = round(0.5 * (left_thr + right_thr), 4)
        min_amp = min(amp_left, amp_right)
        wink_diff = round(max(0.035, min(0.12, 0.35 * min_amp)), 4)
        # Co dải trễ Schmitt thích ứng cho mắt hẹp (tránh 0.018 chiếm quá lớn so với biên độ mở-nhắm)
        hyst_margin = round(max(0.008, min(0.022, 0.18 * min_amp)), 4)

        # Tính Điểm Chất lượng Hiệu chuẩn (0–100) dựa trên SNR mắt, độ đối xứng và tính ổn định baseline
        noise_max = max(0.004, max(self._left_open_std, self._right_open_std))
        snr = min_amp / noise_max
        snr_pts = min(55.0, max(0.0, (snr - 2.0) * 6.5))
        amp_pts = min(25.0, max(0.0, (min_amp - 0.04) * 200.0))
        asym = abs(amp_left - amp_right) / max(0.01, amp_avg)
        sym_pts = max(0.0, 20.0 * (1.0 - min(1.0, asym / 0.55)))
        quality_score = int(round(max(10.0, min(100.0, snr_pts + amp_pts + sym_pts))))

        hints: List[str] = []
        if self._left_open_std > 0.028 or self._right_open_std > 0.028:
            hints.append("nhiễu ánh sáng/lóa kính")
        if min_amp < 0.09:
            hints.append("mắt hẹp")
        if asym > 0.28:
            hints.append("lệch độ mở 2 mắt")

        if quality_score >= 82:
            grade = f"Tốt ({quality_score}/100)"
        elif quality_score >= 60:
            grade = f"Khá ({quality_score}/100)"
        else:
            grade = f"Trung bình ({quality_score}/100)"
        quality_label = f"{grade}" + (f" — {', '.join(hints)}" if hints else "")

        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        result = EarCalibrationResult(
            success=True,
            reason=(
                f"{note} Ngưỡng EAR={avg_thr:.3f} "
                f"(Trái={left_thr:.3f}, Phải={right_thr:.3f}, WinkΔ={wink_diff:.3f}, Hyst={hyst_margin:.3f}) · {quality_label}."
            ),
            ear_threshold=avg_thr,
            left_ear_threshold=left_thr,
            right_ear_threshold=right_thr,
            wink_diff_threshold=wink_diff,
            left_open_ear=round(self._left_open_med, 4),
            right_open_ear=round(self._right_open_med, 4),
            left_closed_ear=round(closed_left, 4),
            right_closed_ear=round(closed_right, 4),
            open_samples=len(self._open_left),
            blinks_detected=len(self._blinks),
            calibrated_at=now_iso,
            hysteresis_margin=hyst_margin,
            quality_score=quality_score,
            quality_label=quality_label,
        )
        self.last_result = result
        self.phase = CalibrationPhase.COMPLETED
        return EarCalibrationStatus(
            phase=CalibrationPhase.COMPLETED,
            progress=1.0,
            remaining_sec=0.0,
            blinks_detected=len(self._blinks),
            blinks_required=self.target_blinks,
            message=result.reason,
            result=result,
        )

    def _fail(self, reason: str) -> EarCalibrationStatus:
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        result = EarCalibrationResult(
            success=False,
            reason=reason,
            ear_threshold=0.21,
            left_ear_threshold=0.21,
            right_ear_threshold=0.21,
            wink_diff_threshold=0.055,
            left_open_ear=round(self._left_open_med, 4),
            right_open_ear=round(self._right_open_med, 4),
            left_closed_ear=0.0,
            right_closed_ear=0.0,
            open_samples=len(self._open_left),
            blinks_detected=len(self._blinks),
            calibrated_at=now_iso,
        )
        self.last_result = result
        self.phase = CalibrationPhase.FAILED
        return EarCalibrationStatus(
            phase=CalibrationPhase.FAILED,
            progress=0.0,
            remaining_sec=0.0,
            blinks_detected=len(self._blinks),
            blinks_required=self.target_blinks,
            message=reason,
            result=result,
        )
