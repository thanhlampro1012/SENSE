"""Quản lý cấu hình adaptive profile theo khả năng vận động của từng người dùng (Schema v3.0+).

Cải tiến Wave 2:
- Ép kiểu boolean chặt (`_parse_bool`: chuỗi "false"/"0"/"off" -> False), chặn bool/NaN/Infinity trong `_clamp_int`/`_clamp_float`.
- Validate đầy đủ mọi trường (kể cả `left_open_ear`/`right_open_ear`, ràng buộc chéo blink & VAD, lọc null), `allow_nan=False`.
- Tách riêng lệnh `drag_start` ("giữ chuột") và `drag_end` ("thả chuột") khỏi `toggle_drag`, thêm lệnh Ngắm tinh / Cuộn mượt / Menu nhanh / Sửa văn bản 2.0.
- Bổ sung bộ 4 Profile Presets thích ứng và thư mục lưu profile người dùng `%APPDATA%\\SENSE\\profiles`.
"""

from __future__ import annotations

import json
import math
import os
import shutil
from dataclasses import dataclass, field, fields
from pathlib import Path
import tempfile
from typing import Any, Dict, List, Optional, Tuple, Type, TypeVar

T = TypeVar("T")
CURRENT_SCHEMA_VERSION = "3.0"


def _build_dataclass(cls: Type[T], raw: Any) -> T:
    """Khởi tạo dataclass an toàn: bỏ qua key lạ và trả mặc định nếu khối JSON sai kiểu."""
    if not isinstance(raw, dict):
        return cls()
    valid_names = {f.name for f in fields(cls)}  # type: ignore[arg-type]
    filtered = {k: v for k, v in raw.items() if k in valid_names}
    return cls(**filtered)


def _parse_bool(val: Any, default: bool) -> bool:
    """Chuyển đổi boolean chặt chẽ: tránh lỗi bool('false') == True khi người dùng sửa tay JSON."""
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        if isinstance(val, float) and not math.isfinite(val):
            return default
        return val != 0
    if isinstance(val, str):
        low = val.strip().lower()
        if low in ("true", "1", "yes", "y", "on", "bat", "bật"):
            return True
        if low in ("false", "0", "no", "n", "off", "tat", "tắt", ""):
            return False
    return default


def _clamp_float(val: Any, lo: float, hi: float, default: float) -> float:
    safe_default = max(lo, min(hi, float(default)))
    if isinstance(val, bool) or val is None:
        return safe_default
    try:
        num = float(val)
    except (TypeError, ValueError, OverflowError):
        return safe_default
    if not math.isfinite(num):
        return safe_default
    return max(lo, min(hi, num))


def _clamp_int(val: Any, lo: int, hi: int, default: int) -> int:
    safe_default = max(lo, min(hi, int(default)))
    if isinstance(val, bool) or val is None:
        return safe_default
    try:
        fnum = float(val)
    except (TypeError, ValueError, OverflowError):
        return safe_default
    if not math.isfinite(fnum):
        return safe_default
    try:
        num = int(round(fnum))
    except (TypeError, ValueError, OverflowError):
        return safe_default
    return max(lo, min(hi, num))


def _clean_str_list(raw: Any, fallback: List[str]) -> List[str]:
    if isinstance(raw, str):
        s = raw.strip()
        return [s] if s else list(fallback)
    if not isinstance(raw, list):
        return list(fallback)
    cleaned: List[str] = []
    for item in raw:
        if item is None:
            continue
        text = str(item).strip()
        if text:
            cleaned.append(text)
    return cleaned


@dataclass
class FilterConfig:
    min_cutoff: float = 1.15
    beta: float = 0.045
    d_cutoff: float = 1.0
    deadzone_px: float = 5.0
    max_spike_px: float = 360.0
    edge_relax_px: float = 20.0
    sniper_speed_scale: float = 0.30


@dataclass
class HeadMappingConfig:
    mode: str = "pose_6dof"
    use_virtual_screen: bool = False
    mirror_camera: bool = False
    x_min: float = 0.34
    x_max: float = 0.66
    y_min: float = 0.34
    y_max: float = 0.64
    invert_x: bool = True
    gain_exponent: float = 1.25
    yaw_min_deg: float = -22.0
    yaw_max_deg: float = 22.0
    pitch_min_deg: float = -16.0
    pitch_max_deg: float = 16.0
    yaw_offset_deg: float = 0.0
    pitch_offset_deg: float = 0.0
    invert_yaw: bool = False
    invert_pitch: bool = False
    depth_compensation: bool = True
    ref_tz_mm: float = 600.0
    iris_fine_enabled: bool = True
    iris_fine_gain_px: float = 36.0
    neutral_iris_x: float = 0.0
    neutral_iris_y: float = 0.0
    auto_recenter_enabled: bool = False
    auto_recenter_rate: float = 0.012
    scroll_pitch_gain: float = 1.0
    mouth_scroll_mar_threshold: float = 0.55
    mouth_scroll_toggle_enabled: bool = False
    mouth_open_hold_sec: float = 0.75
    hot_corners_enabled: bool = True
    hot_corner_size_px: int = 56
    hot_corner_hold_sec: float = 0.65
    hot_corners: Dict[str, str] = field(
        default_factory=lambda: {
            "top_left": "radial_menu",
            "bottom_left": "scroll_mode_toggle",
            "top_right": "precision_toggle",
            "bottom_right": "recenter_pose",
        }
    )
    target_fps: float = 35.0
    monitor_warp_enabled: bool = True
    monitor_warp_hold_sec: float = 0.55


@dataclass
class BlinkConfig:
    ear_threshold: float = 0.21
    wink_diff_threshold: float = 0.055
    min_frames: int = 2
    long_blink_frames: int = 14
    cooldown_sec: float = 0.55
    min_wink_sec: Optional[float] = None
    long_blink_sec: Optional[float] = None
    left_ear_threshold: Optional[float] = None
    right_ear_threshold: Optional[float] = None
    left_open_ear: Optional[float] = None
    right_open_ear: Optional[float] = None
    calibrated_at: Optional[str] = None
    pose_compensation: bool = True
    bilateral_refractory_sec: float = 0.16
    hysteresis_margin: float = 0.018
    fatigue_ema_alpha: float = 0.0


