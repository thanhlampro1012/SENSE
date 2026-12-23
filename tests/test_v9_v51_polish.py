"""Kiểm thử toàn diện SENSE v5.1.0: mic wiring, app icon, model_manager (Zip-Slip), MSAA hysteresis, PS1 BOM & CLI."""

from __future__ import annotations

import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import types
import unittest
from unittest import mock
import zipfile

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from sense import __version__ as SENSE_VERSION
from sense.cli import build_parser
from sense.config import CURRENT_SCHEMA_VERSION, SenseProfile, resolve_app_icon_path
from sense.device_manager import DeviceInfo, resolve_input_device_index
from sense.model_manager import (
    MODEL_CATALOG,
    download_model,
    get_model_statuses,
    models_dir,
    remove_model,
)
from sense.target_snap import INTERACTIVE_MSAA_ROLES, MagneticSnapController, SnapTarget, TargetProvider
from sense.vision_tracker import resolve_face_landmarker_model_path
from sense.voice_engine import _iterate_audio_blocks, resolve_vosk_model_path


class _SeqTargetProvider(TargetProvider):
    def __init__(self, responses: list[SnapTarget | None]) -> None:
        self._responses = list(responses)
        self.calls = 0

    def target_at(self, x: float, y: float) -> SnapTarget | None:
        del x, y
        self.calls += 1
        if not self._responses:
            return None
        return self._responses.pop(0)


class _FakeHttpResp:
    def __init__(self, data: bytes) -> None:
        self._buf = io.BytesIO(data)
        self.headers = {"Content-Length": str(len(data))}

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)

    def __enter__(self) -> "_FakeHttpResp":
        return self

    def __exit__(self, *_args: object) -> None:
        return None


