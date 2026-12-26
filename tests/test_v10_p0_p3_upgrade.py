"""Kiểm thử toàn diện gói nâng cấp P0 + P1 + P2 + P3 cho SENSE v5.1.0.

Bao phủ:
- [P0/P1] MSAA Target Snap bất đồng bộ (chống treo UI, timeout/stale, x64 VARIANT bit cao, CoUninitialize).
- [P0/P1] Model Manager bảo mật (URL cố định phiên bản, SHA-256, timeout=30, chặn HTTP downgrade, Zip Bomb).
- [P0/P1] Voice Privacy (engine='auto' không gửi audio lên Google trừ khi allow_online_fallback=True) & dừng Google STT nhanh.
- [P0/P1] Windows Desktop Stability (SingleInstanceGuard Mutex, TaskbarCreated, tooltip v5.1, AppMutex ISS, sạch pycache).
- [P0/P1] Packaging sense.spec (optional AI collectors), CLI stdio None guard, Webcam MediaPipe reconnect, HUD/Wizard UX.
- [P2] SenseRuntimeController thuần Python (0 Tkinter), Model Manager UI & CI workflow checks.
- [P3] Per-App Accessibility Profiles, Multimodal Voice + MSAA Disambiguation, Wellness Clinical Log & CSV Export.
"""

from __future__ import annotations

import ast
import csv
import datetime as dt
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock
import zipfile

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from sense.app_profiles import AppProfileMatcher, classify_app_context
from sense.cli import _ensure_valid_stdio, main as cli_main
from sense.config import SenseProfile, VoiceConfig
from sense.model_manager import (
    DEFAULT_DOWNLOAD_TIMEOUT_SEC,
    MODEL_CATALOG,
    _HttpsOnlyRedirectHandler,
    download_model,
)
from sense.os_controller import SafeOSController
from sense.runtime_engine import SenseRuntimeController
from sense.system_tray import (
    SINGLE_INSTANCE_MUTEX_NAME,
    SINGLE_INSTANCE_SHOW_MSG,
    SingleInstanceGuard,
    WindowsSystemTray,
    format_tray_tooltip,
)
from sense.target_snap import (
    AsyncTargetProvider,
    MagneticSnapController,
    SnapTarget,
    TargetProvider,
    describe_snap_target,
    extract_variant_i4,
)
from sense.vision_tracker import FaceTelemetry, WebcamFaceTracker
from sense.voice_engine import GoogleSpeechBackend, VoiceCommandRouter, VoiceListener
from sense.voice_eval import run_voice_evaluation
from sense.wellness import WellnessSnapshot
from sense.wellness_log import WellnessLogStore, WellnessSessionRecord, WellnessSessionTracker


class _SlowTargetProvider(TargetProvider):
    def __init__(self, delay_sec: float, target: SnapTarget | None) -> None:
        self.delay_sec = delay_sec
        self.target = target
        self.calls = 0

    def target_at(self, x: float, y: float) -> SnapTarget | None:
        del x, y
        self.calls += 1
        time.sleep(self.delay_sec)
        return self.target


class _StaticTargetProvider(TargetProvider):
    def __init__(self, target: SnapTarget | None) -> None:
        self.target = target
        self.calls = 0

    def target_at(self, x: float, y: float) -> SnapTarget | None:
        del x, y
        self.calls += 1
        return self.target


class _FakeResp:
    def __init__(self, data: bytes, *, final_url: str = "") -> None:
        self._buf = io.BytesIO(data)
        self.headers = {"Content-Length": str(len(data))}
        self._final_url = final_url

    def geturl(self) -> str:
        return self._final_url

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)

    def __enter__(self) -> "_FakeResp":
        return self

    def __exit__(self, *_args: object) -> None:
        return None


