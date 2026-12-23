"""Bộ kiểm thử toàn diện Wave 2 (Vòng 1–5): Vision/Signal, Win32 ABI, Accessibility, Voice 2.0, ISO/MacKenzie, E2E CLI & Fuzz."""

from __future__ import annotations

import ctypes
import io
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import types
import unicodedata
import unittest
from unittest.mock import patch

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from sense.audio_feedback import AudioFeedbackPlayer
from sense.calibration import CalibrationPhase, EarAutoCalibrator, _robust_open_baseline
from sense.cli import main as cli_main
from sense.config import (
    BlinkConfig,
    DwellConfig,
    HeadMappingConfig,
    OverlayConfig,
    SenseProfile,
    VoiceConfig,
    apply_profile_preset,
)
from sense.doctor import format_doctor_report, run_doctor
from sense.filters import CursorSmoother2D, OneEuroFilter
from sense.fitts_benchmark import (
    FittsBenchmarkApp,
    FittsTrial,
    _escape_latex,
    compare_fitts_conditions,
    compute_fitts_regression,
    compute_iso_block_metrics,
    compute_iso_projected_dx_ae,
    compute_mackenzie_trajectory_metrics,
    friedman_test_within_subjects,
    generate_fitts_html_report,
    generate_fitts_json_bundle,
    generate_fitts_latex_table,
    generate_fitts_markdown_report,
    holm_bonferroni_adjust,
    paired_t_test,
    save_fitts_csv,
    student_t_crit_95,
    wilcoxon_signed_rank_test,
)
from sense.gestures import (
    BlinkGestureDetector,
    DwellClickDetector,
    HeadPoseMapper,
    ProportionalScrollController,
)
from sense.head_pose import (
    MODEL_POINTS_10_3D_MM,
    MODEL_POINTS_3D_MM,
    RIGID_POSE_LANDMARK_IDS_10,
    HeadPoseEstimator6DOF,
    build_camera_matrix,
    compute_mar_landmark_weights,
    matrix_to_rodrigues,
    project_points_3d,
    rotation_matrix_from_euler,
)
from sense.os_controller import (
    IS_WINDOWS,
    WIN32_BOOL,
    SafeOSController,
    Win32Backend,
    _HARDWAREINPUT,
    _INPUT,
    _INPUT_UNION,
    _KEYBDINPUT,
    _MOUSEINPUT,
    enable_per_monitor_dpi_awareness,
)
from sense.overlay import compute_overlay_render_spec
from sense.radial_menu import clamp_radial_center, resolve_radial_sector
from sense.vision_tracker import (
    MOUTH_IDX,
    USER_LEFT_EYE_IDX,
    USER_LEFT_IRIS_IDX,
    USER_RIGHT_EYE_IDX,
    USER_RIGHT_IRIS_IDX,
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
    resample_pcm_to_16k,
)