class TestV51PolishAndBugFixes(unittest.TestCase):
    def test_version_and_app_icon_valid_ico(self) -> None:
        self.assertEqual(SENSE_VERSION, "6.0.0")
        self.assertEqual(CURRENT_SCHEMA_VERSION, "3.0")
        icon = resolve_app_icon_path()
        self.assertIsNotNone(icon)
        assert icon is not None
        raw = icon.read_bytes()
        self.assertGreater(len(raw), 500)
        self.assertEqual(raw[:4], b"\x00\x00\x01\x00")

    def test_resolve_input_device_sounddevice_truncated_winmm(self) -> None:
        mics = [
            DeviceInfo(-1, "Mặc định hệ thống", "microphone"),
            DeviceInfo(0, "Microphone (Realtek(R) Audio)", "microphone"),
            DeviceInfo(1, "Microphone Array (Realtek(R) Au", "microphone"),  # cắt ở 31 ký tự winmm
        ]
        sd_devs = [
            {"index": 0, "name": "Speakers (Realtek(R) Audio)", "max_input_channels": 0},
            {"index": 1, "name": "Microphone (Realtek(R) Audio)", "max_input_channels": 2},
            {"index": 2, "name": "Microphone Array (Realtek(R) Audio)", "max_input_channels": 2},
        ]
        self.assertIsNone(resolve_input_device_index(-1, backend="sounddevice", devices=sd_devs, mic_list=mics))
        self.assertEqual(resolve_input_device_index(0, backend="sounddevice", devices=sd_devs, mic_list=mics), 1)
        self.assertEqual(resolve_input_device_index(1, backend="sounddevice", devices=sd_devs, mic_list=mics), 2)

    def test_resolve_input_device_pyaudio_and_sr_fallback(self) -> None:
        mics = [
            DeviceInfo(-1, "Mặc định hệ thống", "microphone"),
            DeviceInfo(0, "USB Headset Mic", "microphone"),
            DeviceInfo(1, "Missing Device", "microphone"),
        ]
        pa_devs = [
            {"index": 0, "name": "HDMI Output", "maxInputChannels": 0},
            {"index": 3, "name": "USB Headset Mic (2- USB)", "maxInputChannels": 1},
            {"index": 5, "name": "Built-in Mic", "maxInputChannels": 2},
        ]
        self.assertEqual(resolve_input_device_index(0, backend="pyaudio", devices=pa_devs, mic_list=mics), 3)
        # Fallback theo thứ tự trong danh sách input-only (index 1 -> device index 5)
        self.assertEqual(resolve_input_device_index(1, backend="pyaudio", devices=pa_devs, mic_list=mics), 5)

        sr_names = ["HDMI Out", "USB Headset Mic", "Desk Mic"]
        self.assertEqual(resolve_input_device_index(0, backend="speech_recognition", devices=sr_names, mic_list=mics), 1)

    def test_iterate_audio_blocks_passes_device_and_falls_back(self) -> None:
        calls: list[dict[str, object]] = []
        stop = threading.Event()
        received: list[bytes] = []

        class _FakeRawInputStream:
            def __init__(self, **kwargs: object) -> None:
                calls.append(dict(kwargs))
                if kwargs.get("device") == 7:
                    raise RuntimeError("device busy")

            def __enter__(self) -> "_FakeRawInputStream":
                return self

            def __exit__(self, *_args: object) -> None:
                return None

            def read(self, _n: int) -> tuple[bytes, bool]:
                stop.set()
                return b"\x00\x00", False

        fake_sd = types.SimpleNamespace(
            query_devices=lambda: [{"index": 7, "name": "USB Mic", "max_input_channels": 1}],
            RawInputStream=_FakeRawInputStream,
        )
        with mock.patch("sense.voice_engine._has_module", side_effect=lambda m: m == "sounddevice"), mock.patch.dict(
            sys.modules, {"sounddevice": fake_sd}
        ), mock.patch("sense.device_manager.list_microphones", return_value=[DeviceInfo(-1, "Def", "microphone"), DeviceInfo(0, "USB Mic", "microphone")]):
            _iterate_audio_blocks(16000, 1600, stop, received.append, microphone_index=0)

        # Lần 1 gọi đúng device=7, lần 2 fallback bỏ key "device"
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0].get("device"), 7)
        self.assertNotIn("device", calls[1])

    def test_model_manager_statuses_and_file_download(self) -> None:
        self.assertIn("face_landmarker", MODEL_CATALOG)
        self.assertIn("vosk_vn_small", MODEL_CATALOG)
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            self.assertEqual(models_dir(tdir), tdir)
            st_before = {s.spec.model_id: s for s in get_model_statuses(tdir)}
            self.assertFalse(st_before["face_landmarker"].installed)

            fake_bytes = b"FAKE_TASK_MODEL_BYTES" * 10
            out = download_model("face_landmarker", dest_dir=tdir, opener=lambda _u: _FakeHttpResp(fake_bytes))
            self.assertEqual(out, tdir / "face_landmarker.task")
            self.assertEqual(out.read_bytes(), fake_bytes)

            st_after = {s.spec.model_id: s for s in get_model_statuses(tdir)}
            self.assertTrue(st_after["face_landmarker"].installed)
            self.assertEqual(st_after["face_landmarker"].size_bytes, len(fake_bytes))
            self.assertTrue(remove_model("face_landmarker", base_dir=tdir))
            self.assertFalse(out.exists())

    def test_model_manager_zip_download_and_zip_slip_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            good_buf = io.BytesIO()
            with zipfile.ZipFile(good_buf, "w") as zf:
                zf.writestr("vosk-model-small-vn-0.4/conf/model.conf", "sample=1")
            extracted = download_model(
                "vosk_vn_small",
                dest_dir=tdir,
                opener=lambda _u: _FakeHttpResp(good_buf.getvalue()),
            )
            self.assertTrue((extracted / "conf" / "model.conf").is_file())
            self.assertFalse((tdir / "vosk-model-small-vn-0.4.zip").exists())

        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            evil_buf = io.BytesIO()
            with zipfile.ZipFile(evil_buf, "w") as zf:
                zf.writestr("../evil.txt", "pwned")
            with self.assertRaises(ValueError):
                download_model(
                    "vosk_vn_small",
                    dest_dir=tdir,
                    opener=lambda _u: _FakeHttpResp(evil_buf.getvalue()),
                )
            self.assertFalse((tdir.parent / "evil.txt").exists())

    def test_model_resolvers_check_models_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            task_p = tdir / "face_landmarker.task"
            task_p.write_bytes(b"ok")
            vosk_p = tdir / "vosk-model-small-vn-0.4"
            (vosk_p / "conf").mkdir(parents=True)
            (vosk_p / "conf" / "model.conf").write_text("ok", encoding="utf-8")

            with mock.patch("sense.model_manager.models_dir", return_value=tdir):
                self.assertEqual(resolve_face_landmarker_model_path(), task_p)
                self.assertEqual(resolve_vosk_model_path(), vosk_p)

    def test_msaa_snap_roles_hysteresis_and_center_stabilization(self) -> None:
        self.assertIn(57, INTERACTIVE_MSAA_ROLES)
        self.assertIn(58, INTERACTIVE_MSAA_ROLES)

        target = SnapTarget(left=100, top=100, width=40, height=20, role=57)  # center (120, 110)
        provider = _SeqTargetProvider([target, None])
        ctrl = MagneticSnapController(enabled=True, strength=0.5, max_radius_px=34.0, query_interval_sec=0.05, provider=provider)
        sx1, sy1, t1 = ctrl.apply(119.2, 110.2, now=1.0)
        self.assertIsNotNone(t1)
        # Cách tâm < 1.5px và speed=0 -> ghim êm ngay tâm
        self.assertEqual((sx1, sy1), (120.0, 110.0))

        # Lần query kế tiếp provider trả None nhưng vẫn còn trong bán kính & tốc độ chậm -> giữ target (hysteresis)
        sx2, sy2, t2 = ctrl.apply(121.0, 110.0, now=1.2)
        self.assertIsNotNone(t2)
        self.assertEqual((sx2, sy2), (120.0, 110.0))

    def test_build_windows_ps1_has_utf8_bom_and_valid_syntax(self) -> None:
        ps1 = ROOT / "packaging" / "build_windows.ps1"
        raw = ps1.read_bytes()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"), msg="build_windows.ps1 cần UTF-8 BOM cho PowerShell 5.1")
        if sys.platform == "win32":
            cmd = (
                "$raw = Get-Content -Raw -Encoding UTF8 'packaging/build_windows.ps1'; "
                "$t=$null; $e=$null; "
                "[System.Management.Automation.Language.Parser]::ParseInput($raw, [ref]$t, [ref]$e) | Out-Null; "
                "if ($e.Count -gt 0) { exit 1 }"
            )
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-Command", cmd],
                cwd=str(ROOT),
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)

    def test_cli_list_models_and_parity(self) -> None:
        help_text = build_parser().format_help()
        self.assertIn("--list-models", help_text)
        self.assertIn("--download-model", help_text)

        env = {"PYTHONPATH": str(SRC), **dict(os.environ)}
        proc = subprocess.run(
            [sys.executable, "-m", "sense", "--list-models", "--json"],
            cwd=str(ROOT),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        payload = json.loads(proc.stdout)
        ids = {m["id"] for m in payload["models"]}
        self.assertEqual(ids, {"face_landmarker", "vosk_vn_small"})

        p_repo = SenseProfile.from_json(ROOT / "config" / "default_profile.json")
        p_pkg = SenseProfile.from_json(ROOT / "src" / "sense" / "data" / "default_profile.json")
        self.assertEqual(p_repo, p_pkg)
        self.assertEqual(p_repo, SenseProfile().validate())

    def test_download_model_rejects_unknown_id_and_supports_cancel(self) -> None:
        with self.assertRaises(ValueError):
            download_model("unknown_model_xyz")
        cancel = threading.Event()
        cancel.set()
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            with self.assertRaises(RuntimeError):
                download_model("face_landmarker", dest_dir=tdir, cancel_event=cancel, opener=lambda _u: _FakeHttpResp(b"abc"))
            self.assertFalse((tdir / "face_landmarker.task").exists())
            self.assertFalse((tdir / "face_landmarker.task.part").exists())

    def test_tray_tooltip_and_icon_wiring_no_leak(self) -> None:
        from sense.system_tray import WindowsSystemTray

        tray = WindowsSystemTray(tooltip="SENSE v5.1 — LIVE")
        self.assertIsNotNone(tray._icon_path)
        tray.update_tooltip("SENSE v5.1 — TẠM DỪNG")
        tray.stop()
        self.assertFalse(tray.is_running)

    def test_wizard_on_close_called_once(self) -> None:
        from sense.onboarding import OnboardingWizardDialog

        # Xác minh hàm close() idempotent bằng instance tối giản không mở cửa sổ Tk
        dlg = OnboardingWizardDialog.__new__(OnboardingWizardDialog)
        closed_calls: list[int] = []
        dlg._closed = False
        dlg.win = types.SimpleNamespace(destroy=lambda: None)
        dlg._on_close_cb = lambda: closed_calls.append(1)
        dlg.close()
        dlg.close()
        self.assertEqual(len(closed_calls), 1)

    def test_packaging_references_icon_and_v51(self) -> None:
        spec_txt = (ROOT / "packaging" / "sense.spec").read_text(encoding="utf-8")
        iss_txt = (ROOT / "packaging" / "sense_installer.iss").read_text(encoding="utf-8")
        self.assertIn("sense.ico", spec_txt)
        self.assertIn("sense.model_manager", spec_txt)
        self.assertIn('MyAppVersion "6.0.0"', iss_txt)
        self.assertIn("SetupIconFile", iss_txt)


if __name__ == "__main__":
    unittest.main()
