"""Bộ Regression & Stress Tests phủ kín toàn bộ bug & nâng cấp của 5 vòng kiểm tra sâu."""

from __future__ import annotations

import ctypes
import io
import json
import math
from pathlib import Path
import sys
import tempfile
import threading
import types
import unittest
from unittest.mock import patch

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from sense.calibration import CalibrationPhase, EarAutoCalibrator
from sense.cli import main as cli_main
from sense.config import BlinkConfig, DwellConfig, OverlayConfig, SenseProfile, VoiceConfig
from sense.filters import CursorSmoother2D, OneEuroFilter
from sense.fitts_benchmark import (
    FittsTrial,
    _clip_line_liang_barsky,
    chord_distance_px,
    compare_fitts_conditions,
    compute_fitts_regression,
    compute_iso_block_metrics,
    generate_fitts_latex_table,
    iso_target_stride,
    load_fitts_csv,
    save_fitts_csv,
)
from sense.gestures import BlinkGestureDetector, DwellClickDetector
from sense.head_pose import (
    MODEL_POINTS_3D_MM,
    POSE_LANDMARK_IDS,
    HeadPoseEstimator6DOF,
    build_camera_matrix,
    matrix_to_rodrigues,
    project_points_3d,
    rotation_matrix_from_euler,
)
from sense.hud import SenseHUD
from sense.os_controller import (
    KEYEVENTF_EXTENDEDKEY,
    KEYEVENTF_KEYUP,
    MOUSEEVENTF_HWHEEL,
    MOUSEEVENTF_WHEEL,
    SM_CXVIRTUALSCREEN,
    SM_CYVIRTUALSCREEN,
    SM_XVIRTUALSCREEN,
    SM_YVIRTUALSCREEN,
    SafeOSController,
    Win32Backend,
    build_hotkey_inputs,
)
from sense.overlay import compute_overlay_render_spec
from sense.vision_tracker import (
    MOUTH_IDX,
    NOSE_TIP_IDX,
    USER_LEFT_EYE_IDX,
    USER_RIGHT_EYE_IDX,
    SyntheticDemoTracker,
    extract_telemetry_from_landmarks,
)
from sense.voice_engine import (
    DictationPostProcessor,
    EnergyVADSegmenter,
    VoiceCommandRouter,
    VoiceListener,
)


