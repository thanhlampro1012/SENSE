"""Kiểm thử toàn diện SENSE v5.0.0 (End-User Edition): MSAA Snap, System Tray, Device Manager, Wizard, Config, CLI & Repo Hygiene."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from sense import __version__ as SENSE_VERSION
from sense.cli import build_parser
from sense.config import CURRENT_SCHEMA_VERSION, SenseProfile
from sense.device_manager import (
    list_cameras,
    list_microphones,
    load_profile_with_recovery,
    translate_error_friendly,
    write_crash_report,
)
from sense.onboarding import WIZARD_PRESET_CARDS, WizardState, apply_wizard_state_to_profile
from sense.system_tray import (
    WindowsSystemTray,
    build_autostart_command,
    format_tray_tooltip,
    is_autostart_enabled,
    set_autostart_enabled,
)
from sense.target_snap import (
    MagneticSnapController,
    SnapTarget,
    TargetProvider,
    Win32MsaaTargetProvider,
)


class _FakeTargetProvider(TargetProvider):
    def __init__(self, target: SnapTarget | None) -> None:
        self._target = target
        self.calls = 0

    def target_at(self, x: float, y: float) -> SnapTarget | None:
        del x, y
        self.calls += 1
        return self._target


class TestV5EndUserEdition(unittest.TestCase):
    def test_magnetic_snap_pulls_when_slow(self) -> None:
        target = SnapTarget(left=100, top=100, width=40, height=24, role=43, name="OK")
        provider = _FakeTargetProvider(target)
        ctrl = MagneticSnapController(enabled=True, strength=0.5, max_radius_px=40.0, provider=provider)
        sx, sy, found = ctrl.apply(102.0, 112.0, now=1.0)
        self.assertIsNotNone(found)
        # Tâm target là (120, 112) -> phải kéo x về phía 120
        self.assertGreater(sx, 102.0)
        self.assertLessEqual(sx, 120.0)
        self.assertAlmostEqual(sy, 112.0, places=3)

    def test_magnetic_snap_ignores_fast_motion(self) -> None:
        target = SnapTarget(left=100, top=100, width=40, height=24, role=43)
        provider = _FakeTargetProvider(target)
        ctrl = MagneticSnapController(enabled=True, strength=0.5, max_radius_px=40.0, max_speed_px_s=300.0, provider=provider)
        ctrl.apply(0.0, 112.0, now=1.0)
        # Lướt nhanh 120 px trong 0.1s = 1200 px/s > 300
        sx, sy, found = ctrl.apply(120.0, 112.0, now=1.1)
        self.assertIsNone(found)
        self.assertEqual((sx, sy), (120.0, 112.0))

    def test_magnetic_snap_disabled_and_cache_throttle(self) -> None:
        target = SnapTarget(left=100, top=100, width=40, height=24, role=43)
        provider = _FakeTargetProvider(target)
        ctrl = MagneticSnapController(enabled=False, provider=provider)
        sx, sy, found = ctrl.apply(110.0, 110.0, now=1.0)
        self.assertEqual((sx, sy, found), (110.0, 110.0, None))
        self.assertEqual(provider.calls, 0)

        ctrl.enabled = True
        ctrl.query_interval_sec = 0.2
        ctrl.apply(110.0, 112.0, now=2.0)
        ctrl.apply(111.0, 112.0, now=2.05)  # còn trong chu kỳ cache
        self.assertEqual(provider.calls, 1)
        ctrl.reset()
        ctrl.apply(111.0, 112.0, now=2.06)
        self.assertEqual(provider.calls, 2)

    def test_win32_msaa_provider_smoke_no_crash(self) -> None:
        prov = Win32MsaaTargetProvider()
        # Chỉ đảm bảo không crash / access violation trên Windows 64-bit
        res = prov.target_at(10.0, 10.0)
        self.assertTrue(res is None or isinstance(res, SnapTarget))
        prov.close()

    def test_autostart_helpers_mock_store(self) -> None:
        store: dict[str, str] = {}
        self.assertFalse(is_autostart_enabled("SENSE", _store=store))
        cmd = build_autostart_command(python_exe=sys.executable, extra_args=("--tray",))
        self.assertIn("-m sense --tray", cmd)
        ok, msg = set_autostart_enabled(True, "SENSE", command=cmd, _store=store)
        self.assertTrue(ok)
        self.assertTrue(msg)
        self.assertTrue(is_autostart_enabled("SENSE", _store=store))
        ok2, _ = set_autostart_enabled(False, "SENSE", _store=store)
        self.assertTrue(ok2)
        self.assertFalse(is_autostart_enabled("SENSE", _store=store))

    def test_tray_tooltip_and_lifecycle_safe(self) -> None:
        long_tip = "SENSE " + ("A" * 200)
        formatted = format_tray_tooltip(long_tip)
        self.assertLessEqual(len(formatted), 127)
        self.assertTrue(formatted.endswith("…"))
        tray = WindowsSystemTray(tooltip="SENSE v5.0")
        # Không gọi start() để tránh bật icon thật trong CI/unit test, chỉ xác nhận stop/update an toàn
        tray.update_tooltip("SENSE đang chạy")
        tray.show_balloon("SENSE", "Thông báo thử")
        tray.stop()
        self.assertFalse(tray.is_running)

    def test_device_discovery_returns_defaults(self) -> None:
        mics = list_microphones()
        self.assertGreaterEqual(len(mics), 1)
        self.assertEqual(mics[0].index, -1)
        self.assertEqual(mics[0].kind, "microphone")

        cams = list_cameras(probe_cv2=False)
        self.assertGreaterEqual(len(cams), 1)
        self.assertEqual(cams[0].index, 0)
        self.assertEqual(cams[0].kind, "camera")

    def test_translate_error_friendly(self) -> None:
        self.assertIn("opencv", translate_error_friendly("no-cv2").lower())
        self.assertIn("mediapipe", translate_error_friendly("no-mediapipe").lower())
        self.assertIn("zoom", translate_error_friendly("webcam busy in use").lower())
        self.assertIn("uipi", translate_error_friendly("UIPI blocked").lower())
        self.assertIn("vosk", translate_error_friendly("missing vosk model").lower())
        self.assertIn("micro", translate_error_friendly("sounddevice mic failed").lower())
        self.assertIn("json", translate_error_friendly("JSONDecodeError").lower())

    def test_crash_log_write_and_rotate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_file = Path(tmp) / "sense_crash.log"
            # Ghi đầy >512 KB để kích hoạt xoay vòng
            log_file.write_text("x" * (520 * 1024), encoding="utf-8")
            try:
                raise RuntimeError("boom-test-v5")
            except RuntimeError as exc:
                written = write_crash_report(exc, context="unit_test", log_path=log_file)
            self.assertEqual(written, log_file)
            self.assertTrue(log_file.is_file())
            self.assertTrue(log_file.with_suffix(".log.old").is_file())
            self.assertIn("boom-test-v5", log_file.read_text(encoding="utf-8"))

    def test_load_profile_recovery_from_bak_and_corrupt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            prof_path = Path(tmp) / "user.json"
            bak_path = prof_path.with_name("user.json.bak")

            good = SenseProfile().validate()
            good.profile_name = "saved_good"
            good.blink.ear_threshold = 0.19
            good.to_json(bak_path)
            prof_path.write_text("{broken json!!!", encoding="utf-8")

            rec, msg = load_profile_with_recovery(prof_path)
            self.assertIsNotNone(msg)
            self.assertEqual(rec.profile_name, "saved_good")
            self.assertAlmostEqual(rec.blink.ear_threshold, 0.19, places=3)

            # Trường hợp không có .bak -> tạo mặc định và cất file hỏng
            prof2 = Path(tmp) / "bad.json"
            prof2.write_text("{not valid json", encoding="utf-8")
            fresh, msg2 = load_profile_with_recovery(prof2)
            self.assertIsNotNone(msg2)
            self.assertEqual(fresh.schema_version, "3.0")
            self.assertTrue(prof2.with_name("bad.json.corrupt.bak").is_file())

    def test_onboarding_wizard_preserves_calibration(self) -> None:
        self.assertEqual(len(WIZARD_PRESET_CARDS), 4)
        prof = SenseProfile().validate()
        prof.blink.ear_threshold = 0.185
        prof.head_mapping.neutral_yaw_deg = 2.5
        state = WizardState(
            preset_id="tremor_assist",
            camera_index=1,
            microphone_index=0,
            magnetic_snap_enabled=True,
            simple_mode=True,
            minimize_to_tray=True,
            autostart_windows=False,
        )
        updated = apply_wizard_state_to_profile(prof, state)
        self.assertEqual(updated.camera_index, 1)
        self.assertEqual(updated.voice.microphone_index, 0)
        self.assertTrue(updated.accessibility.onboarding_completed)
        self.assertTrue(updated.accessibility.simple_mode)
        self.assertAlmostEqual(updated.blink.ear_threshold, 0.185, places=3)
        self.assertAlmostEqual(updated.head_mapping.neutral_yaw_deg, 2.5, places=3)
        self.assertAlmostEqual(updated.filter.deadzone_px, 10.0, places=2)

    def test_config_v5_clamping_backward_compat_and_parity(self) -> None:
        self.assertEqual(SENSE_VERSION, "6.0.0")
        self.assertEqual(CURRENT_SCHEMA_VERSION, "3.0")

        p_repo = SenseProfile.from_json(ROOT / "config" / "default_profile.json")
        p_pkg = SenseProfile.from_json(ROOT / "src" / "sense" / "data" / "default_profile.json")
        p_def = SenseProfile().validate()
        self.assertEqual(p_repo, p_pkg)
        self.assertEqual(p_repo, p_def)

        with tempfile.TemporaryDirectory() as tmp:
            legacy_path = Path(tmp) / "legacy.json"
            legacy_path.write_text(
                json.dumps(
                    {
                        "schema_version": "3.0",
                        "profile_name": "old_user",
                        "accessibility": {"magnetic_snap_strength": 5.0, "magnetic_snap_radius_px": 999.0},
                        "voice": {"microphone_index": -9},
                    }
                ),
                encoding="utf-8",
            )
            loaded = SenseProfile.from_json(legacy_path)
            self.assertEqual(loaded.schema_version, "3.0")
            self.assertAlmostEqual(loaded.accessibility.magnetic_snap_strength, 0.85, places=3)
            self.assertAlmostEqual(loaded.accessibility.magnetic_snap_radius_px, 80.0, places=3)
            self.assertEqual(loaded.voice.microphone_index, -1)

    def test_cli_v5_flags_and_list_devices_json(self) -> None:
        help_text = build_parser().format_help()
        for flag in ("--tray", "--simple", "--advanced", "--wizard", "--no-wizard", "--no-snap", "--list-devices"):
            self.assertIn(flag, help_text)

        env = {"PYTHONPATH": str(SRC), **dict(__import__("os").environ)}
        proc = subprocess.run(
            [sys.executable, "-m", "sense", "--list-devices", "--json"],
            cwd=str(ROOT),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        data = json.loads(proc.stdout)
        self.assertIn("cameras", data)
        self.assertIn("microphones", data)
        self.assertGreaterEqual(len(data["microphones"]), 1)

    def test_repo_public_hygiene_and_packaging_files(self) -> None:
        required = [
            ROOT / "LICENSE",
            ROOT / ".github" / "workflows" / "ci.yml",
            ROOT / "packaging" / "sense.spec",
            ROOT / "packaging" / "build_windows.ps1",
            ROOT / "packaging" / "sense_installer.iss",
        ]
        for path in required:
            self.assertTrue(path.is_file(), msg=f"Thiếu file: {path}")
            self.assertGreater(path.stat().st_size, 50, msg=f"File rỗng bất thường: {path}")
        self.assertIn("MIT License", (ROOT / "LICENSE").read_text(encoding="utf-8"))
        self.assertIn("tiếng Việt", (ROOT / "README.md").read_text(encoding="utf-8"))

    def test_magnetic_snap_nan_and_outside_radius_safe(self) -> None:
        target = SnapTarget(left=100, top=100, width=40, height=24, role=43)
        provider = _FakeTargetProvider(target)
        ctrl = MagneticSnapController(enabled=True, strength=0.6, max_radius_px=25.0, provider=provider)
        sx, sy, found = ctrl.apply(float("nan"), 112.0, now=1.0)
        self.assertIsNone(found)
        self.assertNotEqual(sx, sx)  # NaN pass-through
        self.assertEqual(sy, 112.0)
        # Xa quá bán kính hút 25px (tâm là 120,112)
        sx2, sy2, found2 = ctrl.apply(200.0, 112.0, now=2.0)
        self.assertIsNone(found2)
        self.assertEqual((sx2, sy2), (200.0, 112.0))

    def test_autostart_command_prefers_pythonw(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake_dir = Path(tmp)
            fake_py = fake_dir / "python.exe"
            fake_pyw = fake_dir / "pythonw.exe"
            fake_py.write_text("", encoding="utf-8")
            fake_pyw.write_text("", encoding="utf-8")
            cmd = build_autostart_command(python_exe=str(fake_py), extra_args=("--tray", "--simple"))
            self.assertIn("pythonw.exe", cmd.lower())
            self.assertIn("-m sense --tray --simple", cmd)

    def test_cli_eval_voice_and_doctor_json(self) -> None:
        env = {"PYTHONPATH": str(SRC), **dict(__import__("os").environ)}
        p_voice = subprocess.run(
            [sys.executable, "-m", "sense", "--eval-voice", "--json"],
            cwd=str(ROOT),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=20,
            check=False,
        )
        self.assertEqual(p_voice.returncode, 0, msg=p_voice.stderr)
        v_data = json.loads(p_voice.stdout)
        self.assertEqual(v_data["itn"]["accuracy"], 1.0)

        p_doc = subprocess.run(
            [sys.executable, "-m", "sense", "--doctor", "--json"],
            cwd=str(ROOT),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=20,
            check=False,
        )
        self.assertEqual(p_doc.returncode, 0, msg=p_doc.stderr)
        d_data = json.loads(p_doc.stdout)
        self.assertEqual(d_data["failures"], 0)


if __name__ == "__main__":
    unittest.main()