class TestWave2VisionSignalAndCalibration(unittest.TestCase):
    def test_6dof_10_rigid_landmarks_roll_guard_portrait_and_1080p_scale(self) -> None:
        # 1. Portrait 720x1280 vẫn hội tụ chuẩn với 10 mốc hộp sọ cứng
        K_port = build_camera_matrix(720, 1280)
        K_land = build_camera_matrix(1280, 720)
        self.assertAlmostEqual(K_port[0, 0], K_land[0, 0], places=4)

        rvec = matrix_to_rodrigues(rotation_matrix_from_euler(14.0, -9.0, 6.0))
        tvec = np.array([20.0, -15.0, 580.0], dtype=np.float64)
        pts10 = project_points_3d(MODEL_POINTS_10_3D_MM, rvec, tvec, K_port)

        est = HeadPoseEstimator6DOF(prefer_cv2=False)
        pose = est.estimate(pts10, 720, 1280)
        self.assertTrue(pose.valid)
        self.assertAlmostEqual(pose.yaw_deg, 14.0, delta=0.3)
        self.assertAlmostEqual(pose.pitch_deg, -9.0, delta=0.3)

        # 2. Chặn nghiệm lật ngược |roll| > 65° (roll=160°)
        r_flip = matrix_to_rodrigues(rotation_matrix_from_euler(0.0, 0.0, 160.0))
        pts_flip = project_points_3d(MODEL_POINTS_3D_MM, r_flip, np.array([0.0, 0.0, 600.0]), K_land)
        pose_flip = est.estimate(pts_flip, 1280, 720)
        self.assertFalse(pose_flip.valid)

        # 3. Trọng số MAR sigmoid giảm liên tục (không nhảy bậc)
        w_closed = compute_mar_landmark_weights(10, 0.10)
        w_mid = compute_mar_landmark_weights(10, 0.30)
        w_open = compute_mar_landmark_weights(10, 0.55)
        self.assertGreater(w_closed[1], w_mid[1])
        self.assertGreater(w_mid[1], w_open[1])

    def test_one_euro_fps_invariance_edge_relaxed_deadzone_and_2frame_spike_gate(self) -> None:
        # 1. One-Euro dùng mẫu thô trước (_x_filter.y): vận tốc ước lượng đồng nhất 15 vs 30 vs 60 FPS
        eds = []
        for fps in (15, 30, 60):
            f = OneEuroFilter(min_cutoff=1.0, beta=0.05, d_cutoff=1.0)
            dt = 1.0 / fps
            for i in range(fps * 2):
                f.update(100.0 + 40.0 * (i * dt), i * dt)
            eds.append(f._dx_filter.s)
        self.assertLess(max(eds) - min(eds), 2.5)

        # 2. Edge-Relaxed Deadzone chạm trọn vẹn mép/góc màn hình (1919, 0) bất chấp deadzone=15px
        sm = CursorSmoother2D(min_cutoff=2.0, beta=0.1, deadzone_px=15.0, edge_relax_px=25.0)
        sm.set_screen_bounds(0, 0, 1920, 1080)
        sm.update(1800.0, 100.0, 0.0)
        pos = (0.0, 0.0)
        for i in range(1, 50):
            pos = sm.update(1919.0, 0.0, i * 0.033)
        self.assertGreater(pos[0], 1918.0)
        self.assertLess(pos[1], 1.0)

        # 3. 2-Frame Consistency Gate: quay đầu nhanh thật KHÔNG bị rớt 50% khung hình xen kẽ
        sm_fast = CursorSmoother2D(deadzone_px=0.0, max_spike_px=250.0)
        sm_fast.update(100.0, 500.0, 0.0)
        xs_out = []
        for i in range(1, 8):
            nx, _ = sm_fast.update(100.0 + i * 320.0, 500.0, i * 0.033)
            xs_out.append(nx)
        # Sau frame 1 giữ kiểm chứng, các frame 2..7 phải tiến liên tục không bị khựng xen kẽ
        moving_steps = sum(1 for a, b in zip(xs_out[1:], xs_out[2:]) if b > a + 20.0)
        self.assertGreaterEqual(moving_steps, 4)

        # 4. dt lớn sau Pause (20s) không teleport
        sm_res = CursorSmoother2D(min_cutoff=1.0, beta=0.05, deadzone_px=0.0)
        sm_res.update(200.0, 200.0, 0.0)
        rx, ry = sm_res.update(800.0, 200.0, 20.0)
        self.assertLess(rx, 420.0)

        # 5. Precision / Sniper mode nén biên độ chuyển động ~0.3x
        sm_p = CursorSmoother2D(min_cutoff=5.0, beta=0.1, deadzone_px=0.0)
        sm_p.update(500.0, 500.0, 0.0)
        sm_p.set_precision_mode(True, speed_scale=0.30)
        for i in range(1, 20):
            px, _ = sm_p.update(600.0, 500.0, i * 0.033)
        self.assertLess(px, 536.0)
        self.assertGreater(px, 520.0)

    def test_pose_compensated_blink_refractory_hysteresis_and_smart_dwell(self) -> None:
        # 1. Nhìn xuống (pitch=+24°) làm EAR tụt nhẹ xuống 0.19 -> KHÔNG kích toggle_pause giả
        det = BlinkGestureDetector(
            BlinkConfig(ear_threshold=0.22, min_frames=2, long_blink_frames=4, cooldown_sec=0.3, pose_compensation=True)
        )
        for i in range(8):
            self.assertIsNone(det.update(0.19, 0.19, 1.0 + i * 0.033, pitch_deg=24.0, yaw_deg=0.0))

        # 2. Chớp tự nhiên 2 mắt lệch pha 1 frame -> bilateral refractory chặn left_click giả!
        det2 = BlinkGestureDetector(
            BlinkConfig(ear_threshold=0.22, wink_diff_threshold=0.06, min_frames=2, cooldown_sec=0.3, bilateral_refractory_sec=0.16)
        )
        self.assertIsNone(det2.update(0.13, 0.13, 1.00))
        self.assertIsNone(det2.update(0.13, 0.13, 1.033))
        # Mắt phải mở trước 2 frame trong cửa sổ refractory -> không kích left_click giả
        self.assertIsNone(det2.update(0.13, 0.31, 1.066))
        self.assertIsNone(det2.update(0.13, 0.31, 1.099))

        # 3. Schmitt hysteresis: mắt mỏi dao động sát ngưỡng (0.205 / 0.225) không nhả latch & không spam
        det3 = BlinkGestureDetector(
            BlinkConfig(ear_threshold=0.22, wink_diff_threshold=0.06, min_frames=2, cooldown_sec=0.2, hysteresis_margin=0.025)
        )
        self.assertIsNone(det3.update(0.14, 0.32, 1.00))
        self.assertEqual(det3.update(0.14, 0.32, 1.04), "left_click")
        # Chỉ mở lên 0.225 (< 0.22 + 0.025 = 0.245) rồi tụt lại -> latch vẫn giữ!
        self.assertIsNone(det3.update(0.225, 0.32, 1.40))
        self.assertIsNone(det3.update(0.14, 0.32, 1.44))
        self.assertIsNone(det3.update(0.14, 0.32, 1.48))

        # 4. Camera lag 0.5s không biến 1 frame nhắm thành toggle_pause giả
        det4 = BlinkGestureDetector(BlinkConfig(ear_threshold=0.22, long_blink_frames=4, cooldown_sec=0.2))
        self.assertIsNone(det4.update(0.11, 0.11, 1.00))
        self.assertIsNone(det4.update(0.11, 0.11, 1.55))  # dt = 0.55 > 0.25 -> reset chuỗi

        # 5. Smart Dwell: Stale-frame guard + Drag-safe + Leaky decay
        dwell = DwellClickDetector(
            DwellConfig(enabled=True, radius_px=20.0, hold_sec=0.8, cooldown_sec=0.5, leaky_decay_rate=2.0, drag_safe=True, drag_min_distance_px=40.0, stale_frame_sec=0.4)
        )
        dwell.update(200.0, 200.0, 0.0)
        st_mid = dwell.update(202.0, 200.0, 0.6)
        self.assertGreater(st_mid.progress, 0.7)
        # Nhích nhẹ ra vành đệm (25px) trong 0.05s -> tụt nhẹ nhờ leaky decay, KHÔNG cắt về 0 ngay!
        st_leak = dwell.update(225.0, 200.0, 0.65)
        self.assertGreater(st_leak.progress, 0.4)
        # Frame quá cũ (camera treo 1.0s) -> chặn tuyệt đối Phantom Click
        st_stale = dwell.update(202.0, 200.0, 1.2, frame_age_sec=1.0)
        self.assertFalse(st_stale.triggered)
        self.assertEqual(st_stale.progress, 0.0)
        # Drag-safe: khi vừa bắt đầu kéo tại (200,200) mà chưa đi quá 40px -> không tự hủy kéo
        self.assertFalse(dwell.update(205.0, 205.0, 2.0, is_dragging=True).triggered)
        self.assertFalse(dwell.update(205.0, 205.0, 4.0, is_dragging=True).triggered)

    def test_calibration_noisy_reject_and_phase2_auto_unstuck(self) -> None:
        # 1. Tín hiệu nhiễu nặng không bị che giấu bởi trần 0.045
        rng = np.random.default_rng(7)
        noisy_vals = (0.30 + rng.normal(0.0, 0.11, size=60)).clip(0.05, 0.75).tolist()
        _med, std = _robust_open_baseline(noisy_vals)
        self.assertGreater(std, 0.07)

        cal_noisy = EarAutoCalibrator(open_duration_sec=1.0, target_blinks=3)
        cal_noisy.start(0.0)
        st = None
        for i, v in enumerate(noisy_vals):
            st = cal_noisy.update(v, v, i * 0.025)
        assert st is not None
        self.assertEqual(st.phase, CalibrationPhase.FAILED)

        # 2. Pha 2 tự giải kẹt _in_blink nếu mắt hạ nhẹ dưới exit_thr quá max_blink_duration_sec
        cal = EarAutoCalibrator(open_duration_sec=1.0, target_blinks=2, max_blink_duration_sec=0.8)
        cal.start(0.0)
        t = 0.0
        for i in range(36):
            t = i * 0.033
            st = cal.update(0.32, 0.32, t)
        self.assertEqual(st.phase, CalibrationPhase.BLINKS)
        # Nhìn xuống lơ lửng tại 0.24 (< exit_thr ~0.272) sau khi nhắm 1 lần trong 1.2s -> tự giải kẹt!
        t += 0.033
        cal.update(0.14, 0.14, t)
        for _ in range(40):
            t += 0.033
            cal.update(0.24, 0.24, t)
        self.assertFalse(cal._in_blink)
        # Sau đó nháy 2 lần bình thường vẫn hoàn tất thành công
        for _ in range(2):
            for j in range(10):
                t += 0.033
                v = 0.12 if 2 <= j <= 4 else 0.31
                st = cal.update(v, v, t)
        self.assertEqual(st.phase, CalibrationPhase.COMPLETED)

    def test_proportional_scroll_iris_fine_and_mediapipe_tasks_adapter(self) -> None:
        # 1. ProportionalScrollController
        sc = ProportionalScrollController(deadzone_deg=4.0, gain=1.2)
        sc.start(0.0, 0.0)
        self.assertEqual(sc.update(2.0, 0.1), 0)  # trong deadzone
        total_notches = sum(sc.update(14.0, 0.1 + i * 0.05) for i in range(1, 15))
        self.assertLess(total_notches, -3)  # gật xuống -> cuộn xuống (âm)

        # 2. Trích xuất Iris-Fine từ 478 landmarks
        lms = [types.SimpleNamespace(x=0.5, y=0.5, z=0.0) for _ in range(478)]
        w, h = 1280, 720
        K = build_camera_matrix(w, h)
        pts10 = project_points_3d(MODEL_POINTS_10_3D_MM, np.zeros(3), np.array([0.0, 0.0, 600.0]), K)
        for lm_id, (px, py) in zip(RIGID_POSE_LANDMARK_IDS_10, pts10):
            lms[lm_id] = types.SimpleNamespace(x=float(px / w), y=float(py / h), z=0.0)

        def _place_eye(indices: tuple[int, ...], cx: float, cy: float) -> None:
            pts = [(cx - 25, cy), (cx - 10, cy - 8), (cx + 10, cy - 8), (cx + 25, cy), (cx + 10, cy + 8), (cx - 10, cy + 8)]
            for idx, (ex, ey) in zip(indices, pts):
                lms[idx] = types.SimpleNamespace(x=ex / w, y=ey / h, z=0.0)

        _place_eye(USER_LEFT_EYE_IDX, 730.0, 290.0)
        _place_eye(USER_RIGHT_EYE_IDX, 550.0, 290.0)
        # Đặt mống mắt lệch sang trái ảnh (-5px -> liếc phải màn hình -> iris_offset_x > 0)
        lms[USER_LEFT_IRIS_IDX[0]] = types.SimpleNamespace(x=725.0 / w, y=290.0 / h, z=0.0)
        lms[USER_RIGHT_IRIS_IDX[0]] = types.SimpleNamespace(x=545.0 / w, y=290.0 / h, z=0.0)
        for idx, (mx, my) in zip(MOUTH_IDX, [(600, 420), (680, 420), (640, 412), (640, 428)]):
            lms[idx] = types.SimpleNamespace(x=mx / w, y=my / h, z=0.0)

        tel = extract_telemetry_from_landmarks(lms, w, h, 1.0, HeadPoseEstimator6DOF(prefer_cv2=False))
        self.assertIsNotNone(tel.iris_offset_x)
        assert tel.iris_offset_x is not None
        self.assertGreater(tel.iris_offset_x, 0.2)

        # 3. WebcamFaceTracker hỗ trợ MediaPipe Tasks API (khi mp.solutions đã bị xóa)
        with tempfile.TemporaryDirectory() as tmp:
            fake_model = Path(tmp) / "face_landmarker.task"
            fake_model.write_bytes(b"fake-tflite-model")

            class _FakeCap:
                def isOpened(self) -> bool:
                    return True

                def set(self, *_a: object) -> bool:
                    return True

                def read(self) -> tuple[bool, np.ndarray]:
                    return True, np.zeros((480, 640, 3), dtype=np.uint8)

                def release(self) -> None:
                    return None

            class _FakeLandmarker:
                def detect(self, _img: object) -> object:
                    return types.SimpleNamespace(face_landmarks=[lms])

                def close(self) -> None:
                    return None

            fake_cv2 = types.SimpleNamespace(
                CAP_PROP_BUFFERSIZE=38,
                CAP_PROP_FRAME_WIDTH=3,
                CAP_PROP_FRAME_HEIGHT=4,
                COLOR_BGR2RGB=4,
                VideoCapture=lambda _idx: _FakeCap(),
                cvtColor=lambda f, _c: f.copy(),
                flip=lambda f, _d: f[:, ::-1].copy(),
            )
            fake_vision = types.SimpleNamespace(
                FaceLandmarkerOptions=lambda **kw: kw,
                FaceLandmarker=types.SimpleNamespace(create_from_options=lambda _opts: _FakeLandmarker()),
            )
            fake_mp = types.SimpleNamespace(
                tasks=types.SimpleNamespace(
                    BaseOptions=lambda model_asset_path: model_asset_path,
                    vision=fake_vision,
                ),
                ImageFormat=types.SimpleNamespace(SRGB=1),
                Image=lambda image_format, data: (image_format, data),
            )
            with patch.dict(sys.modules, {"cv2": fake_cv2, "mediapipe": fake_mp}):
                tracker = WebcamFaceTracker(threaded=False, landmarker_model_path=str(fake_model))
                tracker.start()
                out_tel = tracker.read()
                self.assertEqual(out_tel.source, "mediapipe-tasks")
                self.assertTrue(out_tel.face_detected)
                tracker.close()


