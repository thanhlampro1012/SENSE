"""Bộ kiểm thử toàn diện cho toàn bộ lộ trình nâng cấp SENSE v2 -> v3:
1. 6-DOF Head Pose (cv2.solvePnP + fallback NumPy LM) & bất biến dịch ghế
2. Tự động hiệu chuẩn ngưỡng EAR cá nhân hóa (3s mở mắt + 3 lần nháy)
3. Offline Vietnamese ASR (Vosk / faster-whisper / Energy VAD) & Dictation Mode + Win32 SendInput Unicode
4. Click-through Transparent Overlay (Win32 Layered Window)
5. Phân tích hồi quy Fitts's Law (ISO 9241-9, OLS R², báo cáo Markdown & biểu đồ SVG) + HUD smoke test
"""

from __future__ import annotations

import ctypes
import json
import math
from pathlib import Path
import sys
import tempfile
import tkinter as tk
import types
import unittest

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from sense.calibration import CalibrationPhase, EarAutoCalibrator
from sense.cli import main as cli_main
from sense.config import BlinkConfig, HeadMappingConfig, OverlayConfig, SenseProfile, VoiceConfig
from sense.fitts_benchmark import (
    FittsTrial,
    compute_fitts_regression,
    generate_fitts_markdown_report,
    generate_fitts_svg_chart,
    load_fitts_csv,
    save_fitts_csv,
)
from sense.gestures import BlinkGestureDetector, HeadPoseMapper
from sense.head_pose import (
    MODEL_POINTS_3D_MM,
    HeadPoseEstimator6DOF,
    build_camera_matrix,
    euler_from_rotation_matrix,
    matrix_to_rodrigues,
    project_points_3d,
    rodrigues_to_matrix,
    rotation_matrix_from_euler,
)
from sense.hud import SenseHUD
from sense.os_controller import (
    IS_WINDOWS,
    KEYEVENTF_KEYUP,
    KEYEVENTF_UNICODE,
    SafeOSController,
    _INPUT,
    build_unicode_inputs,
)
from sense.overlay import (
    DwellOverlayWindow,
    WS_EX_LAYERED,
    WS_EX_NOACTIVATE,
    WS_EX_TOOLWINDOW,
    WS_EX_TRANSPARENT,
    compute_overlay_render_spec,
    hex_to_win32_colorref,
)
from sense.vision_tracker import FaceTelemetry, SyntheticDemoTracker
from sense.voice_engine import (
    EnergyVADSegmenter,
    FasterWhisperOfflineBackend,
    VoiceCommandRouter,
    VoiceListener,
    VoskOfflineBackend,
)