@dataclass
class DwellConfig:
    enabled: bool = True
    radius_px: float = 22.0
    hold_sec: float = 0.95
    cooldown_sec: float = 1.1
    rearm_on_exit: bool = True
    leaky_decay_rate: float = 2.2
    drag_safe: bool = True
    drag_drop_hold_sec: float = 1.35
    drag_min_distance_px: float = 40.0
    stale_frame_sec: float = 0.45


@dataclass
class SafetyConfig:
    """Cấu hình an toàn đa tầng: tự nhường chuột thật, Away Auto-Pause, Grace Period & Âm báo."""

    manual_override_enabled: bool = True
    manual_override_px: float = 48.0
    manual_override_min_px: float = 18.0
    manual_override_vel_px_s: float = 420.0
    manual_override_sec: float = 3.5
    live_grace_sec: float = 0.5
    away_pause_sec: float = 3.5
    away_auto_resume: bool = True
    audio_feedback: bool = True


@dataclass
class OverlayConfig:
    """Cấu hình vòng tròn tiến độ Dwell nổi (Win32 Click-through Transparent Overlay)."""

    enabled: bool = True
    radius_px: int = 26
    ring_width_px: int = 4
    alpha: float = 0.88
    show_in_dry_run: bool = True


@dataclass
class AccessibilityConfig:
    """Cấu hình trợ năng mở rộng Wave 3/4 (Mini-Dock, Kính lúp GDI, Radial 2.0, Switch-Scan, Per-App Rules & Macros)."""

    mini_dock_enabled: bool = False
    zoom_lens_enabled: bool = True
    zoom_lens_factor: float = 2.5
    zoom_lens_size_px: int = 210
    context_aware_radial: bool = True
    audio_mode: str = "wav"
    audio_volume: float = 0.45
    wellness_enabled: bool = True
    wellness_break_interval_min: float = 20.0
    wellness_low_blink_bpm: float = 6.0
    switch_scan_enabled: bool = False
    switch_scan_interval_sec: float = 1.1
    per_app_rules_enabled: bool = True
    per_app_rules: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    action_macros: Dict[str, List[str]] = field(
        default_factory=lambda: {"copy_all": ["select_all", "copy"], "save_close": ["save", "close_tab"]}
    )
    radial_custom_pages: Dict[str, List[Dict[str, str]]] = field(default_factory=dict)
    magnetic_snap_enabled: bool = True
    magnetic_snap_strength: float = 0.45
    magnetic_snap_radius_px: float = 34.0
    simple_mode: bool = False
    onboarding_completed: bool = False
    minimize_to_tray: bool = True
    autostart_windows: bool = False


def default_voice_commands() -> Dict[str, List[str]]:
    return {
        "left_click": ["nhấp trái", "nhap trai", "bấm", "chọn", "click", "left click"],
        "double_click": ["nhấp đúp", "nhap dup", "mở", "double click"],
        "right_click": ["chuột phải", "chuot phai", "menu", "right click"],
        "middle_click": ["chuột giữa", "chuot giua", "middle click"],
        "toggle_drag": ["kéo thả", "keo tha", "drag"],
        "drag_start": ["giữ chuột", "giu chuot", "bắt đầu kéo", "bat dau keo", "drag start"],
        "drag_end": ["thả chuột", "tha chuot", "kết thúc kéo", "ket thuc keo", "drag end"],
        "scroll_down": ["cuộn xuống", "cuon xuong", "xuống", "scroll down"],
        "scroll_up": ["cuộn lên", "cuon len", "lên", "scroll up"],
        "scroll_left": ["cuộn trái", "cuon trai", "scroll left"],
        "scroll_right": ["cuộn phải", "cuon phai", "scroll right"],
        "precision_toggle": ["chậm lại", "cham lai", "ngắm tinh", "ngam tinh", "tinh chỉnh", "tinh chinh", "sniper mode"],
        "scroll_mode_toggle": ["chế độ cuộn", "che do cuon", "cuộn bằng đầu", "cuon bang dau", "dừng cuộn", "dung cuon", "scroll mode"],
        "radial_menu": ["menu nhanh", "bảng lệnh", "bang lenh", "quick menu"],
        "osk": ["bàn phím ảo", "ban phim ao", "on screen keyboard"],
        "virtual_keyboard": ["bàn phím cảm ứng", "ban phim cam ung", "bàn phím nội bộ", "virtual keyboard"],
        "zoom_lens_toggle": ["kính lúp", "kinh lup", "phóng to", "phong to", "zoom lens"],
        "mini_dock_toggle": ["thanh nổi", "thanh noi", "mini dock"],
        "monitor_warp": ["đổi màn hình", "doi man hinh", "chuyển màn hình", "chuyen man hinh", "next monitor"],
        "recenter_pose": ["định tâm", "dinh tam", "về giữa", "ve giua", "recenter"],
        "pause": ["tạm dừng", "tam dung", "dừng lại", "dung lai", "pause", "stop"],
        "resume": ["tiếp tục", "tiep tuc", "bật lại", "bat lai", "resume"],
        "copy": ["sao chép", "sao chep", "copy"],
        "paste": ["dán", "paste"],
        "cut": ["cắt đoạn", "cat doan", "cut"],
        "save": ["lưu lại", "luu lai", "lưu tệp", "save"],
        "back": ["quay lại", "quay lai", "back"],
        "dictation_on": [
            "bật gõ chữ",
            "bat go chu",
            "chế độ gõ chữ",
            "che do go chu",
            "đọc chính tả",
            "doc chinh ta",
            "chế độ đọc chính tả",
            "dictation on",
            "start dictation",
        ],
        "dictation_off": [
            "tắt gõ chữ",
            "tat go chu",
            "dừng gõ chữ",
            "dung go chu",
            "kết thúc gõ chữ",
            "ket thuc go chu",
            "thoát gõ chữ",
            "thoat go chu",
            "dictation off",
            "stop dictation",
        ],
        "enter": ["xuống dòng", "xuong dong", "enter", "gửi tin", "gui tin"],
        "backspace": ["xóa ký tự", "xoa ky tu", "xóa một chữ", "xoa mot chu", "backspace"],
        "delete_word": ["xóa từ", "xoa tu", "xóa chữ", "xoa chu", "delete word"],
        "delete_last_chunk": ["xóa câu vừa nói", "xoa cau vua noi", "xóa câu", "xoa cau", "delete sentence"],
        "delete_line": ["xóa dòng", "xoa dong", "delete line"],
        "select_all": ["chọn tất cả", "chon tat ca", "select all"],
        "undo": ["hoàn tác", "hoan tac", "undo"],
        "redo": ["làm lại", "lam lai", "redo"],
        "media_play_pause": ["phát nhạc", "phat nhac", "tạm dừng nhạc", "tam dung nhac", "play pause"],
        "media_next": ["bài kế tiếp", "bai ke tiep", "next track"],
        "media_prev": ["bài trước", "bai truoc", "previous track"],
        "switch_scan_toggle": ["quét công tắc", "quet cong tac", "switch scan"],
        "target_click": ["bấm cái này", "bam cai nay", "chọn cái này", "chon cai nay", "click this"],
        "target_double_click": ["nhấp đúp cái này", "nhap dup cai nay", "mở cái này", "mo cai nay", "double click this"],
        "target_focus_dictate": ["gõ vào đây", "go vao day", "nhập vào đây", "nhap vao day", "type here"],
    }


