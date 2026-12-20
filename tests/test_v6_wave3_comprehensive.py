"""Bộ kiểm thử toàn diện Wave 3 (v4.0): xác minh triệt để mọi bug P0-P2 đã fix & mọi tính năng mới Nhánh A + B."""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
import queue
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
import types
import unittest

import numpy as np

from sense.audio_feedback import AudioFeedbackPlayer, EARCON_PATTERNS, synthesize_earcon_wav
from sense.calibration import CalibrationPhase, EarAutoCalibrator
from sense.config import (
    BlinkConfig,
    DwellConfig,
    HeadMappingConfig,
    OverlayConfig,
    SenseProfile,
    VoiceConfig,
    apply_profile_preset,
    packaged_default_profile_path,
    restore_profile_backup,
    save_profile_backup,
)
from sense.filters import CursorSmoother2D
from sense.fitts_benchmark import (
    FittsTrial,
    anonymize_trials,
    compare_fitts_conditions,
    compute_fitts_regression,
    compute_mackenzie_trajectory_metrics,
    detect_and_filter_outliers,
    fit_power_law_of_practice,
    friedman_test_within_subjects,
    generate_fitts_html_report,
    generate_fitts_json_bundle,
    generate_reproducibility_manifest,
    load_fitts_csv,
    paired_t_test,
    save_fitts_csv,
    wilcoxon_signed_rank_test,
)
from sense.gestures import (
    BlinkGestureDetector,
    DwellClickDetector,
    HeadPoseMapper,
    HotCornerDetector,
    MouthGestureDetector,
    ProportionalScrollController,
    compute_mar,
)
from sense.head_pose import (
    HeadPoseEstimator6DOF,
    MODEL_POINTS_10_3D_MM,
    build_camera_matrix,
    compute_mar_landmark_weights,
    matrix_to_rodrigues,
    project_points_3d,
    rotation_matrix_from_euler,
)
from sense.mini_dock import FloatingMiniDock
from sense.os_controller import (
    DryRunBackend,
    MonitorInfo,
    SafeOSController,
    SmartMonitorWarper,
    clamp_point_to_monitors,
    classify_process_category,
    find_monitor_for_point,
)
from sense.overlay import compute_overlay_render_spec
from sense.radial_menu import RadialQuickMenu
from sense.survey import (
    SurveyResponse,
    compute_nasa_tlx,
    compute_sus_score,
    load_survey_csv,
    save_survey_csv,
)
from sense.virtual_keyboard import AssistiveVirtualKeyboard
from sense.vision_tracker import (
    FaceTelemetry,
    WebcamFaceTracker,
    extract_telemetry_from_landmarks,
)
from sense.voice_engine import (
    DictationPostProcessor,
    EnergyVADSegmenter,
    FasterWhisperOfflineBackend,
    VoiceCommandRouter,
    VoiceListener,
    VoskOfflineBackend,
    apply_vietnamese_itn,
    canonicalize_vietnamese_tone,
    filter_whisper_hallucination,
    resample_pcm_to_16k,
)
from sense.wellness import ErgonomicWellnessMonitor
from sense.zoom_lens import (
    compute_zoom_lens_geometry,
    rgb_array_to_ppm_bytes,
    zoom_rgb_nearest,
)


class _Lm:
    def __init__(self, x: float, y: float) -> None:
        self.x = x
        self.y = y


