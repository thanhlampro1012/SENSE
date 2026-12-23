"""Vòng lặp chính của SENSE: đọc camera và giọng nói, quyết định việc cần làm rồi báo lại trên cửa sổ.

Chạy khoảng 60 nhịp mỗi giây. Phần lọc con trỏ chỉ tính khi có hình mới, chữ trên màn hình đổi mười lần
mỗi giây. Phần dựng hình nằm ở `panel.py`.
"""

from __future__ import annotations

from pathlib import Path
import queue
import threading
import time
import tkinter as tk
from tkinter import ttk
from typing import Any, List, Optional, Tuple

from .audio_feedback import AudioFeedbackPlayer
from .calibration import CalibrationPhase, EarAutoCalibrator
from .config import (
    PROFILE_PRESETS,
    SenseProfile,
    apply_profile_preset,
    default_profile_path,
    resolve_app_icon_path,
    restore_profile_backup,
    save_profile_backup,
)
from .filters import CursorSmoother2D
from .device_manager import translate_error_friendly
from .gestures import (
    BlinkGestureDetector,
    DwellClickDetector,
    HeadPoseMapper,
    HotCornerDetector,
    MouthGestureDetector,
    ProportionalScrollController,
)
from .fruit_game import FruitGame
from .look import Nut
from .mini_dock import FloatingMiniDock
from .onboarding import OnboardingWizardDialog, WizardState, apply_wizard_state_to_profile
from .os_controller import (
    IS_WINDOWS,
    MonitorInfo,
    SafeOSController,
    SmartMonitorWarper,
    enable_per_monitor_dpi_awareness,
    find_monitor_for_point,
    get_foreground_app_info,
)
from .overlay import DwellOverlayWindow
from .panel import PanelMixin, describe_action
from .radial_menu import RadialQuickMenu
from . import speech
from .speak_board import SpeakBoard
from .switch_scanner import RowColumnScanner
from .system_tray import WindowsSystemTray, set_autostart_enabled
from .target_snap import MagneticSnapController
from .telemetry_replay import TelemetryRecorder
from .virtual_keyboard import AssistiveVirtualKeyboard
from .vision_tracker import BaseVisionTracker, FaceTelemetry, WebcamFaceTracker, create_tracker
from .voice_engine import VoiceListener
from .wellness import ErgonomicWellnessMonitor
from .zoom_lens import AssistiveZoomLens

MAX_LOG_LINES = 200

_HOT_CORNER_LABELS = {
    "radial_menu": "Menu tròn",
    "scroll_mode_toggle": "Cuộn",
    "precision_toggle": "Ngắm chậm",
    "recenter_pose": "Lấy giữa",
    "virtual_keyboard": "Bàn phím",
    "monitor_warp": "Đổi màn hình",
    "speak_board": "Nói hộ",
}