class TestWave2Win32ABIAccessibilityAndDoctor(unittest.TestCase):
    def test_win32_ctypes_abi_dpi_idempotent_and_smart_override(self) -> None:
        # 1. Xác minh kích thước & offset ABI Win32 trên Windows 64-bit
        if IS_WINDOWS and ctypes.sizeof(ctypes.c_void_p) == 8:
            self.assertEqual(ctypes.sizeof(_INPUT), 40)
            self.assertEqual(ctypes.sizeof(_MOUSEINPUT), 32)
            self.assertEqual(ctypes.sizeof(_KEYBDINPUT), 24)
            self.assertEqual(ctypes.sizeof(_INPUT_UNION), 32)
            self.assertEqual(_INPUT.mi.offset, 8)
            self.assertEqual(WIN32_BOOL, ctypes.c_int)

            # DPI idempotent: gọi 3 lần liên tiếp phải trả cùng giá trị (không rơi xuống system-dpi)
            d1 = enable_per_monitor_dpi_awareness()
            d2 = enable_per_monitor_dpi_awareness()
            d3 = enable_per_monitor_dpi_awareness()
            self.assertEqual(d1, d2)
            self.assertEqual(d2, d3)

        # 2. Manual Override tự gia hạn + UAC GetCursorPos=False không gây override giả + không nuốt type_text
        cursor_pos = [200, 200]
        get_pos_ok = [True]

        class _MockU32:
            def GetSystemMetrics(self, idx: int) -> int:
                return 1920 if idx in (0, 78) else (1080 if idx in (1, 79) else 0)

            def MapVirtualKeyW(self, vk: int, _m: int) -> int:
                return vk

            def SetCursorPos(self, x: int, y: int) -> int:
                cursor_pos[0], cursor_pos[1] = x, y
                return 1

            def GetCursorPos(self, pt_ptr: object) -> int:
                if not get_pos_ok[0]:
                    return 0
                pt = pt_ptr._obj  # type: ignore[attr-defined]
                pt.x, pt.y = cursor_pos[0], cursor_pos[1]
                return 1

            def GetAsyncKeyState(self, _vk: int) -> int:
                return 0

            def SendInput(self, count: int, _buf: object, _size: int) -> int:
                return count

        backend = Win32Backend(user32=_MockU32())
        ctrl = SafeOSController(
            dry_run=False,
            live_backend=backend,
            manual_override_px=48.0,
            manual_override_min_px=18.0,
            manual_override_vel_px_s=400.0,
            manual_override_sec=2.0,
        )
        ctrl.move(200, 200, now=1.0)
        # UAC làm GetCursorPos trả 0 -> KHÔNG kích hoạt override giả
        get_pos_ok[0] = False
        ctrl.move(210, 210, now=1.033)
        self.assertFalse(ctrl.is_manual_override_active(now=1.05))
        get_pos_ok[0] = True

        # Di chuột nhẹ 22px trong 0.033s (v = 666 px/s > 400) -> kích hoạt override mượt mà!
        cursor_pos[0] = 222
        self.assertFalse(ctrl.move(200, 200, now=1.033))
        self.assertTrue(ctrl.is_manual_override_active(now=1.05))

        # Trong lúc override, người dùng vẫn tiếp tục di chuột ở t=2.5 -> gia hạn override tới 4.5s!
        cursor_pos[0] = 280
        ctrl.move(200, 200, now=2.5)
        self.assertTrue(ctrl.is_manual_override_active(now=3.8))

        # Dictation type_text KHÔNG bị nuốt trong lúc override
        msg_type = ctrl.execute_action("type_text", "Xin chào", now=3.8)
        self.assertIn("Gõ chữ", msg_type)

        # double_click / right_click tự giải phóng cờ dragging
        ctrl.execute_action("drag_start", now=5.0)
        self.assertTrue(ctrl.dragging)
        ctrl.execute_action("double_click", now=5.1)
        self.assertFalse(ctrl.dragging)

    def test_overlay_dpi_scale_radial_menu_earcons_and_doctor(self) -> None:
        # 1. Overlay tự mở rộng kích thước cửa sổ theo DPI 2.0x và hiển thị badge mới
        cfg = OverlayConfig(enabled=True, radius_px=20, show_in_dry_run=True)
        spec_1x = compute_overlay_render_spec(500, 400, 0.5, cfg, precision_mode=True, dpi_scale=1.0)
        spec_2x = compute_overlay_render_spec(500, 400, 0.5, cfg, precision_mode=True, dpi_scale=2.0)
        self.assertGreater(spec_2x.window_size, spec_1x.window_size)
        self.assertEqual(spec_2x.badge_text, "Ngắm chậm")

        spec_scroll = compute_overlay_render_spec(500, 400, 0.8, cfg, scroll_mode=True)
        self.assertEqual(spec_scroll.badge_text, "Đang cuộn")
        self.assertEqual(spec_scroll.arc_extent_deg, 0.0)

        # 2. Radial Quick Menu hình học 8 ô & kẹp mép màn hình
        self.assertIsNone(resolve_radial_sector(500, 500, 505, 505, 38, 128, 8))  # vùng tâm hủy
        self.assertEqual(resolve_radial_sector(500, 500, 500, 420, 38, 128, 8), 0)  # hướng 12 giờ
        self.assertEqual(resolve_radial_sector(500, 500, 580, 500, 38, 128, 8), 2)  # hướng 3 giờ
        cx, cy = clamp_radial_center(10, 10, 128, (0, 0, 1920, 1080))
        self.assertGreaterEqual(cx, 140)
        self.assertGreaterEqual(cy, 140)

        # 3. Audio Earcons non-blocking với mock beep
        beeps: list[tuple[int, int]] = []
        player = AudioFeedbackPlayer(enabled=True, beep_fn=lambda f, d: beeps.append((f, d)))
        self.assertTrue(player.play("drag_start"))
        time.sleep(0.08)
        player.close()
        self.assertEqual(len(beeps), 2)

        # 4. System Doctor & Profile Presets
        checks = run_doctor(probe_hardware=False)
        report = format_doctor_report(checks)
        self.assertIn("SENSE SYSTEM DOCTOR", report)
        self.assertIn("Python & Win32 ABI", report)

        prof = SenseProfile()
        self.assertTrue(apply_profile_preset(prof, "tremor_assist"))
        self.assertEqual(prof.profile_name, "preset_tremor_assist")
        self.assertLess(prof.filter.min_cutoff, 0.6)