class TestV10P0P3Upgrade(unittest.TestCase):
    # ------------------------------------------------------------------
    # [P0/P1] 1. Safe Non-blocking MSAA Target Snap & x64 VARIANT fix
    # ------------------------------------------------------------------
    def test_x64_variant_i4_high_bits_garbage_masked(self) -> None:
        var_btn = types.SimpleNamespace(val1=(0x7FFE1234 << 32) | 43)  # ROLE_SYSTEM_PUSHBUTTON = 43
        var_link = types.SimpleNamespace(val1=(0xDEADBEEF << 32) | 30)  # ROLE_SYSTEM_LINK = 30
        var_neg = types.SimpleNamespace(val1=(0x12345678 << 32) | 0xFFFFFFFF)  # -1 signed 32-bit
        self.assertEqual(extract_variant_i4(var_btn), 43)
        self.assertEqual(extract_variant_i4(var_link), 30)
        self.assertEqual(extract_variant_i4(var_neg), -1)

    def test_async_msaa_timeout_nonblocking_and_stale_discard(self) -> None:
        slow_target = SnapTarget(left=100, top=100, width=40, height=24, role=43)
        slow_inner = _SlowTargetProvider(delay_sec=0.32, target=slow_target)
        provider = AsyncTargetProvider(slow_inner, timeout_sec=0.07)
        try:
            t0 = time.monotonic()
            res = provider.target_at(120.0, 112.0)
            elapsed = time.monotonic() - t0
            self.assertIsNone(res)
            self.assertLess(elapsed, 0.22, msg="target_at không được treo quá timeout_sec")

            # poll_target hoàn toàn không chặn (~0ms) kể cả khi worker đang treo ở app đích
            t1 = time.monotonic()
            polled, fresh = provider.poll_target(120.0, 112.0)
            poll_dt = time.monotonic() - t1
            self.assertIsNone(polled)
            self.assertFalse(fresh)
            self.assertLess(poll_dt, 0.05)

            # Đợi lời gọi chậm hoàn tất -> kết quả stale phải bị loại bỏ
            time.sleep(0.36)
            polled_after, _ = provider.poll_target(120.0, 112.0)
            self.assertIsNone(polled_after)
            self.assertGreaterEqual(provider.timeout_count, 1)
        finally:
            provider.close()

    def test_async_msaa_com_lifecycle_calls_init_and_uninit(self) -> None:
        lifecycle: list[str] = []
        target = SnapTarget(left=200, top=150, width=50, height=28, role=43, name="Lưu")
        provider = AsyncTargetProvider(
            _StaticTargetProvider(target),
            timeout_sec=0.20,
            on_thread_start=lambda: lifecycle.append("com_init"),
            on_thread_exit=lambda: lifecycle.append("com_uninit"),
        )
        got = provider.target_at(225.0, 164.0)
        self.assertEqual(got, target)
        self.assertIn("Nút bấm", describe_snap_target(got))
        provider.close()
        self.assertEqual(lifecycle, ["com_init", "com_uninit"])

    # ------------------------------------------------------------------
    # [P0/P1] 2. Secure Model Manager & Voice Privacy
    # ------------------------------------------------------------------
    def test_model_catalog_pinned_versioned_urls(self) -> None:
        self.assertEqual(DEFAULT_DOWNLOAD_TIMEOUT_SEC, 30.0)
        for spec in MODEL_CATALOG.values():
            self.assertTrue(spec.url.startswith("https://"))
            self.assertNotIn("/latest/", spec.url)
            self.assertTrue(bool(spec.version))

    def test_model_manager_sha256_verify_pass_and_fail(self) -> None:
        payload = b"PINNED_FACE_LANDMARKER_BYTES" * 32
        good_sha = hashlib.sha256(payload).hexdigest()
        bad_sha = "0" * 64
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            out = download_model(
                "face_landmarker",
                dest_dir=tdir,
                expected_sha256=good_sha,
                opener=lambda _u: _FakeResp(payload),
            )
            self.assertTrue(out.is_file())

        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            with self.assertRaises(ValueError):
                download_model(
                    "face_landmarker",
                    dest_dir=tdir,
                    expected_sha256=bad_sha,
                    opener=lambda _u: _FakeResp(payload),
                )
            self.assertFalse((tdir / "face_landmarker.task").exists())
            self.assertFalse((tdir / "face_landmarker.task.part").exists())

    def test_model_manager_http_downgrade_redirect_rejected(self) -> None:
        handler = _HttpsOnlyRedirectHandler()
        with self.assertRaises(ValueError):
            handler.redirect_request(None, None, 302, "Found", {}, "http://insecure.example.com/model.task")

        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                download_model(
                    "face_landmarker",
                    dest_dir=Path(tmp),
                    opener=lambda _u: _FakeResp(b"data", final_url="http://downgraded.example/file.task"),
                )

    def test_model_manager_timeout_and_zip_bomb_limits(self) -> None:
        seen_timeouts: list[float] = []

        def _opener_with_timeout(url: str, timeout: float = 0.0) -> _FakeResp:
            del url
            seen_timeouts.append(timeout)
            return _FakeResp(b"ok_payload")

        with tempfile.TemporaryDirectory() as tmp:
            download_model("face_landmarker", dest_dir=Path(tmp), opener=_opener_with_timeout)
        self.assertEqual(seen_timeouts, [30.0])

        # Zip Bomb theo tổng dung lượng giải nén
        with tempfile.TemporaryDirectory() as tmp:
            bomb_buf = io.BytesIO()
            with zipfile.ZipFile(bomb_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("vosk-model-small-vn-0.4/big.bin", b"A" * 8192)
            with self.assertRaises(ValueError):
                download_model(
                    "vosk_vn_small",
                    dest_dir=Path(tmp),
                    max_uncompressed_bytes=2048,
                    opener=lambda _u: _FakeResp(bomb_buf.getvalue()),
                )

        # Zip Bomb theo số lượng tệp tối đa
        with tempfile.TemporaryDirectory() as tmp:
            many_buf = io.BytesIO()
            with zipfile.ZipFile(many_buf, "w") as zf:
                for i in range(6):
                    zf.writestr(f"vosk-model-small-vn-0.4/f{i}.txt", "x")
            with self.assertRaises(ValueError):
                download_model(
                    "vosk_vn_small",
                    dest_dir=Path(tmp),
                    max_zip_files=4,
                    opener=lambda _u: _FakeResp(many_buf.getvalue()),
                )

    def test_voice_privacy_auto_never_silently_uses_google(self) -> None:
        def _only_google(mod: str) -> bool:
            return mod in ("speech_recognition", "pyaudio")

        with mock.patch("sense.voice_engine._has_module", side_effect=_only_google), mock.patch(
            "sense.voice_engine.resolve_vosk_model_path", return_value=None
        ):
            # Mặc định allow_online_fallback=False -> tuyệt đối không rơi về GoogleSpeechBackend
            cfg_private = VoiceConfig(engine="auto")
            self.assertFalse(cfg_private.allow_online_fallback)
            vl_private = VoiceListener(cfg_private, on_action=lambda _a, _p: None)
            backend, msg = vl_private.select_backend()
            self.assertIsNone(backend)
            self.assertIn("riêng tư", msg.lower())

            # Khi người dùng chủ động bật allow_online_fallback=True -> mới cho phép Google
            cfg_opt_in = VoiceConfig(engine="auto", allow_online_fallback=True)
            vl_opt_in = VoiceListener(cfg_opt_in, on_action=lambda _a, _p: None)
            backend2, _ = vl_opt_in.select_backend()
            self.assertIsInstance(backend2, GoogleSpeechBackend)

            # Chọn tường minh engine="google" -> vẫn hoạt động theo ý muốn người dùng
            cfg_explicit = VoiceConfig(engine="google", allow_online_fallback=False)
            vl_explicit = VoiceListener(cfg_explicit, on_action=lambda _a, _p: None)
            backend3, _ = vl_explicit.select_backend()
            self.assertIsInstance(backend3, GoogleSpeechBackend)

    def test_google_speech_backend_responsive_stop(self) -> None:
        exited = {"flag": False}

        class _FakeTimeout(Exception):
            pass

        class _FakeUnknown(Exception):
            pass

        class _FakeMic:
            def __init__(self, device_index: int | None = None) -> None:
                del device_index

            @staticmethod
            def list_microphone_names() -> list[str]:
                return ["Default Mic"]

            def __enter__(self) -> object:
                return object()

            def __exit__(self, *_args: object) -> None:
                exited["flag"] = True

        class _FakeRecognizer:
            def __init__(self) -> None:
                self.operation_timeout = None

            def adjust_for_ambient_noise(self, _src: object, duration: float = 0.3) -> None:
                del duration

            def listen(self, _src: object, timeout: float = 0.6, phrase_time_limit: float = 3.5) -> bytes:
                del timeout, phrase_time_limit
                time.sleep(0.03)
                raise _FakeTimeout()

        fake_sr = types.SimpleNamespace(
            Recognizer=_FakeRecognizer,
            Microphone=_FakeMic,
            WaitTimeoutError=_FakeTimeout,
            UnknownValueError=_FakeUnknown,
        )
        stop = threading.Event()
        backend = GoogleSpeechBackend(VoiceConfig(engine="google"))
        with mock.patch.dict(sys.modules, {"speech_recognition": fake_sr}):
            th = threading.Thread(target=backend.run_loop, args=(stop, lambda _t: None), daemon=True)
            th.start()
            time.sleep(0.08)
            t0 = time.monotonic()
            stop.set()
            th.join(timeout=0.6)
            self.assertFalse(th.is_alive())
            self.assertLess(time.monotonic() - t0, 0.5)
            self.assertTrue(exited["flag"])

    # ------------------------------------------------------------------
    # [P0/P1] 3. Windows Desktop Stability (Mutex, Tray, ISS, pycache)
    # ------------------------------------------------------------------
    def test_single_instance_mutex_helper_blocks_second_and_releases(self) -> None:
        self.assertEqual(SINGLE_INSTANCE_MUTEX_NAME, r"Local\SENSE_SingleInstance")
        test_name = f"Local\\SENSE_UnitTest_Mutex_{os.getpid()}_{int(time.time() * 1000)}"
        g1 = SingleInstanceGuard(mutex_name=test_name)
        g2 = SingleInstanceGuard(mutex_name=test_name)
        try:
            self.assertTrue(g1.acquire())
            self.assertFalse(g1.already_running)
            if sys.platform == "win32":
                self.assertFalse(g2.acquire())
                self.assertTrue(g2.already_running)
            g1.release()
            g3 = SingleInstanceGuard(mutex_name=test_name)
            try:
                self.assertTrue(g3.acquire())
            finally:
                g3.release()
        finally:
            g2.release()
            g1.release()

    def test_tray_taskbar_created_readds_icon_and_v51_tooltip(self) -> None:
        self.assertEqual(format_tray_tooltip(""), "SENSE v5.1")
        shown: list[int] = []
        tray = WindowsSystemTray(on_show_window=lambda: shown.append(1))
        tray._taskbar_created_msg = 0xC123
        tray._show_window_msg = 0xC124

        with mock.patch.object(tray, "_readd_tray_icon", return_value=True) as mock_readd:
            res_tb = tray._handle_window_message(1, 0xC123, 0, 0)
            self.assertEqual(res_tb, 0)
            mock_readd.assert_called_once()

        res_show = tray._handle_window_message(1, 0xC124, 0, 0)
        self.assertEqual(res_show, 0)
        self.assertEqual(shown, [1])
        self.assertTrue(bool(SINGLE_INSTANCE_SHOW_MSG))

    def test_installer_iss_has_app_mutex_and_no_stale_v6_pyc(self) -> None:
        iss_txt = (ROOT / "packaging" / "sense_installer.iss").read_text(encoding="utf-8")
        self.assertIn(r"AppMutex=Local\SENSE_SingleInstance", iss_txt)

        pycache = ROOT / "src" / "sense" / "__pycache__"
        if pycache.is_dir():
            py_stems = {p.stem for p in (ROOT / "src" / "sense").glob("*.py")}
            orphans = [p.name for p in pycache.glob("*.pyc") if p.name.split(".")[0] not in py_stems]
            self.assertEqual(orphans, [], msg=f"Phát hiện tệp .pyc mồ côi cũ: {orphans}")

    # ------------------------------------------------------------------
    # [P0/P1] 4. Packaging sense.spec & CLI null stdio resilience
    # ------------------------------------------------------------------
    def test_packaging_spec_valid_syntax_and_optional_collectors(self) -> None:
        spec_txt = (ROOT / "packaging" / "sense.spec").read_text(encoding="utf-8")
        ast.parse(spec_txt, filename="packaging/sense.spec")
        for needle in (
            "collect_all",
            "_collect_optional_package",
            '"mediapipe"',
            '"vosk"',
            '"sounddevice"',
            '"faster_whisper"',
            '"sense.runtime_engine"',
            '"sense.app_profiles"',
            '"sense.wellness_log"',
            '"sense.model_manager_ui"',
        ):
            self.assertIn(needle, spec_txt)

    def test_cli_null_stdout_stderr_resilience(self) -> None:
        orig_out, orig_err = sys.stdout, sys.stderr
        created_out = None
        created_err = None
        try:
            sys.stdout = None  # type: ignore[assignment]
            sys.stderr = None  # type: ignore[assignment]
            _ensure_valid_stdio(attach_console=False)
            created_out = sys.stdout
            created_err = sys.stderr
            self.assertIsNotNone(created_out)
            self.assertIsNotNone(created_err)
            # Đảm bảo CLI chạy lệnh thông tin mà không ném AttributeError
            buf = io.StringIO()
            sys.stdout = buf
            rc = cli_main(["--list-models", "--json"])
            self.assertEqual(rc, 0)
            parsed = json.loads(buf.getvalue())
            self.assertIn("models", parsed)
        finally:
            sys.stdout = orig_out
            sys.stderr = orig_err
            for st in (created_out, created_err):
                if st is not None and st not in (orig_out, orig_err):
                    try:
                        st.close()
                    except Exception:
                        pass

    # ------------------------------------------------------------------
    # [P0/P1] 5. Webcam Recovery & HUD/Onboarding UX Polish
    # ------------------------------------------------------------------
    def test_webcam_reconnect_reinitializes_mediapipe_detector(self) -> None:
        tracker = WebcamFaceTracker(camera_index=0, threaded=False, auto_reconnect=True)
        closed_flags = {"old_landmarker": False, "old_cap": False, "reinit": 0}

        class _FakeCap:
            def __init__(self, tag: str) -> None:
                self.tag = tag

            def release(self) -> None:
                if self.tag == "old":
                    closed_flags["old_cap"] = True

        class _FakeLandmarker:
            def close(self) -> None:
                closed_flags["old_landmarker"] = True

        tracker._cv2 = object()
        tracker._mp = object()
        tracker._cap = _FakeCap("old")
        tracker._landmarker = _FakeLandmarker()
        tracker._last_tasks_ts_ms = 99999
        tracker._reconnect_backoff = 0.01

        def _fake_init_mp(_mp: object) -> None:
            closed_flags["reinit"] += 1
            tracker._landmarker = _FakeLandmarker()

        with mock.patch.object(tracker, "_open_camera", return_value=_FakeCap("new")), mock.patch.object(
            tracker, "_init_mediapipe_detector", side_effect=_fake_init_mp
        ):
            ok = tracker._attempt_reconnect(reinit_detector=True)
        self.assertTrue(ok)
        self.assertTrue(closed_flags["old_cap"])
        self.assertTrue(closed_flags["old_landmarker"])
        self.assertEqual(closed_flags["reinit"], 1)
        self.assertEqual(tracker._last_tasks_ts_ms, 0)
        tracker.close()

    def test_hud_typo_scoped_wheel_and_onboarding_dpi_safe(self) -> None:
        hud_txt = (ROOT / "src" / "sense" / "hud.py").read_text(encoding="utf-8")
        self.assertIn('"PHÍM ẢO"', hud_txt)
        self.assertNotIn("PHÍM Ảo", hud_txt)
        self.assertNotIn('bind_all("<MouseWheel>"', hud_txt)
        self.assertIn('self.root.bind("<MouseWheel>"', hud_txt)

        onb_txt = (ROOT / "src" / "sense" / "onboarding.py").read_text(encoding="utf-8")
        self.assertIn("resizable(True, True)", onb_txt)
        self.assertIn("Dò camera thật", onb_txt)
        self.assertIn("probe_cv2=True", onb_txt)
        self.assertNotIn("SENSE v5.0", onb_txt)

    # ------------------------------------------------------------------
    # [P2] 6, 7, 8. Headless Runtime Engine, Model Manager UI & CI
    # ------------------------------------------------------------------
    def test_core_p2_p3_modules_are_tkinter_free(self) -> None:
        for rel in ("src/sense/runtime_engine.py", "src/sense/app_profiles.py", "src/sense/wellness_log.py"):
            tree = ast.parse((ROOT / rel).read_text(encoding="utf-8"))
            imports: set[str] = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    imports.update(a.name.split(".")[0] for a in node.names)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    imports.add(node.module.split(".")[0])
            self.assertNotIn("tkinter", imports, msg=f"{rel} không được import tkinter!")

    def test_runtime_engine_headless_tracking_snap_dwell_and_away(self) -> None:
        profile = SenseProfile().validate()
        profile.dwell.hold_sec = 0.25
        profile.safety.away_pause_sec = 1.0
        ctrl = SafeOSController(dry_run=True)
        provider = _StaticTargetProvider(None)
        rt = SenseRuntimeController(
            profile,
            ctrl,
            target_provider=provider,
            foreground_app_provider=lambda: ("chrome.exe", "Google Chrome"),
        )
        # Đặt nút tương đối theo tâm vùng hiển thị thực tế của runtime để test độc lập 100% với DPI / đa màn hình
        cx_scr = int(rt.origin_x + rt.screen_w * 0.5)
        cy_scr = int(rt.origin_y + rt.screen_h * 0.5)
        btn = SnapTarget(left=cx_scr - 20, top=cy_scr - 20, width=44, height=28, role=43, name="Xác nhận")
        provider.target = btn
        try:
            # Gửi chuỗi khung hình mặt nhìn gần tâm nút -> kiểm tra map + smooth + snap + dwell click
            triggered_any = False
            last_res = None
            for i in range(18):
                ts = 10.0 + i * 0.08
                tel = FaceTelemetry(
                    timestamp=ts,
                    head_x=0.5,
                    head_y=0.5,
                    left_ear=0.31,
                    right_ear=0.31,
                    mouth_mar=0.1,
                    face_detected=True,
                    source="unit-test",
                    yaw_deg=0.0,
                    pitch_deg=0.0,
                    roll_deg=0.0,
                    tz_mm=600.0,
                    pose_valid=True,
                    fps=30.0,
                    quality_score=95,
                )
                last_res = rt.step(tel, ts, foreground_app=("chrome.exe", "Google Chrome"))
                if last_res.dwell_triggered:
                    triggered_any = True
            self.assertIsNotNone(last_res)
            assert last_res is not None
            self.assertEqual(last_res.snapped_target, btn)
            self.assertTrue(triggered_any)
            self.assertGreaterEqual(rt.wellness_tracker.dwell_clicks, 1)
            self.assertEqual(last_res.active_app_profile.category, "browser")

            # Mất khuôn mặt quá away_pause_sec -> tự tạm nghỉ AWAY
            no_face_1 = FaceTelemetry(20.0, 0.5, 0.5, 0.3, 0.3, 0.1, False, "no-face")
            rt.step(no_face_1, 20.0)
            no_face_2 = FaceTelemetry(21.5, 0.5, 0.5, 0.3, 0.3, 0.1, False, "no-face")
            res_away = rt.step(no_face_2, 21.5)
            self.assertTrue(res_away.away_paused)

            # Quay lại ổn định > 0.55s -> tự tiếp tục
            back_1 = FaceTelemetry(22.0, 0.5, 0.5, 0.3, 0.3, 0.1, True, "unit-test", yaw_deg=0.0, pitch_deg=0.0, roll_deg=0.0, pose_valid=True)
            rt.step(back_1, 22.0)
            back_2 = FaceTelemetry(22.7, 0.5, 0.5, 0.3, 0.3, 0.1, True, "unit-test", yaw_deg=0.0, pitch_deg=0.0, roll_deg=0.0, pose_valid=True)
            res_back = rt.step(back_2, 22.7)
            self.assertFalse(res_back.away_paused)
        finally:
            rt.close()

    def test_ci_workflow_checks_spec_bom_and_dialogs_idempotent(self) -> None:
        ci_txt = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        self.assertIn("packaging/sense.spec", ci_txt)
        self.assertIn("packaging/build_windows.ps1", ci_txt)
        self.assertIn("0xef", ci_txt.lower()) if "0xef" in ci_txt.lower() else self.assertIn(r"\xef\xbb\xbf", ci_txt)

        from sense.model_manager_ui import AppProfilesDialog, ModelManagerDialog, WellnessDashboardDialog

        for cls in (ModelManagerDialog, AppProfilesDialog, WellnessDashboardDialog):
            inst = cls.__new__(cls)
            calls: list[int] = []
            inst._closed = False
            inst.win = types.SimpleNamespace(destroy=lambda: None)
            inst._on_close_cb = lambda: calls.append(1)
            if cls is ModelManagerDialog:
                inst._cancel_events = {}
            inst.close()
            inst.close()
            self.assertEqual(len(calls), 1)

    # ------------------------------------------------------------------
    # [P3] 9. Per-App Accessibility Profiles
    # ------------------------------------------------------------------
    def test_per_app_profile_matcher_builtin_title_and_custom_override(self) -> None:
        self.assertEqual(classify_app_context("chrome.exe", "SENSE Repo - Google Chrome"), "browser")
        self.assertEqual(classify_app_context("chrome.exe", "Nhạc Chill - YouTube - Google Chrome"), "media")
        self.assertEqual(classify_app_context("msedge.exe", "Báo cáo - Google Docs"), "editor")
        self.assertEqual(classify_app_context("winword.exe", "Document1 - Word"), "editor")
        self.assertEqual(classify_app_context("code.exe", "hud.py - Visual Studio Code"), "ide")

        matcher = AppProfileMatcher(use_builtin_defaults=True)
        yt = matcher.resolve("chrome.exe", "Relaxing Piano - YouTube")
        self.assertEqual(yt.category, "media")
        self.assertEqual(yt.radial_page, "media")
        self.assertEqual(yt.blink_mode, "relaxed")
        self.assertAlmostEqual(yt.dwell_hold_sec, 1.20, places=2)

        ide = matcher.resolve("code.exe", "app.py - VS Code")
        self.assertEqual(ide.category, "ide")
        self.assertEqual(ide.blink_mode, "precise")
        self.assertAlmostEqual(ide.sniper_speed_scale, 0.22, places=2)

        custom = {"code.exe": {"sensitivity_scale": 1.35, "dwell_hold_sec": 0.65, "blink_mode": "off", "radial_page": "window"}}
        ide_custom = matcher.resolve("code.exe", "app.py", custom_rules=custom)
        self.assertTrue(ide_custom.is_custom)
        self.assertAlmostEqual(ide_custom.sensitivity_scale, 1.35, places=2)
        self.assertAlmostEqual(ide_custom.dwell_hold_sec, 0.65, places=2)
        self.assertEqual(ide_custom.blink_mode, "off")
        self.assertEqual(ide_custom.radial_page, "window")

        disabled = matcher.resolve("code.exe", "app.py", custom_rules=custom, enabled=False, base_dwell_hold_sec=0.95)
        self.assertEqual(disabled.sensitivity_scale, 1.0)
        self.assertAlmostEqual(disabled.dwell_hold_sec, 0.95, places=2)

    def test_runtime_per_app_sensitivity_nondestructive(self) -> None:
        profile = SenseProfile().validate()
        orig_yaw_min, orig_yaw_max = profile.head_mapping.yaw_min_deg, profile.head_mapping.yaw_max_deg
        rt = SenseRuntimeController(profile, SafeOSController(dry_run=True))
        try:
            eff_media = rt.apply_per_app_profile(1.0, foreground_app=("vlc.exe", "Movie - VLC"), force=True)
            self.assertAlmostEqual(rt.mapper.sensitivity_scale, eff_media.sensitivity_scale, places=3)
            self.assertEqual(profile.head_mapping.yaw_min_deg, orig_yaw_min)
            self.assertEqual(profile.head_mapping.yaw_max_deg, orig_yaw_max)

            rt.apply_per_app_profile(3.0, foreground_app=("explorer.exe", "Desktop"), force=True)
            self.assertAlmostEqual(rt.mapper.sensitivity_scale, 1.0, places=3)
        finally:
            rt.close()

    # ------------------------------------------------------------------
    # [P3] 10. Multimodal Voice + MSAA Target Disambiguation
    # ------------------------------------------------------------------
    def test_voice_router_multimodal_target_intents(self) -> None:
        router = VoiceCommandRouter(VoiceConfig())
        i1 = router.route("bấm cái này", dictation_mode=False)
        self.assertEqual((i1.kind, i1.action), ("command", "target_click"))

        i2 = router.route("nhấp đúp cái này", dictation_mode=False)
        self.assertEqual((i2.kind, i2.action), ("command", "target_double_click"))

        # "gõ vào đây" KHÔNG bị tiền tố "gõ" nuốt thành dictation thường!
        i3 = router.route("gõ vào đây", dictation_mode=False)
        self.assertEqual((i3.kind, i3.action, i3.text), ("command", "target_focus_dictate", ""))

        i4 = router.route("gõ vào đây xin chào SENSE", dictation_mode=False)
        self.assertEqual((i4.kind, i4.action, i4.text), ("command", "target_focus_dictate", "xin chào SENSE"))

        # Kiểm tra không làm hỏng đánh giá hồi quy Voice 4.0
        ev = run_voice_evaluation(voice_cfg=VoiceConfig())
        self.assertEqual(ev["commands"]["f1"], 1.0)
        self.assertEqual(ev["itn"]["accuracy"], 1.0)

    def test_runtime_multimodal_voice_target_execution_and_fallback(self) -> None:
        profile = SenseProfile().validate()
        ctrl = SafeOSController(dry_run=True)
        target_btn = SnapTarget(left=300, top=200, width=60, height=30, role=43, name="Gửi")  # center (330, 215)
        rt = SenseRuntimeController(profile, ctrl, target_provider=_StaticTargetProvider(target_btn))
        try:
            rt.last_snapped_target = target_btn
            r1 = rt.execute_multimodal_voice_target("target_click", now=1.0)
            self.assertTrue(r1.executed_ok)
            self.assertTrue(r1.used_snap_target)
            self.assertEqual(r1.cursor_xy, (330.0, 215.0))
            self.assertIn("Nút bấm", r1.target_label)

            r2 = rt.execute_multimodal_voice_target("target_double_click", now=2.0)
            self.assertTrue(r2.executed_ok)
            self.assertTrue(r2.used_snap_target)

            target_input = SnapTarget(left=400, top=260, width=200, height=32, role=42, name="Tìm kiếm")
            rt.last_snapped_target = target_input
            r3 = rt.execute_multimodal_voice_target("target_focus_dictate", "", now=3.0)
            self.assertTrue(r3.executed_ok)
            self.assertTrue(r3.enable_dictation)
            self.assertEqual(r3.cursor_xy, (500.0, 276.0))

            r4 = rt.execute_multimodal_voice_target("target_focus_dictate", "tìm đường về nhà", now=4.0)
            self.assertTrue(r4.executed_ok)
            self.assertFalse(r4.enable_dictation)
            self.assertEqual(r4.typed_text, "tìm đường về nhà")
        finally:
            rt.close()

        # Fallback an toàn khi không có MSAA target
        rt_empty = SenseRuntimeController(profile, SafeOSController(dry_run=True), target_provider=_StaticTargetProvider(None))
        try:
            rt_empty.last_cursor_xy = (512.0, 384.0)
            r_fb = rt_empty.execute_multimodal_voice_target("target_click", now=5.0)
            self.assertTrue(r_fb.executed_ok)
            self.assertFalse(r_fb.used_snap_target)
            self.assertEqual(r_fb.cursor_xy, (512.0, 384.0))
        finally:
            rt_empty.close()

    # ------------------------------------------------------------------
    # [P3] 11. Personal Wellness & Clinical Session Dashboard + CSV
    # ------------------------------------------------------------------
    def test_wellness_tracker_jsonl_daily_aggregation_and_csv_export(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            log_file = tdir / "wellness_sessions.jsonl"
            store = WellnessLogStore(log_file)

            tracker = WellnessSessionTracker(started_at=dt.datetime(2026, 12, 24, 9, 0, 0))
            tracker.record_frame(pitch_deg=-6.0, quality_score=92)
            tracker.record_frame(pitch_deg=-10.0, quality_score=88)
            tracker.record_dwell_click()
            tracker.record_dwell_click()
            tracker.record_voice_action(is_dictation=False)
            tracker.record_voice_action(is_dictation=True)

            snap = WellnessSnapshot(
                session_duration_sec=600.0,
                blinks_per_min=14.0,
                total_blinks=140,
                dry_eye_warning=False,
                neck_strain_sec=30.0,
                neck_strain_warning=False,
                too_close_sec=0.0,
                too_close_warning=False,
                break_due=False,
                summary_vi="Tốt",
            )
            rec1 = tracker.build_record(snap, ended_at=dt.datetime(2026, 12, 24, 9, 10, 0))
            self.assertAlmostEqual(rec1.avg_neck_pitch_deg, -8.0, places=2)
            self.assertAlmostEqual(rec1.avg_quality_score, 90.0, places=1)
            self.assertEqual(rec1.dwell_clicks, 2)
            self.assertEqual(rec1.voice_commands, 1)
            self.assertEqual(rec1.voice_dictations, 1)

            rec2 = WellnessSessionRecord(
                date="2026-12-24",
                started_at="2026-12-24T14:00:00",
                ended_at="2026-12-24T14:20:00",
                duration_sec=1200.0,
                blinks_per_min=10.0,
                total_blinks=200,
                avg_neck_pitch_deg=-4.0,
                max_abs_pitch_deg=12.0,
                neck_strain_sec=60.0,
                too_close_sec=0.0,
                dwell_clicks=10,
                voice_commands=5,
                voice_dictations=3,
                avg_quality_score=86.0,
                breaks_due=1,
                dry_eye_warnings=0,
            )
            rec3 = WellnessSessionRecord(
                date="2026-12-25",
                started_at="2026-12-25T08:00:00",
                ended_at="2026-12-25T08:15:00",
                duration_sec=900.0,
                blinks_per_min=15.0,
                total_blinks=225,
                avg_neck_pitch_deg=-3.0,
                max_abs_pitch_deg=9.0,
                neck_strain_sec=15.0,
                too_close_sec=0.0,
                dwell_clicks=8,
                voice_commands=4,
                voice_dictations=2,
                avg_quality_score=94.0,
                breaks_due=0,
                dry_eye_warnings=0,
            )

            store.append_record(rec1)
            # Thêm 1 dòng lỗi JSON để xác nhận load_records bỏ qua an toàn
            with log_file.open("a", encoding="utf-8") as fh:
                fh.write("{corrupted_json_line\n")
            store.append_record(rec2)
            store.append_record(rec3)

            loaded = store.load_records()
            self.assertEqual(len(loaded), 3)

            daily = store.aggregate_daily(loaded)
            self.assertEqual(len(daily), 2)
            self.assertEqual(daily[0].date, "2026-12-25")
            self.assertEqual(daily[1].date, "2026-12-24")
            self.assertEqual(daily[1].session_count, 2)
            self.assertAlmostEqual(daily[1].total_duration_min, 30.0, places=2)
            self.assertAlmostEqual(daily[1].mean_blinks_per_min, 12.0, places=2)
            self.assertEqual(daily[1].total_dwell_clicks, 12)
            self.assertEqual(daily[1].total_voice_actions, 10)
            self.assertGreater(daily[0].comfort_score, 80.0)

            summary = store.overall_summary(loaded)
            self.assertEqual(summary["total_sessions"], 3)
            self.assertEqual(summary["total_days"], 2)

            daily_csv = store.export_daily_csv(tdir / "daily.csv", loaded)
            sess_csv = store.export_sessions_csv(tdir / "sessions.csv", loaded)
            self.assertTrue(daily_csv.read_bytes().startswith(b"\xef\xbb\xbf"))
            with daily_csv.open("r", encoding="utf-8-sig", newline="") as fh:
                rows = list(csv.DictReader(fh))
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[0]["date"], "2026-12-25")
            with sess_csv.open("r", encoding="utf-8-sig", newline="") as fh:
                srows = list(csv.DictReader(fh))
            self.assertEqual(len(srows), 3)

    # ------------------------------------------------------------------
    # Parity & BOM Guard
    # ------------------------------------------------------------------
    def test_3way_default_profile_parity_and_ps1_bom(self) -> None:
        a = json.loads((ROOT / "config" / "default_profile.json").read_text(encoding="utf-8"))
        b = json.loads((ROOT / "src" / "sense" / "data" / "default_profile.json").read_text(encoding="utf-8"))
        p = SenseProfile().validate()
        c = {
            "schema_version": p.schema_version,
            "profile_name": p.profile_name,
            "camera_index": p.camera_index,
            "dry_run": p.dry_run,
            "filter": vars(p.filter),
            "head_mapping": vars(p.head_mapping),
            "blink": vars(p.blink),
            "dwell": vars(p.dwell),
            "safety": vars(p.safety),
            "overlay": vars(p.overlay),
            "accessibility": vars(p.accessibility),
            "voice": vars(p.voice),
        }
        self.assertEqual(a, b)
        self.assertEqual(b, c)
        self.assertFalse(a["voice"]["allow_online_fallback"])
        self.assertIn("target_click", a["voice"]["commands"])
        self.assertIn("target_double_click", a["voice"]["commands"])
        self.assertIn("target_focus_dictate", a["voice"]["commands"])

        ps1_raw = (ROOT / "packaging" / "build_windows.ps1").read_bytes()
        self.assertTrue(ps1_raw.startswith(b"\xef\xbb\xbf"))


if __name__ == "__main__":
    unittest.main()
