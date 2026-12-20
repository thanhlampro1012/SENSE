"""Bộ điều khiển Quét Công Tắc Hàng–Cột (Row-Column Switch Scanning) thuần Python cho trợ năng nặng.

Cho phép người dùng chỉ phát được 1 tín hiệu đơn (nháy mắt, há miệng, phím Space/Enter, lệnh giọng nói)
vẫn thao tác trọn vẹn Bàn phím ảo Tiếng Việt (AssistiveVirtualKeyboard) và Thanh nổi (FloatingMiniDock).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import math
from typing import Optional, Sequence, Tuple


class ScanPhase(str, Enum):
    IDLE = "idle"
    SCAN_ROW = "scan_row"
    SCAN_COL = "scan_col"


@dataclass(frozen=True)
class ScanSnapshot:
    phase: ScanPhase
    row_index: int
    col_index: int
    loop_count: int


class RowColumnScanner:
    """Bộ máy trạng thái quét hàng–cột xác định (100% không phụ thuộc Tkinter để dễ kiểm thử)."""

    def __init__(
        self,
        row_lengths: Sequence[int],
        *,
        interval_sec: float = 1.1,
        max_loops: int = 2,
    ) -> None:
        self._row_lengths = [max(1, int(n)) for n in row_lengths] if row_lengths else [1]
        self.interval_sec = max(0.25, min(5.0, float(interval_sec)))
        self.max_loops = max(1, int(max_loops))

        self.phase: ScanPhase = ScanPhase.IDLE
        self.row_index: int = 0
        self.col_index: int = 0
        self.loop_count: int = 0
        self._last_step_ts: float = 0.0

    @property
    def active(self) -> bool:
        return self.phase != ScanPhase.IDLE

    def set_row_lengths(self, row_lengths: Sequence[int]) -> None:
        self._row_lengths = [max(1, int(n)) for n in row_lengths] if row_lengths else [1]
        self.row_index = min(self.row_index, len(self._row_lengths) - 1)
        self.col_index = min(self.col_index, self._row_lengths[self.row_index] - 1)

    def start(self, now: float, *, single_column: bool = False) -> ScanSnapshot:
        """Bắt đầu quét từ hàng 0 (nếu single_column=True cho MiniDock, quét thẳng qua các mục của hàng 0)."""
        self.row_index = 0
        self.col_index = 0
        self.loop_count = 0
        self._last_step_ts = float(now) if math.isfinite(now) else 0.0
        self.phase = ScanPhase.SCAN_COL if single_column else ScanPhase.SCAN_ROW
        return self.snapshot()

    def stop(self) -> None:
        self.phase = ScanPhase.IDLE
        self.row_index = 0
        self.col_index = 0
        self.loop_count = 0

    def snapshot(self) -> ScanSnapshot:
        return ScanSnapshot(
            phase=self.phase,
            row_index=self.row_index,
            col_index=self.col_index,
            loop_count=self.loop_count,
        )

    def advance(self, now: float) -> Tuple[bool, ScanSnapshot]:
        """Tịnh tiến bước quét khi đủ `interval_sec`. Trả `(changed, snapshot)`."""
        if self.phase == ScanPhase.IDLE or not math.isfinite(now):
            return False, self.snapshot()
        ts = float(now)
        if ts < self._last_step_ts:
            self._last_step_ts = ts
            return False, self.snapshot()
        if (ts - self._last_step_ts) < self.interval_sec:
            return False, self.snapshot()

        self._last_step_ts = ts
        if self.phase == ScanPhase.SCAN_ROW:
            nxt = self.row_index + 1
            if nxt >= len(self._row_lengths):
                self.loop_count += 1
                if self.loop_count >= self.max_loops:
                    self.row_index = 0
                    self.loop_count = 0
                    return True, self.snapshot()
                self.row_index = 0
            else:
                self.row_index = nxt
            return True, self.snapshot()

        # Pha SCAN_COL
        col_len = self._row_lengths[self.row_index]
        nxt_col = self.col_index + 1
        if nxt_col >= col_len:
            self.loop_count += 1
            if len(self._row_lengths) > 1 and self.loop_count >= self.max_loops:
                # Tự thoát về quét hàng sau max_loops vòng không chọn
                self.phase = ScanPhase.SCAN_ROW
                self.col_index = 0
                self.loop_count = 0
                return True, self.snapshot()
            self.col_index = 0
            if self.loop_count >= self.max_loops:
                self.loop_count = 0
        else:
            self.col_index = nxt_col
        return True, self.snapshot()

    def trigger_select(self, now: float) -> Optional[Tuple[int, int]]:
        """Nhận 1 tín hiệu công tắc đơn:
        - Từ SCAN_ROW -> khóa hàng hiện tại, chuyển sang SCAN_COL (trả None).
        - Từ SCAN_COL -> chốt và trả `(row_index, col_index)`, đồng thời quay về quét lại.
        """
        if self.phase == ScanPhase.IDLE:
            return None
        ts = float(now) if math.isfinite(now) else self._last_step_ts
        self._last_step_ts = ts
        if self.phase == ScanPhase.SCAN_ROW:
            self.phase = ScanPhase.SCAN_COL
            self.col_index = 0
            self.loop_count = 0
            return None

        chosen = (self.row_index, self.col_index)
        self.loop_count = 0
        if len(self._row_lengths) > 1:
            self.phase = ScanPhase.SCAN_ROW
            self.col_index = 0
        return chosen