class TestHeadPose6DOF(unittest.TestCase):
    def test_rodrigues_and_euler_roundtrip(self) -> None:
        for yaw, pitch, roll in [(0.0, 0.0, 0.0), (20.0, -14.0, 7.5), (-25.0, 18.0, -12.0)]:
            R = rotation_matrix_from_euler(yaw, pitch, roll)
            rvec = matrix_to_rodrigues(R)
            R2 = rodrigues_to_matrix(rvec)
            self.assertTrue(np.allclose(R, R2, atol=1e-6))
            y2, p2, r2 = euler_from_rotation_matrix(R2)
            self.assertAlmostEqual(yaw, y2, delta=1e-5)
            self.assertAlmostEqual(pitch, p2, delta=1e-5)
            self.assertAlmostEqual(roll, r2, delta=1e-5)

    def test_6dof_pnp_translation_invariance_when_shifting_chair(self) -> None:
        K = build_camera_matrix(1280, 720)
        target_yaw, target_pitch, target_roll = 16.5, -11.0, 5.5
        rvec = matrix_to_rodrigues(rotation_matrix_from_euler(target_yaw, target_pitch, target_roll))

        # Mô phỏng người dùng dịch ghế mạnh trái/phải, lên/xuống, gần/xa nhưng giữ nguyên hướng nhìn
        seat_positions = [
            np.array([-140.0, 50.0, 480.0]),
            np.array([0.0, 0.0, 620.0]),
            np.array([160.0, -70.0, 780.0]),
        ]
        estimator = HeadPoseEstimator6DOF(prefer_cv2=False)
        mapper = HeadPoseMapper(HeadMappingConfig(mode="pose_6dof", gain_exponent=1.0), 1920, 1080)

        mapped_coords = []
        nose_2d_xs = []
        for tvec in seat_positions:
            pts2 = project_points_3d(MODEL_POINTS_3D_MM, rvec, tvec, K)
            pose = estimator.estimate(pts2, 1280, 720)
            self.assertTrue(pose.valid)
            self.assertAlmostEqual(pose.yaw_deg, target_yaw, delta=0.25)
            self.assertAlmostEqual(pose.pitch_deg, target_pitch, delta=0.25)
            self.assertAlmostEqual(pose.roll_deg, target_roll, delta=0.25)
            self.assertLess(pose.reprojection_error_px, 0.1)

            sx, sy = mapper.map_pose_to_screen(pose.yaw_deg, pose.pitch_deg)
            mapped_coords.append((sx, sy))
            nose_2d_xs.append(float(pts2[0, 0]))

        # Trên ảnh 2D đầu mũi đã dịch hàng trăm pixel khi dịch ghế
        self.assertGreater(max(nose_2d_xs) - min(nose_2d_xs), 400.0)
        # Nhưng con trỏ 6-DOF hầu như đứng yên tại cùng một điểm trên màn hình!
        self.assertLess(max(c[0] for c in mapped_coords) - min(c[0] for c in mapped_coords), 2.0)
        self.assertLess(max(c[1] for c in mapped_coords) - min(c[1] for c in mapped_coords), 2.0)

    def test_6dof_cv2_code_path_with_mock_cv2(self) -> None:
        K = build_camera_matrix(640, 480)
        true_rvec = matrix_to_rodrigues(rotation_matrix_from_euler(-12.0, 9.0, -3.0))
        true_tvec = np.array([30.0, -10.0, 560.0], dtype=np.float64)
        pts2 = project_points_3d(MODEL_POINTS_3D_MM, true_rvec, true_tvec, K)

        fake_cv2 = types.SimpleNamespace(
            SOLVEPNP_ITERATIVE=0,
            solvePnP=lambda *args, **kwargs: (True, true_rvec.reshape(3, 1), true_tvec.reshape(3, 1)),
        )
        estimator = HeadPoseEstimator6DOF(prefer_cv2=False)
        estimator._cv2 = fake_cv2
        pose = estimator.estimate(pts2, 640, 480)
        self.assertTrue(pose.valid)
        self.assertEqual(pose.solver, "cv2-solvePnP")
        self.assertAlmostEqual(pose.yaw_deg, -12.0, delta=1e-4)
        self.assertAlmostEqual(pose.pitch_deg, 9.0, delta=1e-4)

    def test_recenter_pose_percentile_calibration_and_2d_fallback(self) -> None:
        mapper = HeadPoseMapper(HeadMappingConfig(mode="pose_6dof", gain_exponent=1.0), 1920, 1080)
        mapper.recenter_pose(yaw_deg=10.0, pitch_deg=-5.0)
        cx, cy = mapper.map_pose_to_screen(10.0, -5.0)
        self.assertAlmostEqual(cx, 1919 * 0.5, delta=1.0)
        self.assertAlmostEqual(cy, 1079 * 0.5, delta=1.0)

        # Hiệu chuẩn 6-DOF chịu được nhiễu ngoại lai (outlier 80°) nhờ phân vị 5%-95%
        yaws = [-18.0] * 10 + [0.0] * 20 + [22.0] * 10 + [80.0]
        pitches = [-12.0] * 10 + [0.0] * 20 + [14.0] * 10 + [-75.0]
        self.assertTrue(mapper.calibrate_pose_from_samples(yaws, pitches))
        self.assertLess(mapper.cfg.yaw_max_deg, 25.0)
        self.assertGreater(mapper.cfg.pitch_min_deg, -20.0)

        # Telemetry không có pose hợp lệ -> tự fallback sang nose_2d
        tel_2d = FaceTelemetry(0.0, 0.5, 0.5, 0.3, 0.3, 0.1, True, "test", pose_valid=False)
        fx, fy = mapper.map_telemetry(tel_2d)
        expected_2d = mapper.map_to_screen(0.5, 0.5)
        self.assertAlmostEqual(fx, expected_2d[0], delta=1e-6)
        self.assertAlmostEqual(fy, expected_2d[1], delta=1e-6)