def default_voice_macros() -> Dict[str, str]:
    return {
        "chèn cảm ơn": "Cảm ơn bạn rất nhiều!",
        "chèn lời chào": "Xin chào, rất vui được trao đổi với bạn.",
    }


@dataclass
class VoiceConfig:
    enabled: bool = True
    language: str = "vi-VN"
    engine: str = "auto"
    allow_online_fallback: bool = False
    vosk_model_path: str = ""
    whisper_model: str = "small"
    whisper_device: str = "cpu"
    whisper_compute_type: str = "int8"
    sample_rate: int = 16000
    microphone_index: int = -1
    vad_energy_threshold: float = 0.015
    vad_silence_sec: float = 0.75
    vad_max_phrase_sec: float = 8.0
    vosk_grammar_enabled: bool = True
    vosk_command_grammar_override: bool = False
    whisper_hallucination_filter: bool = True
    push_to_dictate: bool = False
    max_short_command_words: int = 5
    wake_word: str = ""
    dictation_enabled: bool = True
    auto_space: bool = True
    spoken_punctuation: bool = True
    auto_capitalize: bool = True
    auto_proper_nouns: bool = False
    enable_itn: bool = True
    code_symbols_enabled: bool = False
    custom_aliases: Dict[str, str] = field(default_factory=dict)
    dictation_prefixes: List[str] = field(
        default_factory=lambda: ["gõ", "viết", "nhập chữ", "nhap chu", "type", "dictate"]
    )
    macros: Dict[str, str] = field(default_factory=default_voice_macros)
    commands: Dict[str, List[str]] = field(default_factory=default_voice_commands)


