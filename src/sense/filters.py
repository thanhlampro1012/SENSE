"""Bộ lọc One-Euro đẳng hướng 2D (Casiez et al., CHI 2012) + 2-Frame Consistency Gate + Edge-Relaxed Deadzone.

Cải tiến Wave 2:
- Sửa đạo hàm One-Euro dùng mẫu thô trước đó `_x_filter.y` thay vì `_x_filter.s` -> đạt tính bất biến FPS (15/30/60 FPS).
- Chặn `dt > max_dt_sec` (sau Pause/Resume hoặc đứng camera) để không gây cursor teleport.
- Edge-Relaxed Deadzone: giữ vùng chống run hoàn hảo ở giữa màn hình nhưng tự động co bán kính deadzone về 0 khi tiến
  sát biên/góc màn hình (chạm trọn vẹn nút X, Taskbar, Start — Fitts infinite edges).
- 2-Frame Consistency Spike Gate: chặn nhiễu 1-frame nhưng cho thông suốt chuỗi quay đầu nhanh thật (0% stutter 50%).
- Hỗ trợ Precision / Sniper Mode (làm chậm vi chỉnh quanh tâm hiện tại để nhắm nút siêu nhỏ).
"""

from __future__ import annotations

import math
from typing import Optional, Tuple


class _LowPassFilter:
    def __init__(self, alpha: float) -> None:
        self.alpha = alpha
        self.initialized = False
        self.y = 0.0
        self.s = 0.0

    def filter(self, value: float, alpha: Optional[float] = None) -> float:
        if alpha is not None:
            self.alpha = alpha
        if not self.initialized:
            self.s = value
            self.initialized = True
        else:
            self.s = self.alpha * value + (1.0 - self.alpha) * self.s
        self.y = value
        return self.s


class OneEuroFilter:
    def __init__(
        self,
        min_cutoff: float = 1.0,
        beta: float = 0.04,
        d_cutoff: float = 1.0,
        max_dt_sec: float = 0.35,
    ) -> None:
        self.min_cutoff = max(1e-4, float(min_cutoff))
        self.beta = max(0.0, float(beta))
        self.d_cutoff = max(1e-4, float(d_cutoff))
        self.max_dt_sec = max(0.05, float(max_dt_sec))
        self._x_filter = _LowPassFilter(1.0)
        self._dx_filter = _LowPassFilter(1.0)
        self._last_time: Optional[float] = None

    @staticmethod
    def _alpha(cutoff: float, dt: float) -> float:
        tau = 1.0 / (2.0 * math.pi * max(1e-4, cutoff))
        return 1.0 / (1.0 + tau / max(1e-6, dt))

    def reset(self) -> None:
        self._x_filter = _LowPassFilter(1.0)
        self._dx_filter = _LowPassFilter(1.0)
        self._last_time = None

    def update(self, value: float, timestamp: float) -> float:
        if not (math.isfinite(value) and math.isfinite(timestamp)):
            return self._x_filter.s if self._x_filter.initialized else 0.0

        if self._last_time is None:
            self._last_time = timestamp
            self._dx_filter.filter(0.0, 1.0)
            return self._x_filter.filter(value, 1.0)

        dt = timestamp - self._last_time
        if dt <= 1e-6:
            return self._x_filter.s

        self._last_time = timestamp
        if dt > self.max_dt_sec:
            # Sau khoảng nghỉ dài (Pause/Resume): giảm mạnh xung đạo hàm và dùng bước dt danh nghĩa
            dt_eff = 1.0 / 30.0
            self._dx_filter.filter(0.0, 1.0)
            return self._x_filter.filter(value, self._alpha(self.min_cutoff, dt_eff))

        # Dùng mẫu thô trước đó `self._x_filter.y` (đúng công thức gốc Casiez CHI 2012 -> bất biến FPS)
        d_value = (value - self._x_filter.y) / dt
        ed_value = self._dx_filter.filter(d_value, self._alpha(self.d_cutoff, dt))
        cutoff = self.min_cutoff + self.beta * abs(ed_value)
        return self._x_filter.filter(value, self._alpha(cutoff, dt))


