"""Nhận diện cử chỉ khuôn mặt/mắt (Pose-Compensated EAR, Schmitt Hysteresis, Smart Dwell) & ánh xạ 6-DOF + Iris-Fine.

Cải tiến Wave 2:
- `BlinkGestureDetector`: bù góc đầu (Pitch-EAR & Yaw-EAR coupling -> nhìn xuống không Pause giả, nhìn mép không Click giả),
  bilateral refractory window chống chớp tự nhiên lệch pha, Schmitt hysteresis chống mắt sụp spam click, và max_dt guard chống camera lag.
- `DwellClickDetector`: EMA centroid, leaky decay chống cliff-reset 90%->0% cho người run đầu, drag-safe (không tự hủy kéo thả),
  và stale-frame guard chặn tuyệt đối Phantom Dwell Click khi webcam treo.
- `HeadPoseMapper`: hỗ trợ bù khoảng cách 3D (`tz_mm`) và Head-Coarse / Iris-Fine precision boost.
- `ProportionalScrollController`: cuộn mượt tỷ lệ theo góc gật đầu (`pitch_deg`) không cần hô khẩu lệnh lặp lại.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Optional, Sequence, Tuple

from .config import BlinkConfig, DwellConfig, HeadMappingConfig

Point2D = Tuple[float, float]


def compute_ear(eye_points: Sequence[Point2D]) -> float:
    """Tính Eye Aspect Ratio (EAR) từ 6 điểm quanh mắt (Soukupová & Čech, 2016)."""
    if len(eye_points) != 6:
        raise ValueError("compute_ear yêu cầu đúng 6 điểm quanh mắt.")
    p1, p2, p3, p4, p5, p6 = eye_points
    v1 = math.hypot(p2[0] - p6[0], p2[1] - p6[1])
    v2 = math.hypot(p3[0] - p5[0], p3[1] - p5[1])
    h = math.hypot(p1[0] - p4[0], p1[1] - p4[1])
    if h < 1e-6:
        return 0.0
    return (v1 + v2) / (2.0 * h)


def compute_mar(mouth_points: Sequence[Point2D]) -> float:
    """Tính Mouth Aspect Ratio (MAR) từ 4 điểm miệng: [trái, phải, trên, dưới] (kẹp trần an toàn <= 3.0)."""
    if len(mouth_points) != 4:
        raise ValueError("compute_mar yêu cầu đúng 4 điểm miệng.")
    left, right, top, bottom = mouth_points
    horiz = math.hypot(right[0] - left[0], right[1] - left[1])
    vert = math.hypot(bottom[0] - top[0], bottom[1] - top[1])
    if horiz < 1e-6:
        return 0.0
    return min(3.0, vert / horiz)


def _percentile(values: Sequence[float], q: float) -> float:
    """Tính phân vị q in [0, 1] thuần Python (không phụ thuộc numpy)."""
    ordered = sorted(float(v) for v in values)
    if not ordered:
        return 0.0
    if len(ordered) == 1:
        return ordered[0]
    pos = max(0.0, min(1.0, q)) * (len(ordered) - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return ordered[lo]
    frac = pos - lo
    return ordered[lo] * (1.0 - frac) + ordered[hi] * frac


class HeadPoseMapper:
    """Ánh xạ hướng đầu sang vùng màn hình đích (6-DOF + Bù độ sâu tz + Head-Coarse/Iris-Fine + 2D fallback)."""

    def __init__(
        self,
        cfg: HeadMappingConfig,
        screen_width: int,
        screen_height: int,
        origin_x: int = 0,
        origin_y: int = 0,
    ) -> None:
        self.cfg = cfg
        self.origin_x = int(origin_x)
        self.origin_y = int(origin_y)
        self.screen_width = max(1, int(screen_width))
        self.screen_height = max(1, int(screen_height))
        self.sensitivity_scale: float = 1.0
        self._tz_ema: Optional[float] = None
        self._last_pose_ts: Optional[float] = None
        self._last_yaw: Optional[float] = None
        self._last_pitch: Optional[float] = None
        self._iris_ema_x: float = 0.0
        self._iris_ema_y: float = 0.0
        self._iris_has_signal: bool = False
        self._last_raw_iris_x: Optional[float] = None
        self._last_raw_iris_y: Optional[float] = None

    def update_screen_bounds(self, width: int, height: int, origin_x: int = 0, origin_y: int = 0) -> None:
        self.origin_x = int(origin_x)
        self.origin_y = int(origin_y)
        self.screen_width = max(1, int(width))
        self.screen_height = max(1, int(height))

    def set_sensitivity_scale(self, scale: float) -> None:
        """Đặt hệ số nhân độ nhạy đầu không phá hủy hiệu chuẩn (dùng cho Per-App Profiles)."""
        try:
            val = float(scale)
        except (TypeError, ValueError):
            val = 1.0
        if not math.isfinite(val):
            val = 1.0
        self.sensitivity_scale = max(0.5, min(1.8, val))

    def map_to_screen(self, norm_x: float, norm_y: float) -> Tuple[float, float]:
        """Ánh xạ chế độ 2D từ tọa độ mũi chuẩn hóa [0..1] (tương thích v1 & fallback)."""
        if not (math.isfinite(norm_x) and math.isfinite(norm_y)):
            return (
                self.origin_x + (self.screen_width - 1) * 0.5,
                self.origin_y + (self.screen_height - 1) * 0.5,
            )

        x_span = max(1e-4, self.cfg.x_max - self.cfg.x_min)
        y_span = max(1e-4, self.cfg.y_max - self.cfg.y_min)

        rx = (norm_x - self.cfg.x_min) / x_span
        ry = (norm_y - self.cfg.y_min) / y_span

        if self.cfg.invert_x:
            rx = 1.0 - rx

        if abs(self.sensitivity_scale - 1.0) > 1e-6:
            rx = 0.5 + (rx - 0.5) * self.sensitivity_scale
            ry = 0.5 + (ry - 0.5) * self.sensitivity_scale

        rx = self._apply_center_curve(rx, self.cfg.gain_exponent)
        ry = self._apply_center_curve(ry, self.cfg.gain_exponent)

        px = self.origin_x + max(0.0, min(1.0, rx)) * (self.screen_width - 1)
        py = self.origin_y + max(0.0, min(1.0, ry)) * (self.screen_height - 1)
        return px, py

    def map_pose_to_screen(
        self,
        yaw_deg: float,
        pitch_deg: float,
        tz_mm: Optional[float] = None,
    ) -> Tuple[float, float]:
        """Ánh xạ chế độ 6-DOF từ góc quay đầu (yaw_deg, pitch_deg), tùy chọn bù khoảng cách ngồi tz_mm."""
        if not (math.isfinite(yaw_deg) and math.isfinite(pitch_deg)):
            return (
                self.origin_x + (self.screen_width - 1) * 0.5,
                self.origin_y + (self.screen_height - 1) * 0.5,
            )

        adj_yaw = float(yaw_deg) - self.cfg.yaw_offset_deg
        adj_pitch = float(pitch_deg) - self.cfg.pitch_offset_deg
        if abs(self.sensitivity_scale - 1.0) > 1e-6:
            adj_yaw *= self.sensitivity_scale
            adj_pitch *= self.sensitivity_scale

        # Bù khoảng cách ngồi 3D nhẹ nhàng khi cúi gần hoặc ngả xa màn hình
        if (
            tz_mm is not None
            and math.isfinite(tz_mm)
            and tz_mm > 180.0
            and getattr(self.cfg, "depth_compensation", False)
        ):
            if self._tz_ema is None:
                self._tz_ema = float(tz_mm)
            else:
                self._tz_ema = 0.90 * self._tz_ema + 0.10 * float(tz_mm)
            ref_tz = max(250.0, float(getattr(self.cfg, "ref_tz_mm", 600.0)))
            ratio = self._tz_ema / ref_tz
            # Ngồi xa hơn (ratio > 1) -> tăng nhẹ góc hiệu dụng; ngồi gần (ratio < 1) -> giảm nhẹ
            depth_scale = max(0.80, min(1.25, 1.0 + 0.35 * (ratio - 1.0)))
            adj_yaw *= depth_scale
            adj_pitch *= depth_scale

        yaw_span = max(4.0, self.cfg.yaw_max_deg - self.cfg.yaw_min_deg)
        pitch_span = max(4.0, self.cfg.pitch_max_deg - self.cfg.pitch_min_deg)

        rx = (adj_yaw - self.cfg.yaw_min_deg) / yaw_span
        ry = (adj_pitch - self.cfg.pitch_min_deg) / pitch_span

        if self.cfg.invert_yaw:
            rx = 1.0 - rx
        if self.cfg.invert_pitch:
            ry = 1.0 - ry

        rx = self._apply_center_curve(rx, self.cfg.gain_exponent)
        ry = self._apply_center_curve(ry, self.cfg.gain_exponent)

        px = self.origin_x + max(0.0, min(1.0, rx)) * (self.screen_width - 1)
        py = self.origin_y + max(0.0, min(1.0, ry)) * (self.screen_height - 1)
        return px, py

    def map_telemetry(self, telemetry: Any, *, pause_auto_recenter: bool = False) -> Tuple[float, float]:
        """Tự chọn 6-DOF + bù khoảng cách + vi chỉnh Iris-Fine khi đầu đứng chậm; fallback 2D nếu pose không hợp lệ."""
        if (
            self.cfg.mode == "pose_6dof"
            and getattr(telemetry, "pose_valid", False)
            and getattr(telemetry, "yaw_deg", None) is not None
            and getattr(telemetry, "pitch_deg", None) is not None
        ):
            tz_val = getattr(telemetry, "tz_mm", 0.0)
            px, py = self.map_pose_to_screen(
                telemetry.yaw_deg,
                telemetry.pitch_deg,
                tz_mm=tz_val if (tz_val and tz_val > 180.0) else None,
            )

            # Tính vận tốc góc đầu (°/s) — giữ vận tốc thực cả khi dt >= 0.35s để không ép blend=0 khi webcam lag lúc nháy mắt
            ts = float(getattr(telemetry, "timestamp", 0.0))
            head_speed_dps = 0.0
            dt_pose = 0.0
            if (
                self._last_pose_ts is not None
                and self._last_yaw is not None
                and self._last_pitch is not None
                and ts > self._last_pose_ts
            ):
                dt_pose = ts - self._last_pose_ts
                head_speed_dps = math.hypot(
                    telemetry.yaw_deg - self._last_yaw,
                    telemetry.pitch_deg - self._last_pitch,
                ) / max(1e-4, dt_pose)
            self._last_pose_ts = ts
            self._last_yaw = float(telemetry.yaw_deg)
            self._last_pitch = float(telemetry.pitch_deg)

            # Smart Auto-Recenter (tùy chọn): theo dõi chậm xu hướng tụt tư thế/slouching mà không kéo lệch khi nhìn ra mép
            if (
                getattr(self.cfg, "auto_recenter_enabled", False)
                and not pause_auto_recenter
                and 0.0 < dt_pose < 0.35
                and head_speed_dps < 2.2
            ):
                mid_yaw = 0.5 * (self.cfg.yaw_min_deg + self.cfg.yaw_max_deg)
                mid_pitch = 0.5 * (self.cfg.pitch_min_deg + self.cfg.pitch_max_deg)
                rel_yaw = float(telemetry.yaw_deg) - self.cfg.yaw_offset_deg - mid_yaw
                rel_pitch = float(telemetry.pitch_deg) - self.cfg.pitch_offset_deg - mid_pitch
                # Chỉ thích nghi khi đang giữ đầu ổn định quanh vùng trung tính (chống trượt khi đọc mép màn hình)
                if abs(rel_yaw) <= 8.0 and abs(rel_pitch) <= 6.0:
                    rate = max(0.001, min(0.1, float(getattr(self.cfg, "auto_recenter_rate", 0.012))))
                    alpha_drift = min(0.05, rate * dt_pose)
                    step_y = max(-0.08, min(0.08, rel_yaw * alpha_drift))
                    step_p = max(-0.08, min(0.08, rel_pitch * alpha_drift))
                    self.cfg.yaw_offset_deg = max(-35.0, min(35.0, self.cfg.yaw_offset_deg + step_y))
                    self.cfg.pitch_offset_deg = max(-35.0, min(35.0, self.cfg.pitch_offset_deg + step_p))

            # Vi chỉnh mống mắt (Iris-Fine) với Blink-Freeze & Neutral Iris Calibration:
            # - Khi đang chớp/nháy mắt (iris=None): ĐÓNG BĂNG _iris_ema để con trỏ không nhảy ngược 36px ra khỏi nút!
            # - Chỉ xả dần khi người dùng quay đầu nhanh (>12°/s)
            iris_x = getattr(telemetry, "iris_offset_x", None)
            iris_y = getattr(telemetry, "iris_offset_y", None)
            gain = float(getattr(self.cfg, "iris_fine_gain_px", 36.0))
            if getattr(self.cfg, "iris_fine_enabled", False) and gain > 0.0:
                if iris_x is not None and iris_y is not None and math.isfinite(iris_x) and math.isfinite(iris_y):
                    self._last_raw_iris_x = float(iris_x)
                    self._last_raw_iris_y = float(iris_y)
                    nx = float(getattr(self.cfg, "neutral_iris_x", 0.0))
                    ny = float(getattr(self.cfg, "neutral_iris_y", 0.0))
                    adj_ix = max(-1.0, min(1.0, float(iris_x) - nx))
                    adj_iy = max(-1.0, min(1.0, float(iris_y) - ny))
                    if self.cfg.invert_yaw:
                        adj_ix = -adj_ix
                    if self.cfg.invert_pitch:
                        adj_iy = -adj_iy
                    self._iris_ema_x = 0.72 * self._iris_ema_x + 0.28 * adj_ix
                    self._iris_ema_y = 0.72 * self._iris_ema_y + 0.28 * adj_iy
                    self._iris_has_signal = True
                elif self._iris_has_signal and head_speed_dps > 12.0:
                    # Chỉ xả dần offset mống mắt khi đầu quay nhanh thật sự, không xóa khi nháy mắt click
                    self._iris_ema_x *= 0.75
                    self._iris_ema_y *= 0.75

                if self._iris_has_signal:
                    blend = max(0.0, min(1.0, 1.0 - max(0.0, head_speed_dps - 3.0) / 10.0))
                    if blend > 0.01:
                        px = max(
                            float(self.origin_x),
                            min(float(self.origin_x + self.screen_width - 1), px + self._iris_ema_x * gain * blend),
                        )
                        py = max(
                            float(self.origin_y),
                            min(float(self.origin_y + self.screen_height - 1), py + self._iris_ema_y * gain * blend),
                        )
            return px, py

        return self.map_to_screen(telemetry.head_x, telemetry.head_y)

    def recenter_pose(
        self,
        yaw_deg: float,
        pitch_deg: float,
        tz_mm: Optional[float] = None,
        iris_x: Optional[float] = None,
        iris_y: Optional[float] = None,
    ) -> None:
        """Đặt góc đầu + bias mống mắt hiện tại làm tâm màn hình (0.5, 0.5) và lưu khoảng cách tham chiếu."""
        if not (math.isfinite(yaw_deg) and math.isfinite(pitch_deg)):
            return
        mid_yaw = 0.5 * (self.cfg.yaw_min_deg + self.cfg.yaw_max_deg)
        mid_pitch = 0.5 * (self.cfg.pitch_min_deg + self.cfg.pitch_max_deg)
        self.cfg.yaw_offset_deg = round(float(yaw_deg) - mid_yaw, 3)
        self.cfg.pitch_offset_deg = round(float(pitch_deg) - mid_pitch, 3)
        if tz_mm is not None and math.isfinite(tz_mm) and 250.0 <= tz_mm <= 1500.0:
            self.cfg.ref_tz_mm = round(float(tz_mm), 1)
            self._tz_ema = float(tz_mm)
        ref_ix = iris_x if (iris_x is not None and math.isfinite(iris_x)) else self._last_raw_iris_x
        ref_iy = iris_y if (iris_y is not None and math.isfinite(iris_y)) else self._last_raw_iris_y
        if ref_ix is not None and ref_iy is not None:
            self.cfg.neutral_iris_x = round(max(-0.8, min(0.8, float(ref_ix))), 4)
            self.cfg.neutral_iris_y = round(max(-0.8, min(0.8, float(ref_iy))), 4)
        self._iris_ema_x = 0.0
        self._iris_ema_y = 0.0

    @staticmethod
    def _apply_center_curve(val: float, exp: float) -> float:
        if not math.isfinite(val):
            return 0.5
        safe_exp = max(0.2, min(4.0, float(exp) if math.isfinite(exp) else 1.0))
        clamped = max(0.0, min(1.0, val))
        centered = (clamped - 0.5) * 2.0
        curved = math.copysign(abs(centered) ** safe_exp, centered)
        return curved * 0.5 + 0.5

    def calibrate_from_samples(self, xs: Sequence[float], ys: Sequence[float]) -> None:
        """Hiệu chuẩn 4 góc cho chế độ 2D (chống outlier bằng phân vị 5%–95% khi đủ >= 10 mẫu)."""
        valid_x = [float(v) for v in xs if math.isfinite(v)]
        valid_y = [float(v) for v in ys if math.isfinite(v)]
        if len(valid_x) < 2 or len(valid_y) < 2:
            return
        if len(valid_x) >= 10 and len(valid_y) >= 10:
            lo_x, hi_x = _percentile(valid_x, 0.05), _percentile(valid_x, 0.95)
            lo_y, hi_y = _percentile(valid_y, 0.05), _percentile(valid_y, 0.95)
            if hi_x - lo_x >= 0.04 and hi_y - lo_y >= 0.04:
                self.cfg.x_min, self.cfg.x_max = round(lo_x, 4), round(hi_x, 4)
                self.cfg.y_min, self.cfg.y_max = round(lo_y, 4), round(hi_y, 4)
                return
        self.cfg.x_min = min(valid_x)
        self.cfg.x_max = max(valid_x)
        self.cfg.y_min = min(valid_y)
        self.cfg.y_max = max(valid_y)

    def calibrate_pose_from_samples(
        self,
        yaws: Sequence[float],
        pitches: Sequence[float],
        min_span_deg: float = 8.0,
        tzs: Optional[Sequence[float]] = None,
    ) -> bool:
        """Hiệu chuẩn biên độ quay đầu 6-DOF bằng phân vị 5%–95% (và lưu khoảng cách ngồi tham chiếu)."""
        valid_y = [float(v) for v in yaws if math.isfinite(v)]
        valid_p = [float(v) for v in pitches if math.isfinite(v)]
        if len(valid_y) < 6 or len(valid_p) < 6:
            return False
        lo_y = _percentile(valid_y, 0.05)
        hi_y = _percentile(valid_y, 0.95)
        lo_p = _percentile(valid_p, 0.05)
        hi_p = _percentile(valid_p, 0.95)

        if (hi_y - lo_y) < min_span_deg or (hi_p - lo_p) < min_span_deg:
            return False

        mid_y = 0.5 * (lo_y + hi_y)
        mid_p = 0.5 * (lo_p + hi_p)
        half_y = 0.5 * (hi_y - lo_y)
        half_p = 0.5 * (hi_p - lo_p)

        self.cfg.yaw_offset_deg = round(mid_y, 3)
        self.cfg.pitch_offset_deg = round(mid_p, 3)
        self.cfg.yaw_min_deg = round(-half_y, 3)
        self.cfg.yaw_max_deg = round(half_y, 3)
        self.cfg.pitch_min_deg = round(-half_p, 3)
        self.cfg.pitch_max_deg = round(half_p, 3)

        if tzs:
            valid_tz = [float(z) for z in tzs if math.isfinite(z) and 250.0 <= z <= 1500.0]
            if valid_tz:
                self.cfg.ref_tz_mm = round(_percentile(valid_tz, 0.5), 1)
                self._tz_ema = self.cfg.ref_tz_mm
        return True


class ProportionalScrollController:
    """Cuộn tài liệu/web mượt tỷ lệ theo góc gật đầu (pitch_deg hoặc fallback head_y 2D), có lối thoát không chạm cho Dwell-only."""

    def __init__(
        self,
        deadzone_deg: float = 4.5,
        gain: float = 1.0,
        max_notches_per_sec: float = 18.0,
        invert_pitch: bool = False,
        neutral_exit_sec: float = 2.8,
        yaw_exit_deg: float = 19.0,
    ) -> None:
        self.deadzone_deg = max(1.0, float(deadzone_deg))
        self.gain = max(0.2, float(gain))
        self.max_notches_per_sec = max(2.0, float(max_notches_per_sec))
        self.invert_pitch = bool(invert_pitch)
        self.neutral_exit_sec = max(1.0, float(neutral_exit_sec))
        self.yaw_exit_deg = max(10.0, float(yaw_exit_deg))
        self.active: bool = False
        self._anchor_pitch: Optional[float] = None
        self._anchor_yaw: Optional[float] = None
        self._anchor_head_y: Optional[float] = None
        self._source_mode: Optional[str] = None
        self._accumulator: float = 0.0
        self._last_ts: Optional[float] = None
        self._has_scrolled: bool = False
        self._neutral_hold_sec: float = 0.0
        self._yaw_exit_hold_sec: float = 0.0

    def start(
        self,
        anchor_pitch_deg: float,
        timestamp: float,
        *,
        anchor_yaw_deg: Optional[float] = None,
        anchor_head_y: Optional[float] = None,
        invert_pitch: Optional[bool] = None,
    ) -> None:
        self.active = True
        self._anchor_pitch = float(anchor_pitch_deg) if math.isfinite(anchor_pitch_deg) else 0.0
        self._anchor_yaw = float(anchor_yaw_deg) if (anchor_yaw_deg is not None and math.isfinite(anchor_yaw_deg)) else None
        self._anchor_head_y = float(anchor_head_y) if (anchor_head_y is not None and math.isfinite(anchor_head_y)) else None
        self._source_mode = None
        if invert_pitch is not None:
            self.invert_pitch = bool(invert_pitch)
        self._accumulator = 0.0
        self._last_ts = float(timestamp)
        self._has_scrolled = False
        self._neutral_hold_sec = 0.0
        self._yaw_exit_hold_sec = 0.0

    def stop(self) -> None:
        self.active = False
        self._anchor_pitch = None
        self._anchor_yaw = None
        self._anchor_head_y = None
        self._source_mode = None
        self._accumulator = 0.0
        self._last_ts = None
        self._has_scrolled = False
        self._neutral_hold_sec = 0.0
        self._yaw_exit_hold_sec = 0.0

    def update_with_exit(
        self,
        pitch_deg: Optional[float],
        timestamp: float,
        *,
        yaw_deg: Optional[float] = None,
        head_y: Optional[float] = None,
    ) -> Tuple[int, bool]:
        """Trả về `(notches, exit_requested)` hỗ trợ fallback 2D, đảo chiều pitch và thoát không chạm cho Dwell-only."""
        if not self.active or not math.isfinite(timestamp):
            return 0, False

        # Fallback sang tọa độ mũi 2D nếu mất pose 6-DOF (re-anchor khi đổi nguồn 6-DOF <-> 2D để không cuộn vọt)
        eff_pitch: Optional[float] = None
        new_mode: Optional[str] = None
        if pitch_deg is not None and math.isfinite(pitch_deg):
            eff_pitch = float(pitch_deg)
            new_mode = "6dof"
        elif head_y is not None and math.isfinite(head_y):
            new_mode = "2d"
            if (self._source_mode == "6dof") or self._anchor_head_y is None:
                self._anchor_head_y = float(head_y)
                self._anchor_pitch = 0.0
                self._source_mode = "2d"
                self._accumulator = 0.0
                self._last_ts = float(timestamp)
                return 0, False
            eff_pitch = (float(head_y) - self._anchor_head_y) * 90.0
            if self._anchor_pitch is None:
                self._anchor_pitch = 0.0

        if eff_pitch is None or new_mode is None:
            return 0, False

        if self._source_mode == "2d" and new_mode == "6dof":
            self._source_mode = "6dof"
            self._anchor_pitch = eff_pitch
            self._accumulator = 0.0
            self._last_ts = float(timestamp)
            return 0, False
        self._source_mode = new_mode

        if self._anchor_pitch is None:
            self._anchor_pitch = eff_pitch
            self._last_ts = float(timestamp)
            return 0, False
        if self._last_ts is None:
            self._last_ts = float(timestamp)
            return 0, False

        dt = float(timestamp) - self._last_ts
        if dt <= 0.0 or dt > 0.35:
            self._last_ts = float(timestamp)
            return 0, False
        self._last_ts = float(timestamp)

        # Lối thoát không chạm 1: quay đầu sang ngang rõ rệt (> yaw_exit_deg trong 0.28s)
        if yaw_deg is not None and math.isfinite(yaw_deg):
            if self._anchor_yaw is None:
                self._anchor_yaw = float(yaw_deg)
            elif abs(float(yaw_deg) - self._anchor_yaw) >= self.yaw_exit_deg:
                self._yaw_exit_hold_sec += dt
                if self._yaw_exit_hold_sec >= 0.28:
                    return 0, True
            else:
                self._yaw_exit_hold_sec = max(0.0, self._yaw_exit_hold_sec - dt * 2.0)

        delta_deg = eff_pitch - self._anchor_pitch
        if self.invert_pitch:
            delta_deg = -delta_deg

        if abs(delta_deg) <= self.deadzone_deg:
            self._accumulator *= 0.5
            # Lối thoát không chạm 2: sau khi đã cuộn xong, giữ đầu yên ở trung tính >= neutral_exit_sec
            if self._has_scrolled:
                self._neutral_hold_sec += dt
                if self._neutral_hold_sec >= self.neutral_exit_sec:
                    return 0, True
            return 0, False

        self._neutral_hold_sec = 0.0
        # Pitch > 0 (gật xuống) -> cuộn xuống (delta âm); Pitch < 0 (ngước lên) -> cuộn lên (delta dương)
        excess = abs(delta_deg) - self.deadzone_deg
        rate = min(self.max_notches_per_sec, (excess ** 1.35) * 0.45 * self.gain)
        signed_rate = -rate if delta_deg > 0 else rate
        self._accumulator += signed_rate * dt

        notches = int(math.trunc(self._accumulator))
        if notches != 0:
            self._accumulator -= float(notches)
            self._has_scrolled = True
        return notches, False

    def update(self, pitch_deg: Optional[float], timestamp: float) -> int:
        """Trả về số nấc cuộn nguyên (dương = cuộn lên, âm = cuộn xuống) cần gửi trong tick này."""
        notches, _ = self.update_with_exit(pitch_deg, timestamp)
        return notches


@dataclass
class HotCornerState:
    corner: Optional[str]
    action: Optional[str]
    progress: float
    triggered: bool


class HotCornerDetector:
    """Phát hiện giữ đầu tại 4 góc nóng màn hình (Hot-Corner Triggers) cho người dùng Dwell-only / ALS 100% không chạm."""

    def __init__(
        self,
        corner_size_px: int = 56,
        hold_sec: float = 0.65,
        cooldown_sec: float = 1.6,
        actions: Optional[dict[str, str]] = None,
    ) -> None:
        self.corner_size_px = max(24, int(corner_size_px))
        self.hold_sec = max(0.25, float(hold_sec))
        self.cooldown_sec = max(0.4, float(cooldown_sec))
        self.actions: dict[str, str] = dict(
            actions
            or {
                "top_left": "radial_menu",
                "bottom_left": "scroll_mode_toggle",
                "top_right": "precision_toggle",
                "bottom_right": "recenter_pose",
            }
        )
        self._active_corner: Optional[str] = None
        self._enter_ts: Optional[float] = None
        self._armed_corner: Optional[str] = None
        self._last_trigger_ts: float = -10.0

    def reset(self) -> None:
        self._active_corner = None
        self._enter_ts = None
        self._armed_corner = None

    def _detect_corner(
        self,
        x: float,
        y: float,
        bounds: Tuple[int, int, int, int],
    ) -> Optional[str]:
        ox, oy, w, h = bounds
        x1 = ox + max(1, w) - 1
        y1 = oy + max(1, h) - 1
        sz = float(self.corner_size_px)
        in_left = (x - ox) <= sz
        in_right = (x1 - x) <= sz
        in_top = (y - oy) <= sz
        in_bottom = (y1 - y) <= sz
        if in_top and in_left:
            return "top_left"
        if in_top and in_right:
            return "top_right"
        if in_bottom and in_left:
            return "bottom_left"
        if in_bottom and in_right:
            return "bottom_right"
        return None

    def update(
        self,
        x: float,
        y: float,
        timestamp: float,
        bounds: Tuple[int, int, int, int],
        *,
        enabled: bool = True,
        frame_age_sec: float = 0.0,
    ) -> HotCornerState:
        if not enabled or not (math.isfinite(x) and math.isfinite(y) and math.isfinite(timestamp)):
            self._active_corner = None
            self._enter_ts = None
            return HotCornerState(None, None, 0.0, False)
        if frame_age_sec > 0.25:
            self._active_corner = None
            self._enter_ts = None
            return HotCornerState(None, None, 0.0, False)

        corner = self._detect_corner(x, y, bounds)
        if corner is None:
            self._active_corner = None
            self._enter_ts = None
            self._armed_corner = None
            return HotCornerState(None, None, 0.0, False)

        action = (self.actions.get(corner) or "").strip()
        if not action or corner == self._armed_corner:
            return HotCornerState(corner, action or None, 0.0, False)

        if timestamp - self._last_trigger_ts < self.cooldown_sec:
            return HotCornerState(corner, action, 0.0, False)

        if self._active_corner != corner or self._enter_ts is None:
            self._active_corner = corner
            self._enter_ts = timestamp
            return HotCornerState(corner, action, 0.0, False)

        elapsed = max(0.0, timestamp - self._enter_ts)
        progress = min(1.0, elapsed / self.hold_sec)
        if progress >= 1.0:
            self._last_trigger_ts = timestamp
            self._armed_corner = corner
            self._active_corner = None
            self._enter_ts = None
            return HotCornerState(corner, action, 1.0, True)

        return HotCornerState(corner, action, progress, False)


class MouthGestureDetector:
    """Kích hoạt cử chỉ không chạm bằng há miệng giữ ổn định (tận dụng `mouth_scroll_mar_threshold`)."""

    def __init__(
        self,
        mar_threshold: float = 0.55,
        hold_sec: float = 0.75,
        cooldown_sec: float = 1.6,
        action: str = "scroll_mode_toggle",
    ) -> None:
        self.mar_threshold = max(0.25, float(mar_threshold))
        self.hold_sec = max(0.25, float(hold_sec))
        self.cooldown_sec = max(0.5, float(cooldown_sec))
        self.action = action
        self._open_start_ts: Optional[float] = None
        self._latched: bool = False
        self._last_trigger_ts: float = -10.0

    def reset(self) -> None:
        self._open_start_ts = None
        self._latched = False

    def update(self, mouth_mar: float, timestamp: float, *, enabled: bool = True) -> Optional[str]:
        if not enabled or not (math.isfinite(mouth_mar) and math.isfinite(timestamp)):
            self._open_start_ts = None
            return None

        if mouth_mar < self.mar_threshold * 0.72:
            self._latched = False
            self._open_start_ts = None
            return None

        if self._latched or (timestamp - self._last_trigger_ts < self.cooldown_sec):
            return None

        if mouth_mar >= self.mar_threshold:
            if self._open_start_ts is None:
                self._open_start_ts = timestamp
                return None
            if (timestamp - self._open_start_ts) >= self.hold_sec:
                self._latched = True
                self._open_start_ts = None
                self._last_trigger_ts = timestamp
                return self.action
        else:
            self._open_start_ts = None
        return None


class BlinkGestureDetector:
    """Phát hiện nháy mắt trái (left_click), nháy mắt phải (right_click), nhắm giữ 2 mắt (toggle_pause).

    Cải tiến Wave 2:
    - Pose-Compensated EAR: bù sụp mi sinh lý khi nhìn xuống (Pitch > 6°) và che khuất góc khi quay đầu (|Yaw| > 15°).
    - Bilateral Refractory Window: chống chớp mắt tự nhiên lệch pha 1 frame bắn nhầm left_click/right_click.
    - Schmitt Trigger Hysteresis: chống mắt mỏi sụp dao động quanh ngưỡng làm nhả latch & spam click.
    - Max-dt Guard: chặn trường hợp camera lag 0.5s biến 1 frame nhắm thành toggle_pause giả.
    """

    _NOMINAL_FRAME_SEC = 1.0 / 30.0
    _MAX_CONTIGUOUS_DT = 0.25

    def __init__(self, cfg: BlinkConfig) -> None:
        self.cfg = cfg
        self._left_frames = 0
        self._right_frames = 0
        self._both_frames = 0
        self._left_start_ts: Optional[float] = None
        self._right_start_ts: Optional[float] = None
        self._both_start_ts: Optional[float] = None
        self._left_latched = False
        self._right_latched = False
        self._both_latched = False
        self._was_both_closed = False
        self._bilateral_block_until = -10.0
        self._last_trigger_ts = -10.0
        self._last_sample_ts: Optional[float] = None
        self._ema_left_open: Optional[float] = cfg.left_open_ear
        self._ema_right_open: Optional[float] = cfg.right_open_ear

    def reset(self, preserve_latches: bool = False) -> None:
        self._left_frames = 0
        self._right_frames = 0
        self._both_frames = 0
        self._left_start_ts = None
        self._right_start_ts = None
        self._both_start_ts = None
        self._was_both_closed = False
        if not preserve_latches:
            self._left_latched = False
            self._right_latched = False
            self._both_latched = False
            self._bilateral_block_until = -10.0
            # Đồng bộ lại baseline mở mắt mới nhất sau khi người dùng vừa hiệu chuẩn EAR
            self._ema_left_open = self.cfg.left_open_ear
            self._ema_right_open = self.cfg.right_open_ear

    def _min_wink_duration(self) -> float:
        explicit = getattr(self.cfg, "min_wink_sec", None)
        if explicit is not None and explicit > 0:
            return float(explicit)
        return max(0.0, (max(1, int(self.cfg.min_frames)) - 1) * self._NOMINAL_FRAME_SEC * 0.85)

    def _long_blink_duration(self) -> float:
        explicit = getattr(self.cfg, "long_blink_sec", None)
        if explicit is not None and explicit > 0:
            return float(explicit)
        return max(0.05, (max(2, int(self.cfg.long_blink_frames)) - 1) * self._NOMINAL_FRAME_SEC * 0.85)

    def _pose_adjusted_thresholds(
        self,
        pitch_deg: Optional[float],
        yaw_deg: Optional[float],
    ) -> Tuple[float, float, float]:
        left_thr = self.cfg.left_ear_threshold if self.cfg.left_ear_threshold is not None else self.cfg.ear_threshold
        right_thr = self.cfg.right_ear_threshold if self.cfg.right_ear_threshold is not None else self.cfg.ear_threshold
        diff = self.cfg.wink_diff_threshold

        # Thích nghi mỏi mắt an toàn: khi _ema_left_open/_ema_right_open hạ nhẹ cuối ngày, co tỷ lệ ngưỡng theo (kẹp 0.78..1.05)
        if float(getattr(self.cfg, "fatigue_ema_alpha", 0.0)) > 0.0:
            if self._ema_left_open is not None and self.cfg.left_open_ear and self.cfg.left_open_ear > 0.12:
                ratio_l = max(0.78, min(1.05, self._ema_left_open / self.cfg.left_open_ear))
                left_thr *= ratio_l
            if self._ema_right_open is not None and self.cfg.right_open_ear and self.cfg.right_open_ear > 0.12:
                ratio_r = max(0.78, min(1.05, self._ema_right_open / self.cfg.right_open_ear))
                right_thr *= ratio_r

        if not getattr(self.cfg, "pose_compensation", True):
            return max(0.05, left_thr), max(0.05, right_thr), diff

        # Khi nhìn xuống (pitch > 6°), mi trên hạ sinh lý + co ngắn phối cảnh (~1.2%/độ) -> hạ ngưỡng tương ứng
        if pitch_deg is not None and math.isfinite(pitch_deg) and pitch_deg > 6.0:
            eff_pitch = min(35.0, float(pitch_deg) - 4.0)
            scale = max(0.55, 1.0 - 0.012 * eff_pitch)
            left_thr *= scale
            right_thr *= scale

        # Khi quay đầu ra mép ngang (|yaw| > 15°), mắt xa camera bị co ngắn -> tăng độ lệch yêu cầu & bù nhẹ mắt xa
        if yaw_deg is not None and math.isfinite(yaw_deg) and abs(yaw_deg) > 15.0:
            excess_yaw = min(30.0, abs(float(yaw_deg)) - 15.0)
            diff = diff + 0.0028 * excess_yaw
            far_scale = max(0.72, 1.0 - 0.008 * excess_yaw)
            if yaw_deg > 0:
                right_thr *= far_scale
            else:
                left_thr *= far_scale

        return max(0.05, left_thr), max(0.05, right_thr), diff

    def update(
        self,
        left_ear: float,
        right_ear: float,
        timestamp: float,
        *,
        pitch_deg: Optional[float] = None,
        yaw_deg: Optional[float] = None,
    ) -> Optional[str]:
        if not (math.isfinite(left_ear) and math.isfinite(right_ear) and math.isfinite(timestamp)):
            return None
        if self._last_sample_ts is not None and timestamp <= self._last_sample_ts:
            return None

        # Chặn camera lag (dt > 0.25s): reset chuỗi frame đang đếm để không nổ Pause/Wink giả
        if self._last_sample_ts is not None and (timestamp - self._last_sample_ts) > self._MAX_CONTIGUOUS_DT:
            self._left_frames = 0
            self._right_frames = 0
            self._both_frames = 0
            self._left_start_ts = None
            self._right_start_ts = None
            self._both_start_ts = None
        self._last_sample_ts = timestamp

        left_thr, right_thr, diff = self._pose_adjusted_thresholds(pitch_deg, yaw_deg)
        hyst = max(0.0, float(getattr(self.cfg, "hysteresis_margin", 0.018)))

        left_closed = left_ear < left_thr
        right_closed = right_ear < right_thr
        left_clearly_open = left_ear >= (left_thr + hyst)
        right_clearly_open = right_ear >= (right_thr + hyst)

        # Schmitt Trigger Hysteresis: chỉ nhả latch khi mắt mở vượt qua ngưỡng + dải trễ (chống mắt sụp spam click)
        if left_clearly_open:
            self._left_latched = False
        if right_clearly_open:
            self._right_latched = False
        if left_clearly_open and right_clearly_open:
            self._both_latched = False

        # Theo dõi chậm baseline mở mắt (nếu bật thích nghi mỏi mắt cuối ngày)
        ema_a = float(getattr(self.cfg, "fatigue_ema_alpha", 0.0))
        if ema_a > 0.0 and left_clearly_open and right_clearly_open:
            self._ema_left_open = left_ear if self._ema_left_open is None else (1.0 - ema_a) * self._ema_left_open + ema_a * left_ear
            self._ema_right_open = right_ear if self._ema_right_open is None else (1.0 - ema_a) * self._ema_right_open + ema_a * right_ear

        # Vừa kết thúc một cú nhắm cả 2 mắt (chớp tự nhiên) -> mở cửa sổ ức chế wink để chống lệch pha 1 frame
        if self._was_both_closed and not (left_closed and right_closed):
            refrac = max(0.0, float(getattr(self.cfg, "bilateral_refractory_sec", 0.16)))
            if refrac > 0.0:
                self._bilateral_block_until = max(self._bilateral_block_until, timestamp + refrac)
            self._was_both_closed = False

        if timestamp - self._last_trigger_ts < self.cfg.cooldown_sec:
            if left_closed and right_closed:
                self._was_both_closed = True
            return None

        if left_closed and right_closed:
            self._was_both_closed = True
            self._left_frames = 0
            self._right_frames = 0
            self._left_start_ts = None
            self._right_start_ts = None
            if self._both_latched:
                return None

            if self._both_start_ts is None:
                self._both_start_ts = timestamp
            self._both_frames += 1
            elapsed = max(0.0, timestamp - self._both_start_ts)
            if self._both_frames >= 2 and elapsed >= self._long_blink_duration():
                self._both_frames = 0
                self._both_start_ts = None
                self._both_latched = True
                self._last_trigger_ts = timestamp
                return "toggle_pause"
            return None

        self._both_frames = 0
        self._both_start_ts = None

        # Trong cửa sổ ức chế sau chớp 2 mắt tự nhiên -> bỏ qua wink 1 mắt
        if timestamp < self._bilateral_block_until:
            self._left_frames = 0
            self._right_frames = 0
            self._left_start_ts = None
            self._right_start_ts = None
            return None

        open_l = self._ema_left_open if self._ema_left_open is not None else self.cfg.left_open_ear
        open_r = self._ema_right_open if self._ema_right_open is not None else self.cfg.right_open_ear
        if open_l is not None and open_r is not None:
            left_drop = open_l - left_ear
            right_drop = open_r - right_ear
            left_wink_margin = left_drop - right_drop
            right_wink_margin = right_drop - left_drop
        else:
            left_wink_margin = right_ear - left_ear
            right_wink_margin = left_ear - right_ear

        min_wink_sec = self._min_wink_duration()
        min_frames = max(1, int(self.cfg.min_frames))

        if left_closed and left_wink_margin >= diff and not self._left_latched:
            self._right_frames = 0
            self._right_start_ts = None
            if self._left_start_ts is None:
                self._left_start_ts = timestamp
            self._left_frames += 1
            elapsed = max(0.0, timestamp - self._left_start_ts)
            if self._left_frames >= min_frames and elapsed >= min_wink_sec:
                self._left_frames = 0
                self._left_start_ts = None
                self._left_latched = True
                self._last_trigger_ts = timestamp
                return "left_click"
        elif right_closed and right_wink_margin >= diff and not self._right_latched:
            self._left_frames = 0
            self._left_start_ts = None
            if self._right_start_ts is None:
                self._right_start_ts = timestamp
            self._right_frames += 1
            elapsed = max(0.0, timestamp - self._right_start_ts)
            if self._right_frames >= min_frames and elapsed >= min_wink_sec:
                self._right_frames = 0
                self._right_start_ts = None
                self._right_latched = True
                self._last_trigger_ts = timestamp
                return "right_click"
        else:
            self._left_frames = 0
            self._right_frames = 0
            self._left_start_ts = None
            self._right_start_ts = None

        return None


@dataclass
class DwellState:
    progress: float
    triggered: bool


class DwellClickDetector:
    """Dwell Click thông minh: EMA Centroid + Leaky Decay chống run + Drag-Safe + Stale-Frame Guard."""

    def __init__(self, cfg: DwellConfig) -> None:
        self.cfg = cfg
        self._anchor: Optional[Point2D] = None
        self._progress: float = 0.0
        self._last_ts: Optional[float] = None
        self._last_click_ts: float = -10.0
        self._last_click_pos: Optional[Point2D] = None
        self._needs_rearm: bool = False
        self._was_enabled: bool = bool(cfg.enabled)
        self._was_dragging: bool = False
        self._drag_origin: Optional[Point2D] = None

    def reset(self) -> None:
        self._anchor = None
        self._progress = 0.0
        self._last_ts = None
        self._needs_rearm = False
        self._last_click_pos = None
        self._drag_origin = None
        self._was_dragging = False

    def update(
        self,
        x: float,
        y: float,
        timestamp: float,
        *,
        is_dragging: bool = False,
        frame_age_sec: float = 0.0,
    ) -> DwellState:
        if not self.cfg.enabled:
            if self._was_enabled:
                self.reset()
                self._was_enabled = False
            return DwellState(progress=0.0, triggered=False)

        if not self._was_enabled:
            self.reset()
            self._was_enabled = True

        if not (math.isfinite(x) and math.isfinite(y) and math.isfinite(timestamp)):
            return DwellState(progress=0.0, triggered=False)

        # Chặn Phantom Dwell Click khi webcam treo / khung hình đã quá cũ (kẹp theo hold_sec cho Dwell nhanh 0.35s)
        drag_safe = bool(getattr(self.cfg, "drag_safe", True))
        active_hold = (
            max(0.2, float(getattr(self.cfg, "drag_drop_hold_sec", 1.35)))
            if (is_dragging and drag_safe)
            else max(0.1, float(self.cfg.hold_sec))
        )
        stale_limit = min(
            float(getattr(self.cfg, "stale_frame_sec", 0.45)),
            max(0.15, active_hold * 0.45),
        )
        if math.isfinite(frame_age_sec) and frame_age_sec > stale_limit:
            self._anchor = None
            self._progress = 0.0
            self._last_ts = timestamp
            return DwellState(progress=0.0, triggered=False)
        # Khi tick HUD lặp lại trên frame cũ (0.12s < frame_age <= stale_limit), đóng băng tiến độ thay vì cộng dồn giả
        if math.isfinite(frame_age_sec) and frame_age_sec > 0.12:
            self._last_ts = timestamp
            return DwellState(progress=self._progress, triggered=False)

        # Theo dõi chuyển trạng thái kéo-thả để không tự hủy drag ngay tại chỗ
        if is_dragging and not self._was_dragging:
            self._was_dragging = True
            self._drag_origin = (x, y)
            self._anchor = None
            self._progress = 0.0
            self._last_ts = timestamp
        elif not is_dragging and self._was_dragging:
            self._was_dragging = False
            self._drag_origin = None

        # Nếu đang kéo-thả và chưa di chuyển ra đủ xa điểm bắt đầu kéo -> tạm khóa Dwell
        if is_dragging and drag_safe and self._drag_origin is not None:
            min_drag_dist = float(getattr(self.cfg, "drag_min_distance_px", 40.0))
            if math.hypot(x - self._drag_origin[0], y - self._drag_origin[1]) < min_drag_dist:
                self._anchor = None
                self._progress = 0.0
                self._last_ts = timestamp
                return DwellState(progress=0.0, triggered=False)

        rearm_enabled = bool(getattr(self.cfg, "rearm_on_exit", True))
        if rearm_enabled and self._needs_rearm and self._last_click_pos is not None:
            exit_dist = math.hypot(x - self._last_click_pos[0], y - self._last_click_pos[1])
            if exit_dist <= self.cfg.radius_px * 1.15:
                self._last_ts = timestamp
                return DwellState(progress=0.0, triggered=False)
            self._needs_rearm = False
            self._anchor = None
            self._progress = 0.0

        if timestamp - self._last_click_ts < self.cfg.cooldown_sec:
            self._anchor = None
            self._progress = 0.0
            self._last_ts = timestamp
            return DwellState(progress=0.0, triggered=False)

        if self._anchor is None:
            self._anchor = (x, y)
            self._progress = 0.0
            self._last_ts = timestamp
            return DwellState(progress=0.0, triggered=False)

        dt = max(0.0, timestamp - self._last_ts) if self._last_ts is not None else 0.0
        self._last_ts = timestamp

        hold_sec = (
            max(0.2, float(getattr(self.cfg, "drag_drop_hold_sec", 1.35)))
            if (is_dragging and drag_safe)
            else max(0.1, float(self.cfg.hold_sec))
        )
        # Nếu UI/GC bị đóng băng dài bất thường (> max(1.25s, 1.35*hold_sec)) -> reset neo chống Phantom Click 1-tick
        if dt > max(1.25, hold_sec * 1.35):
            self._anchor = (x, y)
            self._progress = 0.0
            return DwellState(progress=0.0, triggered=False)

        dist = math.hypot(x - self._anchor[0], y - self._anchor[1])
        if dist <= self.cfg.radius_px:
            # EMA Centroid: trượt nhẹ tâm neo về giữa cụm dao động thực tế
            self._anchor = (0.92 * self._anchor[0] + 0.08 * x, 0.92 * self._anchor[1] + 0.08 * y)
            self._progress = min(1.0, self._progress + dt / hold_sec)
        else:
            decay = float(getattr(self.cfg, "leaky_decay_rate", 2.2))
            if decay > 0.0 and dist <= self.cfg.radius_px * 1.65 and self._progress > 0.0:
                # Vành đệm chống run (Leaky Decay): giảm dần thay vì xóa trắng 90% -> 0% ngay lập tức
                self._progress = max(0.0, self._progress - decay * dt)
                if self._progress <= 0.0:
                    self._anchor = (x, y)
            else:
                self._anchor = (x, y)
                self._progress = 0.0

        if self._progress >= 1.0:
            self._last_click_ts = timestamp
            self._last_click_pos = (x, y)
            self._needs_rearm = rearm_enabled
            self._anchor = None
            self._progress = 0.0
            return DwellState(progress=1.0, triggered=True)

        return DwellState(progress=self._progress, triggered=False)