@dataclass
class SenseProfile:
    schema_version: str = CURRENT_SCHEMA_VERSION
    profile_name: str = "default_adaptive_vi"
    camera_index: int = 0
    dry_run: bool = True
    filter: FilterConfig = field(default_factory=FilterConfig)
    head_mapping: HeadMappingConfig = field(default_factory=HeadMappingConfig)
    blink: BlinkConfig = field(default_factory=BlinkConfig)
    dwell: DwellConfig = field(default_factory=DwellConfig)
    safety: SafetyConfig = field(default_factory=SafetyConfig)
    overlay: OverlayConfig = field(default_factory=OverlayConfig)
    accessibility: AccessibilityConfig = field(default_factory=AccessibilityConfig)
    voice: VoiceConfig = field(default_factory=VoiceConfig)

    def validate(self) -> "SenseProfile":
        """Chuẩn hóa và kiểm tra biên an toàn toàn diện cho mọi thông số trong profile."""
        self.schema_version = CURRENT_SCHEMA_VERSION
        raw_name = "" if self.profile_name is None else str(self.profile_name).strip()
        self.profile_name = raw_name if (raw_name and raw_name.lower() != "none") else "default_adaptive_vi"
        self.camera_index = _clamp_int(self.camera_index, 0, 16, 0)
        self.dry_run = _parse_bool(self.dry_run, True)

        # Filter
        self.filter.min_cutoff = _clamp_float(self.filter.min_cutoff, 0.05, 60.0, 1.15)
        self.filter.beta = _clamp_float(self.filter.beta, 0.0, 5.0, 0.045)
        self.filter.d_cutoff = _clamp_float(self.filter.d_cutoff, 0.05, 60.0, 1.0)
        self.filter.deadzone_px = _clamp_float(self.filter.deadzone_px, 0.0, 80.0, 5.0)
        self.filter.max_spike_px = _clamp_float(self.filter.max_spike_px, 80.0, 2000.0, 360.0)
        self.filter.edge_relax_px = _clamp_float(self.filter.edge_relax_px, 0.0, 120.0, 20.0)
        self.filter.sniper_speed_scale = _clamp_float(self.filter.sniper_speed_scale, 0.1, 0.8, 0.30)

        # Head mapping
        if self.head_mapping.mode not in ("pose_6dof", "nose_2d"):
            self.head_mapping.mode = "pose_6dof"
        self.head_mapping.use_virtual_screen = _parse_bool(self.head_mapping.use_virtual_screen, False)
        self.head_mapping.mirror_camera = _parse_bool(self.head_mapping.mirror_camera, False)
        self.head_mapping.invert_x = _parse_bool(self.head_mapping.invert_x, True)
        self.head_mapping.invert_yaw = _parse_bool(self.head_mapping.invert_yaw, False)
        self.head_mapping.invert_pitch = _parse_bool(self.head_mapping.invert_pitch, False)
        self.head_mapping.depth_compensation = _parse_bool(self.head_mapping.depth_compensation, True)
        self.head_mapping.ref_tz_mm = _clamp_float(self.head_mapping.ref_tz_mm, 250.0, 1500.0, 600.0)
        self.head_mapping.iris_fine_enabled = _parse_bool(self.head_mapping.iris_fine_enabled, True)
        self.head_mapping.iris_fine_gain_px = _clamp_float(self.head_mapping.iris_fine_gain_px, 0.0, 100.0, 36.0)
        self.head_mapping.neutral_iris_x = _clamp_float(self.head_mapping.neutral_iris_x, -0.8, 0.8, 0.0)
        self.head_mapping.neutral_iris_y = _clamp_float(self.head_mapping.neutral_iris_y, -0.8, 0.8, 0.0)
        self.head_mapping.auto_recenter_enabled = _parse_bool(self.head_mapping.auto_recenter_enabled, False)
        self.head_mapping.auto_recenter_rate = _clamp_float(self.head_mapping.auto_recenter_rate, 0.001, 0.1, 0.012)
        self.head_mapping.scroll_pitch_gain = _clamp_float(self.head_mapping.scroll_pitch_gain, 0.2, 4.0, 1.0)
        self.head_mapping.mouth_scroll_mar_threshold = _clamp_float(
            self.head_mapping.mouth_scroll_mar_threshold, 0.25, 1.2, 0.55
        )
        self.head_mapping.mouth_scroll_toggle_enabled = _parse_bool(self.head_mapping.mouth_scroll_toggle_enabled, False)
        self.head_mapping.mouth_open_hold_sec = _clamp_float(self.head_mapping.mouth_open_hold_sec, 0.25, 3.0, 0.75)
        self.head_mapping.hot_corners_enabled = _parse_bool(self.head_mapping.hot_corners_enabled, True)
        self.head_mapping.hot_corner_size_px = _clamp_int(self.head_mapping.hot_corner_size_px, 24, 140, 56)
        self.head_mapping.hot_corner_hold_sec = _clamp_float(self.head_mapping.hot_corner_hold_sec, 0.25, 2.5, 0.65)
        default_hc = {
            "top_left": "radial_menu",
            "bottom_left": "scroll_mode_toggle",
            "top_right": "precision_toggle",
            "bottom_right": "recenter_pose",
        }
        if isinstance(self.head_mapping.hot_corners, dict):
            clean_hc: Dict[str, str] = {}
            for ck in ("top_left", "bottom_left", "top_right", "bottom_right"):
                if ck in self.head_mapping.hot_corners:
                    val_hc = self.head_mapping.hot_corners[ck]
                    clean_hc[ck] = "" if val_hc is None else str(val_hc).strip()
                else:
                    clean_hc[ck] = default_hc[ck]
            self.head_mapping.hot_corners = clean_hc
        else:
            self.head_mapping.hot_corners = dict(default_hc)
        self.head_mapping.target_fps = _clamp_float(self.head_mapping.target_fps, 15.0, 120.0, 35.0)
        self.head_mapping.monitor_warp_enabled = _parse_bool(self.head_mapping.monitor_warp_enabled, True)
        self.head_mapping.monitor_warp_hold_sec = _clamp_float(self.head_mapping.monitor_warp_hold_sec, 0.2, 2.5, 0.55)

        self.head_mapping.x_min = _clamp_float(self.head_mapping.x_min, 0.0, 0.95, 0.34)
        self.head_mapping.x_max = _clamp_float(self.head_mapping.x_max, 0.05, 1.0, 0.66)
        if self.head_mapping.x_max <= self.head_mapping.x_min + 0.02:
            self.head_mapping.x_min, self.head_mapping.x_max = 0.34, 0.66
        self.head_mapping.y_min = _clamp_float(self.head_mapping.y_min, 0.0, 0.95, 0.34)
        self.head_mapping.y_max = _clamp_float(self.head_mapping.y_max, 0.05, 1.0, 0.64)
        if self.head_mapping.y_max <= self.head_mapping.y_min + 0.02:
            self.head_mapping.y_min, self.head_mapping.y_max = 0.34, 0.64
        self.head_mapping.gain_exponent = _clamp_float(self.head_mapping.gain_exponent, 0.25, 3.5, 1.25)

        self.head_mapping.yaw_min_deg = _clamp_float(self.head_mapping.yaw_min_deg, -70.0, 60.0, -22.0)
        self.head_mapping.yaw_max_deg = _clamp_float(self.head_mapping.yaw_max_deg, -60.0, 70.0, 22.0)
        if self.head_mapping.yaw_max_deg <= self.head_mapping.yaw_min_deg + 4.0:
            self.head_mapping.yaw_min_deg, self.head_mapping.yaw_max_deg = -22.0, 22.0
        self.head_mapping.pitch_min_deg = _clamp_float(self.head_mapping.pitch_min_deg, -60.0, 50.0, -16.0)
        self.head_mapping.pitch_max_deg = _clamp_float(self.head_mapping.pitch_max_deg, -50.0, 60.0, 16.0)
        if self.head_mapping.pitch_max_deg <= self.head_mapping.pitch_min_deg + 4.0:
            self.head_mapping.pitch_min_deg, self.head_mapping.pitch_max_deg = -16.0, 16.0
        self.head_mapping.yaw_offset_deg = _clamp_float(self.head_mapping.yaw_offset_deg, -45.0, 45.0, 0.0)
        self.head_mapping.pitch_offset_deg = _clamp_float(self.head_mapping.pitch_offset_deg, -45.0, 45.0, 0.0)

        # Blink
        self.blink.ear_threshold = _clamp_float(self.blink.ear_threshold, 0.06, 0.45, 0.21)
        self.blink.wink_diff_threshold = _clamp_float(self.blink.wink_diff_threshold, 0.015, 0.25, 0.055)
        self.blink.min_frames = _clamp_int(self.blink.min_frames, 1, 30, 2)
        self.blink.long_blink_frames = _clamp_int(self.blink.long_blink_frames, 3, 180, 14)
        if self.blink.long_blink_frames <= self.blink.min_frames:
            self.blink.long_blink_frames = min(180, self.blink.min_frames + 2)
        self.blink.cooldown_sec = _clamp_float(self.blink.cooldown_sec, 0.1, 5.0, 0.55)
        if self.blink.min_wink_sec is not None:
            self.blink.min_wink_sec = _clamp_float(self.blink.min_wink_sec, 0.015, 1.0, 0.04)
        if self.blink.long_blink_sec is not None:
            self.blink.long_blink_sec = _clamp_float(self.blink.long_blink_sec, 0.1, 3.0, 0.45)
        if (
            self.blink.min_wink_sec is not None
            and self.blink.long_blink_sec is not None
            and self.blink.long_blink_sec <= self.blink.min_wink_sec + 0.05
        ):
            self.blink.long_blink_sec = min(3.0, self.blink.min_wink_sec + 0.15)
        if self.blink.left_ear_threshold is not None:
            self.blink.left_ear_threshold = _clamp_float(
                self.blink.left_ear_threshold, 0.06, 0.45, self.blink.ear_threshold
            )
        if self.blink.right_ear_threshold is not None:
            self.blink.right_ear_threshold = _clamp_float(
                self.blink.right_ear_threshold, 0.06, 0.45, self.blink.ear_threshold
            )
        # Validate chặt left_open_ear / right_open_ear (không để chuỗi hay NaN lọt qua)
        if self.blink.left_open_ear is not None:
            val = _clamp_float(self.blink.left_open_ear, 0.12, 0.65, -1.0)
            l_thr = self.blink.left_ear_threshold or self.blink.ear_threshold
            self.blink.left_open_ear = val if val > l_thr + 0.02 else None
        if self.blink.right_open_ear is not None:
            val = _clamp_float(self.blink.right_open_ear, 0.12, 0.65, -1.0)
            r_thr = self.blink.right_ear_threshold or self.blink.ear_threshold
            self.blink.right_open_ear = val if val > r_thr + 0.02 else None
        if self.blink.calibrated_at is not None:
            s_cal = str(self.blink.calibrated_at).strip()
            self.blink.calibrated_at = s_cal if s_cal and s_cal.lower() != "none" else None
        self.blink.pose_compensation = _parse_bool(self.blink.pose_compensation, True)
        self.blink.bilateral_refractory_sec = _clamp_float(self.blink.bilateral_refractory_sec, 0.0, 0.8, 0.16)
        self.blink.hysteresis_margin = _clamp_float(self.blink.hysteresis_margin, 0.0, 0.08, 0.018)
        self.blink.fatigue_ema_alpha = _clamp_float(self.blink.fatigue_ema_alpha, 0.0, 0.05, 0.0)

        # Dwell
        self.dwell.enabled = _parse_bool(self.dwell.enabled, True)
        self.dwell.radius_px = _clamp_float(self.dwell.radius_px, 5.0, 120.0, 22.0)
        self.dwell.hold_sec = _clamp_float(self.dwell.hold_sec, 0.2, 5.0, 0.95)
        self.dwell.cooldown_sec = _clamp_float(self.dwell.cooldown_sec, 0.2, 5.0, 1.1)
        self.dwell.rearm_on_exit = _parse_bool(self.dwell.rearm_on_exit, True)
        self.dwell.leaky_decay_rate = _clamp_float(self.dwell.leaky_decay_rate, 0.0, 10.0, 2.2)
        self.dwell.drag_safe = _parse_bool(self.dwell.drag_safe, True)
        self.dwell.drag_drop_hold_sec = _clamp_float(self.dwell.drag_drop_hold_sec, 0.4, 5.0, 1.35)
        self.dwell.drag_min_distance_px = _clamp_float(self.dwell.drag_min_distance_px, 10.0, 300.0, 40.0)
        self.dwell.stale_frame_sec = _clamp_float(self.dwell.stale_frame_sec, 0.15, 5.0, 0.45)

        # Safety
        self.safety.manual_override_enabled = _parse_bool(self.safety.manual_override_enabled, True)
        self.safety.manual_override_px = _clamp_float(self.safety.manual_override_px, 12.0, 300.0, 48.0)
        self.safety.manual_override_min_px = _clamp_float(
            self.safety.manual_override_min_px, 6.0, self.safety.manual_override_px, 18.0
        )
        self.safety.manual_override_vel_px_s = _clamp_float(self.safety.manual_override_vel_px_s, 100.0, 4000.0, 420.0)
        self.safety.manual_override_sec = _clamp_float(self.safety.manual_override_sec, 0.5, 20.0, 3.5)
        self.safety.live_grace_sec = _clamp_float(self.safety.live_grace_sec, 0.0, 3.0, 0.5)
        self.safety.away_pause_sec = _clamp_float(self.safety.away_pause_sec, 0.0, 30.0, 3.5)
        self.safety.away_auto_resume = _parse_bool(self.safety.away_auto_resume, True)
        self.safety.audio_feedback = _parse_bool(self.safety.audio_feedback, True)

        # Overlay
        self.overlay.enabled = _parse_bool(self.overlay.enabled, True)
        self.overlay.radius_px = _clamp_int(self.overlay.radius_px, 14, 80, 26)
        self.overlay.ring_width_px = _clamp_int(self.overlay.ring_width_px, 2, 12, 4)
        self.overlay.alpha = _clamp_float(self.overlay.alpha, 0.25, 1.0, 0.88)
        self.overlay.show_in_dry_run = _parse_bool(self.overlay.show_in_dry_run, True)

        # Accessibility (Wave 3)
        self.accessibility.mini_dock_enabled = _parse_bool(self.accessibility.mini_dock_enabled, False)
        self.accessibility.zoom_lens_enabled = _parse_bool(self.accessibility.zoom_lens_enabled, True)
        self.accessibility.zoom_lens_factor = _clamp_float(self.accessibility.zoom_lens_factor, 1.5, 5.0, 2.5)
        self.accessibility.zoom_lens_size_px = _clamp_int(self.accessibility.zoom_lens_size_px, 120, 360, 210)
        self.accessibility.context_aware_radial = _parse_bool(self.accessibility.context_aware_radial, True)
        if str(self.accessibility.audio_mode or "").strip().lower() not in ("wav", "beep"):
            self.accessibility.audio_mode = "wav"
        else:
            self.accessibility.audio_mode = str(self.accessibility.audio_mode).strip().lower()
        self.accessibility.audio_volume = _clamp_float(self.accessibility.audio_volume, 0.05, 1.0, 0.45)
        self.accessibility.wellness_enabled = _parse_bool(self.accessibility.wellness_enabled, True)
        self.accessibility.wellness_break_interval_min = _clamp_float(
            self.accessibility.wellness_break_interval_min, 2.0, 120.0, 20.0
        )
        self.accessibility.wellness_low_blink_bpm = _clamp_float(
            self.accessibility.wellness_low_blink_bpm, 1.0, 20.0, 6.0
        )
        self.accessibility.switch_scan_enabled = _parse_bool(self.accessibility.switch_scan_enabled, False)
        self.accessibility.switch_scan_interval_sec = _clamp_float(
            self.accessibility.switch_scan_interval_sec, 0.25, 5.0, 1.1
        )
        self.accessibility.per_app_rules_enabled = _parse_bool(self.accessibility.per_app_rules_enabled, True)
        clean_rules: Dict[str, Dict[str, Any]] = {}
        if isinstance(self.accessibility.per_app_rules, dict):
            for app_k, app_cfg in self.accessibility.per_app_rules.items():
                if not app_k or not isinstance(app_cfg, dict):
                    continue
                ks = str(app_k).strip().lower()
                if not ks:
                    continue
                entry: Dict[str, Any] = {}
                if "sensitivity_scale" in app_cfg:
                    entry["sensitivity_scale"] = _clamp_float(app_cfg["sensitivity_scale"], 0.5, 1.8, 1.0)
                if "dwell_hold_sec" in app_cfg:
                    entry["dwell_hold_sec"] = _clamp_float(app_cfg["dwell_hold_sec"], 0.2, 5.0, 0.95)
                if "dwell_enabled" in app_cfg:
                    entry["dwell_enabled"] = _parse_bool(app_cfg["dwell_enabled"], True)
                if "blink_mode" in app_cfg and app_cfg["blink_mode"]:
                    bm = str(app_cfg["blink_mode"]).strip().lower()
                    if bm in ("normal", "relaxed", "precise", "off"):
                        entry["blink_mode"] = bm
                if "sniper_speed_scale" in app_cfg:
                    entry["sniper_speed_scale"] = _clamp_float(app_cfg["sniper_speed_scale"], 0.1, 0.8, 0.30)
                if "radial_page" in app_cfg and app_cfg["radial_page"]:
                    entry["radial_page"] = str(app_cfg["radial_page"]).strip().lower()
                if entry:
                    clean_rules[ks] = entry
        self.accessibility.per_app_rules = clean_rules
        clean_act_macros: Dict[str, List[str]] = {}
        if isinstance(self.accessibility.action_macros, dict):
            for m_k, m_steps in self.accessibility.action_macros.items():
                if not m_k or not isinstance(m_steps, list):
                    continue
                steps_ok = _clean_str_list(m_steps, [])[:8]
                if steps_ok:
                    clean_act_macros[str(m_k).strip()] = steps_ok
        self.accessibility.action_macros = (
            clean_act_macros
            if isinstance(self.accessibility.action_macros, dict)
            else {"copy_all": ["select_all", "copy"], "save_close": ["save", "close_tab"]}
        )
        clean_pages: Dict[str, List[Dict[str, str]]] = {}
        if isinstance(self.accessibility.radial_custom_pages, dict):
            for page_name, items in self.accessibility.radial_custom_pages.items():
                if not page_name or not isinstance(items, list):
                    continue
                valid_items: List[Dict[str, str]] = []
                for item in items[:8]:
                    if isinstance(item, dict) and item.get("action") and item.get("label"):
                        valid_items.append(
                            {
                                "action": str(item["action"]).strip(),
                                "label": str(item["label"]).strip(),
                                "color": str(item.get("color", "#38BDF8")).strip() or "#38BDF8",
                            }
                        )
                if valid_items:
                    clean_pages[str(page_name).strip()] = valid_items
        self.accessibility.radial_custom_pages = clean_pages
        self.accessibility.magnetic_snap_enabled = _parse_bool(self.accessibility.magnetic_snap_enabled, True)
        self.accessibility.magnetic_snap_strength = _clamp_float(
            self.accessibility.magnetic_snap_strength, 0.0, 0.85, 0.45
        )
        self.accessibility.magnetic_snap_radius_px = _clamp_float(
            self.accessibility.magnetic_snap_radius_px, 10.0, 80.0, 34.0
        )
        self.accessibility.simple_mode = _parse_bool(self.accessibility.simple_mode, False)
        self.accessibility.onboarding_completed = _parse_bool(self.accessibility.onboarding_completed, False)
        self.accessibility.minimize_to_tray = _parse_bool(self.accessibility.minimize_to_tray, True)
        self.accessibility.autostart_windows = _parse_bool(self.accessibility.autostart_windows, False)

        # Voice
        self.voice.enabled = _parse_bool(self.voice.enabled, True)
        lang_str = str(self.voice.language or "vi-VN").strip()
        self.voice.language = lang_str if lang_str and lang_str.lower() != "none" else "vi-VN"
        if self.voice.engine not in ("auto", "vosk", "faster_whisper", "google", "manual"):
            self.voice.engine = "auto"
        self.voice.allow_online_fallback = _parse_bool(self.voice.allow_online_fallback, False)
        self.voice.vosk_model_path = "" if self.voice.vosk_model_path is None else str(self.voice.vosk_model_path).strip()
        self.voice.whisper_model = str(self.voice.whisper_model or "small").strip() or "small"
        if self.voice.whisper_device not in ("cpu", "cuda", "auto"):
            self.voice.whisper_device = "cpu"
        if self.voice.whisper_compute_type not in ("int8", "int8_float16", "float16", "float32", "default"):
            self.voice.whisper_compute_type = "int8"

        self.voice.sample_rate = _clamp_int(self.voice.sample_rate, 8000, 48000, 16000)
        self.voice.microphone_index = _clamp_int(self.voice.microphone_index, -1, 64, -1)
        self.voice.vad_energy_threshold = _clamp_float(self.voice.vad_energy_threshold, 0.001, 0.5, 0.015)
        self.voice.vad_silence_sec = _clamp_float(self.voice.vad_silence_sec, 0.15, 5.0, 0.75)
        self.voice.vad_max_phrase_sec = _clamp_float(self.voice.vad_max_phrase_sec, 1.0, 30.0, 8.0)
        if self.voice.vad_max_phrase_sec <= self.voice.vad_silence_sec + 0.5:
            self.voice.vad_max_phrase_sec = min(30.0, self.voice.vad_silence_sec + 1.5)

        self.voice.vosk_grammar_enabled = _parse_bool(self.voice.vosk_grammar_enabled, True)
        self.voice.vosk_command_grammar_override = _parse_bool(self.voice.vosk_command_grammar_override, False)
        self.voice.whisper_hallucination_filter = _parse_bool(self.voice.whisper_hallucination_filter, True)
        self.voice.push_to_dictate = _parse_bool(self.voice.push_to_dictate, False)
        self.voice.max_short_command_words = _clamp_int(self.voice.max_short_command_words, 1, 15, 5)
        self.voice.wake_word = "" if self.voice.wake_word is None else str(self.voice.wake_word).strip()
        self.voice.dictation_enabled = _parse_bool(self.voice.dictation_enabled, True)
        self.voice.auto_space = _parse_bool(self.voice.auto_space, True)
        self.voice.spoken_punctuation = _parse_bool(self.voice.spoken_punctuation, True)
        self.voice.auto_capitalize = _parse_bool(self.voice.auto_capitalize, True)
        self.voice.auto_proper_nouns = _parse_bool(self.voice.auto_proper_nouns, False)
        self.voice.enable_itn = _parse_bool(self.voice.enable_itn, True)
        self.voice.code_symbols_enabled = _parse_bool(self.voice.code_symbols_enabled, False)
        clean_aliases: Dict[str, str] = {}
        if isinstance(self.voice.custom_aliases, dict):
            for ak, av in self.voice.custom_aliases.items():
                if ak is None or av is None:
                    continue
                aks, avs = str(ak).strip(), str(av).strip()
                if aks and avs:
                    clean_aliases[aks] = avs
        self.voice.custom_aliases = clean_aliases

        self.voice.dictation_prefixes = _clean_str_list(
            self.voice.dictation_prefixes,
            ["gõ", "viết", "nhập chữ", "nhap chu", "type", "dictate"],
        )

        clean_macros: Dict[str, str] = {}
        if isinstance(self.voice.macros, dict):
            for k, v in self.voice.macros.items():
                if k is None or v is None:
                    continue
                ks, vs = str(k).strip(), str(v).strip()
                if ks and vs:
                    clean_macros[ks] = vs
        self.voice.macros = clean_macros

        clean_cmds: Dict[str, List[str]] = {}
        if isinstance(self.voice.commands, dict):
            for action, phrases in self.voice.commands.items():
                if action is None:
                    continue
                if phrases is None or (isinstance(phrases, list) and len(phrases) == 0):
                    # Giữ nguyên key rỗng [] để tắt vĩnh viễn lệnh qua các lần to_json -> from_json (W3-12)
                    clean_cmds[str(action)] = []
                    continue
                cleaned = _clean_str_list(phrases, [])
                clean_cmds[str(action)] = cleaned
        self.voice.commands = clean_cmds if clean_cmds else default_voice_commands()
        return self

    @classmethod
    def from_json(cls, path: Path) -> "SenseProfile":
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(raw, dict):
            raise ValueError(f"File profile JSON phải là object ({{...}}): {path}")

        voice_raw = dict(raw.get("voice") or {}) if isinstance(raw.get("voice"), dict) else {}
        if isinstance(voice_raw.get("commands"), dict):
            merged_cmds = default_voice_commands()
            for k, v in voice_raw["commands"].items():
                if k is None:
                    continue
                key_str = str(k)
                # Cho phép đặt [] hoặc null để tắt riêng 1 lệnh giọng nói bền vững qua save/load (W3-12)
                if v is None or (isinstance(v, list) and len(v) == 0):
                    merged_cmds[key_str] = []
                    continue
                cleaned = _clean_str_list(v, [])
                if cleaned:
                    merged_cmds[key_str] = cleaned
            voice_raw["commands"] = merged_cmds

        raw_prof_name = raw.get("profile_name", "default_adaptive_vi")
        prof_name_str = (
            "default_adaptive_vi"
            if raw_prof_name is None
            else (str(raw_prof_name).strip() or "default_adaptive_vi")
        )
        profile = cls(
            schema_version=str(raw.get("schema_version", CURRENT_SCHEMA_VERSION)),
            profile_name=prof_name_str,
            camera_index=_clamp_int(raw.get("camera_index", 0), 0, 16, 0),
            dry_run=_parse_bool(raw.get("dry_run", True), True),
            filter=_build_dataclass(FilterConfig, raw.get("filter")),
            head_mapping=_build_dataclass(HeadMappingConfig, raw.get("head_mapping")),
            blink=_build_dataclass(BlinkConfig, raw.get("blink")),
            dwell=_build_dataclass(DwellConfig, raw.get("dwell")),
            safety=_build_dataclass(SafetyConfig, raw.get("safety")),
            overlay=_build_dataclass(OverlayConfig, raw.get("overlay")),
            accessibility=_build_dataclass(AccessibilityConfig, raw.get("accessibility")),
            voice=_build_dataclass(VoiceConfig, voice_raw),
        )
        return profile.validate()

    def to_json(self, path: Path) -> None:
        self.validate()
        payload = {
            "schema_version": self.schema_version,
            "profile_name": self.profile_name,
            "camera_index": self.camera_index,
            "dry_run": self.dry_run,
            "filter": vars(self.filter),
            "head_mapping": vars(self.head_mapping),
            "blink": vars(self.blink),
            "dwell": vars(self.dwell),
            "safety": vars(self.safety),
            "overlay": vars(self.overlay),
            "accessibility": vars(self.accessibility),
            "voice": vars(self.voice),
        }
        path.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps(payload, indent=2, ensure_ascii=False, allow_nan=False)
        fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, path)
        except Exception:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise


# ---------------------------------------------------------------------------
# Bộ Preset Thích Ứng cho Người Dùng Khuyết Tật Vận Động
# ---------------------------------------------------------------------------

PROFILE_PRESETS: Dict[str, Tuple[str, str]] = {
    "balanced": ("Cân bằng (Mặc định)", "Cân bằng giữa tốc độ quay đầu, chống rung và độ chính xác Dwell."),
    "tremor_assist": ("Chống run đầu/cổ", "Lọc rung sâu, mở rộng vùng Dwell + xả tiến độ chậm cho người run cơ."),
    "limited_neck": ("Biên độ cổ hẹp", "Tăng độ nhạy góc quay đầu (±14°/±10°) cho người xoay cổ hạn chế."),
    "dwell_only": ("Chỉ dùng Dwell (Không giọng nói)", "Tắt mic, bật Dwell nhạy & tối ưu cho người không nói được."),
}


def list_profile_presets() -> List[Tuple[str, str, str]]:
    """Trả về danh sách (preset_id, label, description)."""
    return [(pid, meta[0], meta[1]) for pid, meta in PROFILE_PRESETS.items()]


def apply_profile_preset(
    profile: SenseProfile,
    preset_id: str,
    *,
    preserve_name: bool = False,
) -> bool:
    """Áp dụng preset độc lập thứ tự (luôn reset đầy đủ cùng 1 tập tham số chuẩn trước khi ghi đè, giữ calibration)."""
    key = preset_id.strip().lower()
    if key not in PROFILE_PRESETS:
        return False

    # Bước 1: đưa toàn bộ tập tham số preset về nền chuẩn `balanced` để không rò trạng thái khi đổi qua lại
    profile.filter.min_cutoff = 1.15
    profile.filter.beta = 0.045
    profile.filter.deadzone_px = 5.0
    profile.filter.max_spike_px = 360.0
    profile.head_mapping.yaw_min_deg, profile.head_mapping.yaw_max_deg = -22.0, 22.0
    profile.head_mapping.pitch_min_deg, profile.head_mapping.pitch_max_deg = -16.0, 16.0
    profile.head_mapping.gain_exponent = 1.25
    profile.dwell.enabled = True
    profile.dwell.radius_px = 22.0
    profile.dwell.hold_sec = 0.95
    profile.dwell.leaky_decay_rate = 2.2
    profile.voice.enabled = True

    # Bước 2: áp dụng tinh chỉnh riêng của preset đích
    if key == "tremor_assist":
        profile.filter.min_cutoff = 0.45
        profile.filter.beta = 0.018
        profile.filter.deadzone_px = 10.0
        profile.head_mapping.gain_exponent = 1.45
        profile.dwell.radius_px = 34.0
        profile.dwell.hold_sec = 1.15
        profile.dwell.leaky_decay_rate = 1.1
    elif key == "limited_neck":
        profile.filter.min_cutoff = 1.0
        profile.filter.beta = 0.055
        profile.filter.deadzone_px = 4.0
        profile.head_mapping.yaw_min_deg, profile.head_mapping.yaw_max_deg = -14.0, 14.0
        profile.head_mapping.pitch_min_deg, profile.head_mapping.pitch_max_deg = -10.0, 10.0
        profile.head_mapping.gain_exponent = 1.15
        profile.dwell.radius_px = 24.0
        profile.dwell.hold_sec = 0.90
    elif key == "dwell_only":
        profile.filter.min_cutoff = 0.95
        profile.filter.beta = 0.035
        profile.filter.deadzone_px = 6.0
        profile.dwell.radius_px = 24.0
        profile.dwell.hold_sec = 0.85
        profile.dwell.leaky_decay_rate = 1.6
        profile.voice.enabled = False
        profile.head_mapping.hot_corners_enabled = True

    if not preserve_name:
        profile.profile_name = f"preset_{key}"
    profile.validate()
    return True