class TestDeepAuditVisionMath(unittest.TestCase):
    def test_head_pose_extreme_angle_gt_85_no_crash(self) -> None:
        K = build_camera_matrix(640, 480)
        # Dùng pitch=88° để khoảng cách ngang 2 mắt vẫn đủ rộng (>10px) và đi thẳng vào nhánh |angle| > 85°
        rvec = matrix_to_rodrigues(rotation_matrix_from_euler(0.0, 88.0, 0.0))
        tvec = np.array([0.0, 0.0, 600.0], dtype=np.float64)
        pts2 = project_points_3d(MODEL_POINTS_3D_MM, rvec, tvec, K)

        fake_cv2 = types.SimpleNamespace(
            SOLVEPNP_ITERATIVE=0,
            solvePnP=lambda *a, **kw: (True, rvec.reshape(3, 1), tvec.reshape(3, 1)),
        )
        est = HeadPoseEstimator6DOF(prefer_cv2=False)
        est._cv2 = fake_cv2
        pose = est.estimate(pts2, 640, 480)
        # Không văng TypeError NoneType khi góc vượt 85 độ
        self.assertFalse(pose.valid)
        self.assertAlmostEqual(pose.tz_mm, 600.0, delta=1.0)

    def test_6dof_zero_roll_cross_coupling(self) -> None:
        K = build_camera_matrix(1280, 720)
        est = HeadPoseEstimator6DOF(prefer_cv2=False)
        tvec = np.array([20.0, -15.0, 600.0], dtype=np.float64)

        for roll in (-25.0, -10.0, 0.0, 15.0, 25.0):
            rvec = matrix_to_rodrigues(rotation_matrix_from_euler(20.0, -8.0, roll))
            pts2 = project_points_3d(MODEL_POINTS_3D_MM, rvec, tvec, K)
            pose = est.estimate(pts2, 1280, 720)
            self.assertTrue(pose.valid)
            self.assertAlmostEqual(pose.yaw_deg, 20.0, delta=0.2)
            self.assertAlmostEqual(pose.pitch_deg, -8.0, delta=0.2)
            self.assertAlmostEqual(pose.roll_deg, roll, delta=0.2)

    def test_6dof_talking_mar_guard_reduces_pitch_drift(self) -> None:
        K = build_camera_matrix(1280, 720)
        rvec = matrix_to_rodrigues(rotation_matrix_from_euler(5.0, 0.0, 0.0))
        tvec = np.array([0.0, 0.0, 600.0], dtype=np.float64)
        pts2 = project_points_3d(MODEL_POINTS_3D_MM, rvec, tvec, K)

        # Giả lập người dùng há miệng nói: cằm (idx 1) hạ 14px, 2 khóe miệng (4, 5) hạ 6px
        pts2_talking = pts2.copy()
        pts2_talking[1, 1] += 14.0
        pts2_talking[4, 1] += 6.0
        pts2_talking[5, 1] += 6.0

        est_raw = HeadPoseEstimator6DOF(prefer_cv2=False)
        est_guard = HeadPoseEstimator6DOF(prefer_cv2=False)
        p_raw = est_raw.estimate(pts2_talking, 1280, 720, mouth_mar=0.10)
        p_guard = est_guard.estimate(pts2_talking, 1280, 720, mouth_mar=0.55)
        self.assertTrue(p_guard.valid)
        self.assertEqual(p_guard.solver, "numpy-lm-talking-guard")
        if p_raw.valid:
            self.assertLess(abs(p_guard.pitch_deg), abs(p_raw.pitch_deg))

    def test_extract_telemetry_16x9_pixel_ear_and_anatomical_eyes(self) -> None:
        # Tạo 468 landmark giả trên khung 1280x720 (tỷ lệ 16:9)
        lms = [types.SimpleNamespace(x=0.5, y=0.5, z=0.0) for _ in range(468)]
        w, h = 1280, 720

        # Đặt 6 mốc 6-DOF hợp lệ ở chính diện
        K = build_camera_matrix(w, h)
        pts2 = project_points_3d(MODEL_POINTS_3D_MM, np.zeros(3), np.array([0.0, 0.0, 600.0]), K)
        for lm_id, (px, py) in zip(POSE_LANDMARK_IDS, pts2):
            lms[lm_id] = types.SimpleNamespace(x=float(px / w), y=float(py / h), z=0.0)

        def _place_eye(indices: tuple[int, ...], cx_px: float, cy_px: float, half_w: float, half_h: float) -> None:
            coords = [
                (cx_px - half_w, cy_px),
                (cx_px - half_w * 0.4, cy_px - half_h),
                (cx_px + half_w * 0.4, cy_px - half_h),
                (cx_px + half_w, cy_px),
                (cx_px + half_w * 0.4, cy_px + half_h),
                (cx_px - half_w * 0.4, cy_px + half_h),
            ]
            for idx, (ex, ey) in zip(indices, coords):
                lms[idx] = types.SimpleNamespace(x=ex / w, y=ey / h, z=0.0)

        # Mắt TRÁI giải phẫu người dùng (USER_LEFT_EYE_IDX) đang NHẮM (tỉ lệ dọc/ngang = 0.12)
        _place_eye(USER_LEFT_EYE_IDX, cx_px=730.0, cy_px=290.0, half_w=25.0, half_h=3.0)
        # Mắt PHẢI giải phẫu người dùng (USER_RIGHT_EYE_IDX) đang MỞ (tỉ lệ dọc/ngang = 0.32)
        _place_eye(USER_RIGHT_EYE_IDX, cx_px=550.0, cy_px=290.0, half_w=25.0, half_h=8.0)

        # Miệng (4 điểm)
        mouth_coords = [(600.0, 420.0), (680.0, 420.0), (640.0, 412.0), (640.0, 428.0)]
        for idx, (mx, my) in zip(MOUTH_IDX, mouth_coords):
            lms[idx] = types.SimpleNamespace(x=mx / w, y=my / h, z=0.0)

        est = HeadPoseEstimator6DOF(prefer_cv2=False)
        tel = extract_telemetry_from_landmarks(lms, w, h, timestamp=1.0, pose_estimator=est)
        # Kiểm tra không bị kéo giãn 1.778x trên ảnh 16:9 và đúng mắt trái nhắm / mắt phải mở!
        self.assertAlmostEqual(tel.left_ear, 0.12, delta=0.01)
        self.assertAlmostEqual(tel.right_ear, 0.32, delta=0.01)
        self.assertAlmostEqual(tel.mouth_mar, 0.20, delta=0.01)

    def test_filters_nan_dt_zero_and_1frame_spike_guard(self) -> None:
        f = OneEuroFilter(min_cutoff=1.0, beta=0.05)
        self.assertEqual(f.update(100.0, 1.0), 100.0)
        # dt == 0 và dt < 0 không tạo đỉnh vận tốc
        self.assertEqual(f.update(500.0, 1.0), 100.0)
        self.assertEqual(f.update(500.0, 0.9), 100.0)
        # NaN / Inf không phá hỏng trạng thái bộ lọc
        self.assertEqual(f.update(float("nan"), 1.033), 100.0)
        self.assertEqual(f.update(float("inf"), 1.066), 100.0)
        self.assertTrue(math.isfinite(f.update(105.0, 1.1)))

        smoother = CursorSmoother2D(deadzone_px=5.0, max_spike_px=250.0)
        p0 = smoother.update(400.0, 400.0, 0.0)
        # 1 frame nhiễu nhảy vọt 600px bị chặn hoàn toàn
        p_spike = smoother.update(1000.0, 400.0, 0.033)
        self.assertEqual(p_spike, p0)
        # Frame tiếp quay về bình thường
        p_back = smoother.update(402.0, 401.0, 0.066)
        self.assertEqual(p_back, p0)

    def test_blink_reopen_latch_and_dwell_exit_rearm(self) -> None:
        det = BlinkGestureDetector(
            BlinkConfig(ear_threshold=0.22, wink_diff_threshold=0.06, min_frames=2, cooldown_sec=0.3)
        )
        self.assertIsNone(det.update(0.14, 0.31, 1.00))
        self.assertEqual(det.update(0.14, 0.31, 1.04), "left_click")
        # Giữ nguyên mắt trái nhắm qua cả cooldown -> KHÔNG kích lần 2 nhờ re-open latch
        self.assertIsNone(det.update(0.14, 0.31, 1.50))
        self.assertIsNone(det.update(0.14, 0.31, 1.60))
        # Mở mắt ra rồi nhắm lại mới cho kích lần 2
        self.assertIsNone(det.update(0.31, 0.31, 1.70))
        self.assertIsNone(det.update(0.14, 0.31, 1.75))
        self.assertEqual(det.update(0.14, 0.31, 1.80), "left_click")

        # Dwell exit re-arm chống click lặp vô hạn khi nghỉ mắt
        dwell = DwellClickDetector(DwellConfig(enabled=True, radius_px=20.0, hold_sec=0.5, cooldown_sec=0.5, rearm_on_exit=True))
        dwell.update(300.0, 300.0, 0.0)
        self.assertTrue(dwell.update(301.0, 301.0, 0.6).triggered)
        # Đứng yên tiếp 2 giây -> KHÔNG spam click lần 2
        self.assertFalse(dwell.update(302.0, 300.0, 1.5).triggered)
        self.assertFalse(dwell.update(302.0, 300.0, 2.5).triggered)
        # Di chuyển ra ngoài exit radius rồi dừng lại mới click mới
        dwell.update(360.0, 300.0, 2.6)
        self.assertTrue(dwell.update(361.0, 300.0, 3.2).triggered)

    def test_ear_calibrator_rejects_single_eye_wink_in_phase2(self) -> None:
        cal = EarAutoCalibrator(open_duration_sec=1.0, target_blinks=3)
        cal.start(0.0)
        t = 0.0
        for i in range(35):
            t = i * 0.033
            st = cal.update(0.32, 0.32, t)
        self.assertEqual(st.phase, CalibrationPhase.BLINKS)

        # Thực hiện 4 lần wink 1 mắt trái -> KHÔNG được tính là nháy 2 mắt
        for _ in range(4):
            for j in range(10):
                t += 0.033
                l_ear = 0.12 if 2 <= j <= 5 else 0.32
                st = cal.update(l_ear, 0.32, t)
        self.assertEqual(st.blinks_detected, 0)

        # Thực hiện 3 lần nháy cả 2 mắt -> hoàn tất thành công
        for _ in range(3):
            for j in range(10):
                t += 0.033
                val = 0.12 if 2 <= j <= 5 else 0.32
                st = cal.update(val, val, t)
        self.assertEqual(st.phase, CalibrationPhase.COMPLETED)
        assert st.result is not None and st.result.success


