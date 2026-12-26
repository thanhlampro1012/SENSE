"""Động cơ vòng lặp thời gian thực thuần Python (Tkinter-free) cho SENSE v5.1.

Tách biệt hoàn toàn luồng xử lý lõi khỏi giao diện Tkinter để:
- Kiểm thử đơn vị & tích hợp trực tiếp (tracking -> per-app profile -> smoother -> MSAA snap -> dwell/blink/safety)
  không cần mở cửa sổ GUI.
- Điều phối Multimodal Voice + MSAA Target Disambiguation ('Bấm cái này' / 'Nhấp đúp cái này' / 'Gõ vào đây').
- Ghi nhận phiên sức khỏe công thái học & chuyển đổi Hồ sơ theo Ứng dụng nhất quán giữa headless và HUD.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
import time
from typing import Any, Callable, List, Optional, Tuple

from .app_profiles import AppProfileMatcher, EffectiveAppProfile, blink_cooldown_for_mode
from .calibration import EarAutoCalibrator
from .config import SenseProfile
from .filters import CursorSmoother2D
from .gestures import (
    BlinkGestureDetector,
    DwellClickDetector,
    HeadPoseMapper,
    HotCornerDetector,
    MouthGestureDetector,
    ProportionalScrollController,
)
from .os_controller import (
    MonitorInfo,
    SafeOSController,
    SmartMonitorWarper,
    get_foreground_app_info,
    get_foreground_window_title,
)
from .target_snap import MagneticSnapController, SnapTarget, TargetProvider, describe_snap_target
from .vision_tracker import FaceTelemetry
from .wellness import ErgonomicWellnessMonitor, WellnessSnapshot
from .wellness_log import WellnessLogStore, WellnessSessionRecord, WellnessSessionTracker


@dataclass(frozen=True)
class MultimodalTargetResult:
    """Kết quả thực thi khẩu lệnh đa phương thức gắn với mục tiêu MSAA đang hút."""

    action: str
    executed_ok: bool
    used_snap_target: bool
    target: Optional[SnapTarget]
    target_label: str
    cursor_xy: Tuple[float, float]
    enable_dictation: bool
    typed_text: str
    message: str


@dataclass
class RuntimeTickResult:
    """Kết quả một bước xử lý khung hình thuần Python (để HUD render hoặc test headless kiểm chứng)."""

    is_new_frame: bool
    frame_age_sec: float
    face_detected: bool
    away_paused: bool
    paused: bool
    override_active: bool
    uipi_blocked: bool
    cursor_x: float
    cursor_y: float
    snapped_target: Optional[SnapTarget] = None
    dwell_progress: float = 0.0
    dwell_triggered: bool = False
    hot_corner_progress: float = 0.0
    hot_corner_action: str = ""
    hot_corner_corner: str = ""
    hot_corner_triggered: bool = False
    blink_action: Optional[str] = None
    mouth_action: Optional[str] = None
    scroll_notches: int = 0
    scroll_exit_requested: bool = False
    warped_monitor: Optional[MonitorInfo] = None
    wellness_snapshot: Optional[WellnessSnapshot] = None
    active_app_profile: Optional[EffectiveAppProfile] = None
    events: List[Tuple[str, Any]] = field(default_factory=list)


class SenseRuntimeController:
    """Bộ điều phối lõi Tkinter-free cho toàn bộ vòng lặp tracking -> gesture -> snap -> safety."""

    def __init__(
        self,
        profile: SenseProfile,
        controller: SafeOSController,
        *,
        target_provider: Optional[TargetProvider] = None,
        foreground_app_provider: Optional[Callable[[], Tuple[str, str]]] = None,
        wellness_store: Optional[WellnessLogStore] = None,
    ) -> None:
        self.profile = profile.validate()
        self.controller = controller
        self._fg_provider = foreground_app_provider

        monitors = controller.get_monitors()
        self.monitor_warper = SmartMonitorWarper(
            monitors=monitors,
            hold_sec=self.profile.head_mapping.monitor_warp_hold_sec,
        )
        ox, oy, screen_w, screen_h = self.resolve_active_bounds()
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
        self.blink = BlinkGestureDetector(copy.deepcopy(self.profile.blink))
        self.dwell = DwellClickDetector(copy.deepcopy(self.profile.dwell))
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
        self.wellness_tracker = WellnessSessionTracker()
        self.wellness_store = wellness_store or WellnessLogStore()
        self.ear_calibrator = EarAutoCalibrator()
        self.target_snap = MagneticSnapController(
            enabled=self.profile.accessibility.magnetic_snap_enabled,
            strength=self.profile.accessibility.magnetic_snap_strength,
            max_radius_px=self.profile.accessibility.magnetic_snap_radius_px,
            provider=target_provider,
        )
        self.app_matcher = AppProfileMatcher(use_builtin_defaults=True)

        # Trạng thái nội bộ
        self._last_frame_ts: Optional[float] = None
        self._had_face: bool = False
        self._no_face_since: Optional[float] = None
        self._face_back_since: Optional[float] = None
        self.away_paused: bool = False
        self._was_override_active: bool = False
        self._was_uipi_blocked: bool = False
        self._was_break_due: bool = False
        self._last_dwell_prog: float = 0.0
        self.last_cursor_xy: Tuple[float, float] = (ox + screen_w * 0.5, oy + screen_h * 0.5)
        self.last_snapped_target: Optional[SnapTarget] = None

        # Baseline để Per-App Profile không ghi đè vĩnh viễn thông số người dùng
        self.base_dwell_hold_sec: float = float(self.profile.dwell.hold_sec)
        self.base_dwell_enabled: bool = bool(self.profile.dwell.enabled)
        self.base_sniper_scale: float = float(self.profile.filter.sniper_speed_scale)
        self.base_blink_cooldown_sec: float = float(self.profile.blink.cooldown_sec)
        self._last_app_rule_check_ts: float = -1e9
        self.active_app_profile: EffectiveAppProfile = self.app_matcher.resolve(
            "",
            "",
            custom_rules=self.profile.accessibility.per_app_rules,
            base_dwell_hold_sec=self.base_dwell_hold_sec,
            base_dwell_enabled=self.base_dwell_enabled,
            base_sniper_scale=self.base_sniper_scale,
            enabled=self.profile.accessibility.per_app_rules_enabled,
        )
        self.active_blink_mode: str = self.active_app_profile.blink_mode
        self.active_sniper_scale: float = float(self.active_app_profile.sniper_speed_scale)
        self.active_radial_page_override: Optional[str] = None

    def resolve_active_bounds(self) -> Tuple[int, int, int, int]:
        if not self.profile.head_mapping.use_virtual_screen:
            mon = self.monitor_warper.active_monitor
            if mon is not None:
                return mon.bounds
        return self.controller.get_screen_bounds()

    def update_bounds(self, ox: int, oy: int, w: int, h: int) -> None:
        self.origin_x, self.origin_y, self.screen_w, self.screen_h = int(ox), int(oy), int(w), int(h)
        self.mapper.update_screen_bounds(self.screen_w, self.screen_h, origin_x=self.origin_x, origin_y=self.origin_y)
        self.smoother.set_screen_bounds(self.origin_x, self.origin_y, self.screen_w, self.screen_h)

    def sync_baselines_from_profile(self) -> None:
        self.base_dwell_hold_sec = float(self.profile.dwell.hold_sec)
        self.base_dwell_enabled = bool(self.profile.dwell.enabled)
        self.base_sniper_scale = float(self.profile.filter.sniper_speed_scale)
        self.base_blink_cooldown_sec = float(self.profile.blink.cooldown_sec)
        self.blink.cfg = copy.deepcopy(self.profile.blink)
        self.dwell.cfg = copy.deepcopy(self.profile.dwell)
        self._apply_effective_app_profile(self.active_app_profile)

    def apply_per_app_profile(
        self,
        wall_now: float,
        *,
        foreground_app: Optional[Tuple[str, str]] = None,
        force: bool = False,
    ) -> EffectiveAppProfile:
        """Cập nhật cấu hình theo ứng dụng foreground (tối đa 1 lần/giây trừ khi ``force=True``)."""
        if not force and (wall_now - self._last_app_rule_check_ts) < 1.0:
            return self.active_app_profile
        self._last_app_rule_check_ts = wall_now

        if not self.profile.accessibility.per_app_rules_enabled:
            eff = self.app_matcher.resolve(
                "",
                "",
                base_dwell_hold_sec=self.base_dwell_hold_sec,
                base_dwell_enabled=self.base_dwell_enabled,
                base_sniper_scale=self.base_sniper_scale,
                enabled=False,
            )
            self._apply_effective_app_profile(eff)
            return eff

        if foreground_app is not None:
            proc_name, win_title = foreground_app
        elif self._fg_provider is not None:
            proc_name, win_title = self._fg_provider()
        else:
            proc_name, _cat = get_foreground_app_info()
            win_title = get_foreground_window_title()

        eff = self.app_matcher.resolve(
            proc_name,
            win_title,
            custom_rules=self.profile.accessibility.per_app_rules,
            base_dwell_hold_sec=self.base_dwell_hold_sec,
            base_dwell_enabled=self.base_dwell_enabled,
            base_sniper_scale=self.base_sniper_scale,
            enabled=True,
        )
        self._apply_effective_app_profile(eff)
        return eff

    def _apply_effective_app_profile(self, eff: EffectiveAppProfile) -> None:
        self.active_app_profile = eff
        self.mapper.set_sensitivity_scale(eff.sensitivity_scale)
        self.dwell.cfg.hold_sec = eff.dwell_hold_sec
        self.dwell.cfg.enabled = eff.dwell_enabled
        self.active_sniper_scale = float(eff.sniper_speed_scale)
        if self.smoother.precision_active:
            self.smoother.set_precision_mode(True, speed_scale=self.active_sniper_scale)
        self.active_blink_mode = eff.blink_mode
        self.blink.cfg.cooldown_sec = blink_cooldown_for_mode(self.base_blink_cooldown_sec, eff.blink_mode)
        self.active_radial_page_override = eff.radial_page if eff.radial_page != "general" else None

    def execute_multimodal_voice_target(
        self,
        action: str,
        payload: str = "",
        *,
        now: Optional[float] = None,
    ) -> MultimodalTargetResult:
        """Kết hợp khẩu lệnh tiếng Việt ngắn với mục tiêu MSAA đang hút ('Bấm cái này' / 'Nhấp đúp cái này' / 'Gõ vào đây')."""
        ts = time.perf_counter() if now is None else float(now)
        cx, cy = self.last_cursor_xy
        target = self.last_snapped_target or self.target_snap.current_target
        if target is None and self.profile.accessibility.magnetic_snap_enabled:
            try:
                target = self.target_snap.provider.target_at(cx, cy)
            except Exception:
                target = None

        used_snap = target is not None
        if target is not None:
            tx, ty = float(target.center_x), float(target.center_y)
            tx = max(float(self.origin_x), min(float(self.origin_x + self.screen_w - 1), tx))
            ty = max(float(self.origin_y), min(float(self.origin_y + self.screen_h - 1), ty))
            self.controller.move(tx, ty, now=ts)
            self.last_cursor_xy = (tx, ty)
            self.smoother.reset()
            label = describe_snap_target(target)
        else:
            tx, ty = cx, cy
            label = "vị trí con trỏ"

        if action == "target_double_click":
            msg = self.controller.execute_action("double_click", now=ts)
            ok = self.controller.last_action_ok
            self.dwell.reset()
            self.wellness_tracker.record_voice_action(is_dictation=False)
            detail = (
                f"Nhấp đúp đa phương thức vào {label} ({int(tx)}, {int(ty)}) -> {msg}"
                if used_snap
                else f"Chưa khóa control MSAA -> nhấp đúp tại ({int(tx)}, {int(ty)}): {msg}"
            )
            return MultimodalTargetResult(
                action=action,
                executed_ok=ok,
                used_snap_target=used_snap,
                target=target,
                target_label=label,
                cursor_xy=(tx, ty),
                enable_dictation=False,
                typed_text="",
                message=detail,
            )

        if action == "target_focus_dictate":
            click_msg = self.controller.execute_action("left_click", now=ts)
            ok = self.controller.last_action_ok
            self.dwell.reset()
            clean_text = str(payload or "").strip()
            if ok and clean_text:
                type_msg = self.controller.execute_action("type_text", clean_text, now=ts)
                ok = ok and self.controller.last_action_ok
                self.wellness_tracker.record_voice_action(is_dictation=True)
                detail = f"Đã focus {label} ({int(tx)}, {int(ty)}) và gõ '{clean_text}' -> {type_msg}"
                return MultimodalTargetResult(
                    action=action,
                    executed_ok=ok,
                    used_snap_target=used_snap,
                    target=target,
                    target_label=label,
                    cursor_xy=(tx, ty),
                    enable_dictation=False,
                    typed_text=clean_text,
                    message=detail,
                )
            self.wellness_tracker.record_voice_action(is_dictation=False)
            detail = (
                f"Đã focus {label} ({int(tx)}, {int(ty)}) & bật chế độ Đọc chính tả -> {click_msg}"
                if ok
                else f"Không focus được {label}: {click_msg}"
            )
            return MultimodalTargetResult(
                action=action,
                executed_ok=ok,
                used_snap_target=used_snap,
                target=target,
                target_label=label,
                cursor_xy=(tx, ty),
                enable_dictation=bool(ok),
                typed_text="",
                message=detail,
            )

        # Mặc định: target_click ("Bấm cái này")
        msg = self.controller.execute_action("left_click", now=ts)
        ok = self.controller.last_action_ok
        self.dwell.reset()
        self.wellness_tracker.record_voice_action(is_dictation=False)
        detail = (
            f"Bấm đa phương thức vào {label} ({int(tx)}, {int(ty)}) -> {msg}"
            if used_snap
            else f"Chưa khóa control MSAA -> bấm tại ({int(tx)}, {int(ty)}): {msg}"
        )
        return MultimodalTargetResult(
            action="target_click",
            executed_ok=ok,
            used_snap_target=used_snap,
            target=target,
            target_label=label,
            cursor_xy=(tx, ty),
            enable_dictation=False,
            typed_text="",
            message=detail,
        )

    def step(
        self,
        tel: FaceTelemetry,
        wall_now: float,
        *,
        over_internal_ui: bool = False,
        is_over_internal_ui: Optional[Callable[[float, float], bool]] = None,
        freeze_cursor: bool = False,
        foreground_app: Optional[Tuple[str, str]] = None,
        execute_os_actions: bool = True,
    ) -> RuntimeTickResult:
        """Thực thi 1 nhịp cốt lõi (tracking -> per-app -> wellness -> away/safety -> map/smooth/snap -> dwell/blink)."""
        events: List[Tuple[str, Any]] = []
        app_prof = self.apply_per_app_profile(wall_now, foreground_app=foreground_app)

        frame_ts = float(tel.timestamp)
        is_new_frame = (self._last_frame_ts is None) or (frame_ts > self._last_frame_ts)
        if is_new_frame:
            self._last_frame_ts = frame_ts
        frame_age_sec = max(0.0, wall_now - frame_ts)

        wsnap: Optional[WellnessSnapshot] = self.wellness.snapshot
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
            self.wellness_tracker.record_frame(
                pitch_deg=tel.pitch_deg if tel.face_detected else None,
                quality_score=getattr(tel, "quality_score", None) if tel.face_detected else None,
                wellness_snap=wsnap,
            )
            if wsnap.break_due and not self._was_break_due:
                events.append(("audio", "wellness"))
                events.append(("log", "Nhắc sức khỏe 20-20-20: hãy nhìn xa 6m trong 20 giây để giảm mỏi mắt!"))
            self._was_break_due = wsnap.break_due

        # 1. Không thấy khuôn mặt -> giải phóng chuột & theo dõi Away Auto-Pause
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
                self.last_snapped_target = None
                self._had_face = False
                events.append(("face_lost", None))

            away_limit = float(self.profile.safety.away_pause_sec)
            if (
                away_limit > 0.0
                and not self.away_paused
                and not self.controller.paused
                and (wall_now - self._no_face_since) >= away_limit
            ):
                self.away_paused = True
                events.append(("audio", "away_pause"))
                events.append(("away_entered", away_limit))

            return RuntimeTickResult(
                is_new_frame=is_new_frame,
                frame_age_sec=frame_age_sec,
                face_detected=False,
                away_paused=self.away_paused,
                paused=self.controller.paused,
                override_active=self.controller.is_manual_override_active(wall_now),
                uipi_blocked=self.controller.uipi_blocked,
                cursor_x=self.last_cursor_xy[0],
                cursor_y=self.last_cursor_xy[1],
                wellness_snapshot=wsnap,
                active_app_profile=app_prof,
                events=events,
            )

        # 2. Khuôn mặt quay lại sau Away Auto-Pause
        self._no_face_since = None
        if self.away_paused:
            if self.profile.safety.away_auto_resume:
                if self._face_back_since is None:
                    self._face_back_since = wall_now
                if (wall_now - self._face_back_since) < 0.55:
                    self.dwell.reset()
                    return RuntimeTickResult(
                        is_new_frame=is_new_frame,
                        frame_age_sec=frame_age_sec,
                        face_detected=True,
                        away_paused=True,
                        paused=self.controller.paused,
                        override_active=False,
                        uipi_blocked=self.controller.uipi_blocked,
                        cursor_x=self.last_cursor_xy[0],
                        cursor_y=self.last_cursor_xy[1],
                        wellness_snapshot=wsnap,
                        active_app_profile=app_prof,
                        events=events,
                    )
                self.away_paused = False
                self._face_back_since = None
                self.smoother.reset()
                self.dwell.reset()
                self.blink.reset()
                events.append(("audio", "resume"))
                events.append(("away_resumed", None))
            else:
                self.dwell.reset()
                b_act = None
                if is_new_frame:
                    b_act = self.blink.update(
                        tel.left_ear, tel.right_ear, frame_ts, pitch_deg=tel.pitch_deg, yaw_deg=tel.yaw_deg
                    )
                return RuntimeTickResult(
                    is_new_frame=is_new_frame,
                    frame_age_sec=frame_age_sec,
                    face_detected=True,
                    away_paused=True,
                    paused=self.controller.paused,
                    override_active=False,
                    uipi_blocked=self.controller.uipi_blocked,
                    cursor_x=self.last_cursor_xy[0],
                    cursor_y=self.last_cursor_xy[1],
                    blink_action=b_act,
                    wellness_snapshot=wsnap,
                    active_app_profile=app_prof,
                    events=events,
                )

        self._had_face = True

        # 3. Đang PAUSED: chỉ lắng nghe nhắm giữ 2 mắt để mở lại
        if self.controller.paused:
            self.dwell.reset()
            self.last_snapped_target = None
            b_act = None
            if is_new_frame:
                b_act = self.blink.update(
                    tel.left_ear, tel.right_ear, frame_ts, pitch_deg=tel.pitch_deg, yaw_deg=tel.yaw_deg
                )
            return RuntimeTickResult(
                is_new_frame=is_new_frame,
                frame_age_sec=frame_age_sec,
                face_detected=True,
                away_paused=False,
                paused=True,
                override_active=False,
                uipi_blocked=self.controller.uipi_blocked,
                cursor_x=self.last_cursor_xy[0],
                cursor_y=self.last_cursor_xy[1],
                blink_action=b_act,
                wellness_snapshot=wsnap,
                active_app_profile=app_prof,
                events=events,
            )

        # 4. Cử chỉ há miệng chuyển chế độ cuộn
        mouth_act: Optional[str] = None
        if is_new_frame and self.profile.head_mapping.mouth_scroll_toggle_enabled:
            mouth_act = self.mouth_gesture.update(tel.mouth_mar, frame_ts, enabled=True)

        # 5. Chế độ Cuộn mượt bằng đầu
        if self.scroll_ctrl.active:
            if self.controller.poll_manual_override_only(wall_now):
                return RuntimeTickResult(
                    is_new_frame=is_new_frame,
                    frame_age_sec=frame_age_sec,
                    face_detected=True,
                    away_paused=False,
                    paused=False,
                    override_active=True,
                    uipi_blocked=self.controller.uipi_blocked,
                    cursor_x=self.last_cursor_xy[0],
                    cursor_y=self.last_cursor_xy[1],
                    scroll_exit_requested=True,
                    wellness_snapshot=wsnap,
                    active_app_profile=app_prof,
                    events=[("scroll_override_exit", None)],
                )
            notches = 0
            exit_req = False
            b_act = None
            if is_new_frame:
                notches, exit_req = self.scroll_ctrl.update_with_exit(
                    tel.pitch_deg, frame_ts, yaw_deg=tel.yaw_deg, head_y=tel.head_y
                )
                if notches != 0 and not exit_req and execute_os_actions:
                    self.controller.execute_action("scroll_steps", str(notches), now=wall_now)
                b_act = self.blink.update(
                    tel.left_ear, tel.right_ear, frame_ts, pitch_deg=tel.pitch_deg, yaw_deg=tel.yaw_deg
                )
            return RuntimeTickResult(
                is_new_frame=is_new_frame,
                frame_age_sec=frame_age_sec,
                face_detected=True,
                away_paused=False,
                paused=False,
                override_active=False,
                uipi_blocked=self.controller.uipi_blocked,
                cursor_x=self.last_cursor_xy[0],
                cursor_y=self.last_cursor_xy[1],
                blink_action=b_act,
                mouth_action=mouth_act,
                scroll_notches=notches,
                scroll_exit_requested=exit_req,
                wellness_snapshot=wsnap,
                active_app_profile=app_prof,
                events=events,
            )

        # 6. Ánh xạ 6-DOF + Làm mượt 1-Euro (chỉ chạy khi is_new_frame=True)
        if is_new_frame:
            pause_recenter = self.smoother.precision_active or self.controller.dragging or self._last_dwell_prog > 0.15
            raw_x, raw_y = self.mapper.map_telemetry(tel, pause_auto_recenter=pause_recenter)
            sx, sy = self.smoother.update(raw_x, raw_y, frame_ts)
            self.last_cursor_xy = (sx, sy)
        else:
            sx, sy = self.last_cursor_xy

        warped_mon: Optional[MonitorInfo] = None
        snapped_target: Optional[SnapTarget] = None

        if not freeze_cursor:
            if (
                not self.profile.head_mapping.use_virtual_screen
                and self.profile.head_mapping.monitor_warp_enabled
                and len(self.monitor_warper.monitors) > 1
            ):
                warped = self.monitor_warper.update(sx, sy, wall_now, enabled=True)
                if warped is not None:
                    warped_mon = warped
                    self.update_bounds(*warped.bounds)
                    self.smoother.reset()
                    sx = self.origin_x + self.screen_w * 0.5
                    sy = self.origin_y + self.screen_h * 0.5
                    self.last_cursor_xy = (sx, sy)
                    events.append(("audio", "monitor_warp"))
                    events.append(("monitor_warped", warped))

            if is_over_internal_ui is not None:
                try:
                    over_internal_ui = bool(over_internal_ui or is_over_internal_ui(sx, sy))
                except Exception:
                    pass

            if (
                self.profile.accessibility.magnetic_snap_enabled
                and not self.controller.dragging
                and not self.controller.is_manual_override_active(wall_now)
                and not self.controller.is_in_grace_period(wall_now)
                and not over_internal_ui
            ):
                sx, sy, snapped_target = self.target_snap.apply(sx, sy, wall_now)
                sx = max(float(self.origin_x), min(float(self.origin_x + self.screen_w - 1), sx))
                sy = max(float(self.origin_y), min(float(self.origin_y + self.screen_h - 1), sy))
                self.last_cursor_xy = (sx, sy)

            self.last_snapped_target = snapped_target
            if execute_os_actions:
                self.controller.move(sx, sy, now=wall_now)
        else:
            if is_over_internal_ui is not None:
                try:
                    over_internal_ui = bool(over_internal_ui or is_over_internal_ui(sx, sy))
                except Exception:
                    pass
            snapped_target = self.last_snapped_target

        # 7. Trạng thái an toàn: Manual Override & UIPI
        override_active = self.controller.is_manual_override_active(wall_now)
        if override_active and not self._was_override_active:
            self.dwell.reset()
            self.blink.reset()
            events.append(("override_started", self.profile.safety.manual_override_sec))
        elif not override_active and self._was_override_active:
            self.smoother.reset()
            events.append(("override_ended", None))
        self._was_override_active = override_active

        uipi_now = self.controller.uipi_blocked
        if uipi_now and not self._was_uipi_blocked:
            events.append(("audio", "warning"))
            events.append(("uipi_started", None))
        elif not uipi_now and self._was_uipi_blocked:
            events.append(("uipi_ended", None))
        self._was_uipi_blocked = uipi_now

        # 8. Góc nóng, Dwell & Blink
        dwell_prog = 0.0
        dwell_trig = False
        hc_prog = 0.0
        hc_action = ""
        hc_corner = ""
        hc_trig = False
        blink_act: Optional[str] = None

        if not override_active and not self.controller.is_in_grace_period(wall_now):
            if not over_internal_ui:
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
                        hc_action = hc_state.action
                        hc_corner = hc_state.corner
                        hc_trig = hc_state.triggered
                        if hc_trig:
                            self.dwell.reset()

                if not hc_trig and hc_prog <= 0.02:
                    dwell_state = self.dwell.update(
                        sx,
                        sy,
                        wall_now,
                        is_dragging=self.controller.dragging,
                        frame_age_sec=frame_age_sec,
                    )
                    dwell_prog = dwell_state.progress
                    dwell_trig = dwell_state.triggered
                    if dwell_trig and execute_os_actions:
                        was_drag = self.controller.dragging
                        msg = self.controller.execute_action("left_click", now=wall_now)
                        ok_act = self.controller.last_action_ok
                        if ok_act:
                            self.wellness_tracker.record_dwell_click()
                            if self.smoother.precision_active:
                                self.smoother.set_precision_mode(False)
                            events.append(("audio", "drag_end" if was_drag else "click"))
                            events.append(("dwell_clicked", msg))
                        else:
                            dwell_trig = False
                            events.append(("audio", "warning"))
                            events.append(("dwell_failed", msg))
                elif not hc_trig:
                    self.dwell.reset()

            if is_new_frame and self.active_blink_mode != "off":
                raw_blink = self.blink.update(
                    tel.left_ear, tel.right_ear, frame_ts, pitch_deg=tel.pitch_deg, yaw_deg=tel.yaw_deg
                )
                if raw_blink:
                    blink_act = raw_blink
                    if raw_blink != "toggle_pause" and not over_internal_ui and execute_os_actions:
                        was_drag = self.controller.dragging
                        msg = self.controller.execute_action(raw_blink, now=wall_now)
                        self.dwell.reset()
                        if self.controller.last_action_ok:
                            if self.smoother.precision_active:
                                self.smoother.set_precision_mode(False)
                            if was_drag and raw_blink == "left_click":
                                events.append(("audio", "drag_end"))
                            else:
                                events.append(("audio", "right_click" if raw_blink == "right_click" else "click"))
                            events.append(("blink_executed", (raw_blink, msg)))
                        else:
                            events.append(("audio", "warning"))
                            events.append(("blink_failed", (raw_blink, msg)))
        else:
            self.dwell.reset()

        self._last_dwell_prog = dwell_prog
        return RuntimeTickResult(
            is_new_frame=is_new_frame,
            frame_age_sec=frame_age_sec,
            face_detected=True,
            away_paused=self.away_paused,
            paused=self.controller.paused,
            override_active=override_active,
            uipi_blocked=uipi_now,
            cursor_x=sx,
            cursor_y=sy,
            snapped_target=snapped_target,
            dwell_progress=dwell_prog,
            dwell_triggered=dwell_trig,
            hot_corner_progress=hc_prog,
            hot_corner_action=hc_action,
            hot_corner_corner=hc_corner,
            hot_corner_triggered=hc_trig,
            blink_action=blink_act,
            mouth_action=mouth_act,
            warped_monitor=warped_mon,
            wellness_snapshot=wsnap,
            active_app_profile=app_prof,
            events=events,
        )

    def save_wellness_session(self, *, min_duration_sec: float = 10.0) -> Optional[WellnessSessionRecord]:
        """Lưu tóm tắt phiên hiện tại vào nhật ký công thái học cục bộ nếu đủ thời lượng."""
        snap = self.wellness.snapshot
        if snap.session_duration_sec < max(0.0, float(min_duration_sec)):
            return None
        rec = self.wellness_tracker.build_record(snap)
        try:
            self.wellness_store.append_record(rec)
        except OSError:
            return None
        return rec

    def close(self) -> None:
        self.target_snap.close()