class TestEarAutoCalibration(unittest.TestCase):
    def test_ear_calibration_handles_asymmetric_eyes_and_accidental_blink(self) -> None:
        cal = EarAutoCalibrator(open_duration_sec=3.0, target_blinks=3)
        st = cal.start(0.0)
        self.assertEqual(st.phase, CalibrationPhase.OPEN_EYES)

        # Pha 1: 3 giây mở mắt tự nhiên với mắt trái 0.34, mắt phải 0.28 + 1 lần chớp mắt ngẫu nhiên
        t = 0.0
        for i in range(95):
            t = i * 0.033
            accidental = 40 <= i <= 44
            l_ear = 0.12 if accidental else 0.34
            r_ear = 0.11 if accidental else 0.28
            st = cal.update(l_ear, r_ear, t)
        self.assertEqual(st.phase, CalibrationPhase.BLINKS)

        # Pha 2: 3 lần nháy mắt tự nhiên
        for _blink in range(3):
            for j in range(16):
                t += 0.033
                closed = 4 <= j <= 7
                l_ear = 0.12 if closed else 0.34
                r_ear = 0.11 if closed else 0.28
                st = cal.update(l_ear, r_ear, t)

        self.assertEqual(st.phase, CalibrationPhase.COMPLETED)
        assert st.result is not None
        self.assertTrue(st.result.success)
        self.assertEqual(st.result.blinks_detected, 3)
        self.assertAlmostEqual(st.result.left_open_ear, 0.34, delta=0.01)
        self.assertAlmostEqual(st.result.right_open_ear, 0.28, delta=0.01)
        self.assertGreater(st.result.left_ear_threshold, st.result.right_ear_threshold)

        # Áp dụng vào BlinkConfig và xác minh nháy từng mắt chính xác dù 2 mắt mở lệch nhau
        cfg = BlinkConfig(min_frames=2, cooldown_sec=0.5)
        self.assertTrue(st.result.apply_to_config(cfg))
        det = BlinkGestureDetector(cfg)

        # Nháy mắt trái (mắt trái xuống 0.13, mắt phải mở 0.28) -> left_click
        self.assertIsNone(det.update(0.13, 0.28, 10.00))
        self.assertEqual(det.update(0.13, 0.28, 10.04), "left_click")

        # Nháy mắt phải (mắt phải xuống 0.12, mắt trái mở 0.34) -> right_click
        self.assertIsNone(det.update(0.34, 0.12, 11.00))
        self.assertEqual(det.update(0.34, 0.12, 11.04), "right_click")

    def test_ear_calibration_fails_gracefully_when_no_blinks(self) -> None:
        cal = EarAutoCalibrator(open_duration_sec=1.0, target_blinks=3, max_blink_wait_sec=3.0)
        cal.start(0.0)
        t = 0.0
        st = None
        for i in range(150):
            t = i * 0.033
            st = cal.update(0.30, 0.30, t)
            if st.phase == CalibrationPhase.FAILED:
                break
        assert st is not None
        self.assertEqual(st.phase, CalibrationPhase.FAILED)
        assert st.result is not None
        self.assertFalse(st.result.success)