class CursorSmoother2D:
    """Làm mượt tọa độ 2D: One-Euro đẳng hướng + 2-Frame Consistency Gate + Edge-Relaxed Deadzone + Sniper Mode."""

    def __init__(
        self,
        min_cutoff: float = 1.15,
        beta: float = 0.045,
        d_cutoff: float = 1.0,
        deadzone_px: float = 5.0,
        max_spike_px: float = 360.0,
        edge_relax_px: float = 20.0,
        max_dt_sec: float = 0.35,
    ) -> None:
        self.min_cutoff = max(1e-4, float(min_cutoff))
        self.beta = max(0.0, float(beta))
        self.d_cutoff = max(1e-4, float(d_cutoff))
        self.deadzone_px = max(0.0, float(deadzone_px))
        self.max_spike_px = max(50.0, float(max_spike_px))
        self.edge_relax_px = max(0.0, float(edge_relax_px))
        self.max_dt_sec = max(0.05, float(max_dt_sec))

        self._fx = _LowPassFilter(1.0)
        self._fy = _LowPassFilter(1.0)
        self._fdx = _LowPassFilter(1.0)
        self._fdy = _LowPassFilter(1.0)
        self._last_time: Optional[float] = None
        self._last_seen_ts: Optional[float] = None
        self._anchor: Optional[Tuple[float, float]] = None
        self._pending_spike_pos: Optional[Tuple[float, float]] = None
        self._fast_motion_streak: int = 0
        self._last_raw_input: Optional[Tuple[float, float]] = None

        # Biên màn hình để tự co deadzone về 0 tại mép (Fitts infinite edges) và scale spike theo độ rộng màn hình
        self._bounds: Optional[Tuple[float, float, float, float]] = None  # (x0, y0, x1, y1)
        # Chế độ Ngắm tinh (Sniper Mode) + xả mượt khi thoát (chống teleport sau cú click)
        self._precision_scale: float = 1.0
        self._precision_origin_raw: Optional[Tuple[float, float]] = None
        self._precision_origin_out: Optional[Tuple[float, float]] = None
        self._exit_offset: Tuple[float, float] = (0.0, 0.0)
        self._exit_decay_tau: float = 0.14

    def set_screen_bounds(self, origin_x: int, origin_y: int, width: int, height: int) -> None:
        w = max(1, int(width))
        h = max(1, int(height))
        self._bounds = (float(origin_x), float(origin_y), float(origin_x + w - 1), float(origin_y + h - 1))

    def set_precision_mode(self, enabled: bool, speed_scale: float = 0.30) -> None:
        if enabled:
            self._precision_scale = max(0.1, min(0.85, float(speed_scale)))
            self._exit_offset = (0.0, 0.0)
            if self._anchor is not None and self._last_raw_input is not None:
                self._precision_origin_raw = self._last_raw_input
                self._precision_origin_out = self._anchor
            elif self._anchor is not None and self._fx.initialized:
                self._precision_origin_raw = (self._fx.y, self._fy.y)
                self._precision_origin_out = self._anchor
        else:
            # Khi tắt Ngắm tinh, lưu phần lệch (vị trí hiện tại - tọa độ thô) để xả mượt trong ~0.35s thay vì giật ngược
            if self.precision_active and self._anchor is not None and self._last_raw_input is not None:
                self._exit_offset = (
                    self._anchor[0] - self._last_raw_input[0],
                    self._anchor[1] - self._last_raw_input[1],
                )
            self._precision_scale = 1.0
            self._precision_origin_raw = None
            self._precision_origin_out = None

    @property
    def precision_active(self) -> bool:
        return self._precision_scale < 0.999

    def reset(self) -> None:
        self._fx = _LowPassFilter(1.0)
        self._fy = _LowPassFilter(1.0)
        self._fdx = _LowPassFilter(1.0)
        self._fdy = _LowPassFilter(1.0)
        self._last_time = None
        self._last_seen_ts = None
        self._anchor = None
        self._pending_spike_pos = None
        self._fast_motion_streak = 0
        self._last_raw_input = None
        self._precision_origin_raw = None
        self._precision_origin_out = None
        self._exit_offset = (0.0, 0.0)

    def _effective_deadzone(self, sx: float, sy: float) -> float:
        dz = self.deadzone_px * (0.4 if self.precision_active else 1.0)
        if dz <= 0.0 or self._bounds is None or self.edge_relax_px <= 0.0:
            return dz
        x0, y0, x1, y1 = self._bounds
        edge_dist = min(sx - x0, x1 - sx, sy - y0, y1 - sy)
        if edge_dist <= 0.0:
            return 0.0
        relax_zone = max(self.edge_relax_px, dz * 2.0)
        if edge_dist >= relax_zone:
            return dz
        # Co tuyến tính deadzone về 0 khi tiến sát biên/góc màn hình
        return dz * (edge_dist / relax_zone)

    def update(self, x: float, y: float, timestamp: float) -> Tuple[float, float]:
        if not (math.isfinite(x) and math.isfinite(y) and math.isfinite(timestamp)):
            return self._anchor if self._anchor is not None else (0.0, 0.0)

        self._last_raw_input = (x, y)

        # Áp dụng chế độ Ngắm tinh (Sniper Mode) hoặc xả mượt độ lệch sau khi vừa thoát Ngắm tinh
        in_x, in_y = x, y
        if self.precision_active:
            if self._precision_origin_raw is None or self._precision_origin_out is None:
                self._precision_origin_raw = (x, y)
                self._precision_origin_out = self._anchor if self._anchor is not None else (x, y)
            ox_r, oy_r = self._precision_origin_raw
            ox_o, oy_o = self._precision_origin_out
            in_x = ox_o + (x - ox_r) * self._precision_scale
            in_y = oy_o + (y - oy_r) * self._precision_scale
            if self._bounds is not None:
                in_x = max(self._bounds[0], min(self._bounds[2], in_x))
                in_y = max(self._bounds[1], min(self._bounds[3], in_y))
        elif abs(self._exit_offset[0]) > 0.5 or abs(self._exit_offset[1]) > 0.5:
            dt_exit = (
                max(0.0, min(0.1, timestamp - self._last_seen_ts))
                if self._last_seen_ts is not None
                else (1.0 / 30.0)
            )
            decay = math.exp(-dt_exit / self._exit_decay_tau)
            ex, ey = self._exit_offset[0] * decay, self._exit_offset[1] * decay
            if math.hypot(ex, ey) < 0.8:
                ex, ey = 0.0, 0.0
            self._exit_offset = (ex, ey)
            in_x = x + ex
            in_y = y + ey
            if self._bounds is not None:
                in_x = max(self._bounds[0], min(self._bounds[2], in_x))
                in_y = max(self._bounds[1], min(self._bounds[3], in_y))

        if self._last_time is None:
            self._last_time = timestamp
            self._last_seen_ts = timestamp
            self._fdx.filter(0.0, 1.0)
            self._fdy.filter(0.0, 1.0)
            sx = self._fx.filter(in_x, 1.0)
            sy = self._fy.filter(in_y, 1.0)
            self._anchor = (sx, sy)
            return sx, sy

        dt_seen = timestamp - (self._last_seen_ts if self._last_seen_ts is not None else self._last_time)
        if dt_seen <= 1e-6:
            return self._anchor if self._anchor is not None else (self._fx.s, self._fy.s)
        self._last_seen_ts = timestamp

        # Sau Pause/Resume dài thực sự (dt_seen > max_dt_sec): tiến êm 1 bước danh nghĩa, không teleport
        if dt_seen > self.max_dt_sec:
            self._last_time = timestamp
            self._pending_spike_pos = None
            self._fast_motion_streak = 0
            self._fdx.filter(0.0, 1.0)
            self._fdy.filter(0.0, 1.0)
            a_resume = OneEuroFilter._alpha(self.min_cutoff, 1.0 / 30.0)
            sx = self._fx.filter(in_x, a_resume)
            sy = self._fy.filter(in_y, a_resume)
            self._anchor = (sx, sy)
            return sx, sy

        # 2-Frame Consistency Spike Gate (scale theo chiều rộng màn hình -> không chặn nhầm trên 4K/Virtual Screen):
        screen_scale = 1.0
        if self._bounds is not None:
            screen_w = max(1.0, self._bounds[2] - self._bounds[0] + 1.0)
            screen_scale = max(1.0, screen_w / 1920.0)
        jump = math.hypot(in_x - self._fx.s, in_y - self._fy.s)
        allowed_jump = self.max_spike_px * screen_scale * max(1.0, dt_seen / (1.0 / 30.0))

        if self._pending_spike_pos is not None:
            px, py = self._pending_spike_pos
            dist_to_pending = math.hypot(in_x - px, in_y - py)
            dist_pending_to_cur = math.hypot(px - self._fx.s, py - self._fy.s)
            self._pending_spike_pos = None
            # Chỉ bật fast_motion_streak khi frame mới THỰC SỰ tiếp tục đi xa cùng hướng
            if jump > allowed_jump * 0.5 and dist_to_pending < max(allowed_jump * 0.75, 0.75 * dist_pending_to_cur):
                self._fast_motion_streak = 3
            elif jump > allowed_jump:
                # 2 nhiễu ngẫu nhiên bắn sang 2 hướng khác hẳn nhau -> giữ chặn tiếp (không phá dt_seen)
                self._pending_spike_pos = (in_x, in_y)
                return self._anchor if self._anchor is not None else (self._fx.s, self._fy.s)
        elif jump > allowed_jump and dt_seen < 0.15 and self._fast_motion_streak == 0:
            self._pending_spike_pos = (in_x, in_y)
            return self._anchor if self._anchor is not None else (self._fx.s, self._fy.s)
        else:
            self._fast_motion_streak = max(0, self._fast_motion_streak - 1)

        dt = max(1e-4, min(self.max_dt_sec, timestamp - self._last_time))
        self._last_time = timestamp

        # Đạo hàm đúng từ mẫu thô trước đó (_fx.y, _fy.y) -> bất biến FPS (15/30/60 FPS)
        dx = (in_x - self._fx.y) / dt
        dy = (in_y - self._fy.y) / dt
        a_d = OneEuroFilter._alpha(self.d_cutoff, dt)
        edx = self._fdx.filter(dx, a_d)
        edy = self._fdy.filter(dy, a_d)

        speed = math.hypot(edx, edy)
        cutoff = self.min_cutoff + self.beta * speed
        a_pos = OneEuroFilter._alpha(cutoff, dt)
        sx = self._fx.filter(in_x, a_pos)
        sy = self._fy.filter(in_y, a_pos)

        if self._anchor is None:
            self._anchor = (sx, sy)
            return sx, sy

        eff_dz = self._effective_deadzone(sx, sy)
        dist = math.hypot(sx - self._anchor[0], sy - self._anchor[1])
        if dist < eff_dz:
            return self._anchor

        if eff_dz > 0.0:
            step = dist - eff_dz
            ratio = step / dist
            nx = self._anchor[0] + (sx - self._anchor[0]) * ratio
            ny = self._anchor[1] + (sy - self._anchor[1]) * ratio
            self._anchor = (nx, ny)
            return nx, ny

        self._anchor = (sx, sy)
        return sx, sy