class TestDeepAuditWin32AndOverlay(unittest.TestCase):
    def test_win32_backend_mocked_atomic_sendinput_uipi_and_virtual_screen(self) -> None:
        sent_batches: list[list[object]] = []
        cursor_pos = [100, 100]
        send_return_override: list[int | None] = [None]
        f8_state = [0]

        class _MockUser32:
            def GetSystemMetrics(self, idx: int) -> int:
                return {
                    0: 1920,
                    1: 1080,
                    SM_XVIRTUALSCREEN: -1920,
                    SM_YVIRTUALSCREEN: 0,
                    SM_CXVIRTUALSCREEN: 3840,
                    SM_CYVIRTUALSCREEN: 1080,
                }.get(idx, 0)

            def MapVirtualKeyW(self, vk: int, _mode: int) -> int:
                return vk + 10

            def SetCursorPos(self, x: int, y: int) -> bool:
                cursor_pos[0], cursor_pos[1] = x, y
                return True

            def GetCursorPos(self, pt_ptr: object) -> bool:
                pt = pt_ptr._obj  # type: ignore[attr-defined]
                pt.x, pt.y = cursor_pos[0], cursor_pos[1]
                return True

            def GetAsyncKeyState(self, _vk: int) -> int:
                return f8_state[0]

            def SendInput(self, count: int, buf: object, size: int) -> int:
                if ctypes.sizeof(ctypes.c_void_p) == 8:
                    assert size == 40
                sent_batches.append([buf[i] for i in range(count)])  # type: ignore[index]
                if send_return_override[0] is not None:
                    return send_return_override[0]
                return count

        backend = Win32Backend(user32=_MockUser32())
        self.assertEqual(backend.get_screen_bounds(virtual=True), (-1920, 0, 3840, 1080))

        # Kiểm tra Alt+Left có KEYEVENTF_EXTENDEDKEY trên VK_LEFT và scan code
        self.assertTrue(backend.hotkey(["alt", "left"]))
        batch = sent_batches[-1]
        self.assertEqual(len(batch), 4)
        self.assertTrue(bool(batch[1].ki.dwFlags & KEYEVENTF_EXTENDEDKEY))  # type: ignore[attr-defined]
        self.assertTrue(bool(batch[2].ki.dwFlags & (KEYEVENTF_EXTENDEDKEY | KEYEVENTF_KEYUP)))  # type: ignore[attr-defined]
        self.assertEqual(batch[1].ki.wScan, 0x25 + 10)  # type: ignore[attr-defined]

        # Phím không hợp lệ trong hotkey -> không gửi phím Ctrl lẻ!
        prev_len = len(sent_batches)
        self.assertFalse(backend.hotkey(["ctrl", "nonexistent_key"]))
        self.assertEqual(len(sent_batches), prev_len)

        # Scroll âm & horizontal scroll
        self.assertTrue(backend.scroll(-4))
        self.assertEqual(sent_batches[-1][0].mi.dwFlags, MOUSEEVENTF_WHEEL)  # type: ignore[attr-defined]
        self.assertEqual(sent_batches[-1][0].mi.mouseData, ctypes.c_uint32(-480).value)  # type: ignore[attr-defined]
        self.assertTrue(backend.hscroll(2))
        self.assertEqual(sent_batches[-1][0].mi.dwFlags, MOUSEEVENTF_HWHEEL)  # type: ignore[attr-defined]

        # Mô phỏng UIPI chặn (SendInput trả 0)
        send_return_override[0] = 0
        ctrl = SafeOSController(dry_run=False, live_backend=backend, manual_override_px=40.0, manual_override_sec=3.0)
        msg = ctrl.execute_action("left_click", now=10.0)
        self.assertTrue(ctrl.uipi_blocked)
        self.assertIn("UIPI", msg)

        # Khôi phục SendInput và test Manual Mouse Override + tự nhả Drag
        send_return_override[0] = None
        ctrl.move(200, 200, now=11.0)
        ctrl.execute_action("toggle_drag", now=11.1)
        self.assertTrue(ctrl.dragging)
        # Người hỗ trợ cầm chuột thật kéo sang (400, 200)
        cursor_pos[0], cursor_pos[1] = 400, 200
        moved = ctrl.move(205, 205, now=11.2)
        self.assertFalse(moved)
        self.assertTrue(ctrl.is_manual_override_active(now=11.3))
        self.assertFalse(ctrl.dragging)  # Đã tự động nhả chuột trái!

        # Test F8 poll bắt cả nhấn nhanh (bit 0x0001) và không lặp khi giữ (0x8000)
        f8_state[0] = 0x0001
        self.assertTrue(ctrl.poll_global_emergency_toggle())
        f8_state[0] = 0x8000
        self.assertTrue(ctrl.poll_global_emergency_toggle())
        self.assertFalse(ctrl.poll_global_emergency_toggle())  # Vẫn đang giữ -> không double toggle
        f8_state[0] = 0x0000
        self.assertFalse(ctrl.poll_global_emergency_toggle())

    def test_overlay_negative_coords_and_paused_suppresses_arc_flash(self) -> None:
        cfg = OverlayConfig(enabled=True, radius_px=26, show_in_dry_run=True)
        spec = compute_overlay_render_spec(
            -500.0,
            200.0,
            0.85,
            cfg,
            paused=True,
            flash_intensity=0.9,
        )
        self.assertTrue(spec.visible)
        self.assertEqual(spec.left + spec.center, -500)
        self.assertEqual(spec.arc_extent_deg, 0.0)
        self.assertFalse(spec.show_flash)
        self.assertEqual(spec.badge_text, "Đang nghỉ")