class TestOfflineVoiceAndDictation(unittest.TestCase):
    def test_word_boundary_prevents_vietnamese_false_positives(self) -> None:
        router = VoiceCommandRouter(VoiceConfig())
        # Không khớp nhầm "mở" vào "một"/"mọi" hay "dán" vào "đang"
        self.assertIsNone(router.match("một người đang đi dạo mọi nơi"))
        self.assertEqual(router.match("xin hãy dán đoạn này"), "paste")
        self.assertEqual(router.match("nhấp đúp vào thư mục"), "double_click")

    def test_inline_dictation_and_dictation_mode_flow(self) -> None:
        received: list[tuple[str, str]] = []
        modes: list[bool] = []
        listener = VoiceListener(
            VoiceConfig(engine="manual"),
            on_action=lambda act, payload: received.append((act, payload)),
            on_mode_change=lambda m: modes.append(m),
        )

        # 1. Gõ một phát trong Command Mode (giữ nguyên dấu & chữ hoa)
        intent = listener.inject_intent("Gõ: Xin chào Việt Nam 2026!")
        self.assertEqual(intent.kind, "dictation")
        self.assertEqual(intent.text, "Xin chào Việt Nam 2026!")
        self.assertEqual(received[-1], ("type_text", "Xin chào Việt Nam 2026!"))

        # 2. Bật chế độ đọc chính tả liên tục
        listener.inject_text("bật gõ chữ")
        self.assertTrue(listener.dictation_mode)
        self.assertEqual(modes[-1], True)

        # 3. Đọc câu dài có chứa từ lệnh -> vẫn gõ văn bản, không bấm nhầm click/scroll
        listener.inject_text("Hôm nay tôi mở báo cáo và nhìn xuống trang cuối")
        self.assertEqual(received[-1], ("type_text", "Hôm nay tôi mở báo cáo và nhìn xuống trang cuối"))

        # 4. Lệnh chỉnh sửa ngắn trong Dictation Mode vẫn hoạt động
        listener.inject_text("xuống dòng")
        self.assertEqual(received[-1][0], "enter")
        listener.inject_text("xóa từ")
        self.assertEqual(received[-1][0], "delete_word")

        # 5. Tắt chế độ đọc chính tả
        listener.inject_text("tắt gõ chữ")
        self.assertFalse(listener.dictation_mode)
        self.assertEqual(modes[-1], False)

    def test_energy_vad_and_offline_backends_mocked(self) -> None:
        # Test VAD tách câu nói sạch
        vad = EnergyVADSegmenter(sample_rate=16000, energy_threshold=0.02, silence_sec=0.25, min_speech_sec=0.15)
        sr = 16000
        silence = np.zeros(int(sr * 0.4), dtype=np.int16)
        t = np.linspace(0, 0.5, int(sr * 0.5), endpoint=False)
        voice_wave = (np.sin(2.0 * np.pi * 440.0 * t) * 10000).astype(np.int16)

        self.assertEqual(vad.process_chunk(silence), [])
        segs = vad.process_chunk(np.concatenate([voice_wave, silence]))
        self.assertEqual(len(segs), 1)
        self.assertGreaterEqual(segs[0].size, voice_wave.size)

        # Test VoskOfflineBackend với mock KaldiRecognizer
        class _FakeKaldi:
            def __init__(self) -> None:
                self.calls = 0

            def AcceptWaveform(self, _data: bytes) -> bool:
                self.calls += 1
                return self.calls >= 2

            def PartialResult(self) -> str:
                return json.dumps({"partial": "nhấp"})

            def Result(self) -> str:
                return json.dumps({"text": "nhấp trái"})

        partials: list[str] = []
        finals: list[str] = []
        vosk_backend = VoskOfflineBackend(VoiceConfig(), Path("models/fake-vosk"), recognizer=_FakeKaldi())
        vosk_backend.process_pcm_bytes(b"\x00\x00" * 400, finals.append, partials.append)
        vosk_backend.process_pcm_bytes(b"\x00\x00" * 400, finals.append, partials.append)
        self.assertEqual(partials, ["nhấp"])
        self.assertEqual(finals, ["nhấp trái"])

        # Test FasterWhisperOfflineBackend với mock WhisperModel
        class _FakeWhisper:
            def transcribe(self, audio_f32: np.ndarray, language: str = "vi", **_kw: object) -> tuple[list[object], object]:
                assert audio_f32.dtype == np.float32
                assert language == "vi"
                return [types.SimpleNamespace(text="Xin chào"), types.SimpleNamespace(text="SENSE")], None

        whisper_backend = FasterWhisperOfflineBackend(
            VoiceConfig(vad_energy_threshold=0.02, vad_silence_sec=0.25),
            model=_FakeWhisper(),
        )
        whisper_finals: list[str] = []
        out = whisper_backend.process_pcm_chunk(np.concatenate([voice_wave, silence]).tobytes(), whisper_finals.append)
        self.assertEqual(out, ["Xin chào SENSE"])
        self.assertEqual(whisper_finals, ["Xin chào SENSE"])

    def test_win32_unicode_sendinput_struct_and_safe_controller(self) -> None:
        if IS_WINDOWS and ctypes.sizeof(ctypes.c_void_p) == 8:
            # Kích thước bắt buộc của Win32 INPUT trên Windows 64-bit
            self.assertEqual(ctypes.sizeof(_INPUT), 40)

        # Kiểm tra chuỗi có dấu tiếng Việt + xuống dòng + emoji ngoài BMP (surrogate pair)
        events = build_unicode_inputs("Việt\n👍")
        # 4 ký tự BMP (8 events) + 1 newline (2 events) + 1 emoji 2 UTF-16 units (4 events) = 14
        self.assertEqual(len(events), 14)
        self.assertEqual(events[0].ki.wScan, ord("V"))
        self.assertEqual(events[0].ki.dwFlags, KEYEVENTF_UNICODE)
        self.assertEqual(events[1].ki.dwFlags, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP)
        self.assertEqual(events[4].ki.wScan, ord("ệ"))

        ctrl = SafeOSController(dry_run=True)
        msg = ctrl.execute_action("type_text", "Xin chào tiếng Việt!")
        self.assertIn("DRY-RUN", msg)
        self.assertEqual(ctrl.dry_backend.history[-1].action, "type_text")
        self.assertEqual(ctrl.dry_backend.history[-1].detail, "Xin chào tiếng Việt!")

        ctrl.execute_action("enter")
        ctrl.execute_action("delete_word")
        ctrl.execute_action("undo")
        self.assertEqual(
            [r.detail for r in ctrl.dry_backend.history[-3:]],
            ["enter", "ctrl+backspace", "ctrl+z"],
        )