class SenseHUD(PanelMixin):
    # Thời gian căn chỉnh độ rộng xoay đầu: bốn hướng, mỗi hướng hai giây.
    HEAD_CALIB_SEC = 8.0
    HEAD_CALIB_STEPS = ("Quay sang trái", "Quay sang phải", "Ngẩng lên", "Cúi xuống")

    def __init__(
        self,
        profile: SenseProfile,
        tracker: BaseVisionTracker,
        controller: SafeOSController,
        profile_path: Optional[Path] = None,
        enable_overlay: Optional[bool] = None,
        telemetry_recorder: Optional[TelemetryRecorder] = None,
        enable_tray: bool = True,
        start_in_tray: bool = False,
        show_wizard_on_start: bool = False,
    ) -> None:
        enable_per_monitor_dpi_awareness()

        self.profile = profile.validate()
        self.profile_path = profile_path or default_profile_path()
        self.tracker = tracker
        self.controller = controller
        self.telemetry_recorder = telemetry_recorder
        self._enable_tray = bool(enable_tray)
        self._start_in_tray = bool(start_in_tray)
        self._show_wizard_on_start = bool(show_wizard_on_start)
        self._window_visible = not self._start_in_tray
        self._wizard: Optional[OnboardingWizardDialog] = None
        self.tray: Optional[WindowsSystemTray] = None
        if enable_overlay is not None:
            self.profile.overlay.enabled = bool(enable_overlay)

        monitors = controller.get_monitors()
        self.monitor_warper = SmartMonitorWarper(
            monitors=monitors,
            hold_sec=self.profile.head_mapping.monitor_warp_hold_sec,
        )

        ox, oy, screen_w, screen_h = self._resolve_active_bounds()
        self.origin_x = ox
        self.origin_y = oy
        self.screen_w = screen_w
        self.screen_h = screen_h

        self.mapper = HeadPoseMapper(self.profile.head_mapping, screen_w, screen_h, origin_x=ox, origin_y=oy)
        self.smoother = CursorSmoother2D(
            min_cutoff=self.profile.filter.min_cutoff,
            beta=self.profile.filter.beta,
            d_cutoff=self.profile.filter.d_cutoff,
            deadzone_px=self.profile.filter.deadzone_px,
            max_spike_px=self.profile.filter.max_spike_px,
            edge_relax_px=self.profile.filter.edge_relax_px,
        )
        self.smoother.set_screen_bounds(ox, oy, screen_w, screen_h)
        self.blink = BlinkGestureDetector(self.profile.blink)
        self.dwell = DwellClickDetector(self.profile.dwell)
        self.scroll_ctrl = ProportionalScrollController(
            gain=self.profile.head_mapping.scroll_pitch_gain,
            invert_pitch=self.profile.head_mapping.invert_pitch,
        )
        self.hot_corners = HotCornerDetector(
            corner_size_px=self.profile.head_mapping.hot_corner_size_px,
            hold_sec=self.profile.head_mapping.hot_corner_hold_sec,
            actions=self.profile.head_mapping.hot_corners,
        )
        self.mouth_gesture = MouthGestureDetector(
            mar_threshold=self.profile.head_mapping.mouth_scroll_mar_threshold,
            hold_sec=self.profile.head_mapping.mouth_open_hold_sec,
        )
        self.wellness = ErgonomicWellnessMonitor(
            enabled=self.profile.accessibility.wellness_enabled,
            break_interval_min=self.profile.accessibility.wellness_break_interval_min,
            low_blink_bpm=self.profile.accessibility.wellness_low_blink_bpm,
        )
        self.ear_calibrator = EarAutoCalibrator()
        self.target_snap = MagneticSnapController(
            enabled=self.profile.accessibility.magnetic_snap_enabled,
            strength=self.profile.accessibility.magnetic_snap_strength,
            max_radius_px=self.profile.accessibility.magnetic_snap_radius_px,
        )
        self.audio = AudioFeedbackPlayer(
            enabled=self.profile.safety.audio_feedback,
            mode=self.profile.accessibility.audio_mode,
            volume=self.profile.accessibility.audio_volume,
        )

        self._ui_queue: "queue.Queue[Tuple[str, Any]]" = queue.Queue(maxsize=256)
        self.voice = VoiceListener(
            self.profile.voice,
            on_action=lambda act, payload: self._enqueue_ui("voice_action", (act, payload)),
            on_mode_change=lambda enabled: self._enqueue_ui("dictation_mode", enabled),
            on_partial=lambda partial: self._enqueue_ui("voice_partial", partial),
            on_status=lambda status: self._enqueue_ui("voice_status", status),
        )

        self._calibrating_head = False
        self._head_calib_after_id: Optional[str] = None
        self._calib_started = 0.0
        self._ear_words = ""
        self._ever_seen = False
        self._camera_error = ""
        self._board_opened_keyboard = False
        self._autosave = False
        self._autosave_id: Optional[str] = None
        self._calib_xs: List[float] = []
        self._calib_ys: List[float] = []
        self._calib_yaws: List[float] = []
        self._calib_pitches: List[float] = []
        self._calib_tzs: List[float] = []
        self._last_tel: Optional[FaceTelemetry] = None
        self._last_frame_ts: Optional[float] = None
        self._had_face = False
        self._no_face_since: Optional[float] = None
        self._face_back_since: Optional[float] = None
        self._away_paused = False
        self._was_override_active = False
        self._was_uipi_blocked = False
        self._was_break_due = False
        self._precision_before_radial = False
        self._post_radial_freeze_until = 0.0
        self._radial_open_yaw: Optional[float] = None
        self._radial_open_pitch: Optional[float] = None
        self._radial_open_hx: Optional[float] = None
        self._radial_open_hy: Optional[float] = None
        self._zoom_manual_enabled = False
        self._last_dwell_prog = 0.0
        self._last_bounds_check_ts = time.perf_counter()
        self._last_app_rule_check_ts = 0.0
        self._active_app_category = "general"
        self._active_radial_page_override: Optional[str] = None
        self._base_dwell_hold_sec = self.profile.dwell.hold_sec
        self._base_sniper_scale = self.profile.filter.sniper_speed_scale
        self._last_label_update_ts = 0.0
        self._last_cursor_xy: Tuple[float, float] = (ox + screen_w * 0.5, oy + screen_h * 0.5)
        self._log_line_count = 0
        self._tick_after_id: Optional[str] = None
        self._running = True
        self.switch_scanner = RowColumnScanner(
            AssistiveVirtualKeyboard.row_lengths(),
            interval_sec=self.profile.accessibility.switch_scan_interval_sec,
        )

        self.root = tk.Tk()
        self.root.title("SENSE")
        icon_p = resolve_app_icon_path()
        if icon_p is not None:
            try:
                self.root.iconbitmap(default=str(icon_p))
            except Exception:
                pass
        self.root.attributes("-topmost", True)
        self.root.protocol("WM_DELETE_WINDOW", self._on_window_close_button)
        self.root.bind("<Escape>", self._on_escape_event)
        self.root.bind("<F9>", lambda _e: self._toggle_radial_menu())
        self.root.bind("<space>", self._on_space_switch_event)
        if not IS_WINDOWS:
            self.root.bind("<F8>", lambda _e: self._toggle_pause())

        self._build_ui()
        self._fit_window_dpi_safe()
        self.overlay = DwellOverlayWindow(self.root, self.profile.overlay)
        self.radial_menu = RadialQuickMenu(
            self.root,
            on_select=self._on_radial_select,
            custom_pages=self.profile.accessibility.radial_custom_pages,
        )
        hold = self._panel_hold()
        self.mini_dock = FloatingMiniDock(
            self.root,
            on_action=self._on_mini_dock_action,
            dwell_hold_sec=hold,
        )
        self.virtual_keyboard = AssistiveVirtualKeyboard(
            self.root,
            on_type_text=self._on_vk_type_text,
            on_action=self._on_vk_action,
            dwell_hold_sec=hold,
            on_replace=self._on_vk_replace,
        )
        self.speak_board = SpeakBoard(
            self.root,
            on_say=self._speak,
            dwell_hold_sec=max(0.6, self.profile.dwell.hold_sec),
            phrases=self.profile.accessibility.phrases,
            on_phrases=self._keep_phrases,
            on_compose=self._on_board_compose,
            on_close=self._refresh_status_widgets,
        )
        self.fruit_game = FruitGame(
            self.root,
            dwell_hold_sec=self.profile.dwell.hold_sec,
            on_pick=lambda: self.audio.play("click"),
            on_finish=lambda: self.audio.play("calib_ok"),
            on_hold=self._set_dwell_hold,
            on_steady=lambda: self._choose_preset("tremor_assist"),
            on_close=self._refresh_status_widgets,
        )
        self.zoom_lens = AssistiveZoomLens(
            self.root,
            win_size=self.profile.accessibility.zoom_lens_size_px,
            zoom_factor=self.profile.accessibility.zoom_lens_factor,
        )
        if self.profile.accessibility.mini_dock_enabled:
            self.mini_dock.show((self.origin_x, self.origin_y, self.screen_w, self.screen_h))
        if self.profile.accessibility.switch_scan_enabled:
            self._toggle_switch_scan(force_state=True)

    def _resolve_active_bounds(self) -> Tuple[int, int, int, int]:
        """Xác định hình chữ nhật hoạt động: 1 màn hình hiện tại (khi dùng Smart Warp) hoặc Virtual Screen."""
        if not self.profile.head_mapping.use_virtual_screen:
            mon = self.monitor_warper.active_monitor
            if mon is not None:
                return mon.bounds
        return self.controller.get_screen_bounds()

    def _active_monitor_for_point(self, x: float, y: float) -> Optional[MonitorInfo]:
        monitors = self.controller.get_monitors()
        if not monitors:
            return self.monitor_warper.active_monitor
        if not self.profile.head_mapping.use_virtual_screen and self.monitor_warper.active_monitor is not None:
            return self.monitor_warper.active_monitor
        return find_monitor_for_point(x, y, monitors)

    def _panel_hold(self) -> float:
        """Bảng nổi toàn nút to nên được phép nhấp nhanh hơn ngoài màn hình."""
        return min(0.9, max(0.45, self.profile.dwell.hold_sec * 0.75))

    @property
    def _panels(self) -> Tuple[Any, ...]:
        """Các bảng nổi, bảng nằm trên xét trước."""
        return (self.virtual_keyboard, self.speak_board, self.fruit_game, self.mini_dock)

    def _enqueue_ui(self, event_type: str, data: Any) -> None:
        if not self._running:
            return
        try:
            self._ui_queue.put_nowait((event_type, data))
        except queue.Full:
            try:
                self._ui_queue.get_nowait()
                self._ui_queue.put_nowait((event_type, data))
            except queue.Empty:
                pass

    def _on_escape_event(self, event: Any = None) -> None:
        # Không cướp phím Escape bật Pause nếu người dùng đang nhập ô giọng nói hoặc mở Combobox
        focused = None
        try:
            focused = self.root.focus_get()
        except Exception:
            focused = None
        if isinstance(focused, (tk.Entry, ttk.Combobox)):
            self.root.focus_set()
            return
        self._on_escape_key()

    def _restore_radial_precision(self) -> None:
        if self._precision_before_radial:
            self.smoother.set_precision_mode(True, speed_scale=self.profile.filter.sniper_speed_scale)
            self._precision_before_radial = False

    def _on_escape_key(self) -> None:
        if self.radial_menu.is_open:
            self.radial_menu.close()
            self._restore_radial_precision()
            self._refresh_status_widgets()
            return
        for panel in (self.virtual_keyboard, self.speak_board, self.fruit_game):
            if panel.is_visible:
                panel.hide()
                self._refresh_status_widgets()
                return
        self._toggle_pause()

    def _is_busy_mode_blocked(self) -> bool:
        return bool(
            self.controller.paused
            or self._away_paused
            or self._calibrating_head
            or self.ear_calibrator.active
        )

    def _refresh_status_widgets(self, override_active: bool = False) -> None:
        self._refresh_controls()
        if hasattr(self, "mini_dock"):
            self.mini_dock.set_state_flags(
                paused=self.controller.paused,
                precision=self.smoother.precision_active,
                scroll=self.scroll_ctrl.active,
                dragging=self.controller.dragging,
                vk_open=self.virtual_keyboard.is_visible,
                speak_open=self.speak_board.is_visible,
            )
        if getattr(self, "tray", None) is not None and self.tray.is_running:
            if self.controller.paused:
                words = "đang nghỉ"
            elif self._away_paused:
                words = "không thấy bạn"
            elif override_active:
                words = "đang nhường chuột"
            else:
                words = "đang tập" if self.controller.dry_run else "đang theo bạn"
            self.tray.update_tooltip(f"SENSE {words}")

    def _log(self, line: str) -> None:
        self.log_text.configure(state="normal")
        self.log_text.insert("end", f"{line}\n")
        self._log_line_count += 1
        if self._log_line_count > MAX_LOG_LINES:
            self.log_text.delete("1.0", "2.0")
            self._log_line_count = MAX_LOG_LINES
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _save_profile_safe(self, context: str, announce: bool = False, backup: bool = False) -> bool:
        # Quy tắc theo từng ứng dụng đổi tạm hai số này; chỉ ghi mức do người dùng chọn.
        shown = self.profile.dwell.hold_sec, self.profile.filter.sniper_speed_scale
        self.profile.dwell.hold_sec = self._base_dwell_hold_sec
        self.profile.filter.sniper_speed_scale = self._base_sniper_scale
        try:
            if backup:
                save_profile_backup(self.profile_path)
            self.profile.to_json(self.profile_path)
            if announce:
                self._tell("Đã lưu cài đặt.")
            return True
        except OSError as exc:
            self._tell("Không lưu được cài đặt, có thể ổ đĩa đầy hoặc bị khóa.")
            self._log(f"{context}: {exc}")
            return False
        finally:
            self.profile.dwell.hold_sec, self.profile.filter.sniper_speed_scale = shown

    def _changed(self) -> None:
        """Tự lưu một lúc sau lần đổi cuối cùng (chỉ khi chạy thật, không phải trong kiểm thử)."""
        if not self._autosave or not self._running:
            return
        if self._autosave_id is not None:
            self.root.after_cancel(self._autosave_id)
        self._autosave_id = self.root.after(1500, self._autosave_now)

    def _autosave_now(self) -> None:
        self._autosave_id = None
        self._save_profile_safe("autosave")

    def _undo_calibration_backup(self) -> None:
        restored = restore_profile_backup(self.profile_path)
        if restored is None:
            self._tell("Chưa có lần căn chỉnh nào trước đó.")
            return
        self._apply_loaded_profile(restored, "Đã trả lại căn chỉnh trước.")

    def _load_selected_profile(self) -> None:
        key = self._profile_names.get(self.var_profile_choice.get(), "")
        target = self._profile_choices.get(key)
        if target is None or not target.is_file():
            self._tell("Không tìm thấy bộ cài đặt này nữa.")
            return
        try:
            loaded = SenseProfile.from_json(target)
        except Exception as exc:
            self._tell("Không đọc được bộ cài đặt này.")
            self._log(str(exc))
            return
        self.profile_path = target
        self._apply_loaded_profile(loaded, f"Đang dùng bộ cài đặt {self._profile_label(target.stem)}.")

    def _apply_loaded_profile(self, loaded: SenseProfile, log_msg: str) -> None:
        prev_cam = self.profile.camera_index
        prev_mic = self.profile.voice.microphone_index
        prev_voice_enabled = self.profile.voice.enabled
        self.profile = loaded.validate()
        self.mapper.cfg = self.profile.head_mapping
        self.blink.cfg = self.profile.blink
        self.dwell.cfg = self.profile.dwell
        self.scroll_ctrl.gain = self.profile.head_mapping.scroll_pitch_gain
        self.scroll_ctrl.invert_pitch = self.profile.head_mapping.invert_pitch
        self.hot_corners.actions = dict(self.profile.head_mapping.hot_corners)
        self.hot_corners.corner_size_px = self.profile.head_mapping.hot_corner_size_px
        self.hot_corners.hold_sec = self.profile.head_mapping.hot_corner_hold_sec
        self.mouth_gesture.mar_threshold = self.profile.head_mapping.mouth_scroll_mar_threshold
        self.mouth_gesture.hold_sec = self.profile.head_mapping.mouth_open_hold_sec
        self._sync_smoother_from_profile()
        self.blink.reset()
        self.dwell.reset()
        self.var_pose_6dof.set(self.profile.head_mapping.mode == "pose_6dof")
        self.var_overlay.set(self.profile.overlay.enabled)
        self.var_audio.set(self.profile.safety.audio_feedback)
        self.var_mic.set(self.profile.voice.enabled)
        self.var_auto_recenter.set(self.profile.head_mapping.auto_recenter_enabled)
        self.audio.set_enabled(self.profile.safety.audio_feedback)
        self.audio.set_mode(self.profile.accessibility.audio_mode)
        self.audio.set_volume(self.profile.accessibility.audio_volume)
        # Đồng bộ đầy đủ các sub-component còn lại (W3-11)
        self.overlay.cfg = self.profile.overlay
        self.overlay.set_enabled(self.profile.overlay.enabled)
        self.radial_menu.set_custom_pages(self.profile.accessibility.radial_custom_pages)
        self.wellness.enabled = self.profile.accessibility.wellness_enabled
        self.wellness.break_interval_sec = max(120.0, self.profile.accessibility.wellness_break_interval_min * 60.0)
        self.wellness.low_blink_bpm = max(1.0, self.profile.accessibility.wellness_low_blink_bpm)
        self.zoom_lens.zoom_factor = self.profile.accessibility.zoom_lens_factor
        self.zoom_lens.win_size = self.profile.accessibility.zoom_lens_size_px
        self.switch_scanner.interval_sec = self.profile.accessibility.switch_scan_interval_sec
        self._base_dwell_hold_sec = self.profile.dwell.hold_sec
        self._base_sniper_scale = self.profile.filter.sniper_speed_scale
        self._sync_dwell_hold()
        self.speak_board.set_phrases(self.profile.accessibility.phrases)
        self.voice.cfg = self.profile.voice
        if hasattr(self.voice, "post_processor"):
            self.voice.post_processor.code_symbols_enabled = bool(self.profile.voice.code_symbols_enabled)
            self.voice.post_processor.custom_aliases = {
                str(k).strip().lower(): str(v).strip()
                for k, v in (self.profile.voice.custom_aliases or {}).items()
                if str(k).strip() and str(v).strip()
            }
        self.controller.manual_override_enabled = self.profile.safety.manual_override_enabled
        self.controller.manual_override_px = self.profile.safety.manual_override_px
        self.controller.manual_override_sec = self.profile.safety.manual_override_sec
        self.controller.manual_override_min_px = self.profile.safety.manual_override_min_px
        self.controller.manual_override_vel_px_s = self.profile.safety.manual_override_vel_px_s
        self.var_virtual_screen.set(self.profile.head_mapping.use_virtual_screen)
        self.target_snap.enabled = self.profile.accessibility.magnetic_snap_enabled
        self.target_snap.strength = self.profile.accessibility.magnetic_snap_strength
        self.target_snap.max_radius_px = self.profile.accessibility.magnetic_snap_radius_px
        self.target_snap.reset()
        self.var_magnetic_snap.set(self.profile.accessibility.magnetic_snap_enabled)
        self.var_autostart.set(self.profile.accessibility.autostart_windows)
        cam_label = next(
            (d.name for d in self._camera_devices if d.index == self.profile.camera_index),
            None,
        )
        if cam_label is not None:
            self.var_camera.set(cam_label)
        mic_label = next(
            (d.name for d in self._mic_devices if d.index == self.profile.voice.microphone_index),
            None,
        )
        if mic_label is not None:
            self.var_mic_device.set(mic_label)
        self._apply_simple_mode_ui()
        if self.profile.camera_index != prev_cam and isinstance(self.tracker, WebcamFaceTracker):
            self._reopen_camera()
        if self.profile.voice.enabled != prev_voice_enabled:
            self._sync_voice_async(self.profile.voice.enabled)
        elif self.profile.voice.enabled and self.profile.voice.microphone_index != prev_mic:
            self._restart_voice_async()
        self._refresh_screen_bounds(force_log=False)
        self._refresh_status_widgets()
        self.audio.play("calib_step")
        self._tell(log_msg)

    def _toggle_simple_mode(self) -> None:
        self.profile.accessibility.simple_mode = not self.profile.accessibility.simple_mode
        self._apply_simple_mode_ui()
        self._changed()

    def _on_toggle_magnetic_snap(self) -> None:
        enabled = bool(self.var_magnetic_snap.get())
        self.profile.accessibility.magnetic_snap_enabled = enabled
        self.target_snap.enabled = enabled
        self.target_snap.reset()
        self._tell("Con trỏ sẽ tự bám vào nút khi ở gần." if enabled else "Con trỏ đi tự do, không bám nút nữa.")
        self._changed()

    def _on_toggle_autostart(self) -> None:
        want = bool(self.var_autostart.get())
        ok, msg = set_autostart_enabled(want)
        if ok:
            self.profile.accessibility.autostart_windows = want
        else:
            self.var_autostart.set(not want)
        self._tell(msg)
        self._changed()

    def _on_camera_changed(self, _event: Any = None) -> None:
        new_idx = int(self._camera_map.get(self.var_camera.get(), 0))
        if new_idx == self.profile.camera_index:
            return
        self.profile.camera_index = new_idx
        self._changed()
        if isinstance(self.tracker, WebcamFaceTracker):
            if not self._reopen_camera():
                return
        self._tell(f"Đang dùng {self.var_camera.get()}.")

    def _reopen_camera(self) -> bool:
        """Mở lại camera theo cài đặt hiện tại."""
        try:
            self.tracker.close()
        except Exception:
            pass
        self.tracker = create_tracker(
            demo_mode=False,
            camera_index=self.profile.camera_index,
            mirror_camera=self.profile.head_mapping.mirror_camera,
            target_fps=self.profile.head_mapping.target_fps,
        )
        return self._start_camera()

    def _start_camera(self) -> bool:
        """Không mở được camera thì cửa sổ vẫn chạy, nói rõ lý do và cho thử lại."""
        try:
            self.tracker.start()
            self._camera_error = ""
        except Exception as exc:
            self._camera_error = translate_error_friendly(str(exc))
            self._log(str(exc))
        self._refresh_status_widgets()
        return not self._camera_error

    def _on_mic_device_changed(self, _event: Any = None) -> None:
        new_idx = int(self._mic_map.get(self.var_mic_device.get(), -1))
        if new_idx == self.profile.voice.microphone_index:
            return
        self.profile.voice.microphone_index = new_idx
        self._tell(f"Đang dùng micro {self.var_mic_device.get()}.")
        self._changed()
        if self.profile.voice.enabled:
            self._restart_voice_async()

    def _restart_voice_async(self) -> None:
        """Khởi động lại luồng nghe VoiceListener bất đồng bộ để áp dụng ngay micro mới."""
        self.lbl_voice.configure(text="Đang đổi micro")

        def _cycle_bg() -> None:
            try:
                self.voice.stop(timeout=0.8)
            except Exception:
                pass
            self._enqueue_ui("voice_restart_start", None)

        threading.Thread(target=_cycle_bg, daemon=True, name="sense-voice-restart").start()

    def _open_onboarding_wizard(self) -> None:
        self._show_from_tray()
        if self._wizard is not None:
            try:
                self._wizard.win.lift()
                return
            except Exception:
                self._wizard = None

        def _on_done(state: WizardState) -> None:
            self._wizard = None
            apply_wizard_state_to_profile(self.profile, state)
            ok, msg = set_autostart_enabled(state.autostart_windows)
            if not ok:
                self._tell(msg)
            self._apply_loaded_profile(self.profile, "Xong rồi. Thử hái vài quả cho quen tay nhé.")
            self._save_profile_safe("onboarding_wizard")

        self._wizard = OnboardingWizardDialog(
            self.root,
            self.profile,
            on_complete=_on_done,
            on_start_head_calib=self._start_head_calibration,
            on_start_ear_calib=self._start_ear_calibration,
            on_close=lambda: setattr(self, "_wizard", None),
            on_downloaded=self._on_model_downloaded,
        )

    def _on_model_downloaded(self, model_id: str) -> None:
        """Dùng ngay tệp vừa tải, khỏi phải mở lại chương trình."""
        if model_id == "vosk_vn_small" and self.profile.voice.enabled:
            self._restart_voice_async()
        elif model_id == "face_landmarker" and isinstance(self.tracker, WebcamFaceTracker):
            self._reopen_camera()

    def _hide_to_tray(self) -> None:
        if self.tray is None or not self.tray.is_running:
            self._tell("Máy này chưa có khay hệ thống để thu xuống.")
            return
        self._window_visible = False
        self.root.withdraw()
        self.tray.show_balloon("SENSE vẫn đang chạy", "Nhấp đúp vào biểu tượng ở khay để mở lại.")

    def _show_from_tray(self) -> None:
        self._window_visible = True
        try:
            self.root.deiconify()
            self.root.lift()
        except Exception:
            pass

    def _toggle_window_visibility(self) -> None:
        if self._window_visible:
            self._hide_to_tray()
        else:
            self._show_from_tray()

    def _on_window_close_button(self) -> None:
        if self.profile.accessibility.minimize_to_tray and self.tray is not None and self.tray.is_running:
            self._hide_to_tray()
            return
        self._on_close()

    def _sync_smoother_from_profile(self) -> None:
        self.smoother.min_cutoff = self.profile.filter.min_cutoff
        self.smoother.beta = self.profile.filter.beta
        self.smoother.d_cutoff = self.profile.filter.d_cutoff
        self.smoother.deadzone_px = self.profile.filter.deadzone_px
        self.smoother.max_spike_px = self.profile.filter.max_spike_px
        self.smoother.edge_relax_px = self.profile.filter.edge_relax_px
        self.smoother.reset()

    def _sync_voice_async(self, want_enabled: bool) -> None:
        """Bật/tắt VoiceListener bất đồng bộ để không bao giờ làm đơ main thread Tkinter 1 giây."""
        if not want_enabled:
            self.lbl_voice.configure(text="Đang tắt micro")

            def _stop_bg() -> None:
                try:
                    self.voice.stop(timeout=0.8)
                except Exception:
                    pass
                self._enqueue_ui("voice_status", "Đã tắt micro")

            threading.Thread(target=_stop_bg, daemon=True, name="sense-voice-stop").start()
        else:
            self.voice.start()
            self.lbl_voice.configure(text=self.voice.status_message)

    def _choose_preset(self, pid: str) -> None:
        had_voice = self.profile.voice.enabled
        if not apply_profile_preset(self.profile, pid, preserve_name=True):
            return
        self._sync_smoother_from_profile()
        self.dwell.reset()
        self._base_dwell_hold_sec = self.profile.dwell.hold_sec
        self._sync_dwell_hold()
        self.var_mic.set(self.profile.voice.enabled)
        if self.profile.voice.enabled != had_voice:
            self._sync_voice_async(self.profile.voice.enabled)
        self.audio.play("calib_step")
        self._tell(f"Đã đổi sang kiểu {PROFILE_PRESETS[pid][0].lower()}.")
        self._changed()

    def _nudge_dwell(self, step: float) -> None:
        self._set_dwell_hold(self._base_dwell_hold_sec + step)

    def _set_dwell_hold(self, sec: float) -> None:
        self._base_dwell_hold_sec = self.profile.dwell.hold_sec = max(0.35, min(3.0, round(sec, 2)))
        self.dwell.reset()
        self._sync_dwell_hold()
        self._changed()

    def _sync_dwell_hold(self) -> None:
        """Đưa mức giữ mới tới mọi bảng nổi và chữ trên màn hình."""
        self.mini_dock.dwell_hold_sec = self.virtual_keyboard.dwell_hold_sec = self._panel_hold()
        self.speak_board.dwell_hold_sec = max(0.6, self.profile.dwell.hold_sec)
        self.fruit_game.pick_hold = self.profile.dwell.hold_sec
        self._refresh_dwell_words()

    def _toggle_dry_run(self) -> None:
        want_dry = not self.controller.dry_run
        self.profile.dry_run = want_dry
        self.controller.set_dry_run(want_dry, grace_sec=self.profile.safety.live_grace_sec)
        self.smoother.reset()
        self.blink.reset()
        self.dwell.reset()
        self.scroll_ctrl.stop()
        self.radial_menu.close()
        self.zoom_lens.hide()
        self._refresh_status_widgets()
        self._tell(
            "Đang tập, chuột thật đứng yên."
            if self.controller.dry_run
            else "SENSE đang điều khiển chuột thật. Cầm chuột lên là SENSE nhường ngay."
        )
        self._changed()

    def _on_toggle_pose_mode(self) -> None:
        self.profile.head_mapping.mode = "pose_6dof" if self.var_pose_6dof.get() else "nose_2d"
        self.smoother.reset()
        self._changed()

    def _on_toggle_overlay(self) -> None:
        enabled = bool(self.var_overlay.get())
        self.overlay.set_enabled(enabled)
        self._changed()

    def _on_toggle_audio(self) -> None:
        enabled = bool(self.var_audio.get())
        self.profile.safety.audio_feedback = enabled
        self.audio.set_enabled(enabled)
        if enabled:
            self.audio.play("click")
        self._changed()

    def _on_toggle_mic(self) -> None:
        enabled = bool(self.var_mic.get())
        self.profile.voice.enabled = enabled
        self._sync_voice_async(enabled)
        self._changed()

    def _on_toggle_auto_recenter(self) -> None:
        enabled = bool(self.var_auto_recenter.get())
        self.profile.head_mapping.auto_recenter_enabled = enabled
        self._changed()

    def _on_toggle_virtual_screen(self) -> None:
        use_vs = bool(self.var_virtual_screen.get())
        self.profile.head_mapping.use_virtual_screen = use_vs
        self._refresh_screen_bounds(force_log=True)
        self._changed()

    def _refresh_screen_bounds(self, force_log: bool = False) -> None:
        monitors = self.controller.refresh_monitors()
        if monitors:
            self.monitor_warper.update_monitors(monitors)
        self.controller.set_use_virtual_screen(self.profile.head_mapping.use_virtual_screen)
        ox, oy, w, h = self._resolve_active_bounds()
        changed = (ox, oy, w, h) != (self.origin_x, self.origin_y, self.screen_w, self.screen_h)
        if changed or force_log:
            self.origin_x, self.origin_y, self.screen_w, self.screen_h = ox, oy, w, h
            self.mapper.update_screen_bounds(w, h, origin_x=ox, origin_y=oy)
            self.smoother.set_screen_bounds(ox, oy, w, h)
            if changed:
                self.smoother.reset()
                self.radial_menu.close()
                mon = self.monitor_warper.active_monitor
                if mon is not None:
                    self.overlay.set_dpi_scale(mon.dpi_scale)
                if self.mini_dock.is_visible:
                    self.mini_dock.show((ox, oy, w, h))
            where = "mọi màn hình" if self.profile.head_mapping.use_virtual_screen else f"màn hình {self.monitor_warper.active_index + 1}"
            self._log(f"Con trỏ đi trong {where}, {w} x {h} điểm.")

    def _warp_next_monitor(self) -> None:
        mon = self.monitor_warper.warp_next()
        if mon is None or len(self.monitor_warper.monitors) <= 1:
            self._tell("Máy chỉ đang nối một màn hình.")
            return
        self.profile.head_mapping.use_virtual_screen = False
        self.var_virtual_screen.set(False)
        self.origin_x, self.origin_y, self.screen_w, self.screen_h = mon.bounds
        self.mapper.update_screen_bounds(self.screen_w, self.screen_h, origin_x=self.origin_x, origin_y=self.origin_y)
        self.smoother.set_screen_bounds(self.origin_x, self.origin_y, self.screen_w, self.screen_h)
        self.smoother.reset()
        self.overlay.set_dpi_scale(mon.dpi_scale)
        cx = self.origin_x + self.screen_w * 0.5
        cy = self.origin_y + self.screen_h * 0.5
        self._last_cursor_xy = (cx, cy)
        self.controller.move(cx, cy)
        if self.mini_dock.is_visible:
            self.mini_dock.show(mon.bounds)
        self.audio.play("monitor_warp")
        self._tell(f"Đã sang màn hình {mon.index + 1}.")

    def _toggle_drag(self) -> None:
        if self._is_busy_mode_blocked():
            return
        self.controller.execute_action("toggle_drag")
        self.dwell.reset()
        if self.controller.last_action_ok:
            self.audio.play("drag_start" if self.controller.dragging else "drag_end")
        else:
            self.audio.play("warning")
        self._refresh_status_widgets()
        self._report("toggle_drag")

    def _report(self, action: str, payload: str = "") -> None:
        """Nói lại bằng lời thường việc vừa làm."""
        self._tell(
            describe_action(
                action,
                payload,
                ok=self.controller.last_action_ok,
                paused=self.controller.paused,
                blocked=self.controller.uipi_blocked,
                dry_run=self.controller.dry_run,
                dragging=self.controller.dragging,
            )
        )

    def _toggle_precision_mode(self) -> None:
        if self._is_busy_mode_blocked():
            return
        new_state = not self.smoother.precision_active
        self.smoother.set_precision_mode(new_state, speed_scale=self.profile.filter.sniper_speed_scale)
        self.dwell.reset()
        if not new_state and not self._zoom_manual_enabled:
            self.zoom_lens.hide()
        self.audio.play("precision_on" if new_state else "precision_off")
        self._refresh_status_widgets()

    def _toggle_zoom_lens(self) -> None:
        self._zoom_manual_enabled = not self._zoom_manual_enabled
        if not self._zoom_manual_enabled and not (
            self.smoother.precision_active and self.profile.accessibility.zoom_lens_enabled
        ):
            self.zoom_lens.hide()
        self.audio.play("precision_on" if self._zoom_manual_enabled else "precision_off")
        self._refresh_status_widgets()

    def _toggle_mini_dock(self) -> None:
        if self.mini_dock.is_visible:
            self.mini_dock.hide()
        else:
            self.mini_dock.show((self.origin_x, self.origin_y, self.screen_w, self.screen_h))
        self.profile.accessibility.mini_dock_enabled = self.mini_dock.is_visible
        self._changed()
        self._refresh_status_widgets()

    def _on_space_switch_event(self, event: Any = None) -> None:
        if not self.switch_scanner.active:
            return
        widget = getattr(event, "widget", None) or self.root.focus_get()
        if widget is not None and widget.winfo_class() in ("Entry", "TCombobox", "Text"):
            return
        self._trigger_switch_scan_select(time.perf_counter())

    def _toggle_switch_scan(self, force_state: Optional[bool] = None) -> None:
        want = (not self.switch_scanner.active) if force_state is None else bool(force_state)
        if not want:
            self.switch_scanner.stop()
            self.virtual_keyboard.set_scan_highlight("idle", 0, 0)
            self.mini_dock.set_scan_index(None)
            self._tell("Đã thôi quét bằng công tắc.")
            return
        now = time.perf_counter()
        self.switch_scanner.interval_sec = self.profile.accessibility.switch_scan_interval_sec
        if not self.virtual_keyboard.is_visible and not self.mini_dock.is_visible:
            self.virtual_keyboard.show((self.origin_x, self.origin_y, self.screen_w, self.screen_h))
        if self.virtual_keyboard.is_visible:
            self.switch_scanner.set_row_lengths(AssistiveVirtualKeyboard.row_lengths())
            snap = self.switch_scanner.start(now, single_column=False)
            self.virtual_keyboard.set_scan_highlight(snap.phase.value, snap.row_index, snap.col_index)
            self._tell("Các hàng phím sẽ sáng lần lượt. Nháy mắt hoặc nhấn phím cách để chọn.")
        else:
            self.switch_scanner.set_row_lengths([len(self.mini_dock.buttons)])
            snap = self.switch_scanner.start(now, single_column=True)
            self.mini_dock.set_scan_index(snap.col_index)
            self._tell("Các nút trên thanh nổi sẽ sáng lần lượt. Nháy mắt hoặc nhấn phím cách để chọn.")

    def _trigger_switch_scan_select(self, now: float) -> None:
        chosen = self.switch_scanner.trigger_select(now)
        if chosen is None:
            snap = self.switch_scanner.snapshot()
            if self.virtual_keyboard.is_visible:
                self.virtual_keyboard.set_scan_highlight(snap.phase.value, snap.row_index, snap.col_index)
            self.audio.play("calib_step")
            return
        r_idx, c_idx = chosen
        if self.virtual_keyboard.is_visible:
            self.virtual_keyboard.activate_scan_cell(r_idx, c_idx)
            snap = self.switch_scanner.snapshot()
            self.virtual_keyboard.set_scan_highlight(snap.phase.value, snap.row_index, snap.col_index)
        elif self.mini_dock.is_visible:
            self.mini_dock.activate_scan_index(c_idx)
            self.mini_dock.set_scan_index(self.switch_scanner.col_index)
        self.audio.play("click")

    def _apply_per_app_rules_if_needed(self, wall_now: float) -> None:
        if not self.profile.accessibility.per_app_rules_enabled:
            return
        if (wall_now - self._last_app_rule_check_ts) < 1.0:
            return
        self._last_app_rule_check_ts = wall_now
        proc_name, app_cat = get_foreground_app_info()
        self._active_app_category = app_cat
        rules = self.profile.accessibility.per_app_rules or {}
        rule = rules.get((proc_name or "").lower()) or rules.get(app_cat)
        if isinstance(rule, dict):
            self.dwell.cfg.hold_sec = float(rule.get("dwell_hold_sec", self._base_dwell_hold_sec))
            self.profile.filter.sniper_speed_scale = float(rule.get("sniper_speed_scale", self._base_sniper_scale))
            rp = rule.get("radial_page")
            self._active_radial_page_override = str(rp) if rp else None
        else:
            self.dwell.cfg.hold_sec = self._base_dwell_hold_sec
            self.profile.filter.sniper_speed_scale = self._base_sniper_scale
            self._active_radial_page_override = None

    def _toggle_virtual_keyboard(self) -> None:
        if self.virtual_keyboard.is_visible:
            self.virtual_keyboard.hide()
        else:
            self.radial_menu.close()
            self.scroll_ctrl.stop()
            self.virtual_keyboard.show((self.origin_x, self.origin_y, self.screen_w, self.screen_h))
        self._refresh_status_widgets()

    def _toggle_speak_board(self) -> None:
        if self.speak_board.is_visible:
            self.speak_board.hide()
        else:
            self.radial_menu.close()
            self.scroll_ctrl.stop()
            self.fruit_game.hide()
            self.speak_board.show((self.origin_x, self.origin_y, self.screen_w, self.screen_h))
        self._refresh_status_widgets()

    def _toggle_fruit_game(self) -> None:
        if self.fruit_game.is_visible:
            self.fruit_game.hide()
        else:
            self.radial_menu.close()
            self.scroll_ctrl.stop()
            self.speak_board.hide()
            self.fruit_game.show((self.origin_x, self.origin_y, self.screen_w, self.screen_h))
        self._refresh_status_widgets()

    def _speak(self, text: str) -> None:
        """Đọc câu ra loa; trong lúc đó micro không nghe lệnh để khỏi hiểu nhầm chính mình."""

        def started(length: float) -> None:
            self.voice.hush(length + 0.8)
            self._enqueue_ui("spoken", length)

        self._log(f"Nói hộ: {text}")
        self._say_aloud(text, started)

    _say_aloud = staticmethod(speech.say)

    def _keep_phrases(self, phrases: List[str]) -> None:
        self.profile.accessibility.phrases = phrases
        self._changed()

    def _on_board_compose(self, on: bool) -> None:
        """Bảng Nói hộ cần gõ câu riêng: mượn bàn phím nổi."""
        if on and not self.virtual_keyboard.is_visible:
            self._board_opened_keyboard = True
            self.virtual_keyboard.show((self.origin_x, self.origin_y, self.screen_w, self.screen_h))
        elif not on and self._board_opened_keyboard:
            self._board_opened_keyboard = False
            self.virtual_keyboard.hide()
        self._refresh_status_widgets()

    def _on_mini_dock_action(self, action_id: str) -> None:
        if action_id == "expand_hud":
            try:
                self.root.deiconify()
                self.root.lift()
            except Exception:
                pass
            return
        if action_id == "toggle_pause":
            self._toggle_pause()
            return
        if action_id == "recenter_pose":
            self._recenter_head()
            return
        self._dispatch_high_level_action(action_id)

    def _on_vk_type_text(self, text: str) -> None:
        if self.speak_board.composing:
            self.speak_board.type_text(text)
            self.audio.play("click")
            return
        self.controller.execute_action("type_text", text)
        self._typed()

    def _on_vk_action(self, action_id: str) -> None:
        if self.speak_board.composing:
            if action_id == "backspace":
                self.speak_board.erase(1)
            elif action_id == "delete_word":
                self.speak_board.erase_word()
            self.audio.play("click")
            return
        self.controller.execute_action(action_id)
        self._typed()

    def _on_vk_replace(self, count: int, text: str) -> None:
        """Từ gợi ý: xóa phần đang gõ rồi gõ cả từ."""
        if self.speak_board.composing:
            self.speak_board.erase(count)
            self.speak_board.type_text(text)
            self.audio.play("click")
            return
        if count > 0:
            self.controller.execute_action("delete_chars", str(count))
        self.controller.execute_action("type_text", text)
        self._typed()

    def _typed(self) -> None:
        # Không ghi chữ đã gõ vào nhật ký: đó có thể là mật khẩu.
        self.audio.play("click" if self.controller.last_action_ok else "warning")
        if not self.controller.last_action_ok:
            self._report("type_text")

    def _toggle_scroll_mode(self) -> None:
        if self.scroll_ctrl.active:
            self.scroll_ctrl.stop()
            self.smoother.reset()
            self.audio.play("scroll_off")
        else:
            if self._is_busy_mode_blocked():
                self._tell("Đang nghỉ hoặc đang căn chỉnh nên chưa cuộn được.")
                return
            anchor_p = 0.0
            anchor_y = None
            anchor_hy = None
            if self._last_tel is not None:
                if self._last_tel.pitch_deg is not None:
                    anchor_p = self._last_tel.pitch_deg
                anchor_y = self._last_tel.yaw_deg
                anchor_hy = self._last_tel.head_y
            self.controller.release_all_inputs()
            self.radial_menu.close()
            self.scroll_ctrl.start(
                anchor_p,
                time.perf_counter(),
                anchor_yaw_deg=anchor_y,
                anchor_head_y=anchor_hy,
                invert_pitch=self.profile.head_mapping.invert_pitch,
            )
            self.dwell.reset()
            self.audio.play("scroll_on")
        self._refresh_status_widgets()

    def _toggle_radial_menu(self) -> None:
        if self.radial_menu.is_open:
            self.radial_menu.close()
            self._restore_radial_precision()
            self._refresh_status_widgets()
            return
        if self._is_busy_mode_blocked():
            self._tell("Đang nghỉ hoặc đang căn chỉnh nên chưa mở menu được.")
            return
        self.controller.release_all_inputs()
        self.scroll_ctrl.stop()
        self.dwell.reset()
        self.overlay.hide()
        self.zoom_lens.hide()
        for panel in self._panels:
            panel.clear_hover()

        # Tạm tắt Sniper Mode khi mở Radial để người dùng không phải quay đầu gấp 3.3x
        self._precision_before_radial = self.smoother.precision_active
        if self._precision_before_radial:
            self.smoother.set_precision_mode(False)

        # Lưu tư thế đầu gốc để tính góc ngắm Radial KHÔNG kẹp biên màn hình (sửa lỗi W3-02 từ Hot-Corner top_left!)
        if self._last_tel is not None and self._last_tel.face_detected:
            self._radial_open_yaw = self._last_tel.yaw_deg if self._last_tel.pose_valid else None
            self._radial_open_pitch = self._last_tel.pitch_deg if self._last_tel.pose_valid else None
            self._radial_open_hx = self._last_tel.head_x
            self._radial_open_hy = self._last_tel.head_y
        else:
            self._radial_open_yaw = None
            self._radial_open_pitch = None
            self._radial_open_hx = None
            self._radial_open_hy = None

        cx, cy = self.controller.get_cursor_pos() if not self.controller.dry_run else self._last_cursor_xy
        mon = self._active_monitor_for_point(cx, cy)
        bounds = mon.bounds if mon is not None else (self.origin_x, self.origin_y, self.screen_w, self.screen_h)
        dpi_s = mon.dpi_scale if mon is not None else 1.0

        app_cat = "general"
        if self.profile.accessibility.context_aware_radial:
            _, app_cat = get_foreground_app_info()
        if self._active_radial_page_override:
            app_cat = self._active_radial_page_override

        self.radial_menu.open(
            cx,
            cy,
            bounds,
            app_category=app_cat,
            dpi_scale=dpi_s,
            open_cursor_pos=self._last_cursor_xy,
        )
        self.audio.play("radial_open")

    def _on_radial_select(self, action_id: str) -> None:
        if self._precision_before_radial and action_id != "precision_toggle":
            self.smoother.set_precision_mode(True, speed_scale=self.profile.filter.sniper_speed_scale)
        self._precision_before_radial = False

        # Đảm bảo thao tác chuột thực thi đúng vị trí mục tiêu gốc và giữ neo ngắn chống giật 100px hậu chọn
        if action_id in ("left_click", "right_click", "double_click", "middle_click", "toggle_drag", "drag_start"):
            self.controller.move(self.radial_menu.anchor_x, self.radial_menu.anchor_y)
            self._last_cursor_xy = (self.radial_menu.anchor_x, self.radial_menu.anchor_y)
            self.smoother.reset()
            self._post_radial_freeze_until = time.perf_counter() + 0.22
        self._dispatch_high_level_action(action_id)

    def _apply_pause_state(self, want_pause: bool, preserve_blink_latches: bool = False) -> None:
        self.controller.execute_action("pause" if want_pause else "resume")
        self._away_paused = False
        self.scroll_ctrl.stop()
        self.radial_menu.close()
        self.zoom_lens.hide()
        self.smoother.set_precision_mode(False)
        self.smoother.reset()
        self.dwell.reset()
        self.hot_corners.reset()
        self.blink.reset(preserve_latches=preserve_blink_latches)
        self.audio.play("pause" if self.controller.paused else "resume")
        self._refresh_status_widgets()
        self._log("Tạm dừng." if self.controller.paused else "Tiếp tục.")

    def _toggle_pause(self, preserve_blink_latches: bool = False) -> None:
        if self._away_paused and not self.controller.paused:
            self._apply_pause_state(False, preserve_blink_latches=preserve_blink_latches)
            return
        self._apply_pause_state(not self.controller.paused, preserve_blink_latches=preserve_blink_latches)

    def _recenter_head(self) -> None:
        if self._camera_error:
            self._reopen_camera()
            return
        tel = self._last_tel
        if tel is None or not tel.face_detected:
            self._tell("Chưa thấy khuôn mặt nên chưa lấy giữa được.")
            return
        if tel.pose_valid and tel.yaw_deg is not None and tel.pitch_deg is not None:
            self.mapper.recenter_pose(
                tel.yaw_deg,
                tel.pitch_deg,
                tz_mm=tel.tz_mm,
                iris_x=tel.iris_offset_x,
                iris_y=tel.iris_offset_y,
            )
            self.smoother.reset()
            self._save_profile_safe("recenter", backup=True)
            self.audio.play("calib_step")
            self._tell("Hướng bạn đang nhìn giờ là giữa màn hình.")
        else:
            self._tell("Hình chưa đủ rõ, thử lại sau một giây nhé.")

    def _calib_words(self) -> Tuple[str, str]:
        """Lời hướng dẫn cho đúng thời điểm đang căn chỉnh."""
        part = (time.perf_counter() - self._calib_started) / self.HEAD_CALIB_SEC
        step = max(0, min(3, int(part * 4)))
        return self.HEAD_CALIB_STEPS[step], "Tới mức bạn thấy thoải mái thôi. Vành gương đầy là xong."

    def _start_head_calibration(self) -> None:
        if self._calibrating_head:
            return
        if self.ear_calibrator.active:
            self._tell("Đang căn chỉnh nháy mắt, xong rồi hãy làm tiếp phần này.")
            return
        self.controller.release_all_inputs()
        self.scroll_ctrl.stop()
        self.radial_menu.close()
        self.zoom_lens.hide()
        self._calibrating_head = True
        self._calib_xs.clear()
        self._calib_ys.clear()
        self._calib_yaws.clear()
        self._calib_pitches.clear()
        self._calib_tzs.clear()
        self._calib_started = time.perf_counter()
        self._open_tab("dieu_khien")
        self.audio.play("calib_step")
        self._head_calib_after_id = self.root.after(int(self.HEAD_CALIB_SEC * 1000), self._finish_head_calibration)

    def _finish_head_calibration(self) -> None:
        self._head_calib_after_id = None
        self._calibrating_head = False
        pose_ok = False
        if len(self._calib_yaws) >= 10:
            pose_ok = self.mapper.calibrate_pose_from_samples(
                self._calib_yaws, self._calib_pitches, tzs=self._calib_tzs
            )

        updated_2d = False
        if (self.profile.head_mapping.mode != "pose_6dof" or not pose_ok) and len(self._calib_xs) >= 10:
            self.mapper.calibrate_from_samples(self._calib_xs, self._calib_ys)
            updated_2d = True

        if pose_ok or updated_2d:
            self.smoother.reset()
            self._save_profile_safe("head_calibration", backup=True)
            self.audio.play("calib_ok")
            self._tell("Xong. Con trỏ giờ đi hết màn hình theo đúng tầm xoay của bạn.")
        else:
            self.audio.play("calib_fail")
            self._tell("Không thấy khuôn mặt đủ lâu nên giữ nguyên như cũ. Thử lại khi đủ sáng nhé.")

    def _start_ear_calibration(self) -> None:
        if self._calibrating_head:
            self._tell("Đang căn chỉnh độ rộng xoay đầu, chờ vài giây nhé.")
            return
        if self.ear_calibrator.active:
            self.ear_calibrator.cancel()
            self._ear_done("Đã thôi căn chỉnh nháy mắt.")
            return

        self.controller.release_all_inputs()
        self.scroll_ctrl.stop()
        self.radial_menu.close()
        self.zoom_lens.hide()
        # Dùng thời gian tươi để tránh lỗi camera lag cắt ngắn Pha 1
        start_ts = time.perf_counter()
        status = self.ear_calibrator.start(start_ts)
        self.dwell.reset()
        self.blink.reset()
        self.audio.play("calib_step")
        self.btn_ear_calib.dress("stop", "Thôi căn chỉnh")
        self._ear_words = status.message
        self._open_tab("dieu_khien")

    def _ear_done(self, words: str) -> None:
        self.btn_ear_calib.dress("plain", "Nháy mắt")
        self._tell(words)

    def _toggle_dictation_mode(self) -> None:
        self.voice.set_dictation_mode(not self.voice.dictation_mode)

    def _dispatch_high_level_action(self, action: str, payload: str = "", source_tag: str = "") -> None:
        if action in ("dictation_on", "dictation_off"):
            return
        if action == "pause":
            self._apply_pause_state(True)
            return
        if action == "resume":
            self._apply_pause_state(False)
            return
        if action == "recenter_pose":
            self._recenter_head()
            return
        if action == "monitor_warp":
            self._warp_next_monitor()
            return
        if action == "virtual_keyboard":
            self._toggle_virtual_keyboard()
            return
        if action == "speak_board":
            self._toggle_speak_board()
            return
        if action == "fruit_game":
            self._toggle_fruit_game()
            return
        if action == "mini_dock_toggle":
            self._toggle_mini_dock()
            return
        if action == "zoom_lens_toggle":
            self._toggle_zoom_lens()
            return
        if action == "switch_scan_toggle":
            self._toggle_switch_scan()
            return
        if action == "precision_toggle":
            self._toggle_precision_mode()
            return
        if action == "scroll_mode_toggle":
            self._toggle_scroll_mode()
            return
        if action == "radial_menu":
            self._toggle_radial_menu()
            return

        # Chặn các lệnh chuột/gõ chữ khi đang hiệu chuẩn đầu/mắt
        if self._calibrating_head or self.ear_calibrator.active:
            self._tell("Đang căn chỉnh nên chưa làm việc khác.")
            return

        if action == "type_text":
            self.controller.execute_action("type_text", str(payload))
            if not self.controller.last_action_ok:
                # Báo VoiceEngine hoàn tác chunk vừa ghi vào shadow history vì OS không gõ được (paused/UIPI)
                if hasattr(self.voice, "rollback_last_dictation_chunk"):
                    self.voice.rollback_last_dictation_chunk()
                self.audio.play("warning")
            self._report("type_text", str(payload))
            return

        self.controller.execute_action(str(action), str(payload))
        ok = self.controller.last_action_ok
        if ok and action in ("left_click", "double_click", "right_click") and self.smoother.precision_active:
            self.smoother.set_precision_mode(False)
            if not self._zoom_manual_enabled:
                self.zoom_lens.hide()
        if action in ("left_click", "double_click", "right_click", "toggle_drag", "drag_start", "drag_end"):
            self.dwell.reset()

        if not ok:
            self.audio.play("warning")
        else:
            earcon = {
                "left_click": "click",
                "double_click": "double_click",
                "right_click": "right_click",
                "drag_start": "drag_start",
                "drag_end": "drag_end",
            }.get(action)
            if action == "toggle_drag":
                earcon = "drag_start" if self.controller.dragging else "drag_end"
            if earcon:
                self.audio.play(earcon)
        self._refresh_status_widgets()
        self._report(str(action), str(payload))

    def _drain_ui_queue(self) -> None:
        """Xử lý an toàn mọi sự kiện từ các luồng nền trên main thread của Tkinter."""
        processed = 0
        while processed < 32:
            try:
                ev_type, data = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            processed += 1

            if ev_type == "voice_status":
                self.lbl_voice.configure(text=str(data))
            elif ev_type == "voice_partial":
                self._show_heard(str(data), final=False)
            elif ev_type == "spoken":
                if float(data) <= 0.0:
                    self.speak_board.note(speech.NO_VOICE)
            elif ev_type == "dictation_mode":
                self._show_dictation(bool(data))
                self._tell("Nói gì gõ nấy. Nói Tắt gõ chữ để thôi." if data else "Đang nghe lệnh.")
            elif ev_type == "voice_action":
                action, payload = data
                self._show_heard(str(payload), final=True)
                self._dispatch_high_level_action(str(action), str(payload))
            elif ev_type == "tray_toggle_window":
                self._toggle_window_visibility()
            elif ev_type == "tray_toggle_pause":
                self._toggle_pause()
            elif ev_type == "tray_toggle_mini_dock":
                self._toggle_mini_dock()
            elif ev_type == "tray_open_wizard":
                self._open_onboarding_wizard()
            elif ev_type == "tray_quick_calibrate":
                self._show_from_tray()
                self._start_head_calibration()
            elif ev_type == "tray_toggle_simple_mode":
                self._toggle_simple_mode()
            elif ev_type == "tray_toggle_autostart":
                self.var_autostart.set(not bool(self.var_autostart.get()))
                self._on_toggle_autostart()
            elif ev_type == "tray_exit":
                self._on_close()
            elif ev_type == "voice_restart_start":
                if self._running and self.profile.voice.enabled:
                    self.voice.cfg = self.profile.voice
                    self.voice.start()
                    self.lbl_voice.configure(text=self.voice.status_message)

    def _send_text_voice(self) -> None:
        phrase = self.entry_voice.get().strip()
        if not phrase:
            return
        matched = self.voice.inject_text(phrase)
        self._drain_ui_queue()
        if not matched:
            self._tell(f"Chưa có lệnh nào tên {phrase}.")

    def _tick(self) -> None:
        self._tick_after_id = None
        if not self._running:
            return
        try:
            self._tick_body()
        except Exception as exc:
            self._log(f"Lỗi: {exc}")
        finally:
            if self._running and self._tick_after_id is None:
                # Nhịp 60Hz (~16ms) giúp khớp mượt webcam 30–60 FPS trên Windows timer 15.6ms
                self._tick_after_id = self.root.after(16, self._tick)

    def _tick_body(self) -> None:
        self._drain_ui_queue()

        if self.controller.poll_global_emergency_toggle():
            self._toggle_pause()
        if self.controller.poll_global_radial_toggle():
            self._toggle_radial_menu()

        wall_now = time.perf_counter()
        if wall_now - self._last_bounds_check_ts >= 3.0:
            self._last_bounds_check_ts = wall_now
            self._refresh_screen_bounds(force_log=False)
        self._apply_per_app_rules_if_needed(wall_now)

        tel: FaceTelemetry = self.tracker.read()
        self._last_tel = tel
        frame_ts = tel.timestamp
        is_new_frame = (self._last_frame_ts is None) or (frame_ts > self._last_frame_ts)
        if is_new_frame:
            self._last_frame_ts = frame_ts
            if self.telemetry_recorder is not None:
                self.telemetry_recorder.record(tel)
        frame_age_sec = max(0.0, wall_now - frame_ts)

        # Cập nhật Wellness Monitor khi có frame mới (0 chi phí ML thêm)
        if is_new_frame and self.profile.accessibility.wellness_enabled:
            ear_thr = self.profile.blink.ear_threshold
            wsnap = self.wellness.update(
                timestamp=wall_now,
                left_ear=tel.left_ear,
                right_ear=tel.right_ear,
                ear_threshold=ear_thr,
                pitch_deg=tel.pitch_deg,
                roll_deg=tel.roll_deg,
                tz_mm=tel.tz_mm,
                face_detected=tel.face_detected,
            )
            if wsnap.break_due and not self._was_break_due:
                self.audio.play("wellness")
                self._tell("Mắt làm việc lâu rồi. Nhìn ra xa chừng hai mươi giây nhé.")
            self._was_break_due = wsnap.break_due

        self._ever_seen = self._ever_seen or tel.face_detected
        self._paint_mirror(tel, wall_now)
        if (wall_now - self._last_label_update_ts) >= 0.10:
            self._last_label_update_ts = wall_now
            source = str(tel.source)
            problem = self._camera_error
            if source.startswith("webcam-err"):
                problem = translate_error_friendly(source)
            elif source == "webcam-reconnecting":
                problem = "Camera vừa bị rút ra. Đang nối lại."
            self._show_state(tel, wall_now, frame_age_sec, self._was_override_active, problem)
            if self._wizard is not None:
                measuring = self._calibrating_head or self.ear_calibrator.active
                self._wizard.guide(self.lbl_state.cget("text") if self._calibrating_head else self._ear_words if measuring else self.lbl_note.cget("text"))
            self.lbl_source.configure(
                text=problem or ("Đang thấy khuôn mặt bạn." if tel.face_detected else "Camera đang chạy, chưa thấy khuôn mặt.")
            )
            self.lbl_wellness.configure(text=self.wellness.snapshot.summary_vi)

        if not tel.face_detected:
            self._face_back_since = None
            if self._no_face_since is None:
                self._no_face_since = wall_now
            if self._had_face:
                self.controller.release_all_inputs()
                self.scroll_ctrl.stop()
                self.smoother.reset()
                self.blink.reset()
                self.dwell.reset()
                self.hot_corners.reset()
                self.zoom_lens.hide()
                self._had_face = False

            away_limit = float(self.profile.safety.away_pause_sec)
            if (
                away_limit > 0.0
                and not self._away_paused
                and not self.controller.paused
                and (wall_now - self._no_face_since) >= away_limit
            ):
                self._away_paused = True
                self.radial_menu.close()
                if self.ear_calibrator.active:
                    self.ear_calibrator.cancel()
                    self._ear_done("Không thấy mặt nữa nên thôi căn chỉnh.")
                self.audio.play("away_pause")
                self._refresh_status_widgets()
                self._log("Không thấy bạn, SENSE tạm nghỉ.")

            self._last_dwell_prog = 0.0
            if self._away_paused:
                cx, cy = self.controller.get_cursor_pos()
                self.overlay.update(
                    cursor_x=cx,
                    cursor_y=cy,
                    dwell_progress=0.0,
                    away_paused=True,
                    dry_run=self.controller.dry_run,
                    now=wall_now,
                )
            else:
                self.overlay.hide()
            return

        # Khuôn mặt đã xuất hiện trở lại
        self._no_face_since = None
        if self._away_paused:
            if self.profile.safety.away_auto_resume:
                if self._face_back_since is None:
                    self._face_back_since = wall_now
                if (wall_now - self._face_back_since) < 0.55:
                    self.dwell.reset()
                    self._last_dwell_prog = 0.0
                    cx, cy = self.controller.get_cursor_pos()
                    self.overlay.update(
                        cursor_x=cx,
                        cursor_y=cy,
                        dwell_progress=0.0,
                        away_paused=True,
                        dry_run=self.controller.dry_run,
                        now=wall_now,
                    )
                    return
                self._away_paused = False
                self._face_back_since = None
                self.smoother.reset()
                self.dwell.reset()
                self.blink.reset()
                self.audio.play("resume")
                self._refresh_status_widgets()
                self._log("Đã thấy bạn, SENSE chạy tiếp.")
            else:
                self.dwell.reset()
                self._last_dwell_prog = 0.0
                if is_new_frame:
                    blink_act = self.blink.update(
                        tel.left_ear, tel.right_ear, frame_ts, pitch_deg=tel.pitch_deg, yaw_deg=tel.yaw_deg
                    )
                    if blink_act == "toggle_pause":
                        self._toggle_pause(preserve_blink_latches=True)
                cx, cy = self.controller.get_cursor_pos()
                self.overlay.update(
                    cursor_x=cx,
                    cursor_y=cy,
                    dwell_progress=0.0,
                    away_paused=True,
                    dry_run=self.controller.dry_run,
                    now=wall_now,
                )
                return

        self._had_face = True

        # Căn chỉnh độ rộng xoay đầu
        if self._calibrating_head:
            if is_new_frame:
                self._calib_xs.append(tel.head_x)
                self._calib_ys.append(tel.head_y)
                if tel.pose_valid and tel.yaw_deg is not None and tel.pitch_deg is not None:
                    self._calib_yaws.append(tel.yaw_deg)
                    self._calib_pitches.append(tel.pitch_deg)
                    if tel.tz_mm > 150.0:
                        self._calib_tzs.append(tel.tz_mm)
            self.dwell.reset()
            self._last_dwell_prog = 0.0
            return

        # Hiệu chuẩn EAR 2 pha
        if self.ear_calibrator.active:
            if is_new_frame:
                prev_phase = self.ear_calibrator.phase
                st = self.ear_calibrator.update(tel.left_ear, tel.right_ear, frame_ts)
                if st.phase != prev_phase and st.phase == CalibrationPhase.BLINKS:
                    self.audio.play("calib_step")
                self._ear_words = st.message
                if st.phase == CalibrationPhase.COMPLETED and st.result is not None:
                    st.result.apply_to_config(self.profile.blink)
                    self.blink.reset()
                    self._save_profile_safe("ear_calibration", backup=True)
                    self.audio.play("calib_ok")
                    self._ear_done(st.message)
                elif st.phase == CalibrationPhase.FAILED:
                    self.audio.play("calib_fail")
                    self._ear_done(st.message)
            self._last_dwell_prog = 0.0
            return

        # PAUSED: chỉ cho phép nhắm giữ 2 mắt để mở lại
        if self.controller.paused:
            self.dwell.reset()
            self._last_dwell_prog = 0.0
            self.zoom_lens.hide()
            if is_new_frame:
                blink_act = self.blink.update(
                    tel.left_ear, tel.right_ear, frame_ts, pitch_deg=tel.pitch_deg, yaw_deg=tel.yaw_deg
                )
                if blink_act == "toggle_pause":
                    self._toggle_pause(preserve_blink_latches=True)
            cx, cy = self.controller.get_cursor_pos()
            self.overlay.update(
                cursor_x=cx,
                cursor_y=cy,
                dwell_progress=0.0,
                paused=True,
                dictation_mode=self.voice.dictation_mode,
                dry_run=self.controller.dry_run,
                now=wall_now,
            )
            return

        # Cử chỉ há miệng chuyển chế độ cuộn (tùy chọn, nối sẵn mouth_scroll_mar_threshold)
        if is_new_frame and self.profile.head_mapping.mouth_scroll_toggle_enabled and not self.radial_menu.is_open:
            mouth_act = self.mouth_gesture.update(tel.mouth_mar, frame_ts, enabled=True)
            if mouth_act:
                self._dispatch_high_level_action(mouth_act)

        # Chế độ Cuộn mượt bằng đầu: kiểm tra Manual Override & không chạy smoother.update() để thoát không giật con trỏ
        if self.scroll_ctrl.active:
            if self.controller.poll_manual_override_only(wall_now):
                self._toggle_scroll_mode()
                self._refresh_status_widgets(override_active=True)
                return
            if is_new_frame:
                notches, exit_req = self.scroll_ctrl.update_with_exit(
                    tel.pitch_deg,
                    frame_ts,
                    yaw_deg=tel.yaw_deg,
                    head_y=tel.head_y,
                )
                if exit_req:
                    self._toggle_scroll_mode()
                    return
                if notches != 0:
                    self.controller.execute_action("scroll_steps", str(notches), now=wall_now)
                blink_act = self.blink.update(
                    tel.left_ear, tel.right_ear, frame_ts, pitch_deg=tel.pitch_deg, yaw_deg=tel.yaw_deg
                )
                if blink_act in ("left_click", "right_click"):
                    self._toggle_scroll_mode()
                elif blink_act == "toggle_pause":
                    self._toggle_pause(preserve_blink_latches=True)
            cx, cy = self.controller.get_cursor_pos()
            self.overlay.update(
                cursor_x=cx,
                cursor_y=cy,
                dwell_progress=0.0,
                scroll_mode=True,
                dry_run=self.controller.dry_run,
                now=wall_now,
            )
            self._last_dwell_prog = 0.0
            return

        # Chế độ Quét Công Tắc (Switch-Scanning Mode) đang chạy trên Bàn phím ảo / Mini-Dock
        if self.switch_scanner.active:
            changed, snap = self.switch_scanner.advance(wall_now)
            if changed:
                if self.virtual_keyboard.is_visible:
                    self.virtual_keyboard.set_scan_highlight(snap.phase.value, snap.row_index, snap.col_index)
                elif self.mini_dock.is_visible:
                    self.mini_dock.set_scan_index(snap.col_index)
                else:
                    self._toggle_switch_scan(force_state=False)
            if is_new_frame:
                blink_act = self.blink.update(
                    tel.left_ear, tel.right_ear, frame_ts, pitch_deg=tel.pitch_deg, yaw_deg=tel.yaw_deg
                )
                if blink_act == "toggle_pause":
                    self._toggle_pause(preserve_blink_latches=True)
                elif blink_act in ("left_click", "right_click"):
                    self._trigger_switch_scan_select(wall_now)
            self.dwell.reset()
            self.overlay.hide()
            return

        # Chỉ chạy mapper + smoother khi có khung hình mới thực sự (tránh lọc lặp EMA & head_speed=999)
        if is_new_frame:
            pause_recenter = self.smoother.precision_active or self.controller.dragging or self._last_dwell_prog > 0.15
            raw_x, raw_y = self.mapper.map_telemetry(tel, pause_auto_recenter=pause_recenter)
            sx, sy = self.smoother.update(raw_x, raw_y, frame_ts)
            self._last_cursor_xy = (sx, sy)
        else:
            sx, sy = self._last_cursor_xy

        # Radial Quick Menu 2.0 đang mở: dùng độ lệch góc đầu KHÔNG kẹp biên để mở ở góc/mép vẫn với tới đủ 8/8 ô (W3-02)
        if self.radial_menu.is_open:
            if self.controller.poll_manual_override_only(wall_now):
                self.radial_menu.close()
                self._restore_radial_precision()
                self._refresh_status_widgets(override_active=True)
                return
            confirm_blink = False
            if is_new_frame:
                blink_act = self.blink.update(
                    tel.left_ear, tel.right_ear, frame_ts, pitch_deg=tel.pitch_deg, yaw_deg=tel.yaw_deg
                )
                if blink_act == "toggle_pause":
                    self._toggle_pause(preserve_blink_latches=True)
                    return
                confirm_blink = blink_act in ("left_click", "right_click")

            rad_x, rad_y = sx, sy
            if (
                tel.pose_valid
                and tel.yaw_deg is not None
                and tel.pitch_deg is not None
                and self._radial_open_yaw is not None
                and self._radial_open_pitch is not None
            ):
                sgn_y = -1.0 if self.profile.head_mapping.invert_yaw else 1.0
                sgn_p = -1.0 if self.profile.head_mapping.invert_pitch else 1.0
                rad_x = self.radial_menu.open_cursor_x + (tel.yaw_deg - self._radial_open_yaw) * 16.0 * sgn_y
                rad_y = self.radial_menu.open_cursor_y + (tel.pitch_deg - self._radial_open_pitch) * 16.0 * sgn_p
            elif self._radial_open_hx is not None and self._radial_open_hy is not None:
                sgn_x = -1.0 if self.profile.head_mapping.invert_x else 1.0
                rad_x = self.radial_menu.open_cursor_x + (tel.head_x - self._radial_open_hx) * 1400.0 * sgn_x
                rad_y = self.radial_menu.open_cursor_y + (tel.head_y - self._radial_open_hy) * 1400.0

            rad_res = self.radial_menu.update(rad_x, rad_y, wall_now, confirm_now=confirm_blink, frame_age_sec=frame_age_sec)
            if rad_res == "next_page":
                # Đặt lại tư thế gốc khi lật trang kế tiếp
                self._radial_open_yaw = tel.yaw_deg if tel.pose_valid else None
                self._radial_open_pitch = tel.pitch_deg if tel.pose_valid else None
                self._radial_open_hx = tel.head_x
                self._radial_open_hy = tel.head_y
            elif rad_res == "cancel":
                self._restore_radial_precision()
                self._refresh_status_widgets()
            self.overlay.hide()
            self.dwell.reset()
            self._last_dwell_prog = 0.0
            return

        # Giữ neo ngắn 220ms sau khi vừa chọn thao tác chuột trên Radial Menu để không giật 100px rời context menu
        if wall_now < self._post_radial_freeze_until:
            sx, sy = self._last_cursor_xy
        else:
            # Smart Monitor Warp: khi đẩy cạnh chung sang màn hình phụ đủ hold_sec
            if (
                not self.profile.head_mapping.use_virtual_screen
                and self.profile.head_mapping.monitor_warp_enabled
                and len(self.monitor_warper.monitors) > 1
            ):
                warped = self.monitor_warper.update(sx, sy, wall_now, enabled=True)
                if warped is not None:
                    self.origin_x, self.origin_y, self.screen_w, self.screen_h = warped.bounds
                    self.mapper.update_screen_bounds(self.screen_w, self.screen_h, origin_x=self.origin_x, origin_y=self.origin_y)
                    self.smoother.set_screen_bounds(self.origin_x, self.origin_y, self.screen_w, self.screen_h)
                    self.smoother.reset()
                    self.overlay.set_dpi_scale(warped.dpi_scale)
                    sx = self.origin_x + self.screen_w * 0.5
                    sy = self.origin_y + self.screen_h * 0.5
                    self._last_cursor_xy = (sx, sy)
                    if self.mini_dock.is_visible:
                        self.mini_dock.show(warped.bounds)
                    self.audio.play("monitor_warp")
                    self._tell(f"Đã sang màn hình {warped.index + 1}.")

            if (
                self.profile.accessibility.magnetic_snap_enabled
                and not self.controller.dragging
                and not self.controller.is_manual_override_active(wall_now)
                and not self.controller.is_in_grace_period(wall_now)
                and not any(panel.contains_point(sx, sy) for panel in self._panels)
            ):
                sx, sy, _snapped = self.target_snap.apply(sx, sy, wall_now)
                sx = max(float(self.origin_x), min(float(self.origin_x + self.screen_w - 1), sx))
                sy = max(float(self.origin_y), min(float(self.origin_y + self.screen_h - 1), sy))

            self.controller.move(sx, sy, now=wall_now)

        override_active = self.controller.is_manual_override_active(wall_now)
        if override_active and not self._was_override_active:
            self.dwell.reset()
            self.blink.reset()
            self.radial_menu.close()
            self.zoom_lens.hide()
            self._refresh_status_widgets(override_active=True)
        elif not override_active and self._was_override_active:
            self.smoother.reset()
            self._refresh_status_widgets(override_active=False)
        self._was_override_active = override_active

        uipi_now = self.controller.uipi_blocked
        if uipi_now and not self._was_uipi_blocked:
            self.audio.play("warning")
            self._refresh_status_widgets(override_active=override_active)
            self._log("Cửa sổ này chạy bằng quyền quản trị nên Windows chặn SENSE.")
        elif not uipi_now and self._was_uipi_blocked:
            self._refresh_status_widgets(override_active=override_active)
        self._was_uipi_blocked = uipi_now

        # Kiểm tra Dwell hover trực tiếp lên Mini-Dock hoặc Bàn phím ảo nội bộ trước (không bắn OS click đè lên chúng)
        dwell_prog = 0.0
        dwell_trig = False
        hc_prog = 0.0
        hc_label = ""
        over_internal_ui = False

        if not override_active and not self.controller.is_in_grace_period(wall_now):
            under = next((panel for panel in self._panels if panel.contains_point(sx, sy)), None)
            for panel in self._panels:
                # Rời bảng nào thì xóa tô sáng ở bảng đó, nếu không lần quay lại sẽ nhấp nhầm.
                if panel is not under:
                    panel.clear_hover()
            if under is not None:
                over_internal_ui = True
                self.dwell.reset()
                _, dwell_prog = under.update_cursor(sx, sy, wall_now)
            else:
                # 4 Góc nóng không chạm (Hot-Corners): giúp người dùng Dwell-only gọi Radial/Cuộn/Ngắm tinh/Định tâm
                if self.profile.head_mapping.hot_corners_enabled and not self.controller.dragging:
                    hc_state = self.hot_corners.update(
                        sx,
                        sy,
                        wall_now,
                        (self.origin_x, self.origin_y, self.screen_w, self.screen_h),
                        enabled=True,
                        frame_age_sec=frame_age_sec,
                    )
                    if hc_state.action:
                        hc_prog = hc_state.progress
                        hc_label = _HOT_CORNER_LABELS.get(hc_state.action, "Góc màn hình")
                        if hc_state.triggered:
                            self.dwell.reset()
                            self._dispatch_high_level_action(hc_state.action)
                            return

                if hc_prog <= 0.02:
                    dwell_state = self.dwell.update(
                        sx,
                        sy,
                        wall_now,
                        is_dragging=self.controller.dragging,
                        frame_age_sec=frame_age_sec,
                    )
                    dwell_prog = dwell_state.progress
                    dwell_trig = dwell_state.triggered
                    if dwell_trig:
                        was_drag = self.controller.dragging
                        self.controller.execute_action("left_click", now=wall_now)
                        ok_act = self.controller.last_action_ok
                        if ok_act:
                            if self.smoother.precision_active:
                                self.smoother.set_precision_mode(False)
                                if not self._zoom_manual_enabled:
                                    self.zoom_lens.hide()
                            self.audio.play("drag_end" if was_drag else "click")
                            self.mirror.click()
                        else:
                            dwell_trig = False
                            self.audio.play("warning")
                        self._refresh_status_widgets(override_active=override_active)
                        self._report("drag_end" if was_drag else "left_click")
                else:
                    self.dwell.reset()

            if is_new_frame:
                blink_act = self.blink.update(
                    tel.left_ear, tel.right_ear, frame_ts, pitch_deg=tel.pitch_deg, yaw_deg=tel.yaw_deg
                )
                if blink_act:
                    if blink_act == "toggle_pause":
                        self._toggle_pause(preserve_blink_latches=True)
                    elif not over_internal_ui:
                        was_drag = self.controller.dragging
                        self.controller.execute_action(blink_act, now=wall_now)
                        self.dwell.reset()
                        if self.controller.last_action_ok:
                            if self.smoother.precision_active:
                                self.smoother.set_precision_mode(False)
                                if not self._zoom_manual_enabled:
                                    self.zoom_lens.hide()
                            if was_drag and blink_act == "left_click":
                                self.audio.play("drag_end")
                            else:
                                self.audio.play("right_click" if blink_act == "right_click" else "click")
                        else:
                            self.audio.play("warning")
                        self._refresh_status_widgets(override_active=override_active)
                        self._report("drag_end" if was_drag and blink_act == "left_click" else blink_act)
        else:
            for panel in self._panels:
                panel.clear_hover()
            self.dwell.reset()

        self._last_dwell_prog = max(dwell_prog, hc_prog)

        if override_active or not self.controller.dry_run:
            ov_x, ov_y = self.controller.get_cursor_pos()
        else:
            ov_x, ov_y = sx, sy

        # Kính lúp Ngắm tinh (tự bật khi vào Ngắm tinh nếu được bật trong cấu hình, hoặc bật thủ công)
        want_zoom = (
            (self._zoom_manual_enabled or (self.smoother.precision_active and self.profile.accessibility.zoom_lens_enabled))
            and not override_active
            and not over_internal_ui
        )
        cur_mon = self._active_monitor_for_point(ov_x, ov_y)
        if want_zoom:
            z_bounds = cur_mon.bounds if cur_mon is not None else (self.origin_x, self.origin_y, self.screen_w, self.screen_h)
            self.zoom_lens.update(ov_x, ov_y, z_bounds, wall_now)
        elif self.zoom_lens.is_visible:
            self.zoom_lens.hide()

        if cur_mon is not None:
            self.overlay.set_dpi_scale(cur_mon.dpi_scale)
        work_bottom = cur_mon.work_bottom if cur_mon is not None else None

        self.overlay.update(
            cursor_x=ov_x,
            cursor_y=ov_y,
            dwell_progress=dwell_prog,
            triggered=dwell_trig,
            paused=self.controller.paused,
            away_paused=self._away_paused,
            dictation_mode=self.voice.dictation_mode,
            dry_run=self.controller.dry_run,
            dragging=self.controller.dragging,
            precision_mode=self.smoother.precision_active,
            scroll_mode=self.scroll_ctrl.active,
            override_active=override_active,
            uipi_blocked=uipi_now,
            work_area_bottom=work_bottom,
            hot_corner_progress=hc_prog,
            hot_corner_label=hc_label,
            now=wall_now,
        )

    def _on_close(self) -> None:
        self._running = False
        if self._autosave_id is not None:
            self._autosave_now()
        for attr in ("_tick_after_id", "_head_calib_after_id"):
            aid = getattr(self, attr, None)
            if aid is not None:
                try:
                    self.root.after_cancel(aid)
                except Exception:
                    pass
                setattr(self, attr, None)

        # Bọc try/except riêng từng bước để lỗi ở 1 nguồn không bao giờ làm rò rỉ handle/cửa sổ khác
        for cleanup in (
            self.controller.release_all_inputs,
            lambda: self._wizard.close() if self._wizard is not None else None,
            lambda: self.tray.stop() if self.tray is not None else None,
            self.target_snap.close,
            self.radial_menu.destroy,
            self.mini_dock.destroy,
            self.virtual_keyboard.destroy,
            self.speak_board.destroy,
            self.fruit_game.destroy,
            self.zoom_lens.destroy,
            lambda: self.voice.stop(timeout=1.5),
            lambda: self.telemetry_recorder.close() if self.telemetry_recorder is not None else None,
            self.tracker.close,
            self.audio.close,
            self.overlay.destroy,
            lambda: Nut.forget(self.root),
            self.root.destroy,
        ):
            try:
                cleanup()
            except Exception:
                pass

    def run(self) -> None:
        self._autosave = True
        try:
            self._start_camera()
            if self._enable_tray and IS_WINDOWS:
                self.tray = WindowsSystemTray(
                    tooltip="SENSE",
                    on_toggle_window=lambda: self._enqueue_ui("tray_toggle_window", None),
                    on_toggle_pause=lambda: self._enqueue_ui("tray_toggle_pause", None),
                    on_toggle_mini_dock=lambda: self._enqueue_ui("tray_toggle_mini_dock", None),
                    on_open_wizard=lambda: self._enqueue_ui("tray_open_wizard", None),
                    on_quick_calibrate=lambda: self._enqueue_ui("tray_quick_calibrate", None),
                    on_toggle_simple_mode=lambda: self._enqueue_ui("tray_toggle_simple_mode", None),
                    on_toggle_autostart=lambda: self._enqueue_ui("tray_toggle_autostart", None),
                    on_exit=lambda: self._enqueue_ui("tray_exit", None),
                    state_provider=lambda: {
                        "window_visible": self._window_visible,
                        "paused": self.controller.paused,
                        "mini_dock": self.mini_dock.is_visible,
                        "simple_mode": self.profile.accessibility.simple_mode,
                        "autostart": self.profile.accessibility.autostart_windows,
                    },
                )
                self.tray.start()
            if self.profile.voice.enabled:
                self.voice.start()
                self.lbl_voice.configure(text=self.voice.status_message)
            else:
                self.lbl_voice.configure(text="Micro đang tắt.")
            if self._start_in_tray and self.tray is not None and self.tray.is_running:
                self._window_visible = False
                self.root.withdraw()
            if self._show_wizard_on_start:
                self.root.after(250, self._open_onboarding_wizard)
            self._tick()
            self.root.mainloop()
        finally:
            try:
                self.controller.release_all_inputs()
            except Exception:
                pass
            if self._running:
                self._on_close()