def resolve_app_icon_path() -> Optional[Path]:
    """Tìm tệp icon thương hiệu ``sense.ico`` (hỗ trợ cả chạy trực tiếp lẫn PyInstaller ``_MEIPASS``)."""
    import sys

    candidates: List[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / "sense" / "data" / "sense.ico")
    candidates.append(Path(__file__).resolve().parent / "data" / "sense.ico")
    candidates.append(Path(__file__).resolve().parents[2] / "src" / "sense" / "data" / "sense.ico")
    for p in candidates:
        if p.is_file():
            return p
    return None


def packaged_default_profile_path() -> Optional[Path]:
    """Đường dẫn file mẫu `default_profile.json` đóng gói sẵn bên trong package `sense/data/`."""
    candidate = Path(__file__).resolve().parent / "data" / "default_profile.json"
    return candidate if candidate.is_file() else None


def _dir_is_writable(path: Path) -> bool:
    try:
        path.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".sense_w_", suffix=".tmp", dir=str(path))
        os.close(fd)
        Path(tmp).unlink(missing_ok=True)
        return True
    except OSError:
        return False


def user_profiles_dir() -> Path:
    """Thư mục lưu profile người dùng bền vững trên Windows (%APPDATA%\\SENSE\\profiles) hoặc ~/.config/sense."""
    appdata = os.environ.get("APPDATA")
    if appdata:
        return Path(appdata) / "SENSE" / "profiles"
    return Path.home() / ".config" / "sense" / "profiles"