class TestClickThroughOverlay(unittest.TestCase):
    def test_overlay_geometry_color_and_arc_clamp(self) -> None:
        self.assertEqual(hex_to_win32_colorref("#010203"), 0x00030201)
        cfg = OverlayConfig(enabled=True, radius_px=26, ring_width_px=4, show_in_dry_run=True)

        spec = compute_overlay_render_spec(500.0, 400.0, 1.0, cfg, paused=False, dictation_mode=True, dry_run=False)
        self.assertTrue(spec.visible)
        self.assertEqual(spec.left + spec.center, 500)
        self.assertEqual(spec.top + spec.center, 400)
        # Không bao giờ wrap về -360.0 (lỗi biến mất cung trong Tk Canvas)
        self.assertAlmostEqual(spec.arc_extent_deg, -359.5, places=2)
        self.assertEqual(spec.badge_text, "GÕ CHỮ")

        # Ẩn khi show_in_dry_run=False trong chế độ dry_run
        cfg_no_dry = OverlayConfig(enabled=True, show_in_dry_run=False)
        spec_hidden = compute_overlay_render_spec(100.0, 100.0, 0.5, cfg_no_dry, dry_run=True)
        self.assertFalse(spec_hidden.visible)

    def test_win32_layered_click_through_window_live(self) -> None:
        if not IS_WINDOWS:
            self.skipTest("Chỉ kiểm chứng Win32 Layered Window trên Windows.")
        root = tk.Tk()
        root.withdraw()
        try:
            ov = DwellOverlayWindow(root, OverlayConfig(enabled=True, show_in_dry_run=True))
            ov.update(320, 240, 0.55, dry_run=True)
            self.assertTrue(ov.is_click_through_active())
            self.assertTrue(bool(ov.applied_exstyle & WS_EX_LAYERED))
            self.assertTrue(bool(ov.applied_exstyle & WS_EX_TRANSPARENT))
            self.assertTrue(bool(ov.applied_exstyle & WS_EX_NOACTIVATE))
            self.assertTrue(bool(ov.applied_exstyle & WS_EX_TOOLWINDOW))
            ov.hide()
            ov.show()
            self.assertTrue(ov.is_click_through_active())
            ov.destroy()
        finally:
            root.destroy()