class TestDeepAuditVoiceFittsConfigCLI(unittest.TestCase):
    def test_vietnamese_homophones_prefix_and_dictation_post_processor(self) -> None:
        router = VoiceCommandRouter(VoiceConfig())
        # Chống khớp nhầm đồng âm khi câu có dấu tiếng Việt
        self.assertIsNone(router.match("người dân đang đi"))
        self.assertIsNone(router.match("tôi mơ thấy đàn piano"))
        self.assertIsNone(router.match("mặc áo len ấm áp"))
        self.assertEqual(router.match("xin hãy dán đoạn này"), "paste")

        # Chống cắt nhầm tiền tố 'viết'/'gõ' trên từ đồng âm 'Việt'/'gỡ'
        self.assertEqual(router.route("Việt Nam vô địch", dictation_mode=False).kind, "none")
        self.assertEqual(router.route("gỡ cài đặt ứng dụng", dictation_mode=False).kind, "none")

        # Hỗ trợ "Gõ:Xin chào", giữ nguyên dấu âm "-5 độ", và "gõ văn bản báo cáo" không bật nhầm dictation_on
        self.assertEqual(router.route("Gõ:Xin chào", dictation_mode=False).text, "Xin chào")
        self.assertEqual(router.route("gõ -5 độ C", dictation_mode=False).text, "-5 độ C")
        i_vb = router.route("gõ văn bản báo cáo", dictation_mode=False)
        self.assertEqual((i_vb.kind, i_vb.text), ("dictation", "văn bản báo cáo"))

        # Dictation Mode: câu ngắn có chứa từ lệnh không cắt ngang câu nói
        i_dict = router.route("Tôi tiếp tục làm việc", dictation_mode=True)
        self.assertEqual(i_dict.kind, "dictation")

        # Post-processor: đọc dấu câu + auto-space + viết hoa đầu câu
        pp = DictationPostProcessor(auto_space=True, spoken_punctuation=True, auto_capitalize=True)
        s1 = pp.format_chunk("xin chào phẩy việt nam chấm")
        s2 = pp.format_chunk("hôm nay thế nào hỏi chấm")
        s3 = pp.format_chunk("chấm than")
        self.assertEqual(s1, "Xin chào, việt nam.")
        self.assertEqual(s2, " Hôm nay thế nào?")
        self.assertEqual(s3, "!")

    def test_vad_handles_odd_bytes_and_adaptive_noise_floor(self) -> None:
        vad = EnergyVADSegmenter(sample_rate=16000, frame_ms=30, energy_threshold=0.015, adaptive_noise=True)
        # Không crash ValueError khi nhận byte lẻ
        self.assertEqual(vad.process_chunk(b"\x01\x02\x03"), [])
        self.assertEqual(vad.process_chunk(b"\x04"), [])
        # Nền nhiễu đều ở mức 0.01 -> ngưỡng thích ứng giữ ổn định >= 0.015
        low_noise = (np.ones(16000, dtype=np.int16) * 320).tobytes()
        self.assertEqual(vad.process_chunk(low_noise), [])
        self.assertGreaterEqual(vad.effective_threshold, 0.015)

    def test_fitts_iso9241_per_block_stats_latex_bom_and_svg_clip(self) -> None:
        # Hình học dây cung thực & stride nguyên tố cùng nhau
        self.assertEqual(iso_target_stride(12), 5)
        self.assertEqual(math.gcd(iso_target_stride(12), 12), 1)
        self.assertLess(chord_distance_px(200.0, 11, 5), 400.0)

        # Kiểm chứng Liang-Barsky giữ nguyên độ dốc khi cắt đường vượt khung
        clipped = _clip_line_liang_barsky(0.0, -2.0, 4.0, 6.0, 1.0, 0.0, 3.0, 4.0)
        assert clipped is not None
        x0, y0, x1, y1 = clipped
        self.assertAlmostEqual((y1 - y0) / (x1 - x0), 2.0, places=6)

        # Dữ liệu chuẩn ISO với 4 participant (có độ phân tán tự nhiên) x 2 mức ID x 4 trial/block
        base_trials: list[FittsTrial] = []
        adap_trials: list[FittsTrial] = []
        idx = 1
        for p_idx, p in enumerate(("P01", "P02", "P03", "P04")):
            p_jitter = (p_idx - 1.5) * 0.04
            for w, id_v in ((64.0, 2.5), (32.0, 3.5)):
                for k, dx_base in enumerate((-10.0, -4.0, 5.0, 11.0)):
                    base_trials.append(FittsTrial(idx, 300.0, w, id_v, 0.45 + 0.32 * id_v + p_jitter + k * 0.02, 0, "baseline", p, abs(dx_base), dx_base))
                    adap_trials.append(FittsTrial(idx, 300.0, w, id_v, 0.22 + 0.17 * id_v + p_jitter * 0.5 + k * 0.01, 0, "sense_adaptive", p, abs(dx_base) * 0.45, dx_base * 0.45))
                    idx += 1

        blocks = compute_iso_block_metrics(adap_trials)
        self.assertEqual(len(blocks), 8)  # 4 participants x 2 (D, W)
        reg_a = compute_fitts_regression(base_trials)
        reg_b = compute_fitts_regression(adap_trials)
        self.assertEqual(reg_b.n_participants, 4)
        self.assertGreater(reg_b.effective_throughput_bps, reg_a.effective_throughput_bps)

        comps = compare_fitts_conditions({"baseline": base_trials, "sense_adaptive": adap_trials})
        self.assertEqual(len(comps), 2)
        tp_comp = comps[0]
        self.assertLess(tp_comp.p_value, 0.05)
        self.assertGreater(tp_comp.cohens_d, 1.5)

        tex = generate_fitts_latex_table({"baseline": base_trials, "sense_adaptive": adap_trials})
        self.assertIn(r"\begin{tabular}", tex)
        self.assertIn(r"\toprule", tex)

        with tempfile.TemporaryDirectory() as tmp:
            tp = Path(tmp)
            # Kiểm tra đọc CSV có UTF-8 BOM & lọc dòng NaN/<=0
            bom_csv = tp / "bom.csv"
            bom_csv.write_text(
                "\ufefftrial,condition,participant,distance_px,width_px,id_bits,movement_time_sec,misses\n"
                "1,sense_adaptive,P01,300,48,2.85,0.85,0\n"
                "2,sense_adaptive,P01,nan,48,2.85,0.85,0\n"
                "3,sense_adaptive,P01,300,48,2.85,-0.5,0\n",
                encoding="utf-8",
            )
            loaded_bom = load_fitts_csv(bom_csv)
            self.assertEqual(len(loaded_bom), 1)

            # Kiểm tra CLI --analyze tự tách 2 file CSV trùng cột condition + xuất --latex
            c1 = save_fitts_csv([FittsTrial(1, 300, 48, 2.8, 1.2, 0, "same_cond", "P01")], tp / "run_a.csv")
            c2 = save_fitts_csv([FittsTrial(1, 300, 48, 2.8, 0.7, 0, "same_cond", "P01")], tp / "run_b.csv")
            out_dir = tp / "rep"
            with patch("sys.stdout", new=io.StringIO()):
                rc = cli_main(["--analyze", str(c1), str(c2), "--report-dir", str(out_dir), "--latex"])
            self.assertEqual(rc, 0)
            self.assertTrue((out_dir / "fitts_table.tex").is_file())
            md_txt = (out_dir / "fitts_report.md").read_text(encoding="utf-8")
            self.assertIn("same_cond (run_a)", md_txt)
            self.assertIn("same_cond (run_b)", md_txt)

    def test_config_validation_bom_and_cli_missing_profile_exit_code(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "bad.json"
            p.write_text(
                "\ufeff" + json.dumps(
                    {
                        "profile_name": "stress",
                        "head_mapping": {"x_min": 0.9, "x_max": 0.1, "gain_exponent": -3.0},
                        "voice": {"sample_rate": -100, "commands": {"left_click": "bam"}},
                    }
                ),
                encoding="utf-8",
            )
            prof = SenseProfile.from_json(p)
            self.assertLess(prof.head_mapping.x_min, prof.head_mapping.x_max)
            self.assertGreater(prof.head_mapping.gain_exponent, 0.0)
            self.assertGreaterEqual(prof.voice.sample_rate, 8000)
            self.assertEqual(prof.voice.commands["left_click"], ["bam"])

            # Ghi atomic và đọc lại sạch
            out_p = Path(tmp) / "saved.json"
            prof.to_json(out_p)
            self.assertEqual(SenseProfile.from_json(out_p).schema_version, "3.0")

            # CLI báo lỗi ra stderr với exit code 2 khi --profile không tồn tại
            err_buf = io.StringIO()
            with patch("sys.stderr", new=err_buf):
                rc = cli_main(["--profile", str(Path(tmp) / "missing.json")])
            self.assertEqual(rc, 2)
            self.assertIn("Không tìm thấy", err_buf.getvalue())

    def test_hud_paused_no_log_spam_and_multithread_voice_queue(self) -> None:
        profile = SenseProfile()
        profile.voice.engine = "manual"
        tracker = SyntheticDemoTracker()
        tracker.start()
        controller = SafeOSController(dry_run=True)
        hud = SenseHUD(profile=profile, tracker=tracker, controller=controller, enable_overlay=True)
        hud.root.withdraw()
        try:
            hud._toggle_pause()
            self.assertTrue(controller.paused)
            lines_before = hud._log_line_count
            for _ in range(10):
                hud._tick_body()
            # Không spam log khi đang PAUSED
            self.assertEqual(hud._log_line_count, lines_before)

            # Đẩy sự kiện voice từ thread nền khác -> rút an toàn trên main thread
            def _bg() -> None:
                hud._enqueue_ui("voice_partial", "đang thử nghiệm")
                hud._enqueue_ui("voice_status", "Mock Offline OK")
                hud._enqueue_ui("voice_action", ("resume", "tiếp tục"))

            t = threading.Thread(target=_bg)
            t.start()
            t.join()
            hud._drain_ui_queue()
            self.assertFalse(controller.paused)
            self.assertIn("Mock Offline OK", hud.lbl_voice.cget("text"))
        finally:
            hud._on_close()

    def test_qa_regressions_dwell_cooldown_iso_error_multiparticipant_and_latches(self) -> None:
        # 1. Dwell không nổ thẳng 0%->100% khi thoát vùng cũ ngay trong cooldown (cooldown > hold_sec)
        dwell = DwellClickDetector(DwellConfig(enabled=True, radius_px=20.0, hold_sec=0.95, cooldown_sec=1.1, rearm_on_exit=True))
        dwell.update(100.0, 100.0, 0.0)
        self.assertTrue(dwell.update(100.0, 100.0, 1.0).triggered)
        # Rời sang vị trí mới (300, 300) ở t=1.05 (đang trong cooldown tới t=2.1)
        self.assertEqual(dwell.update(300.0, 300.0, 1.05).progress, 0.0)
        # Vừa qua cooldown ở t=2.15 -> mới bắt đầu neo, progress phải là 0.0 (KHÔNG nổ click!)
        st_after_cd = dwell.update(300.0, 300.0, 2.15)
        self.assertFalse(st_after_cd.triggered)
        self.assertEqual(st_after_cd.progress, 0.0)

        # 2. Blink dedup trùng timestamp và giữ latch khi reset(preserve_latches=True)
        blink = BlinkGestureDetector(BlinkConfig(ear_threshold=0.22, min_frames=2, long_blink_frames=4, cooldown_sec=0.3))
        self.assertIsNone(blink.update(0.14, 0.32, 1.0))
        # Gửi trùng timestamp=1.0 -> KHÔNG đếm thành frame 2
        self.assertIsNone(blink.update(0.14, 0.32, 1.0))
        # Nhắm 2 mắt kích toggle_pause rồi gọi reset(preserve_latches=True) -> giữ mắt vẫn nhắm không toggle ngược!
        triggered = [blink.update(0.11, 0.11, 2.0 + i * 0.04) for i in range(5)]
        self.assertEqual(triggered.count("toggle_pause"), 1)
        blink.reset(preserve_latches=True)
        for i in range(6):
            self.assertIsNone(blink.update(0.11, 0.11, 3.0 + i * 0.04))

        # 3. ISO 1-click error_rate đúng 100% (5/5 trượt = 1.0, 1/5 trượt = 0.2)
        all_miss = [FittsTrial(i + 1, 300, 30, 3.4, 0.9, 1, "iso", "P01", 25.0, 25.0, hit=False) for i in range(5)]
        one_miss = [FittsTrial(i + 1, 300, 30, 3.4, 0.9, 1 if i == 0 else 0, "iso", "P01", 5.0, 5.0, hit=(i != 0)) for i in range(5)]
        self.assertAlmostEqual(compute_fitts_regression(all_miss).error_rate, 1.0, places=4)
        self.assertAlmostEqual(compute_fitts_regression(one_miss).error_rate, 0.2, places=4)

        # 4. --analyze giữ nguyên gộp multi-participant khi truyền 4 file (2 người x 2 cấu hình)
        with tempfile.TemporaryDirectory() as tmp:
            tp = Path(tmp)
            f1 = save_fitts_csv([FittsTrial(1, 300, 48, 2.8, 1.3, 0, "baseline", "P01", hit=True)], tp / "p1_base.csv")
            f2 = save_fitts_csv([FittsTrial(1, 300, 48, 2.8, 1.1, 0, "baseline", "P02", hit=True)], tp / "p2_base.csv")
            f3 = save_fitts_csv([FittsTrial(1, 300, 48, 2.8, 0.8, 0, "adaptive", "P01", hit=True)], tp / "p1_adap.csv")
            f4 = save_fitts_csv([FittsTrial(1, 300, 48, 2.8, 0.7, 0, "adaptive", "P02", hit=True)], tp / "p2_adap.csv")
            out_dir = tp / "multi"
            with patch("sys.stdout", new=io.StringIO()):
                rc = cli_main(["--analyze", str(f1), str(f2), str(f3), str(f4), "--report-dir", str(out_dir)])
            self.assertEqual(rc, 0)
            md = (out_dir / "fitts_report.md").read_text(encoding="utf-8")
            self.assertIn("| baseline | 2", md)
            self.assertIn("| adaptive | 2", md)
            self.assertNotIn("baseline (p1_base)", md)

        # 5. SafeOSController.set_dry_run(False) nhả drag từ DRY-RUN tránh rò sang LIVE
        ctrl = SafeOSController(dry_run=True)
        ctrl.execute_action("toggle_drag")
        self.assertTrue(ctrl.dragging)
        ctrl.set_dry_run(False, grace_sec=0.0)
        self.assertFalse(ctrl.dragging)

        # 6. HUD hiệu chuẩn đầu 4s thu mẫu bình thường kể cả khi đang PAUSED và không di chuyển chuột
        profile = SenseProfile()
        profile.voice.engine = "manual"
        tracker = SyntheticDemoTracker()
        tracker.start()
        ctrl_hud = SafeOSController(dry_run=True)
        hud = SenseHUD(profile=profile, tracker=tracker, controller=ctrl_hud, enable_overlay=False)
        hud.root.withdraw()
        try:
            hud._toggle_pause()
            hud._calibrating_head = True
            for _ in range(3):
                hud._tick_body()
            self.assertGreaterEqual(len(hud._calib_yaws), 1)
        finally:
            hud._on_close()


if __name__ == "__main__":
    unittest.main()
