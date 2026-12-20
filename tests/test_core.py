"""Bộ unit test xác minh lõi thuật toán HCI, Win32 safety và telemetry của SENSE."""

from __future__ import annotations

import math
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from sense.config import BlinkConfig, DwellConfig, HeadMappingConfig, SenseProfile, VoiceConfig
from sense.filters import CursorSmoother2D, OneEuroFilter
from sense.fitts_benchmark import FittsTrial, compute_fitts_summary
from sense.gestures import (
    BlinkGestureDetector,
    DwellClickDetector,
    HeadPoseMapper,
    compute_ear,
    compute_mar,
)
from sense.os_controller import IS_WINDOWS, SafeOSController
from sense.vision_tracker import SyntheticDemoTracker
from sense.voice_engine import VoiceCommandRouter, strip_vietnamese_accents


class TestSenseCore(unittest.TestCase):
    def test_one_euro_filter_reduces_jitter_and_tracks_fast_move(self) -> None:
        f = OneEuroFilter(min_cutoff=1.0, beta=0.05, d_cutoff=1.0)
        noisy = [100.0 + (4.0 if i % 2 == 0 else -4.0) for i in range(40)]
        outputs = [f.update(v, i * (1.0 / 30.0)) for i, v in enumerate(noisy)]
        tail_spread = max(outputs[-10:]) - min(outputs[-10:])
        self.assertLess(tail_spread, 4.5, "One-Euro filter phải làm giảm rõ độ rung tĩnh")

        fast = [f.update(500.0, (40 + i) * (1.0 / 30.0)) for i in range(25)]
        self.assertGreater(fast[-1], 475.0, "One-Euro filter phải bám nhanh khi quay đầu")

    def test_cursor_smoother_deadzone(self) -> None:
        smoother = CursorSmoother2D(deadzone_px=10.0)
        x0, y0 = smoother.update(200.0, 200.0, 0.0)
        x1, y1 = smoother.update(203.0, 202.0, 0.033)
        self.assertEqual((x0, y0), (x1, y1))

    def test_ear_and_mar_geometry(self) -> None:
        open_eye = [(0, 0), (2, 1.5), (4, 1.5), (6, 0), (4, -1.5), (2, -1.5)]
        closed_eye = [(0, 0), (2, 0.2), (4, 0.2), (6, 0), (4, -0.2), (2, -0.2)]
        self.assertGreater(compute_ear(open_eye), 0.35)
        self.assertLess(compute_ear(closed_eye), 0.1)

        mouth_open = [(0, 0), (10, 0), (5, 4), (5, -4)]
        self.assertAlmostEqual(compute_mar(mouth_open), 0.8, places=3)

    def test_blink_detector_left_wink_right_wink_and_long_blink(self) -> None:
        det = BlinkGestureDetector(
            BlinkConfig(ear_threshold=0.22, wink_diff_threshold=0.06, min_frames=2, long_blink_frames=4, cooldown_sec=0.5)
        )
        self.assertIsNone(det.update(0.15, 0.30, 1.00))
        self.assertEqual(det.update(0.14, 0.30, 1.03), "left_click")
        self.assertIsNone(det.update(0.14, 0.30, 1.10))

        self.assertIsNone(det.update(0.30, 0.14, 1.70))
        self.assertEqual(det.update(0.30, 0.14, 1.74), "right_click")

        res = None
        for i in range(4):
            res = det.update(0.12, 0.12, 2.5 + i * 0.033)
        self.assertEqual(res, "toggle_pause")

    def test_dwell_click_triggers_after_hold(self) -> None:
        dwell = DwellClickDetector(DwellConfig(enabled=True, radius_px=15.0, hold_sec=0.8, cooldown_sec=1.0))
        s0 = dwell.update(300.0, 300.0, 0.0)
        self.assertFalse(s0.triggered)
        s1 = dwell.update(303.0, 299.0, 0.4)
        self.assertAlmostEqual(s1.progress, 0.5, places=2)
        s2 = dwell.update(302.0, 301.0, 0.85)
        self.assertTrue(s2.triggered)

    def test_head_pose_mapper_with_calibration(self) -> None:
        mapper = HeadPoseMapper(
            HeadMappingConfig(x_min=0.3, x_max=0.7, y_min=0.3, y_max=0.7, invert_x=True, gain_exponent=1.0),
            screen_width=1920,
            screen_height=1080,
        )
        cx, cy = mapper.map_to_screen(0.5, 0.5)
        self.assertAlmostEqual(cx, 1919 * 0.5, delta=1.0)
        self.assertAlmostEqual(cy, 1079 * 0.5, delta=1.0)

        lx, _ = mapper.map_to_screen(0.7, 0.5)
        self.assertAlmostEqual(lx, 0.0, delta=1.0)

        mapper.calibrate_from_samples([0.25, 0.5, 0.75], [0.2, 0.6])
        self.assertAlmostEqual(mapper.cfg.x_min, 0.25)
        self.assertAlmostEqual(mapper.cfg.y_max, 0.6)

    def test_voice_router_vietnamese_and_english(self) -> None:
        router = VoiceCommandRouter(VoiceConfig())
        self.assertEqual(strip_vietnamese_accents("Nhấp Đúp Đi"), "nhap dup di")
        self.assertEqual(router.match("Làm ơn nhấp đúp giúp tôi"), "double_click")
        self.assertEqual(router.match("chuột phải"), "right_click")
        self.assertEqual(router.match("cuộn xuống"), "scroll_down")
        self.assertEqual(router.match("tạm dừng"), "pause")
        self.assertEqual(router.match("tiếp tục"), "resume")
        self.assertIsNone(router.match("hôm nay trời đẹp quá"))

    def test_safe_os_controller_dry_run_pause_and_win32_screen(self) -> None:
        ctrl = SafeOSController(dry_run=True)
        w, h = ctrl.get_screen_size()
        self.assertGreater(w, 300)
        self.assertGreater(h, 200)

        ctrl.move(400, 300)
        self.assertEqual((ctrl.dry_backend.cursor_x, ctrl.dry_backend.cursor_y), (400, 300))
        ctrl.execute_action("left_click")
        ctrl.execute_action("scroll_down")
        ctrl.execute_action("copy")
        self.assertEqual([r.action for r in ctrl.dry_backend.history], ["left_click", "scroll", "hotkey"])

        ctrl.execute_action("pause")
        ctrl.execute_action("right_click")
        self.assertEqual(len(ctrl.dry_backend.history), 3)

        ctrl.execute_action("resume")
        ctrl.execute_action("right_click")
        self.assertEqual(ctrl.dry_backend.history[-1].action, "right_click")

        if IS_WINDOWS:
            # Kiểm tra hàm hỏi trạng thái F8 toàn cục không crash trên Windows 64-bit
            self.assertIsInstance(ctrl.is_global_emergency_key_down(), bool)

    def test_synthetic_tracker_returns_valid_telemetry(self) -> None:
        tracker = SyntheticDemoTracker()
        tracker.start()
        tel = tracker.read()
        self.assertTrue(tel.face_detected)
        self.assertEqual(tel.source, "synthetic-demo")
        self.assertGreater(tel.head_x, 0.0)
        self.assertLess(tel.head_x, 1.0)
        tracker.close()

    def test_profile_json_roundtrip_and_fitts_summary(self) -> None:
        profile = SenseProfile(profile_name="student_test")
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "profile.json"
            profile.to_json(p)
            loaded = SenseProfile.from_json(p)
            self.assertEqual(loaded.profile_name, "student_test")

        trials = [
            FittsTrial(1, 380.0, 56.0, math.log2(380.0 / 56.0 + 1.0), 0.75, 0),
            FittsTrial(2, 380.0, 56.0, math.log2(380.0 / 56.0 + 1.0), 0.85, 1),
        ]
        summary = compute_fitts_summary(trials)
        self.assertGreater(summary["throughput_bps"], 3.0)
        self.assertAlmostEqual(summary["error_rate"], 1 / 3, places=3)


if __name__ == "__main__":
    unittest.main()