def default_profile_path() -> Path:
    """Ưu tiên `config/default_profile.json` khi chạy trong repo ghi được; tự dùng `%APPDATA%\\SENSE\\profiles` khi cài qua wheel."""
    repo_candidate = Path(__file__).resolve().parents[2] / "config" / "default_profile.json"
    if repo_candidate.is_file() and _dir_is_writable(repo_candidate.parent):
        return repo_candidate

    user_default = user_profiles_dir() / "default_profile.json"
    if not user_default.is_file():
        pkg_tpl = packaged_default_profile_path()
        try:
            user_default.parent.mkdir(parents=True, exist_ok=True)
            if pkg_tpl is not None:
                shutil.copy2(pkg_tpl, user_default)
            else:
                SenseProfile().to_json(user_default)
        except OSError:
            pass
    return user_default


def list_user_profiles(extra_paths: Optional[List[Path]] = None) -> List[Path]:
    """Liệt kê tất cả các file profile `.json` (mặc định + thư mục `%APPDATA%\\SENSE\\profiles`)."""
    found: List[Path] = []
    seen: set[str] = set()

    def _add(p: Path) -> None:
        key = str(p.resolve()) if p.exists() else str(p)
        if key not in seen:
            seen.add(key)
            found.append(p)

    d_path = default_profile_path()
    if d_path.exists():
        _add(d_path)
    if extra_paths:
        for ep in extra_paths:
            if ep.is_file():
                _add(ep)
    u_dir = user_profiles_dir()
    if u_dir.is_dir():
        for p in sorted(u_dir.glob("*.json")):
            if not p.name.endswith(".bak.json"):
                _add(p)
    return found


def profile_backup_path(path: Path) -> Path:
    return path.with_suffix(path.suffix + ".bak")


def save_profile_backup(path: Path) -> Optional[Path]:
    """Tạo bản sao lưu `.bak` trước khi ghi đè hiệu chuẩn mới để hỗ trợ Hoàn tác (Undo)."""
    if not path.is_file():
        return None
    bak = profile_backup_path(path)
    try:
        shutil.copy2(path, bak)
        return bak
    except OSError:
        return None


def restore_profile_backup(path: Path) -> Optional[SenseProfile]:
    """Khôi phục profile từ bản sao lưu `.bak` gần nhất."""
    bak = profile_backup_path(path)
    if not bak.is_file():
        return None
    restored = SenseProfile.from_json(bak)
    restored.to_json(path)
    return restored
