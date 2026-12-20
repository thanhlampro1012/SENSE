"""Phản hồi âm thanh nhẹ (Audio Earcons — In-Memory Soft Sine WAV + Beep fallback) không chặn UI.

Cải tiến Wave 3:
- Tổng hợp sóng sin mượt có đường bao ADSR trong RAM (`wave`/`struct`/`math`, 0 thư viện ngoài) phát qua
  `winsound.PlaySound(SND_MEMORY | SND_ASYNC)` có chỉnh âm lượng, thân thiện tai nghe Bluetooth, không gây giật mình.
- Hàng đợi gọn `maxsize=2` (drop-oldest, không trễ 1–2s), `set_enabled(False)` xả sạch queue.
- Worker thread dùng `queue.get()` chặn hoàn toàn + sentinel `None` (0% polling 3.3Hz) và chỉ khởi chạy khi cần.
"""

from __future__ import annotations

import io
import math
import queue
import struct
import sys
import threading
import wave
from typing import Callable, Dict, List, Optional, Tuple

IS_WINDOWS = sys.platform.startswith("win")

# Bảng mẫu âm thanh: danh sách cặp (tần số Hz, thời lượng ms)
EARCON_PATTERNS: Dict[str, List[Tuple[int, int]]] = {
    "click": [(880, 36)],
    "double_click": [(880, 28), (1046, 36)],
    "right_click": [(660, 40)],
    "drag_start": [(523, 36), (784, 46)],
    "drag_end": [(784, 36), (523, 46)],
    "pause": [(480, 44), (330, 60)],
    "resume": [(440, 38), (660, 52)],
    "away_pause": [(392, 48), (294, 64)],
    "precision_on": [(740, 34), (988, 36)],
    "precision_off": [(988, 28), (740, 30)],
    "scroll_on": [(587, 34), (784, 36)],
    "scroll_off": [(784, 28), (587, 30)],
    "radial_open": [(698, 32)],
    "monitor_warp": [(659, 32), (988, 42)],
    "wellness": [(523, 55), (659, 65)],
    "calib_step": [(740, 38)],
    "calib_ok": [(587, 38), (880, 58)],
    "calib_fail": [(330, 58), (247, 78)],
    "warning": [(310, 72)],
}


def synthesize_earcon_wav(
    notes: List[Tuple[int, int]],
    *,
    volume: float = 0.45,
    sample_rate: int = 22050,
    gap_ms: int = 12,
) -> bytes:
    """Tổng hợp chuỗi nốt sin mềm có đường bao mượt (Attack/Release) thành bytes chuẩn RIFF/WAV trong RAM."""
    vol = max(0.05, min(1.0, float(volume)))
    sr = max(8000, int(sample_rate))
    amp = int(32767 * 0.55 * vol)
    samples: List[int] = []
    gap_n = int(sr * max(0, gap_ms) / 1000.0)

    for idx, (freq, dur_ms) in enumerate(notes):
        n_frames = max(64, int(sr * max(12, int(dur_ms)) / 1000.0))
        attack_n = max(16, int(n_frames * 0.16))
        release_n = max(24, int(n_frames * 0.30))
        two_pi_f = 2.0 * math.pi * max(60.0, float(freq)) / float(sr)
        for i in range(n_frames):
            if i < attack_n:
                env = i / float(attack_n)
            elif i >= n_frames - release_n:
                env = max(0.0, (n_frames - 1 - i) / float(release_n))
            else:
                env = 1.0
            # Pha nhẹ hài bậc 2 (12%) giúp âm ấm, rõ hơn trên loa laptop/tai nghe Bluetooth
            val = math.sin(two_pi_f * i) * 0.88 + math.sin(2.0 * two_pi_f * i) * 0.12
            samples.append(int(round(amp * env * val)))
        if idx + 1 < len(notes) and gap_n > 0:
            samples.extend([0] * gap_n)

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        if samples:
            wf.writeframes(struct.pack(f"<{len(samples)}h", *samples))
    return buf.getvalue()