class TestWave3CoreVisionFiltersAndConfig(unittest.TestCase):
    def test_mar_overflow_clamped_and_analytical_huber_pnp_continuous(self) -> None:
        # Không bao giờ văng OverflowError dù mouth_mar cực lớn (80, 1000, inf)
        for bad_mar in (60.0, 500.0, float("inf"), float("nan"), -5.0):
            w6 = compute_mar_landmark_weights(6, bad_mar)
            w10 = compute_mar_landmark_weights(10, bad_mar)
            self.assertEqual(len(w6), 6)
            self.assertEqual(len(w10), 10)
            self.assertTrue(np.all(np.isfinite(w6)))
            self.assertTrue(np.all(np.isfinite(w10)))

        # compute_mar kẹp trần <= 3.0 khi horiz gần 0
        self.assertLessEqual(compute_mar([(0.0, 0.0), (1e-4, 0.0), (0.0, 0.0), (0.0, 50.0)]), 3.0)

        # Kiểm chứng độ chính xác Analytical 2N×6 Huber-IRLS trên 10 điểm hộp sọ cứng
        cam = build_camera_matrix(640, 480)
        R_gt = rotation_matrix_from_euler(14.0, -9.0, 4.0)
        r_gt = matrix_to_rodrigues(R_gt)
        t_gt = np.array([15.0, -10.0, 580.0], dtype=np.float64)
        pts2 = project_points_3d(MODEL_POINTS_10_3D_MM, r_gt, t_gt, cam)
        est = HeadPoseEstimator6DOF(prefer_cv2=False)

        t0 = time.perf_counter()
        p_a = est.estimate(pts2, 640, 480, mouth_mar=0.33)
        p_b = est.estimate(pts2, 640, 480, mouth_mar=0.37)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0

        self.assertTrue(p_a.valid and p_b.valid)
        self.assertAlmostEqual(p_a.yaw_deg, 14.0, delta=0.5)
        self.assertAlmostEqual(p_a.pitch_deg, -9.0, delta=0.5)
        # Không nhảy bậc tại MAR=0.35
        self.assertLess(abs(p_a.pitch_deg - p_b.pitch_deg), 0.3)
        self.assertEqual(p_b.solver, "numpy-lm-talking-guard")
        self.assertLess(elapsed_ms, 80.0)

    def test_iris_blink_freeze_neutral_calibration_and_auto_recenter(self) -> None:
        cfg = HeadMappingConfig(
            mode="pose_6dof",
            iris_fine_enabled=True,
            iris_fine_gain_px=36.0,
            auto_recenter_enabled=True,
            auto_recenter_rate=0.05,
        )
        mapper = HeadPoseMapper(cfg, 1920, 1080)
        # Định tâm với webcam đỉnh laptop có bias iris_y = +0.4
        mapper.recenter_pose(0.0, 0.0, tz_mm=600.0, iris_x=0.0, iris_y=0.4)
        self.assertAlmostEqual(cfg.neutral_iris_y, 0.4, places=3)

        # Liếc nhẹ sang phải (iris_x = +0.8), đầu đứng yên -> con trỏ dịch sang phải ~29px
        x_aim, y_aim = 0.0, 0.0
        for i in range(15):
            tel = FaceTelemetry(
                timestamp=1.0 + i * 0.033,
                head_x=0.5, head_y=0.5, left_ear=0.30, right_ear=0.30, mouth_mar=0.08,
                face_detected=True, source="test", yaw_deg=0.0, pitch_deg=0.0, roll_deg=0.0,
                tz_mm=600.0, pose_valid=True, iris_offset_x=0.8, iris_offset_y=0.4,
            )
            x_aim, y_aim = mapper.map_telemetry(tel)
        self.assertGreater(x_aim, 960.0 + 18.0)
        # Do đã trừ neutral_iris_y=0.4 nên y không bị kéo xuống
        self.assertAlmostEqual(y_aim, 539.5, delta=3.0)

        # Ngay lúc nháy mắt click (iris_offset_x=None) -> Blink-Freeze giữ nguyên tọa độ, KHÔNG giật về 960!
        tel_blink = FaceTelemetry(
            timestamp=2.0,
            head_x=0.5, head_y=0.5, left_ear=0.12, right_ear=0.30, mouth_mar=0.08,
            face_detected=True, source="test", yaw_deg=0.0, pitch_deg=0.0, roll_deg=0.0,
            tz_mm=600.0, pose_valid=True, iris_offset_x=None, iris_offset_y=None,
        )
        x_blink, _ = mapper.map_telemetry(tel_blink)
        self.assertAlmostEqual(x_blink, x_aim, delta=1.5)

        # Smart Auto-Recenter: giữ đầu lệch nhẹ +4° ổn định trong 2s -> yaw_offset_deg dịch nhẹ theo
        init_off = cfg.yaw_offset_deg
        for i in range(60):
            tel_slouch = FaceTelemetry(
                timestamp=3.0 + i * 0.033,
                head_x=0.5, head_y=0.5, left_ear=0.30, right_ear=0.30, mouth_mar=0.08,
                face_detected=True, source="test", yaw_deg=4.0, pitch_deg=0.0, roll_deg=0.0,
                tz_mm=600.0, pose_valid=True, iris_offset_x=0.0, iris_offset_y=0.4,
            )
            mapper.map_telemetry(tel_slouch)
        self.assertGreater(cfg.yaw_offset_deg, init_off + 0.1)

    def test_sniper_smooth_exit_spike_gate_backlight_and_phantom_dwell_fix(self) -> None:
        sm = CursorSmoother2D(deadzone_px=0.0, max_spike_px=200.0)
        sm.set_screen_bounds(0, 0, 1920, 1080)
        sm.update(500.0, 500.0, 1.0)
        sm.set_precision_mode(True, speed_scale=0.3)
        x_in, _ = sm.update(800.0, 500.0, 1.033)
        self.assertLess(x_in, 650.0)

        # Tắt Ngắm tinh -> xả mượt không teleport lập tức 200+ px trong 1 frame
        sm.set_precision_mode(False)
        x_after1, _ = sm.update(800.0, 500.0, 1.066)
        self.assertLess(abs(x_after1 - x_in), 95.0)

        # Spike Gate ngược sáng kéo dài >0.4s bắn 2 phía đối diện -> KHÔNG vượt rào qua max_dt_sec
        sm2 = CursorSmoother2D(deadzone_px=0.0, max_spike_px=150.0)
        sm2.update(500.0, 500.0, 1.0)
        for k in range(18):  # 18 * 0.033 = 0.59s > max_dt_sec (0.35s)
            bad_x = 1400.0 if (k % 2 == 0) else 50.0
            ox, _ = sm2.update(bad_x, 500.0, 1.0 + (k + 1) * 0.033)
            self.assertAlmostEqual(ox, 500.0, delta=5.0)

        # Phantom Dwell Click fix khi hold_sec = 0.35s < stale_frame_sec = 0.45s
        dwell = DwellClickDetector(DwellConfig(enabled=True, hold_sec=0.35, stale_frame_sec=0.45))
        dwell.update(400.0, 400.0, 1.0, frame_age_sec=0.0)
        st_stale = dwell.update(400.0, 400.0, 1.40, frame_age_sec=0.30)
        self.assertFalse(st_stale.triggered)
        self.assertEqual(st_stale.progress, 0.0)

    def test_ear_calibration_tight_blink_quality_score_and_hot_corners_mouth_scroll(self) -> None:
        cal = EarAutoCalibrator(open_duration_sec=0.8, target_blinks=3, min_open_samples=8)
        cal.start(0.0)
        ts = 0.0
        # Mắt hẹp (open=0.22, nhắm chặt 0.008 < 0.02 cũ)
        for _ in range(30):
            ts += 0.033
            cal.update(0.22, 0.22, ts)
        self.assertEqual(cal.phase, CalibrationPhase.BLINKS)
        for _ in range(3):
            for ear in (0.12, 0.008, 0.010, 0.22, 0.22, 0.22):
                ts += 0.033
                st = cal.update(ear, ear, ts)
        self.assertEqual(cal.phase, CalibrationPhase.COMPLETED)
        assert cal.last_result is not None
        self.assertGreater(cal.last_result.quality_score, 50)
        self.assertTrue(cal.last_result.quality_label)
        # Apply co hysteresis cho mắt hẹp
        bcfg = BlinkConfig()
        cal.last_result.apply_to_config(bcfg)
        self.assertEqual(bcfg.hysteresis_margin, cal.last_result.hysteresis_margin)

        # HotCornerDetector & MouthGestureDetector
        hc = HotCornerDetector(corner_size_px=50, hold_sec=0.4)
        bounds = (0, 0, 1920, 1080)
        st1 = hc.update(10.0, 10.0, 1.0, bounds)
        self.assertEqual(st1.corner, "top_left")
        self.assertFalse(st1.triggered)
        st2 = hc.update(12.0, 12.0, 1.45, bounds)
        self.assertTrue(st2.triggered)
        self.assertEqual(st2.action, "radial_menu")

        mg = MouthGestureDetector(mar_threshold=0.55, hold_sec=0.5)
        self.assertIsNone(mg.update(0.65, 1.0))
        self.assertEqual(mg.update(0.66, 1.55), "scroll_mode_toggle")
        self.assertIsNone(mg.update(0.66, 2.5))  # Đã latch chờ khép miệng

        # ProportionalScrollController fallback 2D & thoát không chạm bằng yaw shake
        sc = ProportionalScrollController(deadzone_deg=4.0, gain=1.0, invert_pitch=False, yaw_exit_deg=18.0)
        sc.start(0.0, 1.0, anchor_yaw_deg=0.0, anchor_head_y=0.5)
        # 2D fallback khi pitch=None
        notches, ex = sc.update_with_exit(None, 1.25, yaw_deg=0.0, head_y=0.70)
        self.assertLess(notches, 0)
        self.assertFalse(ex)
        # Quay ngang 22° trong 0.35s -> thoát không chạm cho Dwell-only
        sc.update_with_exit(0.0, 1.40, yaw_deg=22.0)
        _, ex2 = sc.update_with_exit(0.0, 1.72, yaw_deg=22.0)
        self.assertTrue(ex2)

    def test_config_presets_order_independent_null_disable_and_backup_undo(self) -> None:
        p = SenseProfile(profile_name="custom_user")
        apply_profile_preset(p, "dwell_only", preserve_name=True)
        self.assertFalse(p.voice.enabled)
        self.assertEqual(p.profile_name, "custom_user")
        apply_profile_preset(p, "limited_neck", preserve_name=True)
        self.assertTrue(p.voice.enabled)  # Không bị kẹt voice=False từ dwell_only!
        self.assertEqual(p.head_mapping.yaw_max_deg, 14.0)
        apply_profile_preset(p, "tremor_assist", preserve_name=True)
        self.assertEqual(p.head_mapping.yaw_max_deg, 22.0)  # Khôi phục biên cổ từ limited_neck!

        # Packaged default profile tồn tại trong sense/data/
        self.assertIsNotNone(packaged_default_profile_path())

        with tempfile.TemporaryDirectory() as tmp:
            fp = Path(tmp) / "p.json"
            fp.write_text(
                json.dumps(
                    {
                        "profile_name": None,
                        "safety": {"manual_override_px": 12.0, "manual_override_min_px": None},
                        "voice": {"commands": {"left_click": []}},
                    }
                ),
                encoding="utf-8",
            )
            loaded = SenseProfile.from_json(fp)
            self.assertEqual(loaded.profile_name, "default_adaptive_vi")
            self.assertLessEqual(loaded.safety.manual_override_min_px, loaded.safety.manual_override_px)
            # W3-12: Lệnh tắt bằng [] phải giữ [] bền vững qua to_json -> from_json (không tự hồi sinh!)
            self.assertEqual(loaded.voice.commands.get("left_click"), [])
            self.assertIsNone(VoiceCommandRouter(loaded.voice).match("nhấp trái"))
            fp2 = Path(tmp) / "p2.json"
            loaded.to_json(fp2)
            reloaded = SenseProfile.from_json(fp2)
            self.assertEqual(reloaded.voice.commands.get("left_click"), [])
            self.assertIsNone(VoiceCommandRouter(reloaded.voice).match("nhấp trái"))

            # Backup & Undo calibration
            loaded.blink.ear_threshold = 0.19
            loaded.to_json(fp)
            bak = save_profile_backup(fp)
            self.assertIsNotNone(bak)
            loaded.blink.ear_threshold = 0.29
            loaded.to_json(fp)
            restored = restore_profile_backup(fp)
            assert restored is not None
            self.assertAlmostEqual(restored.blink.ear_threshold, 0.19, places=3)

    def test_mediapipe_tasks_video_mode_and_signal_quality_score(self) -> None:
        calls: list[tuple[str, int]] = []

        class _FakeRunningMode:
            VIDEO = "VIDEO_MODE"

        class _FakeLandmarker:
            def detect_for_video(self, img, ts_ms: int):
                calls.append(("video", ts_ms))
                return types.SimpleNamespace(face_landmarks=[])

            def close(self) -> None:
                pass

        class _FakeTasksVision:
            RunningMode = _FakeRunningMode

            @staticmethod
            def FaceLandmarkerOptions(**kwargs):
                return kwargs

            class FaceLandmarker:
                @staticmethod
                def create_from_options(opts):
                    assert opts.get("running_mode") == "VIDEO_MODE"
                    return _FakeLandmarker()

        fake_mp = types.SimpleNamespace(
            tasks=types.SimpleNamespace(BaseOptions=lambda model_asset_path: model_asset_path, vision=_FakeTasksVision),
            Image=lambda image_format, data: data,
            ImageFormat=types.SimpleNamespace(SRGB=1),
        )
        with tempfile.TemporaryDirectory() as tmp:
            mpath = Path(tmp) / "face_landmarker.task"
            mpath.write_bytes(b"fake")
            tr = WebcamFaceTracker(landmarker_model_path=str(mpath))
            tr._mp = fake_mp
            tr._init_mediapipe_detector(fake_mp)
            self.assertTrue(tr._tasks_use_video_mode)
            arr = np.zeros((48, 64, 3), dtype=np.uint8)
            tr._detect_landmarks(arr, timestamp=1.0)
            tr._detect_landmarks(arr, timestamp=1.0)  # timestamp bằng nhau vẫn tăng monotonic!
            self.assertEqual(len(calls), 2)
            self.assertGreater(calls[1][1], calls[0][1])