class TestWave2Voice20FittsMacKenzieAndE2E(unittest.TestCase):
    def test_vad_dc_removal_noise_lockup_recovery_and_48khz_resample(self) -> None:
        # 1. DC bias mạnh (5000) KHÔNG đánh lừa VAD
        vad_dc = EnergyVADSegmenter(sample_rate=16000, energy_threshold=0.015, silence_sec=0.2)
        dc_only = np.full(16000, 5000, dtype=np.int16)
        self.assertEqual(vad_dc.process_chunk(dc_only), [])

        # 2. Quạt nền ồn liên tục rms=0.045 (> threshold 0.015) từ đầu -> Minimum-Statistics tự nâng noise_floor và thoát kẹt!
        rng = np.random.default_rng(123)
        vad_fan = EnergyVADSegmenter(sample_rate=16000, energy_threshold=0.015, silence_sec=0.25, max_phrase_sec=3.0)
        fan_noise = (rng.normal(0.0, 0.045, size=16000 * 4) * 32767).clip(-32767, 32767).astype(np.int16)
        vad_fan.process_chunk(fan_noise)
        self.assertGreater(vad_fan.effective_threshold, 0.05)

        # 3. Resample 48kHz -> 16kHz cho Faster-Whisper giữ đúng độ dài và tần số
        t48 = np.linspace(0.0, 1.0, 48000, endpoint=False)
        sig48 = (np.sin(2.0 * np.pi * 440.0 * t48) * 12000).astype(np.int16)
        out16 = resample_pcm_to_16k(sig48, 48000)
        self.assertEqual(out16.dtype, np.float32)
        self.assertEqual(out16.size, 16000)

        # 4. FasterWhisperOfflineBackend gọi resample khi sample_rate=48000
        seen_len = []

        class _FakeW:
            def transcribe(self, audio: np.ndarray, **_kw: object) -> tuple[list[object], object]:
                seen_len.append(audio.size)
                return [types.SimpleNamespace(text="kiểm tra bốn tám")], None

        wb = FasterWhisperOfflineBackend(VoiceConfig(sample_rate=48000), model=_FakeW())
        txt = wb.transcribe_pcm_int16(sig48)
        self.assertEqual(txt, "kiểm tra bốn tám")
        self.assertEqual(seen_len[0], 16000)

    def test_dictation_20_vietnamese_safety_itn_macros_and_delete_last_chunk(self) -> None:
        pp = DictationPostProcessor(auto_space=True, spoken_punctuation=True, auto_capitalize=True, auto_proper_nouns=True, enable_itn=True)
        # Không phá câu tiếng Việt thật chứa "chấm bài", "nước chấm", "dầu hôi", "bà chăm"
        self.assertEqual(pp.format_chunk("cô giáo chấm bài và ăn nước chấm"), "Cô giáo chấm bài và ăn nước chấm")
        pp.reset()
        self.assertEqual(pp.format_chunk("mua dầu hôi với bà chăm"), "Mua dầu hôi với bà chăm")
        # Chống nhân đôi dấu câu khi Whisper đã tự chấm & chuẩn hóa NFC + tên riêng + ITN
        pp.reset()
        nfd_input = unicodedata.normalize("NFD", "việt nam. chấm")
        out = pp.format_chunk(nfd_input)
        self.assertEqual(out, "Việt Nam.")
        self.assertEqual(out, unicodedata.normalize("NFC", out))

        # ITN email "thanh a cong gmail dấu chấm com" -> ghép gọn tên miền email!
        pp.reset()
        self.assertEqual(pp.format_chunk("thanh a cong gmail dấu chấm com"), "Thanh@gmail.com")

        # VoiceListener: Macro + "xóa câu vừa nói" -> delete_chars đúng độ dài
        events: list[tuple[str, str]] = []
        listener = VoiceListener(VoiceConfig(engine="manual"), on_action=lambda a, p: events.append((a, p)))
        listener.set_dictation_mode(True)
        listener.inject_text("chèn cảm ơn")
        self.assertEqual(events[-1], ("type_text", "Cảm ơn bạn rất nhiều!"))
        listener.inject_text("xóa câu vừa nói")
        self.assertEqual(events[-1], ("delete_chars", str(len("Cảm ơn bạn rất nhiều!"))))

        # Vosk Grammar Mode động + FinalResult
        grammar_calls: list[str] = []

        class _FakeVoskRec:
            def SetGrammar(self, g: str) -> None:
                grammar_calls.append(g)

            def FinalResult(self) -> str:
                return json.dumps({"text": "câu cuối cùng"})

        vb = VoskOfflineBackend(VoiceConfig(vosk_grammar_enabled=True), Path("models/fake"), recognizer=_FakeVoskRec(), grammar_phrases=["nhấp trái"])
        vb.set_dictation_mode(False)
        vb.set_dictation_mode(True)
        self.assertIn("nhấp trái", grammar_calls[0])
        self.assertEqual(grammar_calls[1], "[]")
        finals: list[str] = []
        vb.flush_final(finals.append)
        self.assertEqual(finals, ["câu cuối cùng"])

    def test_iso9241_law_of_cosines_mackenzie_2001_paired_stats_html_json_and_latex(self) -> None:
        # 1. Law of Cosines ISO 9241-9 với 2 đầu đều click thiếu đích -10px -> Ae = D - 20 (không phải D - 10)
        c, dx, ae = compute_iso_projected_dx_ae((10.0, 0.0), (200.0, 0.0), (190.0, 0.0))
        self.assertAlmostEqual(c, 190.0, places=4)
        self.assertAlmostEqual(dx, -10.0, places=4)
        self.assertAlmostEqual(ae, 180.0, places=4)

        # 2. 7 chỉ số quỹ đạo MacKenzie (2001)
        pts = [(0.0, 0.0), (50.0, 12.0), (100.0, -8.0), (150.0, 6.0), (200.0, 2.0), (235.0, 0.0), (202.0, 1.0)]
        tm = compute_mackenzie_trajectory_metrics(pts, (0.0, 0.0), (200.0, 0.0), target_radius_px=15.0)
        self.assertEqual(tm.tre, 1)  # vào đích tại (200,2), vọt ra (235,0), quay lại (202,1)
        self.assertGreaterEqual(tm.tac, 2)
        self.assertGreaterEqual(tm.mdc, 1)
        self.assertGreater(tm.mv_px, 0.0)
        self.assertGreater(tm.me_px, 0.0)

        # 3. SDx == 0 không ép sàn 4px tạo TPe ảo
        same_dx_trials = [FittsTrial(i + 1, 300.0, 50.0, 2.8, 0.9, 0, "deg", "P01", 5.0, 5.0) for i in range(4)]
        blk = compute_iso_block_metrics(same_dx_trials)[0]
        self.assertTrue(blk.degenerate_we)
        self.assertAlmostEqual(blk.effective_width_px, 50.0, places=2)

        # 4. Student's t_95 chính xác tại df=3 (3.1824 != 1.96)
        self.assertAlmostEqual(student_t_crit_95(3), 3.1824, places=3)

        # 5. Paired t-test, Wilcoxon, Holm-Bonferroni & Friedman
        t_val, p_t, dz = paired_t_test([1.0, 1.2, 1.4, 1.6, 1.8, 2.0], [2.1, 2.4, 2.5, 2.8, 2.9, 3.2])
        self.assertGreater(t_val, 10.0)
        self.assertLess(p_t, 0.001)
        self.assertGreater(dz, 4.0)
        _w, p_wil = wilcoxon_signed_rank_test([1.0, 1.2, 1.4, 1.6, 1.8, 2.0], [2.1, 2.4, 2.5, 2.8, 2.9, 3.2])
        self.assertLess(p_wil, 0.05)
        self.assertEqual(holm_bonferroni_adjust([0.01, 0.04, 0.20]), [0.03, 0.08, 0.2])
        q_fr, p_fr = friedman_test_within_subjects([[1.0, 2.0, 3.2], [1.1, 2.2, 3.5], [0.9, 1.9, 3.0], [1.2, 2.1, 3.3], [1.0, 2.3, 3.6]])
        self.assertGreater(q_fr, 8.0)
        self.assertLess(p_fr, 0.01)

        # 6. Escape đủ 10 ký tự LaTeX + Xuất JSON bundle & HTML tương tác
        escaped = _escape_latex(r"a_b & c% $1 #2 {3} ~^ \x")
        for token in (r"\_", r"\&", r"\%", r"\$", r"\#", r"\{", r"\}", r"\textasciitilde{}", r"\textasciicircum{}", r"\textbackslash{}"):
            self.assertIn(token, escaped)

        grouped = {
            "base_A": [
                FittsTrial(i + 1, 300, 48, 2.85, 1.25 + p * 0.05, 0, "base_A", f"P0{p}", 8.0, (-6.0 if i % 2 == 0 else 7.0), True, 298.0, 1, 2, 2, 1, 6.5, 5.2, 0.8)
                for p in range(1, 5)
                for i in range(4)
            ],
            "sense_B": [
                FittsTrial(i + 1, 300, 48, 2.85, 0.80 + p * 0.04, 0, "sense_B", f"P0{p}", 3.0, (-2.5 if i % 2 == 0 else 3.0), True, 300.0, 0, 1, 1, 0, 2.8, 2.1, 0.2)
                for p in range(1, 5)
                for i in range(4)
            ],
        }
        comps = compare_fitts_conditions(grouped)
        self.assertEqual(comps[0].design, "within-subjects (paired)")
        self.assertLess(comps[0].p_value, 0.01)

        with tempfile.TemporaryDirectory() as tmp:
            tp = Path(tmp)
            bundle = generate_fitts_json_bundle(grouped, tp / "bundle.json")
            self.assertEqual(bundle["schema"], "sense-fitts-iso9241-9-v2")
            self.assertTrue((tp / "bundle.json").is_file())
            html_path = generate_fitts_html_report(grouped, tp / "report.html")
            html_text = html_path.read_text(encoding="utf-8")
            self.assertIn("<svg", html_text)
            self.assertIn("within-subjects (paired)", html_text)
            md = generate_fitts_markdown_report(grouped)
            self.assertIn("MacKenzie", md)
            tex = generate_fitts_latex_table(grouped)
            self.assertIn("R^2_{ID_e}", tex)

    def test_fitts_benchmark_app_click_motion_and_early_close_autosave(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_csv = Path(tmp) / "early.csv"
            app = FittsBenchmarkApp(output_csv=out_csv, num_targets=7, iso_single_click=True, practice_block=False)
            app.root.withdraw()
            try:
                order = app._target_order()
                ring_r, _w = app._current_ring_spec()
                x0, y0 = app._target_pos(order[0], ring_r)
                app._on_click(types.SimpleNamespace(x=x0, y=y0))
                x1, y1 = app._target_pos(order[1], ring_r)
                app._on_motion(types.SimpleNamespace(x=(x0 + x1) * 0.5, y=(y0 + y1) * 0.5 + 8.0))
                app._on_click(types.SimpleNamespace(x=x1 + 3.0, y=y1))
                self.assertEqual(len(app.trials), 1)
                self.assertIsNotNone(app.trials[0].effective_distance_px)
                self.assertIsNotNone(app.trials[0].me_px)
            finally:
                app._on_close()
            # Đóng sớm giữa chừng vẫn tự lưu CSV, không mất dữ liệu!
            self.assertTrue(out_csv.is_file())

    def test_config_fuzz_concurrency_and_subprocess_cli_e2e(self) -> None:
        # 1. Config fuzz với Infinity / NaN / "false" / null / sai kiểu -> không bao giờ OverflowError
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "fuzz.json"
            bad.write_text(
                '{"camera_index": Infinity, "dry_run": "false", "blink": {"left_open_ear": "invalid", "min_frames": 20, "long_blink_frames": 5}, "voice": {"commands": {"left_click": [null, "bam"]}}}',
                encoding="utf-8",
            )
            prof = SenseProfile.from_json(bad)
            self.assertEqual(prof.camera_index, 0)
            self.assertFalse(prof.dry_run)
            self.assertIsNone(prof.blink.left_open_ear)
            self.assertGreater(prof.blink.long_blink_frames, prof.blink.min_frames)
            self.assertEqual(prof.voice.commands["left_click"], ["bam"])

            # 2. Concurrency stress trên VoiceListener
            results: list[tuple[str, str]] = []
            listener = VoiceListener(VoiceConfig(engine="manual"), on_action=lambda a, p: results.append((a, p)))
            errors: list[Exception] = []

            def _worker(tid: int) -> None:
                try:
                    for k in range(25):
                        listener.set_dictation_mode(k % 2 == 0)
                        listener.inject_text(f"xin chào {tid} {k}" if k % 2 == 0 else "nhấp trái")
                except Exception as exc:
                    errors.append(exc)

            threads = [threading.Thread(target=_worker, args=(i,)) for i in range(4)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            self.assertEqual(errors, [])

            # 3. Subprocess CLI E2E thật trên Windows UTF-8 (`--doctor --json` & `--analyze --html --json --latex`)
            env = dict(os.environ)
            env["PYTHONPATH"] = str(ROOT / "src")
            p_doc = subprocess.run(
                [sys.executable, "-m", "sense", "--doctor", "--json"],
                cwd=str(ROOT),
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=20,
            )
            self.assertIn(p_doc.returncode, (0, 1))
            parsed_doc = json.loads(p_doc.stdout)
            self.assertIn("checks", parsed_doc)

            c_path = save_fitts_csv(
                [
                    FittsTrial(1, 300, 48, 2.85, 0.9, 0, "e2e", "P01", 4.0, -3.0, True, 297.0),
                    FittsTrial(2, 300, 48, 2.85, 0.85, 0, "e2e", "P01", 5.0, 4.0, True, 304.0),
                ],
                Path(tmp) / "e2e.csv",
            )
            rep_dir = Path(tmp) / "e2e_rep"
            p_an = subprocess.run(
                [sys.executable, "-m", "sense", "--analyze", str(c_path), "--report-dir", str(rep_dir), "--latex", "--json", "--html"],
                cwd=str(ROOT),
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=20,
            )
            self.assertEqual(p_an.returncode, 0, msg=p_an.stderr)
            self.assertTrue((rep_dir / "fitts_report.md").is_file())
            self.assertTrue((rep_dir / "fitts_regression.svg").is_file())
            self.assertTrue((rep_dir / "fitts_table.tex").is_file())
            self.assertTrue((rep_dir / "fitts_bundle.json").is_file())
            self.assertTrue((rep_dir / "fitts_report.html").is_file())

    def test_qa_wave2_regressions_b01_to_b16(self) -> None:
        # B01: Câu nói tiếng Việt dài 2.8s (âm tiết biến thiên tự nhiên) KHÔNG bị VAD cắt cụt ở 1.5s
        sr = 16000
        vad = EnergyVADSegmenter(sample_rate=sr, energy_threshold=0.015, silence_sec=0.35, max_phrase_sec=8.0)
        t = np.linspace(0.0, 2.8, int(sr * 2.8), endpoint=False)
        # Điều biên nhịp âm tiết tiếng Việt (~4 âm tiết/giây, biên độ 0.03..0.14)
        envelope = 0.03 + 0.11 * (0.5 * (1.0 + np.sin(2.0 * np.pi * 4.0 * t))) ** 2
        speech = (np.sin(2.0 * np.pi * 280.0 * t) * envelope * 32767).astype(np.int16)
        tail_sil = np.zeros(int(sr * 0.5), dtype=np.int16)
        segs = vad.process_chunk(np.concatenate([speech, tail_sil]))
        self.assertEqual(len(segs), 1)
        self.assertGreaterEqual(segs[0].size, int(sr * 2.4))

        # B02: VoskOfflineBackend dùng RLock không deadlock khi process_pcm_bytes gọi _ensure_recognizer -> set_dictation_mode
        fake_vosk_mod = types.SimpleNamespace(
            SetLogLevel=lambda _lvl: None,
            Model=lambda _path: object(),
            KaldiRecognizer=lambda _m, _sr, *_a: types.SimpleNamespace(
                AcceptWaveform=lambda _b: True,
                Result=lambda: json.dumps({"text": "nhấp trái"}),
                PartialResult=lambda: "{}",
                FinalResult=lambda: "{}",
            ),
        )
        with patch.dict(sys.modules, {"vosk": fake_vosk_mod}):
            vb = VoskOfflineBackend(VoiceConfig(vosk_grammar_enabled=True), Path("models/fake"), grammar_phrases=["nhấp trái"])
            out_v: list[str] = []
            vb.process_pcm_bytes(b"\x00\x00" * 400, out_v.append)
            self.assertEqual(out_v, ["nhấp trái"])
            vb.set_dictation_mode(True)
            self.assertTrue(vb._dictation_mode)

        # B04 & B08: Kéo thả nhanh không bị Override giả (RIT async) & giữ F8 lâu thả ra không double-toggle
        cursor_pos = [100, 100]
        f8_bits = [0]

        class _MockAsyncDragU32:
            def GetSystemMetrics(self, idx: int) -> int:
                return 1920 if idx in (0, 78) else (1080 if idx in (1, 79) else 0)

            def MapVirtualKeyW(self, vk: int, _m: int) -> int:
                return vk

            def SetCursorPos(self, x: int, y: int) -> int:
                cursor_pos[0], cursor_pos[1] = x, y
                return 1

            def GetCursorPos(self, pt_ptr: object) -> int:
                pt = pt_ptr._obj  # type: ignore[attr-defined]
                pt.x, pt.y = cursor_pos[0], cursor_pos[1]
                return 1

            def GetAsyncKeyState(self, _vk: int) -> int:
                return f8_bits[0]

            def SendInput(self, count: int, _buf: object, _size: int) -> int:
                # Mô phỏng RIT bất đồng bộ chưa kịp cập nhật cursor_pos ngay lập tức
                return count

        ctrl = SafeOSController(dry_run=False, live_backend=Win32Backend(user32=_MockAsyncDragU32()), manual_override_min_px=18.0, manual_override_vel_px_s=420.0)
        ctrl.move(100, 100, now=1.0)
        ctrl.execute_action("drag_start", now=1.02)
        self.assertTrue(ctrl.dragging)
        # Kéo sang (140, 100): SendInput async chưa update GetCursorPos ngay, tick sau RIT mới đặt về (140, 100)
        ctrl.move(140, 100, now=1.053)
        cursor_pos[0] = 140
        self.assertTrue(ctrl.move(180, 100, now=1.086))
        self.assertTrue(ctrl.dragging)
        self.assertFalse(ctrl.is_manual_override_active(now=1.09))

        # Giữ F8 > 0.5s (Windows auto-repeat set bit 0x0001) rồi thả ra -> chỉ trigger 1 lần lúc nhấn!
        f8_bits[0] = 0x8001
        self.assertTrue(ctrl.poll_global_emergency_toggle())
        f8_bits[0] = 0x8001
        self.assertFalse(ctrl.poll_global_emergency_toggle())
        f8_bits[0] = 0x0001  # vừa nhả phím sau khi giữ lâu
        self.assertFalse(ctrl.poll_global_emergency_toggle())

        # B09 & B14: max_short_command_words=4 có hiệu lực thật & "gõ :)" giữ nguyên ":)"
        r4 = VoiceCommandRouter(VoiceConfig(max_short_command_words=4))
        self.assertIsNone(r4.match("hôm nay trời lên đẹp"))
        self.assertEqual(r4.route("gõ :)", dictation_mode=False).text, ":)")

        # B10: BlinkGestureDetector.reset() đồng bộ lại baseline mở mắt sau hiệu chuẩn EAR mới
        bcfg = BlinkConfig(ear_threshold=0.21, left_open_ear=0.30, right_open_ear=0.30)
        bdet = BlinkGestureDetector(bcfg)
        bcfg.left_open_ear = 0.36
        bcfg.right_open_ear = 0.35
        bdet.reset()
        self.assertEqual(bdet._ema_left_open, 0.36)
        self.assertEqual(bdet._ema_right_open, 0.35)

        # B13: Sau 1-frame glitch quay về vị trí cũ -> không bật _fast_motion_streak, glitch frame 3 vẫn bị chặn!
        sm = CursorSmoother2D(deadzone_px=0.0, max_spike_px=250.0)
        p0 = sm.update(400.0, 400.0, 0.0)
        self.assertEqual(sm.update(1000.0, 400.0, 0.033), p0)
        sm.update(401.0, 400.0, 0.066)
        self.assertEqual(sm._fast_motion_streak, 0)
        p_before = sm._anchor
        self.assertEqual(sm.update(1000.0, 400.0, 0.099), p_before)

        # B16: Dwell reset khi UI freeze 3.5s & load_fitts_csv không crash với trial="abc"
        dw = DwellClickDetector(DwellConfig(enabled=True, radius_px=20.0, hold_sec=0.8))
        dw.update(100.0, 100.0, 0.0)
        st_freeze = dw.update(100.0, 100.0, 3.5)
        self.assertFalse(st_freeze.triggered)
        self.assertEqual(st_freeze.progress, 0.0)

        with tempfile.TemporaryDirectory() as tmp:
            bad_trial_csv = Path(tmp) / "bad_trial.csv"
            bad_trial_csv.write_text(
                "trial,condition,participant,distance_px,width_px,id_bits,movement_time_sec,misses\n"
                "abc,test,P01,300,48,2.85,0.9,0\n",
                encoding="utf-8",
            )
            from sense.fitts_benchmark import load_fitts_csv

            loaded = load_fitts_csv(bad_trial_csv)
            self.assertEqual(len(loaded), 1)
            self.assertEqual(loaded[0].trial_index, 1)


if __name__ == "__main__":
    unittest.main()