class AudioFeedbackPlayer:
    """Phát Earcons không chặn UI: ưu tiên WAV sóng sin mềm trong RAM, fallback winsound.Beep."""

    def __init__(
        self,
        enabled: bool = True,
        beep_fn: Optional[Callable[[int, int], object]] = None,
        mode: str = "wav",
        volume: float = 0.45,
        play_wav_fn: Optional[Callable[[bytes], object]] = None,
    ) -> None:
        self.enabled = bool(enabled)
        self.mode = "beep" if str(mode).strip().lower() == "beep" else "wav"
        self.volume = max(0.05, min(1.0, float(volume)))
        self._beep_fn = beep_fn
        self._play_wav_fn = play_wav_fn
        self._wav_cache: Dict[Tuple[str, float], bytes] = {}
        self._queue: "queue.Queue[Optional[str]]" = queue.Queue(maxsize=2)
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self.played_events: List[str] = []

        # Nếu test truyền beep_fn trực tiếp -> tôn trọng chế độ beep; ngược lại tự dò winsound trên Windows
        if self._beep_fn is not None:
            self.mode = "beep"
        elif self._play_wav_fn is None and IS_WINDOWS:
            try:
                import winsound

                self._beep_fn = winsound.Beep

                def _win_play_wav(data: bytes) -> None:
                    # CPython winsound cấm tổ hợp SND_MEMORY|SND_ASYNC -> phát đồng bộ trên worker thread riêng (không chặn UI)
                    winsound.PlaySound(data, winsound.SND_MEMORY)

                self._play_wav_fn = _win_play_wav
            except Exception:
                self._beep_fn = None
                self._play_wav_fn = None

        if self.enabled and (self._beep_fn is not None or self._play_wav_fn is not None):
            self._ensure_worker_started()

    def _ensure_worker_started(self) -> None:
        with self._lock:
            if self._stop_event.is_set():
                return
            if self._thread is not None and self._thread.is_alive():
                return
            if self._beep_fn is None and self._play_wav_fn is None:
                return
            self._thread = threading.Thread(
                target=self._worker, daemon=True, name="sense-audio-earcon"
            )
            self._thread.start()

    def _drain_queue(self) -> None:
        while True:
            try:
                item = self._queue.get_nowait()
                if item is None:
                    # Đẩy lại sentinel nếu đang đóng
                    try:
                        self._queue.put_nowait(None)
                    except queue.Full:
                        pass
                    break
            except queue.Empty:
                break

    def set_enabled(self, enabled: bool) -> None:
        self.enabled = bool(enabled)
        if not self.enabled:
            self._drain_queue()
        else:
            self._ensure_worker_started()

    def set_volume(self, volume: float) -> None:
        self.volume = max(0.05, min(1.0, float(volume)))

    def set_mode(self, mode: str) -> None:
        self.mode = "beep" if str(mode).strip().lower() == "beep" else "wav"

    def _get_wav_bytes(self, event_name: str) -> bytes:
        key = (event_name, round(self.volume, 2))
        cached = self._wav_cache.get(key)
        if cached is not None:
            return cached
        data = synthesize_earcon_wav(EARCON_PATTERNS[event_name], volume=self.volume)
        self._wav_cache[key] = data
        return data

    def play(self, event_name: str) -> bool:
        """Xếp hàng phát 1 earcon không chặn (drop-oldest khi bận để không bao giờ trễ 1–2s)."""
        if not self.enabled or event_name not in EARCON_PATTERNS:
            return False
        self.played_events.append(event_name)
        if len(self.played_events) > 100:
            self.played_events.pop(0)
        if (self._beep_fn is None and self._play_wav_fn is None) or self._stop_event.is_set():
            return True
        self._ensure_worker_started()
        try:
            self._queue.put_nowait(event_name)
        except queue.Full:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                pass
            try:
                self._queue.put_nowait(event_name)
            except queue.Full:
                pass
        return True

    def _worker(self) -> None:
        while not self._stop_event.is_set():
            event_name = self._queue.get()
            if event_name is None or self._stop_event.is_set():
                break
            if not self.enabled:
                continue
            notes = EARCON_PATTERNS.get(event_name, [])
            if self.mode == "wav" and self._play_wav_fn is not None:
                try:
                    wav_bytes = self._get_wav_bytes(event_name)
                    self._play_wav_fn(wav_bytes)
                    continue
                except Exception:
                    pass
            if self._beep_fn is not None:
                for freq, dur_ms in notes:
                    if self._stop_event.is_set() or not self.enabled:
                        break
                    try:
                        self._beep_fn(int(freq), int(dur_ms))
                    except Exception:
                        break

    def close(self) -> None:
        self._stop_event.set()
        self._drain_queue()
        try:
            self._queue.put_nowait(None)
        except queue.Full:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                pass
            try:
                self._queue.put_nowait(None)
            except queue.Full:
                pass
        th = self._thread
        self._thread = None
        if th is not None and th.is_alive():
            th.join(timeout=0.6)