class TestWave3AccessibilityMultiMonitorAudioAndWidgets(unittest.TestCase):
    def test_l_shaped_monitors_smart_warp_and_foreground_app_category(self) -> None:
        m_main = MonitorInfo(0, 0, 0, 1920, 1080, 0, 0, 1920, 1040, 1.0, True)
        m_left = MonitorInfo(1, -1280, 200, 0, 1024, -1280, 200, 0, 984, 1.25, False)
        mons = [m_main, m_left]

        # Tọa độ (-500, 50) nằm trong vùng khuyết chữ L -> kẹp vào màn hình gần nhất hợp lệ
        cx, cy = clamp_point_to_monitors(-500.0, 50.0, mons)
        mon_hit = find_monitor_for_point(cx, cy, mons)
        assert mon_hit is not None
        self.assertTrue(mon_hit.contains(cx, cy))

        # SmartMonitorWarper nhảy sang m_left khi giữ sát cạnh trái của m_main
        warper = SmartMonitorWarper(mons, hold_sec=0.4)
        self.assertEqual(warper.active_index, 0)
        self.assertIsNone(warper.update(3.0, 500.0, 1.0))
        warped = warper.update(3.0, 500.0, 1.45)
        assert warped is not None
        self.assertEqual(warped.index, 1)
        nxt = warper.warp_next()
        assert nxt is not None
        self.assertEqual(nxt.index, 0)

        self.assertEqual(classify_process_category("chrome.exe"), "browser")
        self.assertEqual(classify_process_category(r"C:\Apps\Code.exe"), "editor")
        self.assertEqual(classify_process_category("EXCEL.EXE"), "spreadsheet")

    def test_audio_wav_synthesis_lazy_worker_and_wellness_monitor(self) -> None:
        wav_data = synthesize_earcon_wav(EARCON_PATTERNS["click"], volume=0.5)
        self.assertTrue(wav_data.startswith(b"RIFF"))
        self.assertIn(b"WAVE", wav_data[:16])

        # Lazy startup: enabled=False không tạo thread nền
        wav_calls: list[int] = []
        player = AudioFeedbackPlayer(enabled=False, mode="wav", play_wav_fn=lambda b: wav_calls.append(len(b)))
        self.assertIsNone(player._thread)
        self.assertFalse(player.play("click"))
        player.set_enabled(True)
        for _ in range(10):
            player.play("click")  # Queue maxsize=2 drop-oldest không treo
        time.sleep(0.15)
        player.close()
        self.assertGreaterEqual(len(wav_calls), 1)

        # Wellness Monitor
        wm = ErgonomicWellnessMonitor(break_interval_min=2.0, low_blink_bpm=6.0)
        wm.update(timestamp=0.0, left_ear=0.30, right_ear=0.30, pitch_deg=0.0, roll_deg=0.0, tz_mm=550.0)
        # Cúi cổ 22° và ngồi gần 300mm suốt 30s + chỉ 1 cái chớp trong 70s
        snap = wm.snapshot
        for step in range(1, 260):
            ts = step * 0.5  # tới 130s
            ear = 0.10 if step == 10 else 0.30
            snap = wm.update(timestamp=ts, left_ear=ear, right_ear=ear, pitch_deg=22.0, roll_deg=0.0, tz_mm=300.0)
        self.assertTrue(snap.dry_eye_warning)
        self.assertTrue(snap.neck_strain_warning)
        self.assertTrue(snap.too_close_warning)
        self.assertTrue(snap.break_due)
        with tempfile.TemporaryDirectory() as tmp:
            jpath = wm.export_session_json(Path(tmp) / "w.json")
            cpath = wm.export_session_csv(Path(tmp) / "w.csv")
            self.assertTrue(jpath.is_file() and cpath.is_file())

    def test_overlay_taskbar_flip_and_radial_20_dock_vk_zoom_lifecycle(self) -> None:
        # Overlay tự lật badge lên trên khi sát Taskbar (work_area_bottom=1040)
        spec_bot = compute_overlay_render_spec(
            500, 1025, 0.5, OverlayConfig(), work_area_bottom=1040, dpi_scale=1.5
        )
        self.assertLess(spec_bot.badge_offset_y, 0)
        self.assertGreater(spec_bot.radius_px, 26)  # Đã scale theo DPI 1.5x

        # Zoom lens geometry tự lật khi gần mép phải & đáy màn hình + PPM bytes
        g = compute_zoom_lens_geometry(1900, 1060, (0, 0, 1920, 1080), win_size=200, zoom_factor=2.5)
        self.assertLessEqual(g.win_left + g.win_size, 1920)
        self.assertLessEqual(g.win_top + g.win_size, 1080)
        ppm = rgb_array_to_ppm_bytes(zoom_rgb_nearest(np.zeros((16, 16, 3), dtype=np.uint8), 32))
        self.assertTrue(ppm.startswith(b"P6 32 32 255\n"))

        # Kiểm thử vòng đời thực Tkinter cho Radial 2.0, Mini-Dock & Virtual Keyboard
        root = tk.Tk()
        root.withdraw()
        try:
            picked: list[str] = []
            radial = RadialQuickMenu(root, on_select=picked.append, select_hold_sec=0.3)
            # Mở ngay sát góc (10, 10) -> tâm bị kẹp vào trong nhưng độ lệch đầu tương đối = (0,0) -> KHÔNG chọn nhầm!
            radial.open(10.0, 10.0, (0, 0, 1920, 1080), now=10.0, app_category="browser", open_cursor_pos=(10.0, 10.0))
            self.assertEqual(radial.current_page, "browser")
            # Sau 1.5s vẫn KHÔNG tự hủy (đã sửa lỗi 1.10s!)
            self.assertIsNone(radial.update(10.0, 10.0, 11.5))
            self.assertTrue(radial.is_open)
            # Di đầu tương đối lên trên 80px -> chọn ô số 0 ("back") sau 0.35s
            radial.update(10.0, -70.0, 11.6)
            res = radial.update(10.0, -70.0, 12.0)
            self.assertEqual(res, "back")
            self.assertEqual(picked, ["back"])
            self.assertFalse(radial.is_open)
            radial.destroy()

            # Floating Mini-Dock Dwell-hover
            dock_acts: list[str] = []
            dock = FloatingMiniDock(root, on_action=dock_acts.append, dwell_hold_sec=0.3)
            dock.show((0, 0, 1920, 1080))
            x0, y0, x1, y1 = dock._rect
            mx, my = 0.5 * (x0 + x1), y0 + 8.0
            dock.update_cursor(mx, my, 1.0)
            trig, prog = dock.update_cursor(mx, my, 1.35)
            self.assertEqual(trig, "toggle_pause")
            self.assertEqual(prog, 1.0)
            dock.destroy()

            # Virtual Keyboard miễn nhiễm UIPI (gõ trực tiếp qua callback + Shift)
            typed: list[str] = []
            vk_acts: list[str] = []
            vk = AssistiveVirtualKeyboard(root, on_type_text=typed.append, on_action=vk_acts.append, dwell_hold_sec=0.3)
            vk.press_key("mod:shift")
            vk.press_key("char:đ")
            vk.press_key("char:i")
            vk.press_key("act:backspace")
            self.assertEqual(typed, ["Đ", "i"])
            self.assertEqual(vk_acts, ["backspace"])
            vk.destroy()
        finally:
            root.destroy()


