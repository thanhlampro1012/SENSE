"""Giao diện Tkinter Always-on-Top Accessibility HUD cho SENSE v4.0 — DPI-Safe, WCAG AA & Trợ năng Toàn diện.

Cải tiến Wave 3 (v4.0):
- Nhịp xử lý ~60Hz (`after(16)`) + throttle label ~10Hz; chỉ gọi `mapper`/`smoother` khi `is_new_frame=True`.
- Chống xung đột trạng thái toàn diện (Calibration / Pause / Away / Scroll / Radial / Override / UIPI).
- Tích hợp trọn vẹn: Đa màn hình thực & Smart Monitor Warp, Hot-Corners & MAR Trigger, Radial Menu 2.0
  (F9 toàn cục, Context-Aware, tia chỉ hướng, chống nhảy con trỏ hậu chọn), Floating Mini-Dock (`WS_EX_NOACTIVATE`),
  Bàn phím ảo nội bộ miễn nhiễm UIPI, Kính lúp Ngắm tinh GDI, Sức khỏe Công thái học (Wellness) & Hoàn tác hiệu chuẩn (`.bak`).
- Khắc phục triệt để UX/DPI: `<MouseWheel>` cho vùng cuộn HUD, `wraplength` động, focus ring đầy đủ,
  `<Escape>` an toàn khi đang gõ ở Entry/Combobox, chuyển Preset bất đồng bộ không treo UI, teardown bền bỉ.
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
    SenseProfile,
    apply_profile_preset,
    default_profile_path,
    list_profile_presets,
    list_user_profiles,
    resolve_app_icon_path,
    restore_profile_backup,
    save_profile_backup,
)
from .filters import CursorSmoother2D
from .device_manager import list_cameras, list_microphones, translate_error_friendly
from .gestures import (
    BlinkGestureDetector,
    DwellClickDetector,
    HeadPoseMapper,
    HotCornerDetector,
    MouthGestureDetector,
    ProportionalScrollController,
)
from .mini_dock import FloatingMiniDock
from .model_manager_ui import AppProfilesDialog, ModelManagerDialog, WellnessDashboardDialog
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
from .radial_menu import RadialQuickMenu
from .runtime_engine import SenseRuntimeController
from .switch_scanner import RowColumnScanner
from .system_tray import WindowsSystemTray, is_autostart_enabled, set_autostart_enabled
from .target_snap import MagneticSnapController, describe_snap_target
from .telemetry_replay import TelemetryRecorder
from .virtual_keyboard import AssistiveVirtualKeyboard
from .vision_tracker import BaseVisionTracker, FaceTelemetry, WebcamFaceTracker, create_tracker
from .voice_engine import VoiceListener
from .wellness import ErgonomicWellnessMonitor
from .zoom_lens import AssistiveZoomLens

MAX_LOG_LINES = 200

_HOT_CORNER_LABELS = {
    "radial_menu": "MENU NHANH",
    "scroll_mode_toggle": "CUỘN ĐẦU",
    "precision_toggle": "NGẮM TINH",
    "recenter_pose": "ĐỊNH TÂM",
    "virtual_keyboard": "PHÍM ẢO",
    "monitor_warp": "ĐỔI MÀN",
}


class SenseHUD:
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
        self._model_dialog: Optional[ModelManagerDialog] = None
        self._app_profile_dialog: Optional[AppProfilesDialog] = None
        self._wellness_dialog: Optional[WellnessDashboardDialog] = None
        self.tray: Optional[WindowsSystemTray] = None
        if enable_overlay is not None:
            self.profile.overlay.enabled = bool(enable_overlay)

        # Động cơ vòng lặp cốt lõi Tkinter-free (dùng chung cho HUD và unit test headless)
        self.runtime = SenseRuntimeController(self.profile, self.controller)
        self.monitor_warper = self.runtime.monitor_warper
        self.origin_x = self.runtime.origin_x
        self.origin_y = self.runtime.origin_y
        self.screen_w = self.runtime.screen_w
        self.screen_h = self.runtime.screen_h
        self.mapper = self.runtime.mapper
        self.smoother = self.runtime.smoother
        self.blink = self.runtime.blink
        self.dwell = self.runtime.dwell
        self.scroll_ctrl = self.runtime.scroll_ctrl
        self.hot_corners = self.runtime.hot_corners
        self.mouth_gesture = self.runtime.mouth_gesture
        self.wellness = self.runtime.wellness
        self.ear_calibrator = self.runtime.ear_calibrator
        self.target_snap = self.runtime.target_snap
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
        self._last_cursor_xy: Tuple[float, float] = self.runtime.last_cursor_xy
        self._log_line_count = 0
        self._tick_after_id: Optional[str] = None
        self._running = True
        self.switch_scanner = RowColumnScanner(
            AssistiveVirtualKeyboard.row_lengths(),
            interval_sec=self.profile.accessibility.switch_scan_interval_sec,
        )

        self.root = tk.Tk()
        self.root.title("SENSE v5.1 — Accessibility Controller HUD")
        icon_p = resolve_app_icon_path()
        if icon_p is not None:
            try:
                self.root.iconbitmap(default=str(icon_p))
            except Exception:
                pass
        self.root.configure(bg="#0b1120")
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
        self.mini_dock = FloatingMiniDock(
            self.root,
            on_action=self._on_mini_dock_action,
            dwell_hold_sec=min(0.75, max(0.45, self.profile.dwell.hold_sec * 0.75)),
        )
        self.virtual_keyboard = AssistiveVirtualKeyboard(
            self.root,
            on_type_text=self._on_vk_type_text,
            on_action=self._on_vk_action,
            dwell_hold_sec=min(0.75, max(0.45, self.profile.dwell.hold_sec * 0.75)),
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

    def _fit_window_dpi_safe(self) -> None:
        """Tự đo kích thước thực theo DPI (100%–200%) để không bao giờ bị cắt cụt nội dung."""
        self.root.update_idletasks()
        req_w = max(480, int(self._content_frame.winfo_reqwidth()) + 28)
        req_h = max(620, int(self._content_frame.winfo_reqheight()) + 24)
        max_w = max(480, int(self.root.winfo_screenwidth() * 0.48))
        max_h = max(560, int(self.root.winfo_screenheight() * 0.88))
        win_w = min(req_w, max_w)
        win_h = min(req_h, max_h)
        self.root.geometry(f"{win_w}x{win_h}+20+20")
        self.root.minsize(min(460, win_w), min(520, win_h))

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

    @staticmethod
    def _styled_button(
        parent: tk.Misc,
        text: str,
        command: Any,
        bg: str,
        active_bg: str,
        fg: str = "#ffffff",
        font: Tuple[Any, ...] = ("Segoe UI", 9, "bold"),
        padx: int = 8,
        pady: int = 5,
    ) -> tk.Button:
        """Tạo nút đạt chuẩn tương phản WCAG AA (>= 4.5:1) và có viền focus bàn phím rõ ràng."""
        return tk.Button(
            parent,
            text=text,
            command=command,
            bg=bg,
            fg=fg,
            activebackground=active_bg,
            activeforeground=fg,
            relief="flat",
            highlightthickness=2,
            highlightbackground="#0b1120",
            highlightcolor="#38bdf8",
            padx=padx,
            pady=pady,
            font=font,
            cursor="hand2",
        )

    @staticmethod
    def _styled_check(
        parent: tk.Misc,
        text: str,
        variable: tk.BooleanVar,
        command: Any,
        fg: str = "#e2e8f0",
        bg: str = "#0b1120",
        font: Tuple[Any, ...] = ("Segoe UI", 8),
    ) -> tk.Checkbutton:
        return tk.Checkbutton(
            parent,
            text=text,
            variable=variable,
            command=command,
            fg=fg,
            bg=bg,
            selectcolor="#1e293b",
            activebackground=bg,
            activeforeground="#ffffff",
            highlightthickness=1,
            highlightbackground=bg,
            highlightcolor="#38bdf8",
            font=font,
        )

    def _on_canvas_resize(self, event: Any) -> None:
        width = max(360, int(getattr(event, "width", 460)))
        self._scroll_canvas.itemconfigure(self._content_win_id, width=width)
        wrap = max(300, width - 36)
        for lbl in getattr(self, "_wrappable_labels", []):
            try:
                lbl.configure(wraplength=wrap)
            except Exception:
                pass

    def _on_mousewheel_scroll(self, event: Any) -> None:
        # Chỉ cuộn HUD chính — không cướp sự kiện cuộn chuột của hộp thoại con (Wizard, VirtualKB, Model Manager) hay Log
        widget = getattr(event, "widget", None)
        if widget is not None:
            if widget is getattr(self, "log_text", None):
                return
            try:
                if widget.winfo_toplevel() is not self.root:
                    return
            except Exception:
                return
        delta = getattr(event, "delta", 0)
        if delta:
            direction = -1 if delta > 0 else 1
            steps = max(1, abs(int(delta / 120)))
            self._scroll_canvas.yview_scroll(direction * steps, "units")

    def _build_ui(self) -> None:
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure("TProgressbar", troughcolor="#1e293b", background="#38bdf8")

        outer = tk.Frame(self.root, bg="#0b1120")
        outer.pack(fill="both", expand=True)
        self._scroll_canvas = tk.Canvas(outer, bg="#0b1120", highlightthickness=0, bd=0)
        v_scroll = ttk.Scrollbar(outer, orient="vertical", command=self._scroll_canvas.yview)
        self._scroll_canvas.configure(yscrollcommand=v_scroll.set)
        v_scroll.pack(side="right", fill="y")
        self._scroll_canvas.pack(side="left", fill="both", expand=True)

        self._content_frame = tk.Frame(self._scroll_canvas, bg="#0b1120")
        self._content_win_id = self._scroll_canvas.create_window((0, 0), window=self._content_frame, anchor="nw")
        self._content_frame.bind(
            "<Configure>",
            lambda _e: self._scroll_canvas.configure(scrollregion=self._scroll_canvas.bbox("all")),
        )
        self._scroll_canvas.bind("<Configure>", self._on_canvas_resize)
        self.root.bind("<MouseWheel>", self._on_mousewheel_scroll)
        self._wrappable_labels: List[tk.Label] = []

        body = self._content_frame

        header = tk.Frame(body, bg="#0f172a", padx=12, pady=10)
        header.pack(fill="x")
        title_row = tk.Frame(header, bg="#0f172a")
        title_row.pack(fill="x")
        tk.Label(
            title_row,
            text="SENSE v5.1 Accessibility HUD",
            fg="#f8fafc",
            bg="#0f172a",
            font=("Segoe UI", 12, "bold"),
        ).pack(side="left")

        self.lbl_mode_badge = tk.Label(
            title_row,
            text="DRY-RUN" if self.controller.dry_run else "LIVE",
            fg="#0b1120",
            bg="#facc15" if self.controller.dry_run else "#4ade80",
            font=("Segoe UI", 8, "bold"),
            padx=7,
            pady=2,
        )
        self.lbl_mode_badge.pack(side="right")

        quick_top = tk.Frame(header, bg="#0f172a")
        quick_top.pack(fill="x", pady=(4, 0))
        self.btn_simple_mode = self._styled_button(
            quick_top,
            text="Chế độ: Đơn giản" if self.profile.accessibility.simple_mode else "Chế độ: Nâng cao",
            command=self._toggle_simple_mode,
            bg="#1e293b",
            active_bg="#334155",
            font=("Segoe UI", 8, "bold"),
            padx=7,
            pady=2,
        )
        self.btn_simple_mode.pack(side="left", padx=(0, 4))
        self._styled_button(
            quick_top,
            text="Hướng dẫn",
            command=self._open_onboarding_wizard,
            bg="#0369a1",
            active_bg="#075985",
            font=("Segoe UI", 8, "bold"),
            padx=7,
            pady=2,
        ).pack(side="left", padx=(0, 4))
        self._styled_button(
            quick_top,
            text="Model AI",
            command=self._open_model_manager,
            bg="#1e293b",
            active_bg="#334155",
            fg="#38bdf8",
            font=("Segoe UI", 8, "bold"),
            padx=6,
            pady=2,
        ).pack(side="left", padx=(0, 4))
        self._styled_button(
            quick_top,
            text="Hồ sơ App",
            command=self._open_app_profiles,
            bg="#1e293b",
            active_bg="#334155",
            fg="#7dd3fc",
            font=("Segoe UI", 8, "bold"),
            padx=6,
            pady=2,
        ).pack(side="left", padx=(0, 4))
        self._styled_button(
            quick_top,
            text="Sức khỏe",
            command=self._open_wellness_dashboard,
            bg="#0f766e",
            active_bg="#115e59",
            font=("Segoe UI", 8, "bold"),
            padx=6,
            pady=2,
        ).pack(side="left", padx=(0, 4))
        self._styled_button(
            quick_top,
            text="Thu khay",
            command=self._hide_to_tray,
            bg="#334155",
            active_bg="#475569",
            font=("Segoe UI", 8, "bold"),
            padx=7,
            pady=2,
        ).pack(side="right")

        self.lbl_source = tk.Label(
            header,
            text="Nguồn: đang khởi tạo...",
            fg="#cbd5e1",
            bg="#0f172a",
            font=("Segoe UI", 9),
            justify="left",
            anchor="w",
        )
        self.lbl_source.pack(fill="x", pady=(3, 0))

        self.lbl_quality = tk.Label(
            header,
            text="Chất lượng: chờ tín hiệu camera...",
            fg="#94a3b8",
            bg="#0f172a",
            font=("Consolas", 8),
            justify="left",
            anchor="w",
        )
        self.lbl_quality.pack(fill="x", pady=(1, 0))

        self.lbl_wellness = tk.Label(
            header,
            text="Sức khỏe: Đang theo dõi tư thế & chớp mắt...",
            fg="#86efac",
            bg="#0f172a",
            font=("Segoe UI", 8),
            justify="left",
            anchor="w",
        )
        self.lbl_wellness.pack(fill="x", pady=(1, 0))

        self.lbl_app_profile = tk.Label(
            header,
            text=f"{self.runtime.active_app_profile.badge_label} · Nhạy {self.runtime.active_app_profile.sensitivity_scale:.2f}x",
            fg="#7dd3fc",
            bg="#0f172a",
            font=("Segoe UI", 8),
            justify="left",
            anchor="w",
        )
        self.lbl_app_profile.pack(fill="x", pady=(1, 0))

        # Mini bản đồ con trỏ (Radar 2D)
        radar_box = tk.Frame(body, bg="#0b1120", padx=12, pady=5)
        radar_box.pack(fill="x")
        self._radar_w = 420
        self._radar_h = 108
        self.radar = tk.Canvas(
            radar_box,
            width=self._radar_w,
            height=self._radar_h,
            bg="#0f172a",
            highlightthickness=1,
            highlightbackground="#334155",
        )
        self.radar.pack()
        self.radar.create_line(self._radar_w // 2, 0, self._radar_w // 2, self._radar_h, fill="#1e293b", dash=(3, 3))
        self.radar.create_line(0, self._radar_h // 2, self._radar_w, self._radar_h // 2, fill="#1e293b", dash=(3, 3))
        self.radar_dot = self.radar.create_oval(204, 48, 216, 60, fill="#38bdf8", outline="#ffffff", width=2)
        self.radar_ring = self.radar.create_oval(196, 40, 224, 68, outline="#f59e0b", width=2)

        # Telemetry 6-DOF + EAR + Dwell
        metrics = tk.Frame(body, bg="#0b1120", padx=12, pady=3)
        metrics.pack(fill="x")
        self.lbl_coords = tk.Label(
            metrics,
            text="Con trỏ: (0, 0)",
            fg="#f1f5f9",
            bg="#0b1120",
            font=("Consolas", 9),
        )
        self.lbl_coords.pack(anchor="w")

        self._metrics_adv = tk.Frame(metrics, bg="#0b1120")
        self._metrics_adv.pack(fill="x")
        self.lbl_pose = tk.Label(
            self._metrics_adv,
            text="6-DOF: Yaw 0.0° | Pitch 0.0° | Roll 0.0° | Z 0mm",
            fg="#7dd3fc",
            bg="#0b1120",
            font=("Consolas", 9),
        )
        self.lbl_pose.pack(anchor="w", pady=(2, 0))

        self.lbl_ear = tk.Label(
            self._metrics_adv,
            text="EAR Trái: 0.000 | Phải: 0.000",
            fg="#e2e8f0",
            bg="#0b1120",
            font=("Consolas", 9),
        )
        self.lbl_ear.pack(anchor="w", pady=(2, 3))

        self.lbl_ear_wizard = tk.Label(
            self._metrics_adv,
            text="Hiệu chuẩn mắt EAR: sẵn sàng (3s mở mắt + 3 lần nháy 2 mắt)",
            fg="#cbd5e1",
            bg="#0b1120",
            font=("Segoe UI", 8),
            justify="left",
            anchor="w",
        )
        self.lbl_ear_wizard.pack(fill="x", pady=(0, 3))

        self._lbl_dwell_title = tk.Label(
            metrics,
            text="Tiến độ Dwell-Click (giữ yên để nhấp):",
            fg="#cbd5e1",
            bg="#0b1120",
            font=("Segoe UI", 8),
        )
        self._lbl_dwell_title.pack(anchor="w")
        self.dwell_bar = ttk.Progressbar(metrics, maximum=100, value=0)
        self.dwell_bar.pack(fill="x", pady=(2, 5))

        # Tùy chọn nhanh
        controls = tk.Frame(body, bg="#0b1120", padx=12, pady=2)
        controls.pack(fill="x")

        self.var_dry_run = tk.BooleanVar(value=self.controller.dry_run)
        self._styled_check(
            controls,
            text="Chế độ an toàn DRY-RUN (không di chuyển chuột thật)",
            variable=self.var_dry_run,
            command=self._on_toggle_dry_run,
            fg="#fde68a",
            font=("Segoe UI", 9, "bold"),
        ).pack(anchor="w")

        self._controls_adv = tk.Frame(controls, bg="#0b1120")
        self._controls_adv.pack(fill="x")
        opt_row1 = tk.Frame(self._controls_adv, bg="#0b1120")
        opt_row1.pack(fill="x", pady=(2, 2))
        self.var_pose_6dof = tk.BooleanVar(value=(self.profile.head_mapping.mode == "pose_6dof"))
        self._styled_check(opt_row1, "Ánh xạ 6-DOF", self.var_pose_6dof, self._on_toggle_pose_mode).pack(side="left")

        self.var_overlay = tk.BooleanVar(value=self.profile.overlay.enabled)
        self._styled_check(opt_row1, "Vòng Dwell", self.var_overlay, self._on_toggle_overlay).pack(side="left", padx=(6, 0))

        self.var_audio = tk.BooleanVar(value=self.profile.safety.audio_feedback)
        self._styled_check(opt_row1, "Âm báo", self.var_audio, self._on_toggle_audio).pack(side="left", padx=(6, 0))

        self.var_mic = tk.BooleanVar(value=self.profile.voice.enabled)
        self._styled_check(opt_row1, "Micro", self.var_mic, self._on_toggle_mic).pack(side="right")

        opt_row2 = tk.Frame(self._controls_adv, bg="#0b1120")
        opt_row2.pack(fill="x", pady=(0, 5))
        self.var_virtual_screen = tk.BooleanVar(value=self.profile.head_mapping.use_virtual_screen)
        self._styled_check(
            opt_row2,
            "Đa màn hình (Virtual)",
            self.var_virtual_screen,
            self._on_toggle_virtual_screen,
        ).pack(side="left")

        self.var_auto_recenter = tk.BooleanVar(value=self.profile.head_mapping.auto_recenter_enabled)
        self._styled_check(
            opt_row2,
            "Tự định tâm",
            self.var_auto_recenter,
            self._on_toggle_auto_recenter,
        ).pack(side="left", padx=(6, 0))

        self.btn_drag = self._styled_button(
            opt_row2,
            text="Kéo thả: TẮT",
            command=self._toggle_drag,
            bg="#1e293b",
            active_bg="#334155",
            fg="#f1f5f9",
            font=("Segoe UI", 8, "bold"),
            padx=8,
            pady=2,
        )
        self.btn_drag.pack(side="right")

        # Hàng nút 1: Tạm dừng & Định tâm 6-DOF
        self._btn_row1 = tk.Frame(controls, bg="#0b1120")
        btn_row1 = self._btn_row1
        btn_row1.pack(fill="x", pady=(0, 4))
        self.btn_pause = self._styled_button(
            btn_row1, text="Tạm dừng (F8)", command=self._toggle_pause, bg="#b91c1c", active_bg="#991b1b"
        )
        self.btn_pause.pack(side="left", expand=True, fill="x", padx=(0, 6))

        self.btn_recenter = self._styled_button(
            btn_row1, text="Định tâm đầu (6-DOF)", command=self._recenter_head, bg="#0f766e", active_bg="#115e59"
        )
        self.btn_recenter.pack(side="left", expand=True, fill="x")

        # Hàng nút 2: Hiệu chuẩn đầu & EAR + Hoàn tác (.bak)
        btn_row2 = tk.Frame(controls, bg="#0b1120")
        btn_row2.pack(fill="x", pady=(0, 4))
        self.btn_calib = self._styled_button(
            btn_row2, text="Hiệu chuẩn đầu (4s)", command=self._start_head_calibration, bg="#0369a1", active_bg="#075985"
        )
        self.btn_calib.pack(side="left", expand=True, fill="x", padx=(0, 4))

        self.btn_ear_calib = self._styled_button(
            btn_row2, text="Hiệu chuẩn mắt EAR", command=self._start_ear_calibration, bg="#6d28d9", active_bg="#5b21b6"
        )
        self.btn_ear_calib.pack(side="left", expand=True, fill="x", padx=(0, 4))

        self._styled_button(
            btn_row2,
            text="Hoàn tác",
            command=self._undo_calibration_backup,
            bg="#334155",
            active_bg="#475569",
            font=("Segoe UI", 8, "bold"),
            padx=6,
            pady=5,
        ).pack(side="left")

        # Hàng nút 3: Ngắm tinh, Cuộn đầu, Menu nhanh (F9)
        btn_row3 = tk.Frame(controls, bg="#0b1120")
        btn_row3.pack(fill="x", pady=(0, 4))
        self.btn_precision = self._styled_button(
            btn_row3,
            text="Ngắm tinh: TẮT",
            command=self._toggle_precision_mode,
            bg="#1e293b",
            active_bg="#334155",
            font=("Segoe UI", 8, "bold"),
            padx=6,
            pady=4,
        )
        self.btn_precision.pack(side="left", expand=True, fill="x", padx=(0, 4))

        self.btn_scroll_mode = self._styled_button(
            btn_row3,
            text="Cuộn đầu: TẮT",
            command=self._toggle_scroll_mode,
            bg="#1e293b",
            active_bg="#334155",
            font=("Segoe UI", 8, "bold"),
            padx=6,
            pady=4,
        )
        self.btn_scroll_mode.pack(side="left", expand=True, fill="x", padx=(0, 4))

        self.btn_radial = self._styled_button(
            btn_row3,
            text="Menu nhanh (F9)",
            command=self._toggle_radial_menu,
            bg="#334155",
            active_bg="#475569",
            font=("Segoe UI", 8, "bold"),
            padx=6,
            pady=4,
        )
        self.btn_radial.pack(side="left", expand=True, fill="x")

        # Hàng nút 4 (Mới Wave 3): Mini-Dock nổi, Phím ảo nội bộ, Kính lúp, Đổi màn hình
        btn_row4 = tk.Frame(controls, bg="#0b1120")
        btn_row4.pack(fill="x", pady=(0, 6))
        self.btn_mini_dock = self._styled_button(
            btn_row4,
            text="Thanh nổi",
            command=self._toggle_mini_dock,
            bg="#1e293b",
            active_bg="#334155",
            font=("Segoe UI", 8, "bold"),
            padx=5,
            pady=4,
        )
        self.btn_mini_dock.pack(side="left", expand=True, fill="x", padx=(0, 4))

        self.btn_vk = self._styled_button(
            btn_row4,
            text="Phím ảo",
            command=self._toggle_virtual_keyboard,
            bg="#1e293b",
            active_bg="#334155",
            font=("Segoe UI", 8, "bold"),
            padx=5,
            pady=4,
        )
        self.btn_vk.pack(side="left", expand=True, fill="x", padx=(0, 4))

        self.btn_zoom = self._styled_button(
            btn_row4,
            text="Kính lúp",
            command=self._toggle_zoom_lens,
            bg="#1e293b",
            active_bg="#334155",
            font=("Segoe UI", 8, "bold"),
            padx=5,
            pady=4,
        )
        self.btn_zoom.pack(side="left", expand=True, fill="x", padx=(0, 4))

        self._styled_button(
            btn_row4,
            text="Đổi màn",
            command=self._warp_next_monitor,
            bg="#1d4ed8",
            active_bg="#1e40af",
            font=("Segoe UI", 8, "bold"),
            padx=5,
            pady=4,
        ).pack(side="left", expand=True, fill="x")

        # Khung Preset, Profile & Chỉnh nhanh Dwell + Lưu Profile
        preset_box = tk.Frame(body, bg="#0f172a", padx=10, pady=6)
        preset_box.pack(fill="x", padx=12, pady=(2, 6))

        p_row1 = tk.Frame(preset_box, bg="#0f172a")
        p_row1.pack(fill="x")
        tk.Label(p_row1, text="Preset:", fg="#e2e8f0", bg="#0f172a", font=("Segoe UI", 8, "bold")).pack(side="left")

        self._preset_map = {label: pid for pid, label, _desc in list_profile_presets()}
        self.var_preset = tk.StringVar(value=list(self._preset_map.keys())[0])
        self.cmb_preset = ttk.Combobox(
            p_row1,
            textvariable=self.var_preset,
            values=list(self._preset_map.keys()),
            state="readonly",
            width=20,
        )
        self.cmb_preset.pack(side="left", padx=(6, 6), fill="x", expand=True)
        self._styled_button(
            p_row1,
            text="Áp dụng",
            command=self._apply_selected_preset,
            bg="#0369a1",
            active_bg="#075985",
            font=("Segoe UI", 8, "bold"),
            padx=8,
            pady=2,
        ).pack(side="left", padx=(0, 4))
        self._styled_button(
            p_row1,
            text="Lưu",
            command=lambda: self._save_profile_safe("manual_save", announce=True),
            bg="#15803d",
            active_bg="#166534",
            font=("Segoe UI", 8, "bold"),
            padx=8,
            pady=2,
        ).pack(side="left")

        # Chọn nhanh Profile người dùng (%APPDATA% + profile hiện tại)
        prof_row = tk.Frame(preset_box, bg="#0f172a")
        prof_row.pack(fill="x", pady=(4, 0))
        tk.Label(prof_row, text="Profile:", fg="#e2e8f0", bg="#0f172a", font=("Segoe UI", 8, "bold")).pack(side="left")
        user_profs = list_user_profiles(extra_paths=[self.profile_path])
        self._profile_choices = {p.stem: p for p in user_profs}
        if self.profile_path.stem not in self._profile_choices:
            self._profile_choices[self.profile_path.stem] = self.profile_path
        self.var_profile_choice = tk.StringVar(value=self.profile_path.stem)
        self.cmb_profile = ttk.Combobox(
            prof_row,
            textvariable=self.var_profile_choice,
            values=list(self._profile_choices.keys()),
            state="readonly",
            width=20,
        )
        self.cmb_profile.pack(side="left", padx=(6, 6), fill="x", expand=True)
        self._styled_button(
            prof_row,
            text="Nạp",
            command=self._load_selected_profile,
            bg="#334155",
            active_bg="#475569",
            font=("Segoe UI", 8, "bold"),
            padx=8,
            pady=2,
        ).pack(side="left")

        p_row2 = tk.Frame(preset_box, bg="#0f172a")
        p_row2.pack(fill="x", pady=(4, 0))
        self.lbl_dwell_sec = tk.Label(
            p_row2,
            text=f"Dwell: {self.profile.dwell.hold_sec:.2f}s",
            fg="#cbd5e1",
            bg="#0f172a",
            font=("Consolas", 8),
            width=12,
            anchor="w",
        )
        self.lbl_dwell_sec.pack(side="left")
        self.scale_dwell = tk.Scale(
            p_row2,
            from_=0.35,
            to=2.0,
            resolution=0.05,
            orient="horizontal",
            showvalue=False,
            command=self._on_dwell_hold_change,
            bg="#0f172a",
            fg="#f8fafc",
            troughcolor="#1e293b",
            highlightthickness=1,
            highlightbackground="#0f172a",
            highlightcolor="#38bdf8",
            bd=0,
        )
        self.scale_dwell.set(self.profile.dwell.hold_sec)
        self.scale_dwell.pack(side="left", fill="x", expand=True)

        # Khung Thiết bị & Tiện ích Người dùng cuối (v5.0)
        dev_box = tk.Frame(body, bg="#0f172a", padx=10, pady=6)
        dev_box.pack(fill="x", padx=12, pady=(0, 6))
        self._camera_devices = list_cameras(probe_cv2=False)
        self._camera_map = {d.name: d.index for d in self._camera_devices}
        cur_cam_label = next(
            (d.name for d in self._camera_devices if d.index == self.profile.camera_index),
            self._camera_devices[0].name if self._camera_devices else "Camera 0 (Mặc định)",
        )
        dev_row1 = tk.Frame(dev_box, bg="#0f172a")
        dev_row1.pack(fill="x")
        tk.Label(dev_row1, text="Camera:", fg="#e2e8f0", bg="#0f172a", font=("Segoe UI", 8, "bold"), width=7, anchor="w").pack(side="left")
        self.var_camera = tk.StringVar(value=cur_cam_label)
        self.cmb_camera = ttk.Combobox(
            dev_row1,
            textvariable=self.var_camera,
            values=[d.name for d in self._camera_devices],
            state="readonly",
        )
        self.cmb_camera.pack(side="left", fill="x", expand=True, padx=(4, 0))
        self.cmb_camera.bind("<<ComboboxSelected>>", self._on_camera_changed)

        self._mic_devices = list_microphones()
        self._mic_map = {d.name: d.index for d in self._mic_devices}
        cur_mic_label = next(
            (d.name for d in self._mic_devices if d.index == self.profile.voice.microphone_index),
            self._mic_devices[0].name if self._mic_devices else "Mặc định hệ thống",
        )
        dev_row2 = tk.Frame(dev_box, bg="#0f172a")
        dev_row2.pack(fill="x", pady=(4, 0))
        tk.Label(dev_row2, text="Micro:", fg="#e2e8f0", bg="#0f172a", font=("Segoe UI", 8, "bold"), width=7, anchor="w").pack(side="left")
        self.var_mic_device = tk.StringVar(value=cur_mic_label)
        self.cmb_mic = ttk.Combobox(
            dev_row2,
            textvariable=self.var_mic_device,
            values=[d.name for d in self._mic_devices],
            state="readonly",
        )
        self.cmb_mic.pack(side="left", fill="x", expand=True, padx=(4, 0))
        self.cmb_mic.bind("<<ComboboxSelected>>", self._on_mic_device_changed)

        dev_row3 = tk.Frame(dev_box, bg="#0f172a")
        dev_row3.pack(fill="x", pady=(4, 0))
        self.var_magnetic_snap = tk.BooleanVar(value=self.profile.accessibility.magnetic_snap_enabled)
        self._styled_check(
            dev_row3,
            "Hút mục tiêu thông minh (MSAA)",
            self.var_magnetic_snap,
            self._on_toggle_magnetic_snap,
            bg="#0f172a",
        ).pack(side="left")

        self.var_autostart = tk.BooleanVar(
            value=bool(self.profile.accessibility.autostart_windows or is_autostart_enabled())
        )
        self._styled_check(
            dev_row3,
            "Tự mở cùng Win",
            self.var_autostart,
            self._on_toggle_autostart,
            bg="#0f172a",
        ).pack(side="right")

        # Khung giọng nói Offline & chế độ Đọc chính tả gõ chữ
        voice_box = tk.Frame(body, bg="#0b1120", padx=12, pady=4)
        voice_box.pack(fill="x")
        v_head = tk.Frame(voice_box, bg="#0b1120")
        v_head.pack(fill="x")
        self.lbl_voice = tk.Label(
            v_head,
            text="Giọng nói: đang khởi động...",
            fg="#cbd5e1",
            bg="#0b1120",
            font=("Segoe UI", 8),
            justify="left",
            anchor="w",
        )
        self.lbl_voice.pack(side="left", fill="x", expand=True)

        self.btn_dictation = self._styled_button(
            v_head,
            text="Chế độ: LỆNH",
            command=self._toggle_dictation_mode,
            bg="#1e293b",
            active_bg="#334155",
            fg="#7dd3fc",
            font=("Segoe UI", 8, "bold"),
            padx=8,
            pady=2,
        )
        self.btn_dictation.pack(side="right")

        self.lbl_partial = tk.Label(
            voice_box,
            text="Nghe trực tiếp: —",
            fg="#94a3b8",
            bg="#0b1120",
            font=("Segoe UI", 8, "italic"),
        )
        self.lbl_partial.pack(anchor="w", pady=(2, 2))

        self._voice_test_row = tk.Frame(voice_box, bg="#0b1120")
        v_row = self._voice_test_row
        v_row.pack(fill="x", pady=(2, 0))
        self.entry_voice = tk.Entry(
            v_row,
            bg="#1e293b",
            fg="#f8fafc",
            insertbackground="#38bdf8",
            relief="flat",
            highlightthickness=1,
            highlightbackground="#334155",
            highlightcolor="#38bdf8",
            font=("Segoe UI", 9),
        )
        self.entry_voice.insert(0, "nhấp trái")
        self.entry_voice.bind("<Return>", lambda _e: self._send_text_voice())
        self.entry_voice.pack(side="left", expand=True, fill="x", ipady=4, padx=(0, 6))
        self._styled_button(
            v_row,
            text="Gửi",
            command=self._send_text_voice,
            bg="#334155",
            active_bg="#475569",
            fg="#f8fafc",
            padx=12,
            pady=4,
        ).pack(side="left")

        # Nhật ký sự kiện có Scrollbar riêng (giới hạn 200 dòng)
        self._log_box = tk.Frame(body, bg="#0b1120", padx=12, pady=6)
        log_box = self._log_box
        log_box.pack(fill="both", expand=True)
        log_scroll = ttk.Scrollbar(log_box, orient="vertical")
        self.log_text = tk.Text(
            log_box,
            height=6,
            bg="#0f172a",
            fg="#e2e8f0",
            relief="flat",
            font=("Consolas", 8),
            state="disabled",
            yscrollcommand=log_scroll.set,
        )
        log_scroll.configure(command=self.log_text.yview)
        log_scroll.pack(side="right", fill="y")
        self.log_text.pack(side="left", fill="both", expand=True)

        self._wrappable_labels = [
            self.lbl_source,
            self.lbl_quality,
            self.lbl_wellness,
            self.lbl_app_profile,
            self.lbl_ear_wizard,
            self.lbl_voice,
        ]
        self._apply_simple_mode_ui()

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
            self.smoother.set_precision_mode(True, speed_scale=self.runtime.active_sniper_scale)
            self._precision_before_radial = False

    def _on_escape_key(self) -> None:
        if self.radial_menu.is_open:
            self.radial_menu.close()
            self._restore_radial_precision()
            self._refresh_status_widgets()
            self._log("Đã đóng Menu nhanh.")
            return
        if self.virtual_keyboard.is_visible:
            self.virtual_keyboard.hide()
            self._refresh_status_widgets()
            self._log("Đã ẩn Bàn phím ảo nội bộ.")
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
        if self.controller.paused:
            self.lbl_mode_badge.configure(text="PAUSED", bg="#b91c1c", fg="#ffffff")
        elif self._away_paused:
            self.lbl_mode_badge.configure(text="VẮNG MẶT", bg="#64748b", fg="#ffffff")
        elif override_active:
            self.lbl_mode_badge.configure(text="CHUỘT THẬT", bg="#fde047", fg="#0b1120")
        elif self.controller.uipi_blocked:
            self.lbl_mode_badge.configure(text="UIPI ADMIN", bg="#fb7185", fg="#0b1120")
        elif self.scroll_ctrl.active:
            self.lbl_mode_badge.configure(text="CUỘN ĐẦU", bg="#2dd4bf", fg="#0b1120")
        elif self.smoother.precision_active:
            self.lbl_mode_badge.configure(text="NGẮM TINH", bg="#c084fc", fg="#0b1120")
        elif self.controller.dry_run:
            self.lbl_mode_badge.configure(text="DRY-RUN", bg="#facc15", fg="#0b1120")
        else:
            self.lbl_mode_badge.configure(text="LIVE", bg="#4ade80", fg="#0b1120")

        self.btn_pause.configure(
            text="Tiếp tục (F8)" if self.controller.paused else "Tạm dừng (F8)",
            bg="#15803d" if self.controller.paused else "#b91c1c",
            activebackground="#166534" if self.controller.paused else "#991b1b",
        )
        self.btn_drag.configure(
            text="Kéo thả: ĐANG GIỮ" if self.controller.dragging else "Kéo thả: TẮT",
            bg="#c2410c" if self.controller.dragging else "#1e293b",
            activebackground="#9a3412" if self.controller.dragging else "#334155",
            fg="#ffffff" if self.controller.dragging else "#f1f5f9",
        )
        self.btn_precision.configure(
            text="Ngắm tinh: BẬT" if self.smoother.precision_active else "Ngắm tinh: TẮT",
            bg="#6d28d9" if self.smoother.precision_active else "#1e293b",
            activebackground="#5b21b6" if self.smoother.precision_active else "#334155",
            fg="#ffffff" if self.smoother.precision_active else "#f1f5f9",
        )
        self.btn_scroll_mode.configure(
            text="Cuộn đầu: BẬT" if self.scroll_ctrl.active else "Cuộn đầu: TẮT",
            bg="#0f766e" if self.scroll_ctrl.active else "#1e293b",
            activebackground="#115e59" if self.scroll_ctrl.active else "#334155",
            fg="#ffffff" if self.scroll_ctrl.active else "#f1f5f9",
        )
        if hasattr(self, "btn_mini_dock"):
            self.btn_mini_dock.configure(
                bg="#0284c7" if getattr(self, "mini_dock", None) and self.mini_dock.is_visible else "#1e293b"
            )
        if hasattr(self, "btn_vk"):
            self.btn_vk.configure(
                bg="#0284c7" if getattr(self, "virtual_keyboard", None) and self.virtual_keyboard.is_visible else "#1e293b"
            )
        if hasattr(self, "btn_zoom"):
            zoom_on = self._zoom_manual_enabled or (
                self.smoother.precision_active and self.profile.accessibility.zoom_lens_enabled
            )
            self.btn_zoom.configure(bg="#7e22ce" if zoom_on else "#1e293b")
        if hasattr(self, "mini_dock"):
            self.mini_dock.set_state_flags(
                paused=self.controller.paused,
                precision=self.smoother.precision_active,
                scroll=self.scroll_ctrl.active,
                dragging=self.controller.dragging,
                vk_open=self.virtual_keyboard.is_visible,
            )
        if getattr(self, "tray", None) is not None and self.tray.is_running:
            if self.controller.paused:
                state_lbl = "TẠM DỪNG"
            elif self._away_paused:
                state_lbl = "TẠM NGHỈ (AWAY)"
            elif override_active:
                state_lbl = "NHƯỜNG CHUỘT THẬT"
            else:
                state_lbl = "DRY-RUN" if self.controller.dry_run else "LIVE"
            self.tray.update_tooltip(f"SENSE v5.1 — {state_lbl}")

    def _log(self, line: str) -> None:
        self.log_text.configure(state="normal")
        self.log_text.insert("end", f"> {line}\n")
        self._log_line_count += 1
        if self._log_line_count > MAX_LOG_LINES:
            self.log_text.delete("1.0", "2.0")
            self._log_line_count = MAX_LOG_LINES
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _save_profile_safe(self, context: str, announce: bool = False, backup: bool = False) -> bool:
        try:
            if backup:
                save_profile_backup(self.profile_path)
            self.profile.to_json(self.profile_path)
            if announce:
                self._log(f"Đã lưu profile vào {self.profile_path.name}.")
            return True
        except OSError as exc:
            self._log(f"[Cảnh báo] Không lưu được profile ({context}): {exc}")
            return False

    def _undo_calibration_backup(self) -> None:
        restored = restore_profile_backup(self.profile_path)
        if restored is None:
            self._log("Chưa có bản sao lưu hiệu chuẩn (.bak) để hoàn tác.")
            return
        self._apply_loaded_profile(restored, f"Đã hoàn tác hiệu chuẩn từ {self.profile_path.name}.bak")

    def _load_selected_profile(self) -> None:
        key = self.var_profile_choice.get()
        target = self._profile_choices.get(key)
        if target is None or not target.is_file():
            self._log(f"Không tìm thấy tệp profile '{key}'.")
            return
        try:
            loaded = SenseProfile.from_json(target)
        except Exception as exc:
            self._log(f"Lỗi nạp profile '{target.name}': {exc}")
            return
        self.profile_path = target
        self._apply_loaded_profile(loaded, f"Đã nạp profile '{loaded.profile_name}' từ {target.name}.")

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
        self.scale_dwell.set(self.profile.dwell.hold_sec)
        self.lbl_dwell_sec.configure(text=f"Dwell: {self.profile.dwell.hold_sec:.2f}s")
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
        self.runtime.profile = self.profile
        self.runtime.sync_baselines_from_profile()
        self.runtime.apply_per_app_profile(time.perf_counter(), force=True)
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
            old_tracker = self.tracker
            new_tracker = create_tracker(
                demo_mode=False,
                camera_index=self.profile.camera_index,
                mirror_camera=self.profile.head_mapping.mirror_camera,
                target_fps=self.profile.head_mapping.target_fps,
            )
            try:
                old_tracker.close()
            except Exception:
                pass
            self.tracker = new_tracker
            try:
                self.tracker.start()
            except Exception as exc:
                self._log(translate_error_friendly(str(exc)))
        if self.profile.voice.enabled != prev_voice_enabled:
            self._sync_voice_async(self.profile.voice.enabled)
        elif self.profile.voice.enabled and self.profile.voice.microphone_index != prev_mic:
            self._restart_voice_async()
        self._refresh_screen_bounds(force_log=False)
        self._refresh_status_widgets()
        self.audio.play("calib_step")
        self._log(log_msg)

    def _apply_simple_mode_ui(self) -> None:
        simple = bool(self.profile.accessibility.simple_mode)
        if hasattr(self, "btn_simple_mode"):
            self.btn_simple_mode.configure(text="Chế độ: Đơn giản" if simple else "Chế độ: Nâng cao")
        if simple:
            self._metrics_adv.pack_forget()
            self._controls_adv.pack_forget()
            self._voice_test_row.pack_forget()
            self._log_box.pack_forget()
        else:
            if not self._metrics_adv.winfo_manager():
                self._metrics_adv.pack(fill="x", before=self._lbl_dwell_title)
            if not self._controls_adv.winfo_manager():
                self._controls_adv.pack(fill="x", before=self._btn_row1)
            if not self._voice_test_row.winfo_manager():
                self._voice_test_row.pack(fill="x", pady=(2, 0))
            if not self._log_box.winfo_manager():
                self._log_box.pack(fill="both", expand=True)

    def _toggle_simple_mode(self) -> None:
        self.profile.accessibility.simple_mode = not self.profile.accessibility.simple_mode
        self._apply_simple_mode_ui()
        self._log(
            "Đã chuyển sang Chế độ Đơn giản."
            if self.profile.accessibility.simple_mode
            else "Đã chuyển sang Chế độ Nâng cao."
        )

    def _on_toggle_magnetic_snap(self) -> None:
        enabled = bool(self.var_magnetic_snap.get())
        self.profile.accessibility.magnetic_snap_enabled = enabled
        self.target_snap.enabled = enabled
        self.target_snap.reset()
        self._log("Đã bật hút mục tiêu thông minh (MSAA)." if enabled else "Đã tắt hút mục tiêu thông minh (MSAA).")

    def _on_toggle_autostart(self) -> None:
        want = bool(self.var_autostart.get())
        ok, msg = set_autostart_enabled(want)
        if ok:
            self.profile.accessibility.autostart_windows = want
        else:
            self.var_autostart.set(not want)
        self._log(msg)

    def _on_camera_changed(self, _event: Any = None) -> None:
        new_idx = int(self._camera_map.get(self.var_camera.get(), 0))
        if new_idx == self.profile.camera_index:
            return
        self.profile.camera_index = new_idx
        if isinstance(self.tracker, WebcamFaceTracker):
            old_tracker = self.tracker
            new_tracker = create_tracker(
                demo_mode=False,
                camera_index=new_idx,
                mirror_camera=self.profile.head_mapping.mirror_camera,
                target_fps=self.profile.head_mapping.target_fps,
            )
            try:
                old_tracker.close()
            except Exception:
                pass
            self.tracker = new_tracker
            try:
                self.tracker.start()
            except Exception as exc:
                self._log(translate_error_friendly(str(exc)))
                return
            self._log(f"Đã chuyển sang Camera {new_idx}.")
        else:
            self._log(f"Đã lưu chỉ số Camera {new_idx} (áp dụng khi chạy với webcam thật).")

    def _on_mic_device_changed(self, _event: Any = None) -> None:
        new_idx = int(self._mic_map.get(self.var_mic_device.get(), -1))
        if new_idx == self.profile.voice.microphone_index:
            return
        self.profile.voice.microphone_index = new_idx
        self._log(f"Đã chọn micro: {self.var_mic_device.get()} (mã {new_idx}).")
        if self.profile.voice.enabled:
            self._restart_voice_async()

    def _restart_voice_async(self) -> None:
        """Khởi động lại luồng nghe VoiceListener bất đồng bộ để áp dụng ngay micro mới."""
        self.lbl_voice.configure(text="Giọng nói: Đang chuyển micro...")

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
                self._log(msg)
            self._apply_loaded_profile(self.profile, "Đã hoàn tất thiết lập lần đầu (Onboarding Wizard).")
            self._save_profile_safe("onboarding_wizard", announce=True)

        self._wizard = OnboardingWizardDialog(
            self.root,
            self.profile,
            on_complete=_on_done,
            on_start_head_calib=self._start_head_calibration,
            on_start_ear_calib=self._start_ear_calibration,
            on_close=lambda: setattr(self, "_wizard", None),
        )

    def _open_model_manager(self) -> None:
        self._show_from_tray()
        if self._model_dialog is not None:
            try:
                self._model_dialog.win.lift()
                return
            except Exception:
                self._model_dialog = None

        def _on_models_changed() -> None:
            self._log("Đã cập nhật danh sách Model AI ngoại tuyến.")
            if self.profile.voice.enabled and self.voice.active_engine == "manual":
                self._restart_voice_async()

        self._model_dialog = ModelManagerDialog(
            self.root,
            on_models_changed=_on_models_changed,
            on_close=lambda: setattr(self, "_model_dialog", None),
        )

    def _open_app_profiles(self) -> None:
        self._show_from_tray()
        if self._app_profile_dialog is not None:
            try:
                self._app_profile_dialog.win.lift()
                return
            except Exception:
                self._app_profile_dialog = None

        def _on_rules_saved() -> None:
            eff = self.runtime.apply_per_app_profile(time.perf_counter(), force=True)
            self._active_app_category = eff.category
            self._active_radial_page_override = self.runtime.active_radial_page_override
            self._save_profile_safe("per_app_profiles", announce=True)
            self._log(f"Đã cập nhật Hồ sơ Ứng dụng -> {eff.badge_label}.")

        self._app_profile_dialog = AppProfilesDialog(
            self.root,
            self.profile,
            active_app=self.runtime.active_app_profile,
            on_saved=_on_rules_saved,
            on_close=lambda: setattr(self, "_app_profile_dialog", None),
        )

    def _open_wellness_dashboard(self) -> None:
        self._show_from_tray()
        if self._wellness_dialog is not None:
            try:
                self._wellness_dialog.refresh()
                self._wellness_dialog.win.lift()
                return
            except Exception:
                self._wellness_dialog = None

        self._wellness_dialog = WellnessDashboardDialog(
            self.root,
            self.runtime.wellness_store,
            live_snapshot=self.wellness.snapshot,
            live_tracker=self.runtime.wellness_tracker,
            on_close=lambda: setattr(self, "_wellness_dialog", None),
        )

    def _hide_to_tray(self) -> None:
        if self.tray is None or not self.tray.is_running:
            self._log("Khay hệ thống chưa sẵn sàng trên môi trường này.")
            return
        self._window_visible = False
        self.root.withdraw()
        self.tray.show_balloon("SENSE v5.1", "SENSE vẫn đang chạy nền. Nhấp đúp icon khay để mở lại.")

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
            self.lbl_voice.configure(text="Giọng nói: Đang tắt micro...")

            def _stop_bg() -> None:
                try:
                    self.voice.stop(timeout=0.8)
                except Exception:
                    pass
                self._enqueue_ui("voice_status", "Đã tắt micro")

            threading.Thread(target=_stop_bg, daemon=True, name="sense-voice-stop").start()
        else:
            self.voice.start()
            self.lbl_voice.configure(text=f"Giọng nói: {self.voice.status_message}")

    def _apply_selected_preset(self) -> None:
        label = self.var_preset.get()
        pid = self._preset_map.get(label)
        if not pid or not apply_profile_preset(self.profile, pid, preserve_name=True):
            return
        self._sync_smoother_from_profile()
        self.dwell.reset()
        self.scale_dwell.set(self.profile.dwell.hold_sec)
        self.lbl_dwell_sec.configure(text=f"Dwell: {self.profile.dwell.hold_sec:.2f}s")
        self.var_mic.set(self.profile.voice.enabled)
        self._sync_voice_async(self.profile.voice.enabled)
        self.audio.play("calib_step")
        self._log(
            f"Đã áp dụng preset '{label}' (cutoff={self.profile.filter.min_cutoff}, dwell={self.profile.dwell.hold_sec}s, mic={'BẬT' if self.profile.voice.enabled else 'TẮT'})."
        )

    def _on_dwell_hold_change(self, val_str: str) -> None:
        try:
            sec = round(float(val_str), 2)
        except ValueError:
            return
        self.profile.dwell.hold_sec = sec
        self._base_dwell_hold_sec = sec
        self.runtime.base_dwell_hold_sec = sec
        self.lbl_dwell_sec.configure(text=f"Dwell: {sec:.2f}s")

    def _on_toggle_dry_run(self) -> None:
        want_dry = bool(self.var_dry_run.get())
        self.profile.dry_run = want_dry
        self.controller.set_dry_run(want_dry, grace_sec=self.profile.safety.live_grace_sec)
        self.smoother.reset()
        self.blink.reset()
        self.dwell.reset()
        self.scroll_ctrl.stop()
        self.radial_menu.close()
        self.zoom_lens.hide()
        self._refresh_status_widgets()
        mode = "DRY-RUN (an toàn)" if self.controller.dry_run else "LIVE (chuột thật Windows)"
        self._log(f"Chuyển sang chế độ: {mode}")

    def _on_toggle_pose_mode(self) -> None:
        self.profile.head_mapping.mode = "pose_6dof" if self.var_pose_6dof.get() else "nose_2d"
        self.smoother.reset()
        self._log(f"Chế độ ánh xạ đầu: {self.profile.head_mapping.mode}")

    def _on_toggle_overlay(self) -> None:
        enabled = bool(self.var_overlay.get())
        self.overlay.set_enabled(enabled)
        self._log(f"Vòng Dwell nổi (Click-through): {'BẬT' if enabled else 'TẮT'}")

    def _on_toggle_audio(self) -> None:
        enabled = bool(self.var_audio.get())
        self.profile.safety.audio_feedback = enabled
        self.audio.set_enabled(enabled)
        if enabled:
            self.audio.play("click")
        self._log(f"Âm báo Earcons: {'BẬT' if enabled else 'TẮT'}")

    def _on_toggle_mic(self) -> None:
        enabled = bool(self.var_mic.get())
        self.profile.voice.enabled = enabled
        self._sync_voice_async(enabled)
        self._log(f"Micro giọng nói: {'BẬT' if enabled else 'TẮT'}")

    def _on_toggle_auto_recenter(self) -> None:
        enabled = bool(self.var_auto_recenter.get())
        self.profile.head_mapping.auto_recenter_enabled = enabled
        self._log(f"Tự thích nghi định tâm chống trôi tư thế: {'BẬT' if enabled else 'TẮT'}")

    def _on_toggle_virtual_screen(self) -> None:
        use_vs = bool(self.var_virtual_screen.get())
        self.profile.head_mapping.use_virtual_screen = use_vs
        self._refresh_screen_bounds(force_log=True)

    def _refresh_screen_bounds(self, force_log: bool = False) -> None:
        monitors = self.controller.refresh_monitors()
        if monitors:
            self.monitor_warper.update_monitors(monitors)
        self.controller.set_use_virtual_screen(self.profile.head_mapping.use_virtual_screen)
        ox, oy, w, h = self._resolve_active_bounds()
        changed = (ox, oy, w, h) != (self.origin_x, self.origin_y, self.screen_w, self.screen_h)
        if changed or force_log:
            self.origin_x, self.origin_y, self.screen_w, self.screen_h = ox, oy, w, h
            self.runtime.update_bounds(ox, oy, w, h)
            if changed:
                self.smoother.reset()
                self.radial_menu.close()
                mon = self.monitor_warper.active_monitor
                if mon is not None:
                    self.overlay.set_dpi_scale(mon.dpi_scale)
                if self.mini_dock.is_visible:
                    self.mini_dock.show((ox, oy, w, h))
            tag = "Đa màn hình (Virtual)" if self.profile.head_mapping.use_virtual_screen else f"Màn #{self.monitor_warper.active_index + 1}"
            self._log(f"Vùng màn hình: {tag} ({ox},{oy} {w}x{h})")

    def _warp_next_monitor(self) -> None:
        mon = self.monitor_warper.warp_next()
        if mon is None or len(self.monitor_warper.monitors) <= 1:
            self._log("Hệ thống hiện chỉ có 1 màn hình.")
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
        self._log(f"Đã chuyển nhanh sang Màn #{mon.index + 1} ({mon.width}x{mon.height}, DPI {int(mon.dpi_scale * 100)}%).")

    def _toggle_drag(self) -> None:
        if self._is_busy_mode_blocked():
            return
        msg = self.controller.execute_action("toggle_drag")
        self.dwell.reset()
        if self.controller.last_action_ok:
            self.audio.play("drag_start" if self.controller.dragging else "drag_end")
        else:
            self.audio.play("warning")
        self._refresh_status_widgets()
        self._log(msg)

    def _toggle_precision_mode(self) -> None:
        if self._is_busy_mode_blocked():
            return
        new_state = not self.smoother.precision_active
        self.smoother.set_precision_mode(new_state, speed_scale=self.runtime.active_sniper_scale)
        self.dwell.reset()
        if not new_state and not self._zoom_manual_enabled:
            self.zoom_lens.hide()
        self.audio.play("precision_on" if new_state else "precision_off")
        self._refresh_status_widgets()
        self._log(f"Chế độ Ngắm tinh (Sniper): {'BẬT (0.3x + Kính lúp)' if new_state else 'TẮT'}")

    def _toggle_zoom_lens(self) -> None:
        self._zoom_manual_enabled = not self._zoom_manual_enabled
        if not self._zoom_manual_enabled and not (
            self.smoother.precision_active and self.profile.accessibility.zoom_lens_enabled
        ):
            self.zoom_lens.hide()
        self.audio.play("precision_on" if self._zoom_manual_enabled else "precision_off")
        self._refresh_status_widgets()
        self._log(f"Kính lúp Phóng đại ({self.profile.accessibility.zoom_lens_factor:.1f}x): {'BẬT' if self._zoom_manual_enabled else 'TẮT'}")

    def _toggle_mini_dock(self) -> None:
        if self.mini_dock.is_visible:
            self.mini_dock.hide()
            self._log("Đã ẩn Thanh nổi Mini-Dock.")
        else:
            self.mini_dock.show((self.origin_x, self.origin_y, self.screen_w, self.screen_h))
            self._log("Đã bật Thanh nổi Mini-Dock (không cướp focus, hỗ trợ giữ Dwell).")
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
            self._log("Đã TẮT chế độ Quét Công Tắc (Switch-Scanning).")
            return
        now = time.perf_counter()
        self.switch_scanner.interval_sec = self.profile.accessibility.switch_scan_interval_sec
        if not self.virtual_keyboard.is_visible and not self.mini_dock.is_visible:
            self.virtual_keyboard.show((self.origin_x, self.origin_y, self.screen_w, self.screen_h))
        if self.virtual_keyboard.is_visible:
            self.switch_scanner.set_row_lengths(AssistiveVirtualKeyboard.row_lengths())
            snap = self.switch_scanner.start(now, single_column=False)
            self.virtual_keyboard.set_scan_highlight(snap.phase.value, snap.row_index, snap.col_index)
            self._log("Đã BẬT Quét Công Tắc trên Bàn phím ảo (nhấn Space hoặc nháy mắt để chọn hàng/phím).")
        else:
            self.switch_scanner.set_row_lengths([len(self.mini_dock.buttons)])
            snap = self.switch_scanner.start(now, single_column=True)
            self.mini_dock.set_scan_index(snap.col_index)
            self._log("Đã BẬT Quét Công Tắc trên Mini-Dock (nhấn Space hoặc nháy mắt để chọn nút).")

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
        eff = self.runtime.apply_per_app_profile(wall_now)
        self._active_app_category = eff.category
        self._active_radial_page_override = self.runtime.active_radial_page_override

    def _toggle_virtual_keyboard(self) -> None:
        if self.virtual_keyboard.is_visible:
            self.virtual_keyboard.hide()
            self._log("Đã ẩn Bàn phím ảo nội bộ.")
        else:
            self.radial_menu.close()
            self.scroll_ctrl.stop()
            self.virtual_keyboard.show((self.origin_x, self.origin_y, self.screen_w, self.screen_h))
            self._log("Đã mở Bàn phím ảo nội bộ tiếng Việt (miễn nhiễm UIPI, hỗ trợ Dwell).")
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
        self._dispatch_high_level_action(action_id, source_tag="MiniDock")

    def _on_vk_type_text(self, text: str) -> None:
        msg = self.controller.execute_action("type_text", text)
        self.audio.play("click" if self.controller.last_action_ok else "warning")
        self._log(f"VirtualKB -> {msg}")

    def _on_vk_action(self, action_id: str) -> None:
        msg = self.controller.execute_action(action_id)
        self.audio.play("click" if self.controller.last_action_ok else "warning")
        self._log(f"VirtualKB -> {msg}")

    def _toggle_scroll_mode(self) -> None:
        if self.scroll_ctrl.active:
            self.scroll_ctrl.stop()
            self.smoother.reset()
            self.audio.play("scroll_off")
            self._log("Đã TẮT chế độ Cuộn mượt bằng đầu.")
        else:
            if self._is_busy_mode_blocked():
                self._log("Không bật Cuộn đầu khi đang tạm dừng hoặc hiệu chuẩn.")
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
            self._log("Đã BẬT Cuộn mượt bằng đầu (gật lên/xuống; quay ngang mạnh, giữ yên 2.8s hoặc nháy mắt để thoát).")
        self._refresh_status_widgets()

    def _toggle_radial_menu(self) -> None:
        if self.radial_menu.is_open:
            self.radial_menu.close()
            self._restore_radial_precision()
            self._refresh_status_widgets()
            self._log("Đã đóng Menu nhanh.")
            return
        if self._is_busy_mode_blocked():
            self._log("Không mở Menu nhanh khi đang tạm dừng hoặc hiệu chuẩn.")
            return
        self.controller.release_all_inputs()
        self.scroll_ctrl.stop()
        self.dwell.reset()
        self.overlay.hide()
        self.zoom_lens.hide()
        self.mini_dock.clear_hover()
        self.virtual_keyboard.clear_hover()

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
        self._log(f"Đã mở Menu nhanh 2.0 (ngữ cảnh: {self.radial_menu.current_page}).")

    def _on_radial_select(self, action_id: str) -> None:
        if self._precision_before_radial and action_id != "precision_toggle":
            self.smoother.set_precision_mode(True, speed_scale=self.runtime.active_sniper_scale)
        self._precision_before_radial = False

        # Đảm bảo thao tác chuột thực thi đúng vị trí mục tiêu gốc và giữ neo ngắn chống giật 100px hậu chọn
        if action_id in ("left_click", "right_click", "double_click", "middle_click", "toggle_drag", "drag_start"):
            self.controller.move(self.radial_menu.anchor_x, self.radial_menu.anchor_y)
            self._last_cursor_xy = (self.radial_menu.anchor_x, self.radial_menu.anchor_y)
            self.smoother.reset()
            self._post_radial_freeze_until = time.perf_counter() + 0.22
        self._dispatch_high_level_action(action_id, source_tag="RadialMenu")

    def _apply_pause_state(self, want_pause: bool, preserve_blink_latches: bool = False) -> str:
        msg = self.controller.execute_action("pause" if want_pause else "resume")
        self._away_paused = False
        self.runtime.away_paused = False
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
        return msg

    def _toggle_pause(self, preserve_blink_latches: bool = False) -> None:
        if self._away_paused and not self.controller.paused:
            msg = self._apply_pause_state(False, preserve_blink_latches=preserve_blink_latches)
            self._log(msg)
            return
        msg = self._apply_pause_state(not self.controller.paused, preserve_blink_latches=preserve_blink_latches)
        self._log(msg)

    def _recenter_head(self) -> None:
        tel = self._last_tel
        if tel is None or not tel.face_detected:
            self._log("Chưa nhận diện được khuôn mặt để định tâm.")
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
            self._log(
                f"Đã định tâm 6-DOF + Iris tại Yaw={tel.yaw_deg:+.1f}°, Pitch={tel.pitch_deg:+.1f}°, Z={tel.tz_mm:.0f}mm."
            )
        else:
            self._log("Tư thế 6-DOF chưa sẵn sàng ở khung hình này.")

    def _start_head_calibration(self) -> None:
        if self._calibrating_head:
            return
        if self.ear_calibrator.active:
            self._log("Đang hiệu chuẩn mắt EAR — hãy hoàn tất hoặc hủy trước khi hiệu chuẩn đầu.")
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
        self.btn_calib.configure(text="Đang quay đầu 4 góc...")
        self.audio.play("calib_step")
        self._log("Hiệu chuẩn đầu (4s): quay đầu nhẹ lần lượt sang Trái, Phải, Lên, Xuống.")
        self._head_calib_after_id = self.root.after(4000, self._finish_head_calibration)

    def _finish_head_calibration(self) -> None:
        self._head_calib_after_id = None
        self._calibrating_head = False
        self.btn_calib.configure(text="Hiệu chuẩn đầu (4s)")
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
            if pose_ok:
                self._log(
                    f"Đã lưu hiệu chuẩn 6-DOF: Yaw=[{self.mapper.cfg.yaw_min_deg:+.1f}°, {self.mapper.cfg.yaw_max_deg:+.1f}°], "
                    f"Pitch=[{self.mapper.cfg.pitch_min_deg:+.1f}°, {self.mapper.cfg.pitch_max_deg:+.1f}°]"
                )
            else:
                self._log(
                    f"Đã lưu hiệu chuẩn 2D: X=[{self.mapper.cfg.x_min:.2f}, {self.mapper.cfg.x_max:.2f}], "
                    f"Y=[{self.mapper.cfg.y_min:.2f}, {self.mapper.cfg.y_max:.2f}]"
                )
        else:
            self.audio.play("calib_fail")
            self._log("Chưa đủ mẫu khuôn mặt để hiệu chuẩn đầu.")

    def _start_ear_calibration(self) -> None:
        if self._calibrating_head:
            self._log("Đang hiệu chuẩn đầu 4s — vui lòng đợi xong trước khi hiệu chuẩn EAR.")
            return
        if self.ear_calibrator.active:
            self.ear_calibrator.cancel()
            self.btn_ear_calib.configure(text="Hiệu chuẩn mắt EAR", bg="#6d28d9", activebackground="#5b21b6")
            self.lbl_ear_wizard.configure(text="Đã hủy hiệu chuẩn mắt EAR.", fg="#cbd5e1")
            self._log("Đã hủy phiên hiệu chuẩn mắt EAR.")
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
        self.btn_ear_calib.configure(text="Hủy hiệu chuẩn EAR", bg="#b45309", activebackground="#92400e")
        self.lbl_ear_wizard.configure(text=status.message, fg="#facc15")
        self._log("Bắt đầu tự động hiệu chuẩn EAR: mở mắt tự nhiên 3 giây, sau đó nháy cả 2 mắt 3 lần.")

    def _toggle_dictation_mode(self) -> None:
        self.voice.set_dictation_mode(not self.voice.dictation_mode)

    def _dispatch_high_level_action(self, action: str, payload: str = "", source_tag: str = "Voice") -> None:
        if action in ("dictation_on", "dictation_off"):
            return
        if action == "pause":
            msg = self._apply_pause_state(True)
            self._log(f"{source_tag} -> {msg}")
            return
        if action == "resume":
            msg = self._apply_pause_state(False)
            self._log(f"{source_tag} -> {msg}")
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
            self._log(f"Bỏ qua {source_tag} '{action}' vì đang hiệu chuẩn.")
            return

        # Đa phương thức Giọng nói + Hút mục tiêu MSAA ('Bấm cái này' / 'Nhấp đúp cái này' / 'Gõ vào đây')
        if action in ("target_click", "target_double_click", "target_focus_dictate"):
            self.runtime.last_cursor_xy = self._last_cursor_xy
            mm_res = self.runtime.execute_multimodal_voice_target(action, str(payload))
            self._last_cursor_xy = mm_res.cursor_xy
            if mm_res.executed_ok:
                if action in ("target_click", "target_double_click") and self.smoother.precision_active:
                    self.smoother.set_precision_mode(False)
                    if not self._zoom_manual_enabled:
                        self.zoom_lens.hide()
                self.audio.play("double_click" if action == "target_double_click" else "click")
                if mm_res.enable_dictation:
                    self.voice.set_dictation_mode(True)
            else:
                self.audio.play("warning")
            self._refresh_status_widgets()
            self._log(f"{source_tag} [MSAA] -> {mm_res.message}")
            return

        if action == "type_text":
            result = self.controller.execute_action("type_text", str(payload))
            if not self.controller.last_action_ok:
                # Báo VoiceEngine hoàn tác chunk vừa ghi vào shadow history vì OS không gõ được (paused/UIPI)
                if hasattr(self.voice, "rollback_last_dictation_chunk"):
                    self.voice.rollback_last_dictation_chunk()
                self.audio.play("warning")
            else:
                self.runtime.wellness_tracker.record_voice_action(is_dictation=True)
            self._log(f"Dictation -> {result}")
            return

        result = self.controller.execute_action(str(action), str(payload))
        ok = self.controller.last_action_ok
        if ok and source_tag == "Voice":
            self.runtime.wellness_tracker.record_voice_action(is_dictation=False)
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
        self._log(f"{source_tag} '{payload or action}' -> {result}")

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
                self.lbl_voice.configure(text=f"Giọng nói: {data}")
            elif ev_type == "voice_partial":
                preview = str(data) if len(str(data)) <= 48 else f"...{str(data)[-45:]}"
                self.lbl_partial.configure(text=f"Nghe trực tiếp: {preview}", fg="#38bdf8")
            elif ev_type == "dictation_mode":
                enabled = bool(data)
                if enabled:
                    self.btn_dictation.configure(text="Chế độ: GÕ CHỮ", bg="#6d28d9", activebackground="#5b21b6", fg="#ffffff")
                    self._log("Đã BẬT chế độ Đọc chính tả gõ chữ (nói 'tắt gõ chữ' để thoát).")
                else:
                    self.btn_dictation.configure(text="Chế độ: LỆNH", bg="#1e293b", activebackground="#334155", fg="#7dd3fc")
                    self._log("Đã chuyển về chế độ Lệnh điều khiển.")
            elif ev_type == "voice_action":
                action, payload = data
                self.lbl_partial.configure(text=f"Vừa nhận: {str(payload)[:48]}", fg="#94a3b8")
                self._dispatch_high_level_action(str(action), str(payload), source_tag="Voice")
            elif ev_type == "tray_toggle_window":
                self._toggle_window_visibility()
            elif ev_type == "tray_show_window":
                self._show_from_tray()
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
                    self.lbl_voice.configure(text=f"Giọng nói: {self.voice.status_message}")

    def _send_text_voice(self) -> None:
        phrase = self.entry_voice.get().strip()
        if not phrase:
            return
        matched = self.voice.inject_text(phrase)
        self._drain_ui_queue()
        if not matched:
            self._log(f"Không khớp lệnh cho câu: '{phrase}'")

    def _tick(self) -> None:
        self._tick_after_id = None
        if not self._running:
            return
        try:
            self._tick_body()
        except Exception as exc:
            self._log(f"[Lỗi vòng lặp] {exc}")
        finally:
            if self._running and self._tick_after_id is None:
                # Nhịp 60Hz (~16ms) giúp khớp mượt webcam 30–60 FPS trên Windows timer 15.6ms
                self._tick_after_id = self.root.after(16, self._tick)

    def _is_over_internal_ui(self, sx: float, sy: float) -> bool:
        return bool(
            (self.virtual_keyboard.is_visible and self.virtual_keyboard.contains_point(sx, sy))
            or (self.mini_dock.is_visible and self.mini_dock.contains_point(sx, sy))
        )

    def _update_header_telemetry_labels(
        self,
        tel: FaceTelemetry,
        frame_age_sec: float,
    ) -> None:
        pose_label = f"6-DOF ({tel.pose_solver})" if tel.pose_valid else "2D-nose"
        src_text = (
            translate_error_friendly(tel.source)
            if str(tel.source).startswith("webcam-err")
            else tel.source
        )
        self.lbl_source.configure(
            text=f"Nguồn: {src_text} | Mặt: {'OK' if tel.face_detected else 'Không thấy'} | {pose_label}"
        )
        q_score = getattr(tel, "quality_score", 100)
        q_hint = getattr(tel, "quality_hint", "")
        quality_msg = f"Điểm: {q_score}/100 | FPS: {tel.fps:4.1f} | Err: {tel.reprojection_error_px:4.1f}px"
        quality_fg = "#94a3b8"
        if frame_age_sec > self.profile.dwell.stale_frame_sec:
            quality_msg += f" | ⚠ Camera chậm ({frame_age_sec:.1f}s)"
            quality_fg = "#f87171"
        elif tel.tracking_quality == "too-close":
            quality_msg += " | ⚠ QUÁ GẦN camera (<32cm)"
            quality_fg = "#fbbf24"
        elif tel.tracking_quality == "too-far":
            quality_msg += " | ⚠ QUÁ XA camera (>98cm)"
            quality_fg = "#fbbf24"
        elif tel.tracking_quality == "noisy-pose":
            quality_msg += " | ⚠ Ánh sáng/lóa kính"
            quality_fg = "#fb923c"
        elif q_hint:
            quality_msg += f" | {q_hint}"
        self.lbl_quality.configure(text=quality_msg, fg=quality_fg)

        ws = self.wellness.snapshot
        w_fg = "#fbbf24" if (ws.break_due or ws.dry_eye_warning or ws.neck_strain_warning or ws.too_close_warning) else "#86efac"
        self.lbl_wellness.configure(text=ws.summary_vi, fg=w_fg)
        ap = self.runtime.active_app_profile
        self.lbl_app_profile.configure(
            text=f"{ap.badge_label} · Nhạy {ap.sensitivity_scale:.2f}x · Dwell {ap.dwell_hold_sec:.2f}s · Blink {ap.blink_mode}"
        )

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

        tel: FaceTelemetry = self.tracker.read()
        self._last_tel = tel
        frame_ts = tel.timestamp
        is_new_frame = (self._last_frame_ts is None) or (frame_ts > self._last_frame_ts)
        if is_new_frame and self.telemetry_recorder is not None:
            self.telemetry_recorder.record(tel)
        frame_age_sec = max(0.0, wall_now - frame_ts)

        update_labels = (wall_now - self._last_label_update_ts) >= 0.10
        if update_labels:
            self._last_label_update_ts = wall_now

        # Chế độ UI chuyên biệt (Hiệu chuẩn đầu/EAR, Radial 2.0, Quét công tắc) vẫn quản lý tương tác trực tiếp trên HUD
        in_special_ui = bool(
            self._calibrating_head
            or self.ear_calibrator.active
            or self.radial_menu.is_open
            or self.switch_scanner.active
        )
        if not in_special_ui:
            self.runtime._last_frame_ts = self._last_frame_ts
            self.runtime.last_cursor_xy = self._last_cursor_xy
            self.runtime.away_paused = self._away_paused
            res = self.runtime.step(
                tel,
                wall_now,
                is_over_internal_ui=self._is_over_internal_ui,
                freeze_cursor=(wall_now < self._post_radial_freeze_until),
            )
            self._last_frame_ts = self.runtime._last_frame_ts
            self._away_paused = res.away_paused
            self._had_face = self.runtime._had_face
            self._last_cursor_xy = (res.cursor_x, res.cursor_y)
            self._active_app_category = res.active_app_profile.category if res.active_app_profile else "general"
            self._active_radial_page_override = self.runtime.active_radial_page_override
            self._was_override_active = res.override_active
            self._was_uipi_blocked = res.uipi_blocked

            # Xử lý sự kiện audio / log / chuyển trạng thái từ động cơ lõi
            for ev_kind, ev_val in res.events:
                if ev_kind == "audio":
                    self.audio.play(str(ev_val))
                elif ev_kind == "log":
                    self._log(str(ev_val))
                elif ev_kind == "face_lost":
                    self.zoom_lens.hide()
                elif ev_kind == "away_entered":
                    self.radial_menu.close()
                    self._refresh_status_widgets()
                    self._log(f"Không thấy khuôn mặt quá {float(ev_val):.1f}s -> tự tạm nghỉ (AWAY).")
                elif ev_kind == "away_resumed":
                    self._refresh_status_widgets()
                    self._log("Khuôn mặt đã quay lại ổn định -> tiếp tục điều khiển.")
                elif ev_kind == "scroll_override_exit":
                    self._toggle_scroll_mode()
                    self._refresh_status_widgets(override_active=True)
                    self._log("Chuột thật can thiệp -> tự động tắt Cuộn mượt bằng đầu.")
                elif ev_kind == "monitor_warped" and ev_val is not None:
                    self.origin_x, self.origin_y, self.screen_w, self.screen_h = ev_val.bounds
                    self.overlay.set_dpi_scale(ev_val.dpi_scale)
                    if self.mini_dock.is_visible:
                        self.mini_dock.show(ev_val.bounds)
                    self._log(f"Smart Monitor Warp -> Màn #{ev_val.index + 1} ({ev_val.width}x{ev_val.height}).")
                elif ev_kind == "override_started":
                    self.radial_menu.close()
                    self.zoom_lens.hide()
                    self._refresh_status_widgets(override_active=True)
                    self._log(f"Phát hiện chuột thật can thiệp -> tự động nhường ({float(ev_val):.1f}s).")
                elif ev_kind == "override_ended":
                    self._refresh_status_widgets(override_active=False)
                    self._log("Hết thời gian nhường chuột thật -> tiếp tục điều khiển SENSE.")
                elif ev_kind == "uipi_started":
                    self._refresh_status_widgets(override_active=res.override_active)
                    self._log("[Cảnh báo UIPI] Cửa sổ đang focus/dưới con trỏ chạy quyền Admin/uiAccess nên Windows chặn lệnh.")
                elif ev_kind == "uipi_ended":
                    self._refresh_status_widgets(override_active=res.override_active)
                elif ev_kind in ("dwell_clicked", "dwell_failed"):
                    if not self.smoother.precision_active and not self._zoom_manual_enabled:
                        self.zoom_lens.hide()
                    self._refresh_status_widgets(override_active=res.override_active)
                    self._log(f"Dwell -> {ev_val}")
                elif ev_kind in ("blink_executed", "blink_failed"):
                    if not self.smoother.precision_active and not self._zoom_manual_enabled:
                        self.zoom_lens.hide()
                    self._refresh_status_widgets(override_active=res.override_active)
                    self._log(f"Blink -> {ev_val[1]}")

            if update_labels:
                self._update_header_telemetry_labels(tel, frame_age_sec)
                if tel.face_detected:
                    l_thr = self.profile.blink.left_ear_threshold or self.profile.blink.ear_threshold
                    r_thr = self.profile.blink.right_ear_threshold or self.profile.blink.ear_threshold
                    self.lbl_ear.configure(
                        text=f"EAR Trái: {tel.left_ear:.3f} (<{l_thr:.3f}) | Phải: {tel.right_ear:.3f} (<{r_thr:.3f})"
                    )
                    if tel.pose_valid and tel.yaw_deg is not None and tel.pitch_deg is not None and tel.roll_deg is not None:
                        self.lbl_pose.configure(
                            text=(
                                f"6-DOF: Yaw {tel.yaw_deg:+5.1f}° | Pitch {tel.pitch_deg:+5.1f}° | "
                                f"Roll {tel.roll_deg:+5.1f}° | Z {tel.tz_mm:4.0f}mm"
                            )
                        )
                    else:
                        self.lbl_pose.configure(text="6-DOF: đang dùng fallback 2D (nose)")

            if not tel.face_detected:
                self.dwell_bar["value"] = 0
                if res.away_paused:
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

            if res.away_paused:
                self.dwell_bar["value"] = 0
                if res.blink_action == "toggle_pause":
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

            if res.paused:
                self.dwell_bar["value"] = 0
                self.zoom_lens.hide()
                if res.blink_action == "toggle_pause":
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

            if res.mouth_action:
                self._dispatch_high_level_action(res.mouth_action, source_tag="MouthMAR")

            if self.scroll_ctrl.active:
                if res.scroll_exit_requested or res.blink_action in ("left_click", "right_click"):
                    self._toggle_scroll_mode()
                    return
                if res.blink_action == "toggle_pause":
                    self._toggle_pause(preserve_blink_latches=True)
                    return
                cx, cy = self.controller.get_cursor_pos()
                self.overlay.update(
                    cursor_x=cx,
                    cursor_y=cy,
                    dwell_progress=0.0,
                    scroll_mode=True,
                    dry_run=self.controller.dry_run,
                    now=wall_now,
                )
                self.dwell_bar["value"] = 0
                return

            if res.blink_action == "toggle_pause":
                self._toggle_pause(preserve_blink_latches=True)
                return

            sx, sy = res.cursor_x, res.cursor_y
            rx = ((sx - self.origin_x) / max(1, self.screen_w)) * self._radar_w
            ry = ((sy - self.origin_y) / max(1, self.screen_h)) * self._radar_h
            self.radar.coords(self.radar_dot, rx - 6, ry - 6, rx + 6, ry + 6)

            dwell_prog = res.dwell_progress
            dwell_trig = res.dwell_triggered
            hc_prog = res.hot_corner_progress
            hc_label = _HOT_CORNER_LABELS.get(res.hot_corner_action, "GÓC NÓNG") if res.hot_corner_action else ""
            over_internal_ui = False

            if not res.override_active and not self.controller.is_in_grace_period(wall_now):
                if self.virtual_keyboard.is_visible and self.virtual_keyboard.contains_point(sx, sy):
                    over_internal_ui = True
                    self.mini_dock.clear_hover()
                    _, dwell_prog = self.virtual_keyboard.update_cursor(sx, sy, wall_now)
                elif self.mini_dock.is_visible and self.mini_dock.contains_point(sx, sy):
                    over_internal_ui = True
                    self.virtual_keyboard.clear_hover()
                    _, dwell_prog = self.mini_dock.update_cursor(sx, sy, wall_now)
                else:
                    self.virtual_keyboard.clear_hover()
                    self.mini_dock.clear_hover()
                    if res.hot_corner_triggered and res.hot_corner_action:
                        self._dispatch_high_level_action(
                            res.hot_corner_action, source_tag=f"HotCorner:{res.hot_corner_corner}"
                        )
                        return
            else:
                self.virtual_keyboard.clear_hover()
                self.mini_dock.clear_hover()

            self._last_dwell_prog = dwell_prog
            self.dwell_bar["value"] = int(max(dwell_prog, hc_prog) * 100)
            ring_r = 10 + (1.0 - max(dwell_prog, hc_prog)) * 14
            self.radar.coords(self.radar_ring, rx - ring_r, ry - ring_r, rx + ring_r, ry + ring_r)

            ov_x, ov_y = self.controller.get_cursor_pos() if (res.override_active or not self.controller.dry_run) else (sx, sy)
            want_zoom = (
                (self._zoom_manual_enabled or (self.smoother.precision_active and self.profile.accessibility.zoom_lens_enabled))
                and not res.override_active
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
                paused=res.paused,
                away_paused=res.away_paused,
                dictation_mode=self.voice.dictation_mode,
                dry_run=self.controller.dry_run,
                dragging=self.controller.dragging,
                precision_mode=self.smoother.precision_active,
                scroll_mode=self.scroll_ctrl.active,
                override_active=res.override_active,
                uipi_blocked=res.uipi_blocked,
                work_area_bottom=work_bottom,
                hot_corner_progress=hc_prog,
                hot_corner_label=hc_label,
                now=wall_now,
            )

            if update_labels:
                active_map = "6-DOF" if (self.profile.head_mapping.mode == "pose_6dof" and tel.pose_valid) else "2D"
                snap_lbl = describe_snap_target(res.snapped_target)
                snap_suffix = f" | Snap: {snap_lbl}" if snap_lbl else ""
                self.lbl_coords.configure(
                    text=f"Con trỏ [{active_map}]: ({int(sx)}, {int(sy)}) | Màn: {self.screen_w}x{self.screen_h}{snap_suffix}"
                )
            return

        # Nhánh UI chuyên biệt (Calibration / Radial 2.0 / Switch-Scan)
        self._apply_per_app_rules_if_needed(wall_now)
        if is_new_frame:
            self._last_frame_ts = frame_ts
            self.runtime._last_frame_ts = frame_ts
        if is_new_frame and self.profile.accessibility.wellness_enabled:
            wsnap = self.wellness.update(
                timestamp=wall_now,
                left_ear=tel.left_ear,
                right_ear=tel.right_ear,
                ear_threshold=self.profile.blink.ear_threshold,
                pitch_deg=tel.pitch_deg,
                roll_deg=tel.roll_deg,
                tz_mm=tel.tz_mm,
                face_detected=tel.face_detected,
            )
            self.runtime.wellness_tracker.record_frame(
                pitch_deg=tel.pitch_deg if tel.face_detected else None,
                quality_score=getattr(tel, "quality_score", None) if tel.face_detected else None,
                wellness_snap=wsnap,
            )
        if update_labels:
            self._update_header_telemetry_labels(tel, frame_age_sec)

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
                    self.btn_ear_calib.configure(text="Hiệu chuẩn mắt EAR", bg="#6d28d9", activebackground="#5b21b6")
                self.audio.play("away_pause")
                self._refresh_status_widgets()
                self._log(f"Không thấy khuôn mặt quá {away_limit:.1f}s -> tự tạm nghỉ (AWAY).")

            self.dwell_bar["value"] = 0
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
                    self.dwell_bar["value"] = 0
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
                self._log("Khuôn mặt đã quay lại ổn định -> tiếp tục điều khiển.")
            else:
                self.dwell.reset()
                self.dwell_bar["value"] = 0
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

        if update_labels:
            l_thr = self.profile.blink.left_ear_threshold or self.profile.blink.ear_threshold
            r_thr = self.profile.blink.right_ear_threshold or self.profile.blink.ear_threshold
            self.lbl_ear.configure(
                text=f"EAR Trái: {tel.left_ear:.3f} (<{l_thr:.3f}) | Phải: {tel.right_ear:.3f} (<{r_thr:.3f})"
            )
            if tel.pose_valid and tel.yaw_deg is not None and tel.pitch_deg is not None and tel.roll_deg is not None:
                self.lbl_pose.configure(
                    text=(
                        f"6-DOF: Yaw {tel.yaw_deg:+5.1f}° | Pitch {tel.pitch_deg:+5.1f}° | "
                        f"Roll {tel.roll_deg:+5.1f}° | Z {tel.tz_mm:4.0f}mm"
                    )
                )
            else:
                self.lbl_pose.configure(text="6-DOF: đang dùng fallback 2D (nose)")

        # Hiệu chuẩn đầu 4s
        if self._calibrating_head:
            if is_new_frame:
                self._calib_xs.append(tel.head_x)
                self._calib_ys.append(tel.head_y)
                if tel.pose_valid and tel.yaw_deg is not None and tel.pitch_deg is not None:
                    self._calib_yaws.append(tel.yaw_deg)
                    self._calib_pitches.append(tel.pitch_deg)
                    if tel.tz_mm > 150.0:
                        self._calib_tzs.append(tel.tz_mm)
                raw_x, raw_y = self.mapper.map_telemetry(tel)
                rx = ((raw_x - self.origin_x) / max(1, self.screen_w)) * self._radar_w
                ry = ((raw_y - self.origin_y) / max(1, self.screen_h)) * self._radar_h
                self.radar.coords(self.radar_dot, rx - 6, ry - 6, rx + 6, ry + 6)
            self.dwell.reset()
            self.dwell_bar["value"] = 0
            return

        # Hiệu chuẩn EAR 2 pha
        if self.ear_calibrator.active:
            if is_new_frame:
                prev_phase = self.ear_calibrator.phase
                st = self.ear_calibrator.update(tel.left_ear, tel.right_ear, frame_ts)
                if st.phase != prev_phase and st.phase == CalibrationPhase.BLINKS:
                    self.audio.play("calib_step")
                self.lbl_ear_wizard.configure(text=st.message, fg="#facc15")
                if st.phase == CalibrationPhase.COMPLETED and st.result is not None:
                    st.result.apply_to_config(self.profile.blink)
                    self.blink.reset()
                    self._save_profile_safe("ear_calibration", backup=True)
                    self.audio.play("calib_ok")
                    self.btn_ear_calib.configure(text="Hiệu chuẩn mắt EAR", bg="#6d28d9", activebackground="#5b21b6")
                    self.lbl_ear_wizard.configure(text=st.message, fg="#4ade80")
                    self._log(f"EAR -> {st.message}")
                elif st.phase == CalibrationPhase.FAILED:
                    self.audio.play("calib_fail")
                    self.btn_ear_calib.configure(text="Hiệu chuẩn mắt EAR", bg="#6d28d9", activebackground="#5b21b6")
                    self.lbl_ear_wizard.configure(text=st.message, fg="#f87171")
                    self._log(f"EAR lỗi -> {st.message}")
            self.dwell_bar["value"] = 0
            return

        # PAUSED: chỉ cho phép nhắm giữ 2 mắt để mở lại
        if self.controller.paused:
            self.dwell.reset()
            self.dwell_bar["value"] = 0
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
                self._dispatch_high_level_action(mouth_act, source_tag="MouthMAR")

        # Chế độ Cuộn mượt bằng đầu: kiểm tra Manual Override & không chạy smoother.update() để thoát không giật con trỏ
        if self.scroll_ctrl.active:
            if self.controller.poll_manual_override_only(wall_now):
                self._toggle_scroll_mode()
                self._refresh_status_widgets(override_active=True)
                self._log("Chuột thật can thiệp -> tự động tắt Cuộn mượt bằng đầu.")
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
            self.dwell_bar["value"] = 0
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
                self._log("Chuột thật can thiệp -> đóng Menu nhanh.")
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
            self.dwell_bar["value"] = 0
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
                    self._log(f"Smart Monitor Warp -> Màn #{warped.index + 1} ({warped.width}x{warped.height}).")

            if (
                self.profile.accessibility.magnetic_snap_enabled
                and not self.controller.dragging
                and not self.controller.is_manual_override_active(wall_now)
                and not self.controller.is_in_grace_period(wall_now)
                and not (self.virtual_keyboard.is_visible and self.virtual_keyboard.contains_point(sx, sy))
                and not (self.mini_dock.is_visible and self.mini_dock.contains_point(sx, sy))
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
            self._log(f"Phát hiện chuột thật can thiệp -> tự động nhường ({self.profile.safety.manual_override_sec:.1f}s).")
        elif not override_active and self._was_override_active:
            self.smoother.reset()
            self._refresh_status_widgets(override_active=False)
            self._log("Hết thời gian nhường chuột thật -> tiếp tục điều khiển SENSE.")
        self._was_override_active = override_active

        uipi_now = self.controller.uipi_blocked
        if uipi_now and not self._was_uipi_blocked:
            self.audio.play("warning")
            self._refresh_status_widgets(override_active=override_active)
            self._log("[Cảnh báo UIPI] Cửa sổ đang focus/dưới con trỏ chạy quyền Admin/uiAccess nên Windows chặn lệnh.")
        elif not uipi_now and self._was_uipi_blocked:
            self._refresh_status_widgets(override_active=override_active)
        self._was_uipi_blocked = uipi_now

        # Cập nhật mini radar
        rx = ((sx - self.origin_x) / max(1, self.screen_w)) * self._radar_w
        ry = ((sy - self.origin_y) / max(1, self.screen_h)) * self._radar_h
        self.radar.coords(self.radar_dot, rx - 6, ry - 6, rx + 6, ry + 6)

        # Kiểm tra Dwell hover trực tiếp lên Mini-Dock hoặc Bàn phím ảo nội bộ trước (không bắn OS click đè lên chúng)
        dwell_prog = 0.0
        dwell_trig = False
        hc_prog = 0.0
        hc_label = ""
        over_internal_ui = False

        if not override_active and not self.controller.is_in_grace_period(wall_now):
            if self.virtual_keyboard.is_visible and self.virtual_keyboard.contains_point(sx, sy):
                over_internal_ui = True
                self.mini_dock.clear_hover()
                self.dwell.reset()
                _, dwell_prog = self.virtual_keyboard.update_cursor(sx, sy, wall_now)
            elif self.mini_dock.is_visible and self.mini_dock.contains_point(sx, sy):
                over_internal_ui = True
                self.virtual_keyboard.clear_hover()
                self.dwell.reset()
                _, dwell_prog = self.mini_dock.update_cursor(sx, sy, wall_now)
            else:
                # Luôn xóa hover/armed khi rời khỏi Phím ảo / Mini-Dock (chống kẹt màu & kích ảo W3-07)
                self.virtual_keyboard.clear_hover()
                self.mini_dock.clear_hover()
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
                        hc_label = _HOT_CORNER_LABELS.get(hc_state.action, "GÓC NÓNG")
                        if hc_state.triggered:
                            self.dwell.reset()
                            self._dispatch_high_level_action(hc_state.action, source_tag=f"HotCorner:{hc_state.corner}")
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
                        msg = self.controller.execute_action("left_click", now=wall_now)
                        ok_act = self.controller.last_action_ok
                        if ok_act:
                            if self.smoother.precision_active:
                                self.smoother.set_precision_mode(False)
                                if not self._zoom_manual_enabled:
                                    self.zoom_lens.hide()
                            self.audio.play("drag_end" if was_drag else "click")
                        else:
                            dwell_trig = False
                            self.audio.play("warning")
                        self._refresh_status_widgets(override_active=override_active)
                        self._log(f"Dwell -> {msg}")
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
                        msg = self.controller.execute_action(blink_act, now=wall_now)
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
                        self._log(f"Blink -> {msg}")
        else:
            self.virtual_keyboard.clear_hover()
            self.mini_dock.clear_hover()
            self.dwell.reset()

        self._last_dwell_prog = dwell_prog
        self.dwell_bar["value"] = int(max(dwell_prog, hc_prog) * 100)
        ring_r = 10 + (1.0 - max(dwell_prog, hc_prog)) * 14
        self.radar.coords(self.radar_ring, rx - ring_r, ry - ring_r, rx + ring_r, ry + ring_r)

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

        if update_labels:
            active_map = "6-DOF" if (self.profile.head_mapping.mode == "pose_6dof" and tel.pose_valid) else "2D"
            self.lbl_coords.configure(
                text=f"Con trỏ [{active_map}]: ({int(sx)}, {int(sy)}) | Màn: {self.screen_w}x{self.screen_h}"
            )

    def _on_close(self) -> None:
        self._running = False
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
            lambda: self.runtime.save_wellness_session(min_duration_sec=10.0) if self.profile.accessibility.wellness_enabled else None,
            lambda: self._wizard.close() if self._wizard is not None else None,
            lambda: self._model_dialog.close() if self._model_dialog is not None else None,
            lambda: self._app_profile_dialog.close() if self._app_profile_dialog is not None else None,
            lambda: self._wellness_dialog.close() if self._wellness_dialog is not None else None,
            lambda: self.tray.stop() if self.tray is not None else None,
            self.runtime.close,
            self.radial_menu.destroy,
            self.mini_dock.destroy,
            self.virtual_keyboard.destroy,
            self.zoom_lens.destroy,
            lambda: self.voice.stop(timeout=1.5),
            lambda: self.telemetry_recorder.close() if self.telemetry_recorder is not None else None,
            self.tracker.close,
            self.audio.close,
            self.overlay.destroy,
            self.root.destroy,
        ):
            try:
                cleanup()
            except Exception:
                pass

    def run(self) -> None:
        try:
            self.tracker.start()
            if self._enable_tray and IS_WINDOWS:
                self.tray = WindowsSystemTray(
                    tooltip="SENSE v5.1 — Điều khiển không chạm",
                    on_toggle_window=lambda: self._enqueue_ui("tray_toggle_window", None),
                    on_show_window=lambda: self._enqueue_ui("tray_show_window", None),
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
                self.lbl_voice.configure(text=f"Giọng nói: {self.voice.status_message}")
            else:
                self.lbl_voice.configure(text="Giọng nói: Đã tắt trong profile")
            if self._start_in_tray and self.tray is not None and self.tray.is_running:
                self._window_visible = False
                self.root.withdraw()
            if self._show_wizard_on_start:
                self.root.after(250, self._open_onboarding_wizard)
            ov_status = (
                "Click-through Win32 sẵn sàng"
                if self.overlay.is_click_through_active()
                else ("Đã tắt" if not self.profile.overlay.enabled else "Bật (không phải Win32)")
            )
            self._log(
                f"SENSE v5.1 sẵn sàng! Overlay: {ov_status}. F8: Tạm dừng | F9 / Góc trên-trái: Menu nhanh 2.0."
            )
            self._tick()
            self.root.mainloop()
        finally:
            try:
                self.controller.release_all_inputs()
            except Exception:
                pass
            if self._running:
                self._on_close()