class TestFittsRegressionAndProfileCompat(unittest.TestCase):
    def test_fitts_ols_regression_effective_tp_and_cli_analyze(self) -> None:
        # Tạo dữ liệu tổng hợp chuẩn xác theo phương trình MT = 0.25 + 0.18 * ID
        baseline_trials = [
            FittsTrial(i + 1, 300.0, w, id_v, round(0.40 + 0.30 * id_v, 4), 1 if i % 3 == 0 else 0, "baseline", "P01", 8.0, (i - 2) * 3.0)
            for i, (w, id_v) in enumerate([(64.0, 2.5), (48.0, 3.1), (36.0, 3.7), (26.0, 4.3), (26.0, 4.3)])
        ]
        adaptive_trials = [
            FittsTrial(i + 1, 300.0, w, id_v, round(0.25 + 0.18 * id_v, 4), 0, "sense_adaptive", "P01", 3.0, (i - 2) * 1.4)
            for i, (w, id_v) in enumerate([(64.0, 2.5), (48.0, 3.1), (36.0, 3.7), (26.0, 4.3), (26.0, 4.3)])
        ]

        reg_a = compute_fitts_regression(baseline_trials)
        reg_b = compute_fitts_regression(adaptive_trials)
        self.assertAlmostEqual(reg_b.intercept_a, 0.25, delta=0.005)
        self.assertAlmostEqual(reg_b.slope_b, 0.18, delta=0.005)
        self.assertGreater(reg_b.r_squared, 0.999)
        self.assertGreater(reg_b.throughput_bps, reg_a.throughput_bps)
        self.assertGreater(reg_b.effective_throughput_bps, reg_a.effective_throughput_bps)

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            csv_a = save_fitts_csv(baseline_trials, tmp_path / "baseline.csv")
            csv_b = save_fitts_csv(adaptive_trials, tmp_path / "adaptive.csv")
            reloaded = load_fitts_csv(csv_b)
            self.assertEqual(len(reloaded), len(adaptive_trials))
            self.assertEqual(reloaded[0].condition, "sense_adaptive")

            rc = cli_main(["--analyze", str(csv_a), str(csv_b), "--report-dir", str(tmp_path / "out")])
            self.assertEqual(rc, 0)
            md_path = tmp_path / "out" / "fitts_report.md"
            svg_path = tmp_path / "out" / "fitts_regression.svg"
            self.assertTrue(md_path.exists())
            self.assertTrue(svg_path.exists())
            md_text = md_path.read_text(encoding="utf-8")
            svg_text = svg_path.read_text(encoding="utf-8")
            self.assertIn("baseline", md_text)
            self.assertIn("sense_adaptive", md_text)
            self.assertIn("<svg", svg_text)
            self.assertIn("R²=", svg_text)

    def test_profile_v1_backward_compatibility(self) -> None:
        v1_payload = {
            "profile_name": "legacy_v1",
            "camera_index": 0,
            "dry_run": True,
            "filter": {"min_cutoff": 1.2, "beta": 0.04, "d_cutoff": 1.0, "deadzone_px": 6.0},
            "head_mapping": {"x_min": 0.3, "x_max": 0.7, "y_min": 0.3, "y_max": 0.7, "invert_x": True, "gain_exponent": 1.2},
            "blink": {"ear_threshold": 0.2, "wink_diff_threshold": 0.05, "min_frames": 2, "long_blink_frames": 12, "cooldown_sec": 0.5},
            "dwell": {"enabled": True, "radius_px": 20.0, "hold_sec": 0.9, "cooldown_sec": 1.0},
            "voice": {"enabled": True, "language": "vi-VN", "commands": {"left_click": ["bam"]}},
        }
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "v1.json"
            p.write_text(json.dumps(v1_payload), encoding="utf-8")
            loaded = SenseProfile.from_json(p)
            self.assertEqual(loaded.profile_name, "legacy_v1")
            self.assertEqual(loaded.head_mapping.mode, "pose_6dof")
            self.assertTrue(loaded.overlay.enabled)
            # Lệnh mới v3 vẫn được tự động bổ sung khi nạp file v1
            self.assertIn("dictation_on", loaded.voice.commands)
            self.assertEqual(loaded.voice.commands["left_click"], ["bam"])

    def test_hud_demo_smoke_ticks_cleanly(self) -> None:
        profile = SenseProfile()
        profile.voice.engine = "manual"
        tracker = SyntheticDemoTracker()
        tracker.start()
        controller = SafeOSController(dry_run=True)
        hud = SenseHUD(profile=profile, tracker=tracker, controller=controller, enable_overlay=True)
        hud.root.withdraw()
        try:
            hud.voice.start()
            # Chạy 3 tick mô phỏng để kiểm tra toàn bộ pipeline HUD + 6-DOF + Dwell + Overlay
            for _ in range(3):
                hud._tick()
                hud.root.update_idletasks()
            hud.voice.inject_text("gõ Xin chào HUD")
            hud._drain_ui_queue()
            hud.root.update()
            self.assertEqual(controller.dry_backend.history[-1].action, "type_text")
            self.assertEqual(controller.dry_backend.history[-1].detail, "Xin chào HUD")
        finally:
            hud._on_close()


if __name__ == "__main__":
    unittest.main()