class TestWave3Voice30AndDSP48k(unittest.TestCase):
    def test_tone_canonicalization_itn_30_urls_brackets_and_macros(self) -> None:
        # Không phá chính tả vần khép & âm qu-
        self.assertEqual(
            canonicalize_vietnamese_tone("hoàn tác, cắt đoạn, quý khách, xoá, hoà"),
            "hoàn tác, cắt đoạn, quý khách, xóa, hòa",
        )

        # Vietnamese ITN 3.0
        self.assertEqual(apply_vietnamese_itn("ngày mười lăm tháng ba"), "15/03")
        self.assertEqual(apply_vietnamese_itn("tám giờ rưỡi"), "8:30")
        self.assertEqual(apply_vietnamese_itn("bảy giờ kém mười"), "6:50")
        self.assertEqual(apply_vietnamese_itn("năm trăm nghìn đồng"), "500.000đ")
        self.assertEqual(apply_vietnamese_itn("ba mươi bảy phẩy năm độ c"), "37,5°C")
        self.assertEqual(apply_vietnamese_itn("một triệu rưỡi"), "1.500.000")
        self.assertEqual(apply_vietnamese_itn("ba phẩy năm"), "3,5")
        # An toàn văn xuôi tiếng Việt thường
        self.assertEqual(apply_vietnamese_itn("tôi muốn một cốc nước"), "tôi muốn một cốc nước")

        pp = DictationPostProcessor(auto_capitalize=True, enable_itn=True)
        # URL & ngoặc lồng không bị dedup hỏng
        self.assertEqual(pp.format_chunk("https hai chấm gạch chéo gạch chéo google chấm com"), "https://google.com")
        pp.reset()
        self.assertEqual(pp.format_chunk("mở ngoặc mở ngoặc a đóng ngoặc đóng ngoặc"), "((A))")
        pp.reset()
        self.assertEqual(pp.format_chunk("thanh chấm nguyễn a còng gmail chấm com"), "Thanh.nguyễn@gmail.com")
        pp.reset()
        # Macro giữ nguyên văn không bị spoken punctuation phá
        self.assertEqual(
            pp.format_chunk("bạn chấm điểm xong chưa phần trăm", is_macro=True),
            "bạn chấm điểm xong chưa phần trăm",
        )

    def test_homophones_wake_word_self_correction_and_hybrid_commands(self) -> None:
        router = VoiceCommandRouter(VoiceConfig(wake_word="sense"))
        # Wake word boundary & dính ':'
        self.assertEqual(router.route("sensei nhấp trái").kind, "none")
        self.assertEqual(router.route("Sense:nhấp trái").action, "left_click")

        r2 = VoiceCommandRouter(VoiceConfig(dictation_enabled=False))
        # Khi dictation_enabled=False, 'bật gõ chữ' KHÔNG kích hoạt
        self.assertEqual(r2.route("bật gõ chữ").kind, "none")
        # Chống đồng âm cụm >= 2 từ
        self.assertIsNone(r2.match("nhập trái phép"))
        self.assertIsNone(r2.match("dùng cuộn băng keo"))
        self.assertIsNone(r2.match("bắt lại con mèo"))
        self.assertEqual(r2.route("xuống đồng", dictation_mode=True).kind, "dictation")

        # Tiền tố nhiều từ dính ':'
        r3 = VoiceCommandRouter(VoiceConfig())
        it_pref = r3.route("nhập chữ:xin chào")
        self.assertEqual(it_pref.kind, "dictation")
        self.assertEqual(it_pref.text, "xin chào")

        # Shadow Buffer + Tự sửa bằng giọng nói + Hybrid Command-in-Dictation + Rollback
        events: list[tuple[str, str]] = []
        listener = VoiceListener(VoiceConfig(), on_action=lambda a, p: events.append((a, p)))
        listener.set_dictation_mode(True)
        listener.inject_text("hôm nay trời có con mèo")
        listener.inject_text("sửa mèo thành chó")
        self.assertEqual(events[-1][0], "replace_last_chars")
        self.assertTrue(events[-1][1].endswith(":chó"))

        listener.inject_text("lệnh nhấp trái")
        self.assertEqual(events[-1][0], "left_click")
        self.assertTrue(listener.dictation_mode)

        listener.inject_text("câu thứ hai")
        listener.rollback_last_dictation_chunk()  # Giả lập OS bị pause/UIPI
        self.assertNotIn("câu thứ hai", listener.post_processor.shadow_text)

    def test_dsp_48k_fir_zcr_fan_suppression_vosk_unk_and_whisper_hallucination(self) -> None:
        # 1. FIR 48kHz -> 16kHz triệt tiêu tín hiệu alias 12kHz > 25dB so với 1kHz
        sr = 48000
        t = np.arange(sr // 2, dtype=np.float64) / sr
        sig_1k = (np.sin(2.0 * math.pi * 1000.0 * t) * 16000.0).astype(np.int16)
        sig_12k = (np.sin(2.0 * math.pi * 12000.0 * t) * 16000.0).astype(np.int16)
        r_1k = resample_pcm_to_16k(sig_1k, sr)
        r_12k = resample_pcm_to_16k(sig_12k, sr)
        rms_1k = float(np.sqrt(np.mean(r_1k[50:-50] ** 2)))
        rms_12k = float(np.sqrt(np.mean(r_12k[50:-50] ** 2)))
        self.assertGreater(rms_1k / max(1e-6, rms_12k), 20.0)

        # 2. ZCR chuẩn hóa Hz ở 48kHz bắt được phụ âm vô thanh 2.5kHz
        vad48 = EnergyVADSegmenter(sample_rate=48000, energy_threshold=0.015)
        t_fr = np.arange(vad48.frame_samples, dtype=np.float64) / 48000.0
        fr_2500 = (np.sin(2.0 * math.pi * 2500.0 * t_fr) * 8000.0).astype(np.int16)
        zcr_hz = vad48.frame_zcr_hz(fr_2500)
        self.assertTrue(2000.0 <= zcr_hz <= 3000.0)

        # 3. Nhiễu quạt phẳng kéo dài -> thích ứng noise floor và KHÔNG emit rác sang Whisper
        vad16 = EnergyVADSegmenter(sample_rate=16000, energy_threshold=0.015, silence_sec=0.45)
        fan_frame = (np.sin(2.0 * math.pi * 250.0 * (np.arange(vad16.frame_samples) / 16000.0)) * 2200.0).astype(np.int16)
        emitted: list[np.ndarray] = []
        for _ in range(120):
            emitted.extend(vad16.process_chunk(fan_frame))
        tail = vad16.flush()
        if tail is not None:
            emitted.append(tail)
        self.assertEqual(len(emitted), 0)

        # 4. Vosk lọc [unk] & chịu được JSON hỏng; Whisper lọc hallucination
        class _BadVoskRec:
            def AcceptWaveform(self, _b):
                return True

            def Result(self):
                return json.dumps({"text": "[unk] nhấp trái [unk]"})

        vb = VoskOfflineBackend(VoiceConfig(), Path("models/fake"), recognizer=_BadVoskRec())
        got: list[str] = []
        vb.process_pcm_bytes(b"\x00\x00" * 160, got.append)
        self.assertEqual(got, ["nhấp trái"])

        self.assertEqual(
            filter_whisper_hallucination("Hãy subscribe cho kênh Ghiền Mì Gõ để không bỏ lỡ những video hấp dẫn"),
            "",
        )
        self.assertEqual(filter_whisper_hallucination("Xin chào mọi người"), "Xin chào mọi người")


class TestWave3CHIResearchStatsOutliersSurveyAndCLI(unittest.TestCase):
    def test_five_p0_statistical_fixes_and_mackenzie_high_polling_mdc(self) -> None:
        # P0 #1: Friedman ở n=2, k=3 concordance hoàn hảo -> p = 1/6 = 0.1667 (KHÔNG báo p=0.0 giả!)
        q_stat, p_fr = friedman_test_within_subjects([[1.0, 2.0, 3.0], [1.0, 2.0, 3.0]])
        self.assertAlmostEqual(q_stat, 4.0, places=3)
        self.assertAlmostEqual(p_fr, 0.1667, places=3)

        # P0 #2: paired_t_test khi sd_d == 0 ở n=2 -> exact p = 0.5 (KHÔNG bịa t=1e6, p=0.0, dz=10.0!)
        t_v, p_v, dz_v = paired_t_test([1.0, 2.0], [1.2, 2.2])
        self.assertEqual(t_v, 0.0)
        self.assertAlmostEqual(p_v, 0.5, places=3)
        self.assertEqual(dz_v, 0.0)

        # P0 #3: Chống Pseudoreplication (4 participants × 4 blocks -> ci_aggregation_unit == "participant")
        trials: list[FittsTrial] = []
        for pi, base_mt in enumerate((0.8, 1.0, 1.3, 1.6), start=1):
            for bi, (d, w) in enumerate(((150.0, 60.0), (200.0, 50.0), (240.0, 40.0), (280.0, 30.0)), start=1):
                id_b = math.log2(d / w + 1.0)
                for ti in range(4):
                    trials.append(
                        FittsTrial(
                            len(trials) + 1, d, w, id_b, base_mt + 0.02 * ti, 0,
                            condition="condA", participant=f"P{pi:02d}",
                            signed_dx_px=(-4.0 if ti % 2 == 0 else 4.0), hit=True,
                        )
                    )
        reg = compute_fitts_regression(trials, condition="condA")
        self.assertEqual(reg.ci_aggregation_unit, "participant")
        self.assertGreater(reg.ci95_effective_tp_bps, 0.5)

        # P0 #4: Wilcoxon n=15 có ties (12 × +1, 3 × -1) -> tie-corrected p ≈ 0.0219 (không phải 0.0438)
        a15 = [0.0] * 15
        b15 = [1.0] * 12 + [-1.0] * 3
        _w, p_wil = wilcoxon_signed_rank_test(a15, b15)
        self.assertLess(p_wil, 0.026)

        # P0 #5: load_fitts_csv với misses=inf không crash OverflowError
        with tempfile.TemporaryDirectory() as tmp:
            cp = Path(tmp) / "inf.csv"
            cp.write_text(
                "trial,condition,participant,distance_px,width_px,id_bits,movement_time_sec,misses\n"
                "1,c1,P01,200,40,2.585,0.9,inf\n",
                encoding="utf-8",
            )
            loaded = load_fitts_csv(cp)
            self.assertEqual(len(loaded), 1)
            self.assertEqual(loaded[0].misses, 0)

        # MacKenzie MDC ở polling rate cao (1px/sample vọt lố 50px rồi lùi 30px) -> MDC >= 1 (không bị 0!)
        pts_slow = [(float(x), 0.0) for x in range(0, 251, 1)] + [(float(x), 0.0) for x in range(250, 200, -1)]
        tm = compute_mackenzie_trajectory_metrics(pts_slow, (0.0, 0.0), (200.0, 0.0), 15.0)
        self.assertGreaterEqual(tm.mdc, 1)

    def test_outliers_anonymize_learning_curve_survey_manifest_and_cli_e2e(self) -> None:
        # Tạo dữ liệu 3 cấu hình × 3 phiên dọc + 1 ngoại lai mt=0.05s
        all_trials: list[FittsTrial] = []
        for cond, scale in (("cond_A", 1.25), ("cond_B", 1.00), ("cond_C", 0.78)):
            for sess in (1, 2, 3, 4):
                learn = 1.0 - 0.14 * (1.0 - sess ** -0.5)
                for p in ("NguyenVanA", "TranThiB", "LeVanC"):
                    for idx, (d, w) in enumerate(((160.0, 50.0), (240.0, 40.0))):
                        id_b = math.log2(d / w + 1.0)
                        for k in range(3):
                            all_trials.append(
                                FittsTrial(
                                    len(all_trials) + 1, d, w, id_b,
                                    movement_time_sec=round(0.45 * scale * learn + 0.18 * id_b + 0.01 * k, 4),
                                    misses=0, condition=cond, participant=p,
                                    signed_dx_px=(-3.0 if k % 2 == 0 else 3.0),
                                    effective_distance_px=d, hit=True,
                                    tre=0, tac=1, mdc=1, odc=1, mv_px=4.2, me_px=3.1, mo_px=0.4,
                                    session=sess,
                                )
                            )
        # Thêm 1 ngoại lai double-click 50ms
        all_trials.append(
            FittsTrial(999, 200.0, 40.0, 2.585, 0.05, 0, condition="cond_A", participant="NguyenVanA", hit=True, session=1)
        )

        # Outliers
        filtered, ostats = detect_and_filter_outliers(all_trials, policy="exclude")
        self.assertGreaterEqual(ostats["excluded"], 1)
        self.assertEqual(len(filtered), len(all_trials) - ostats["excluded"])

        # Anonymize
        anon, amap = anonymize_trials(filtered)
        self.assertEqual(len(amap), 3)
        self.assertTrue(all(t.participant.startswith("S") for t in anon))

        # Power Law of Practice
        lc = fit_power_law_of_practice([t for t in anon if t.condition == "cond_C"])
        assert lc is not None
        self.assertEqual(len(lc["sessions"]), 4)
        self.assertGreater(lc["tp_max"], 0.0)

        # All-Pairs (3 conditions -> 3 pairs × 2 metrics = 6 rows)
        grouped = {c: [t for t in anon if t.condition == c] for c in ("cond_A", "cond_B", "cond_C")}
        comps = compare_fitts_conditions(grouped)
        self.assertEqual(len(comps), 6)

        # NASA-TLX & SUS
        resp_a = SurveyResponse("NguyenVanA", "cond_A", tlx_mental=70, tlx_physical=65, tlx_temporal=50, tlx_performance=60, tlx_effort=70, tlx_frustration=55, sus_answers=(3, 3, 3, 3, 3, 3, 3, 3, 3, 3))
        resp_c = SurveyResponse("NguyenVanA", "cond_C", tlx_mental=25, tlx_physical=20, tlx_temporal=20, tlx_performance=15, tlx_effort=25, tlx_frustration=15, sus_answers=(5, 1, 5, 1, 5, 1, 5, 1, 5, 1))
        self.assertLess(compute_nasa_tlx(resp_c), compute_nasa_tlx(resp_a))
        sus_c, grade_c = compute_sus_score(resp_c.sus_answers)
        self.assertEqual(sus_c, 100.0)
        self.assertIn("Xuất sắc", grade_c)

        # HTML 4 biểu đồ tương tác + JSON + Manifest + Subprocess CLI E2E
        with tempfile.TemporaryDirectory() as tmp:
            tp = Path(tmp)
            csv_in = tp / "all_trials.csv"
            surv_in = tp / "survey.csv"
            out_dir = tp / "reports"
            save_fitts_csv(all_trials, csv_in)
            save_survey_csv([resp_a, resp_c], surv_in)
            self.assertEqual(len(load_survey_csv(surv_in)), 2)

            html_p = generate_fitts_html_report(grouped, tp / "direct.html", survey_responses=[resp_a, resp_c], outlier_stats=ostats)
            h_txt = html_p.read_text(encoding="utf-8")
            for marker in ("chartReg", "chartSlope", "chartTradeoff", "chartMac", "MacKenzie", "Friedman", "NASA-TLX"):
                self.assertIn(marker, h_txt)

            # JSON bundle sanitize cả NaN nếu truyền tay
            nan_grouped = {"bad": [FittsTrial(1, 200.0, 40.0, 2.585, 0.8, 0, condition="bad", mv_px=float("nan"))]}
            b_nan = generate_fitts_json_bundle(nan_grouped, tp / "nan_safe.json")
            self.assertIsNone(b_nan["conditions"]["bad"]["mean_mv_px"])

            man = generate_reproducibility_manifest(tp / "manifest.json", input_csvs=[csv_in], anonymized=True)
            self.assertEqual(len(man["inputs"][0]["sha256"]), 64)

            # Subprocess CLI E2E
            env = dict(os.environ)
            env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
            res = subprocess.run(
                [
                    sys.executable, "-m", "sense",
                    "--analyze", str(csv_in),
                    "--report-dir", str(out_dir),
                    "--latex", "--json", "--html", "--manifest",
                    "--anonymize", "--outlier-policy", "exclude",
                    "--survey-csv", str(surv_in),
                ],
                capture_output=True, text=True, encoding="utf-8", env=env, timeout=20,
            )
            self.assertEqual(res.returncode, 0, msg=res.stderr)
            for fname in ("fitts_report.md", "fitts_regression.svg", "fitts_table.tex", "fitts_bundle.json", "fitts_report.html", "fitts_manifest.json"):
                self.assertTrue((out_dir / fname).is_file(), f"Thiếu {fname}")

            res_doc = subprocess.run(
                [sys.executable, "-m", "sense", "--doctor", "--camera", "0", "--json"],
                capture_output=True, text=True, encoding="utf-8", env=env, timeout=20,
            )
            self.assertIn(res_doc.returncode, (0, 1))
            doc_json = json.loads(res_doc.stdout)
            self.assertIn("checks", doc_json)

    def test_hud_state_machine_fitts_miss_close_and_whisper_worker_shutdown(self) -> None:
        from sense.fitts_benchmark import FittsBenchmarkApp
        from sense.hud import SenseHUD
        from sense.vision_tracker import BaseVisionTracker

        # 1. Faster-Whisper worker KHÔNG bao giờ leak thread khi mic văng lỗi lúc seg_queue đầy (8 phần tử)
        import sense.voice_engine as ve

        orig_iter = ve._iterate_audio_blocks
        try:
            class _SlowModel:
                def transcribe(self, audio, **_kw):
                    time.sleep(0.05)
                    return [types.SimpleNamespace(text="test")], None

            def _failing_iter(sample_rate, block_size, stop_event, on_block):
                # Nhồi đủ chunk để tạo vài segment rồi văng lỗi rút mic
                speech = (np.sin(2 * math.pi * 440 * np.arange(8000) / 16000) * 18000).astype(np.int16).tobytes()
                sil = np.zeros(14000, dtype=np.int16).tobytes()
                for _ in range(10):
                    on_block(speech + sil)
                raise RuntimeError("USB mic unplugged")

            ve._iterate_audio_blocks = _failing_iter
            fw = FasterWhisperOfflineBackend(VoiceConfig(vad_silence_sec=0.25), model=_SlowModel())
            stop_ev = threading.Event()
            with self.assertRaises(RuntimeError):
                fw.run_loop(stop_ev, on_transcript=lambda _t: None)
            # Worker phải đã kết thúc sạch sẽ trong <= 1.5s
            alive_whisper = [t for t in threading.enumerate() if t.name == "sense-whisper-worker" and t.is_alive()]
            self.assertEqual(len(alive_whisper), 0)
        finally:
            ve._iterate_audio_blocks = orig_iter

        # 2. FittsBenchmarkApp miss flash (không đổi highlightthickness -> 0 jitter 3px) + đóng sớm không TclError
        with tempfile.TemporaryDirectory() as tmp:
            out_csv = Path(tmp) / "bench.csv"
            app = FittsBenchmarkApp(
                output_csv=out_csv,
                num_targets=5,
                condition="c1",
                participant="P01",
                configs=[(150.0, 50.0)],
                iso_single_click=True,
                practice_block=True,
                randomize_blocks=True,
                seed=7,
            )
            try:
                self.assertEqual(int(app.canvas["highlightthickness"]), 0)
                app._draw_ring(flash_miss=True)
                self.assertEqual(int(app.canvas["highlightthickness"]), 0)
                self.assertIsNotNone(app._miss_border_id)
                self.assertIsNotNone(app._miss_flash_after_id)
            finally:
                app._on_close()
            self.assertIsNone(app._miss_flash_after_id)

        # 3. SenseHUD state machine: away_pause, scroll_mode, virtual_keyboard, radial_menu & negative multi-monitor E2E
        class _ScriptedTracker(BaseVisionTracker):
            def __init__(self) -> None:
                self.tel = FaceTelemetry(
                    timestamp=1.0, head_x=0.5, head_y=0.5, left_ear=0.30, right_ear=0.30,
                    mouth_mar=0.08, face_detected=True, source="scripted",
                    yaw_deg=0.0, pitch_deg=0.0, roll_deg=0.0, tz_mm=580.0, pose_valid=True,
                )

            def start(self) -> None:
                pass

            def read(self) -> FaceTelemetry:
                return self.tel

            def close(self) -> None:
                pass

        prof = SenseProfile(dry_run=True)
        prof.voice.enabled = False
        prof.safety.audio_feedback = False
        prof.safety.away_pause_sec = 0.05
        prof.head_mapping.use_virtual_screen = True

        neg_dry = DryRunBackend(width=3200, height=1080, origin_x=-1280, origin_y=0)
        ctrl = SafeOSController(dry_run=True, use_virtual_screen=True, live_backend=neg_dry)
        tr = _ScriptedTracker()
        hud = SenseHUD(profile=prof, tracker=tr, controller=ctrl)
        try:
            # Frame hợp lệ đầu tiên
            tr.tel.timestamp = time.perf_counter()
            hud._tick_body()
            self.assertEqual(hud.origin_x, -1280)

            # Bật & tắt Cuộn đầu, Bàn phím ảo nội bộ, Thanh nổi Mini-Dock
            hud._dispatch_high_level_action("scroll_mode_toggle")
            self.assertTrue(hud.scroll_ctrl.active)
            hud._dispatch_high_level_action("scroll_mode_toggle")
            self.assertFalse(hud.scroll_ctrl.active)

            hud._dispatch_high_level_action("virtual_keyboard")
            self.assertTrue(hud.virtual_keyboard.is_visible)
            hud._dispatch_high_level_action("virtual_keyboard")
            self.assertFalse(hud.virtual_keyboard.is_visible)

            hud._dispatch_high_level_action("mini_dock_toggle")
            self.assertTrue(hud.mini_dock.is_visible)

            # Mất mặt quá away_pause_sec -> tự bật _away_paused
            tr.tel.face_detected = False
            tr.tel.timestamp = time.perf_counter()
            hud._tick_body()
            time.sleep(0.08)
            tr.tel.timestamp = time.perf_counter()
            hud._tick_body()
            self.assertTrue(hud._away_paused)

            # Không cho mở Radial Menu khi đang AWAY PAUSE
            hud._toggle_radial_menu()
            self.assertFalse(hud.radial_menu.is_open)
        finally:
            hud._on_close()

    def test_wave3_final_qa_regressions_w3_01_to_w3_13(self) -> None:
        # W3-05: ITN 3.0 số >= 120, 'không trăm', năm 2026 & thập phân có số 0 dẫn đầu
        self.assertEqual(apply_vietnamese_itn("một trăm hai mươi"), "120")
        self.assertEqual(apply_vietnamese_itn("hai trăm năm mươi nghìn đồng"), "250.000đ")
        self.assertEqual(apply_vietnamese_itn("một nghìn chín trăm chín mươi lăm"), "1995")
        self.assertEqual(apply_vietnamese_itn("hai nghìn không trăm lẻ năm"), "2005")
        self.assertEqual(apply_vietnamese_itn("ngày mười lăm tháng ba năm hai nghìn không trăm hai mươi sáu"), "15/03/2026")
        self.assertEqual(apply_vietnamese_itn("ba phẩy không năm"), "3,05")

        # W3-06: 'lệnh:copy' và 'lệnh:nhấp trái' không IndexError
        r = VoiceCommandRouter(VoiceConfig())
        self.assertEqual(r.route("lệnh:copy", dictation_mode=True).action, "copy")
        self.assertEqual(r.route("lệnh:nhấp trái", dictation_mode=True).action, "left_click")

        # W3-03: HTML 4-chart report không còn inline onmousemove & escape XML/XSS an toàn
        xss_cond = "Fitts's \"24\" <img onerror=alert(1)>"
        xss_part = "O'Brien<script>"
        t_xss = [
            FittsTrial(1, 200.0, 40.0, 2.585, 0.9, 0, condition=xss_cond, participant=xss_part, signed_dx_px=-2.0, hit=True, tre=0, tac=1, mdc=1, odc=1, mv_px=3.0, me_px=2.0, mo_px=0.1),
            FittsTrial(2, 200.0, 40.0, 2.585, 0.85, 0, condition=xss_cond, participant=xss_part, signed_dx_px=2.0, hit=True, tre=0, tac=1, mdc=1, odc=1, mv_px=3.0, me_px=2.0, mo_px=0.1),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            hp = generate_fitts_html_report({xss_cond: t_xss}, Path(tmp) / "xss.html")
            txt = hp.read_text(encoding="utf-8")
            self.assertNotIn("onmousemove=", txt)
            self.assertIn("data-tip=", txt)
            self.assertIn("escXml(", txt)

        # W3-07, W3-08, W3-01, W3-09: Hover clear, Radial next_page grace, ZoomLens layered alpha & dynamic edge crosshair
        from sense.zoom_lens import AssistiveZoomLens

        root = tk.Tk()
        root.withdraw()
        try:
            # W3-08: Radial next_page đặt lại _has_left_center=False để giữ 2.2s đọc trang mới
            rm = RadialQuickMenu(root, on_select=lambda _a: None, select_hold_sec=0.2)
            rm.open(500.0, 500.0, (0, 0, 1920, 1080), now=1.0, open_cursor_pos=(500.0, 500.0))
            # Ô 7 là "Trang kế ↻" (hướng trên-trái ~315° -> dx=-65, dy=-65)
            rm.update(435.0, 435.0, 1.05)
            res = rm.update(435.0, 435.0, 1.30)
            self.assertEqual(res, "next_page")
            self.assertFalse(rm._has_left_center)
            # Ở tâm trang mới 1.5s sau vẫn mở (chưa bị hủy sớm sau 1.10s!)
            self.assertIsNone(rm.update(435.0, 435.0, 2.80))
            self.assertTrue(rm.is_open)
            rm.destroy()

            # W3-07: Mini-Dock & VirtualKeyboard clear_hover chống bấm ảo khi rời ra ngoài
            fired: list[str] = []
            dock = FloatingMiniDock(root, on_action=fired.append, dwell_hold_sec=0.3)
            dock.show((0, 0, 1920, 1080))
            x0, y0, x1, y1 = dock._rect
            dock.update_cursor(0.5 * (x0 + x1), y0 + 8.0, 1.0)
            dock.clear_hover()
            trig_after, _ = dock.update_cursor(0.5 * (x0 + x1), y0 + 8.0, 2.0)
            self.assertIsNone(trig_after)
            self.assertEqual(fired, [])
            dock.destroy()

            # W3-01 & W3-09: ZoomLens có layered alpha hợp lệ trên Windows + chữ thập dịch động tại góc (5, 5)
            zl = AssistiveZoomLens(root, win_size=200, zoom_factor=2.5)
            zl.update(5.0, 5.0, (0, 0, 1920, 1080), now=1.0)
            assert zl._canvas is not None
            c_fg = zl._canvas.coords(zl._cross_ids[2])
            cx_cross = 0.5 * (c_fg[0] + c_fg[2])
            self.assertLess(cx_cross, 40.0)  # Gần mép trái, không kẹt ở giữa (100px)!
            zl.destroy()
        finally:
            root.destroy()

        # W3-12: Lệnh bị tắt bằng danh sách rỗng [] không bị hồi sinh sau to_json -> from_json
        with tempfile.TemporaryDirectory() as tmp_cfg:
            p_cfg = Path(tmp_cfg) / "disabled_cmd.json"
            prof_dis = SenseProfile()
            prof_dis.voice.commands["scroll_down"] = []
            prof_dis.to_json(p_cfg)
            prof_re = SenseProfile.from_json(p_cfg)
            self.assertEqual(prof_re.voice.commands.get("scroll_down"), [])

        # W3-14: build_parser().format_help() không crash ValueError do ký tự '%' trong %APPDATA%
        from sense.cli import build_parser

        help_txt = build_parser().format_help()
        self.assertIn("%APPDATA%", help_txt)
        self.assertIn("--mini-dock", help_txt)

        # W3-13: Wellness không cảnh báo khô mắt giả sau khi đi nghỉ away >= 20s
        wm = ErgonomicWellnessMonitor(break_interval_min=2.0, low_blink_bpm=6.0)
        wm.update(timestamp=0.0, left_ear=0.30, right_ear=0.30, face_detected=True)
        for i in range(1, 70):  # 35s đi nghỉ không có mặt
            wm.update(timestamp=i * 0.5, left_ear=0.30, right_ear=0.30, face_detected=False)
        snap_back = wm.update(timestamp=36.0, left_ear=0.30, right_ear=0.30, face_detected=True)
        self.assertFalse(snap_back.dry_eye_warning)
        self.assertFalse(snap_back.break_due)


if __name__ == "__main__":
    unittest.main()
