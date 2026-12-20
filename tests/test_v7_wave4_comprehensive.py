"""Kiểm thử toàn diện SENSE v4.5.0 (Wave 4): hồi quy 15 bug + tính năng đột phá Nhánh A & Nhánh B."""

from __future__ import annotations

import json
import math
from pathlib import Path
import sys
import tempfile
import unittest

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from sense import __version__ as SENSE_VERSION
from sense.cli import build_parser, main as cli_main
from sense.config import CURRENT_SCHEMA_VERSION, SenseProfile, VoiceConfig
from sense.fitts_benchmark import (
    FittsTrial,
    anonymize_trials,
    bootstrap_ci95,
    cliffs_delta,
    compare_fitts_conditions,
    compute_iso_block_metrics,
    generate_apa7_summary,
    generate_fitts_html_report,
    generate_fitts_json_bundle,
    generate_fitts_markdown_report,
    kendalls_w,
    save_fitts_csv,
    tost_equivalence_test,
)
from sense.gestures import (
    DwellClickDetector,
    HeadPoseMapper,
    ProportionalScrollController,
)
from sense.config import DwellConfig, HeadMappingConfig
from sense.os_controller import SafeOSController, VK_MAP, parse_macro_steps
from sense.overlay import format_tk_geometry
from sense.radial_menu import CONTEXT_RADIAL_PAGES
from sense.steering_benchmark import (
    SteeringTrial,
    compute_steering_id,
    compute_steering_regression,
    generate_steering_markdown_report,
    load_steering_csv,
    save_steering_csv,
)
from sense.survey import (
    SurveyResponse,
    anonymize_surveys,
    compute_nasa_tlx,
    load_survey_csv,
    save_survey_csv,
)
from sense.switch_scanner import RowColumnScanner, ScanPhase
from sense.telemetry_replay import (
    TelemetryRecorder,
    TelemetryReplayTracker,
    evaluate_replay_session,
)
from sense.virtual_keyboard import KEYBOARD_ROWS, compose_vietnamese_tone
from sense.vision_tracker import FaceTelemetry
from sense.voice_engine import (
    DictationPostProcessor,
    EnergyVADSegmenter,
    apply_vietnamese_itn,
)
from sense.voice_eval import compute_cer, compute_wer, run_voice_evaluation
from sense.wellness import ErgonomicWellnessMonitor


class TestWave4BugRegressions(unittest.TestCase):
    def test_itn_year_noun_vs_digit_five_regression(self) -> None:
        self.assertEqual(apply_vietnamese_itn("mười năm"), "10 năm")
        self.assertEqual(apply_vietnamese_itn("hai mươi năm"), "20 năm")
        self.assertEqual(apply_vietnamese_itn("một trăm năm"), "100 năm")
        self.assertEqual(apply_vietnamese_itn("mười lăm"), "15")
        self.assertEqual(apply_vietnamese_itn("hai mươi lăm"), "25")
        self.assertEqual(apply_vietnamese_itn("một trăm lẻ năm"), "105")
        self.assertEqual(apply_vietnamese_itn("hai nghìn năm trăm"), "2500")
        self.assertEqual(apply_vietnamese_itn("năm trăm nghìn đồng"), "500.000đ")
        self.assertEqual(apply_vietnamese_itn("ba phẩy không năm"), "3,05")

    def test_dwell_one_tick_lag_guard_regression(self) -> None:
        dwell = DwellClickDetector(DwellConfig(enabled=True, radius_px=20.0, hold_sec=0.8))
        dwell.update(300.0, 300.0, 0.0, frame_age_sec=0.0)
        # Lag 1.4s (> max(1.25, 1.35 * 0.8 = 1.08)) -> reset neo, KHÔNG nhảy 0 -> 100% click giả
        st = dwell.update(300.0, 300.0, 1.4, frame_age_sec=0.0)
        self.assertFalse(st.triggered)
        self.assertEqual(st.progress, 0.0)

    def test_auto_recenter_pause_and_scroll_reanchor_regression(self) -> None:
        cfg = HeadMappingConfig(mode="pose_6dof", auto_recenter_enabled=True, auto_recenter_rate=0.05)
        mapper = HeadPoseMapper(cfg, 1920, 1080)
        for i in range(40):
            tel = FaceTelemetry(
                timestamp=1.0 + i * 0.033,
                head_x=0.5, head_y=0.5, left_ear=0.3, right_ear=0.3, mouth_mar=0.08,
                face_detected=True, source="test", yaw_deg=4.0, pitch_deg=0.0, roll_deg=0.0,
                tz_mm=600.0, pose_valid=True,
            )
            mapper.map_telemetry(tel, pause_auto_recenter=True)
        self.assertEqual(cfg.yaw_offset_deg, 0.0)

        sc = ProportionalScrollController(deadzone_deg=4.0)
        sc.start(anchor_pitch_deg=0.0, timestamp=0.0, anchor_head_y=0.5)
        # Khởi đầu bằng 6-DOF
        sc.update_with_exit(0.0, 0.016, head_y=0.5)
        # Chuyển sang 2D fallback (pitch=None, head_y=0.8) -> re-anchor, KHÔNG cuộn vọt ở frame chuyển
        n1, _ = sc.update_with_exit(None, 0.033, head_y=0.8)
        self.assertEqual(n1, 0)
        # Quay lại 6-DOF (pitch=15.0) -> re-anchor, KHÔNG cuộn vọt ở frame chuyển
        n2, _ = sc.update_with_exit(15.0, 0.066, head_y=0.8)
        self.assertEqual(n2, 0)

    def test_wellness_sleep_resume_break_reset_regression(self) -> None:
        w = ErgonomicWellnessMonitor(enabled=True, break_interval_min=20.0)
        w.update(timestamp=0.0, left_ear=0.3, right_ear=0.3, pitch_deg=25.0, tz_mm=300.0)
        w.update(timestamp=10.0, left_ear=0.3, right_ear=0.3, pitch_deg=25.0, tz_mm=300.0)
        # PC sleep/resume 30 phút (raw_dt = 1800s >= 20s) -> tự ghi nhận nghỉ 20-20-20 & không cảnh báo giả
        snap = w.update(timestamp=1810.0, left_ear=0.3, right_ear=0.3, pitch_deg=0.0, tz_mm=600.0)
        self.assertFalse(snap.break_due)
        self.assertFalse(snap.dry_eye_warning)
        self.assertFalse(snap.neck_strain_warning)
        self.assertFalse(snap.too_close_warning)

    def test_shadow_buffer_preserves_chunks_and_rollbacks_edit(self) -> None:
        pp = DictationPostProcessor(auto_space=True, spoken_punctuation=False, auto_capitalize=False)
        c1 = pp.format_chunk("chào bạn hôm nay")
        c2 = pp.format_chunk("tôi đi học bài")
        self.assertIn("chào bạn hôm nay", c1)
        self.assertIn("tôi đi học bài", c2)

        res = pp.compute_voice_correction("đi học", "đi làm")
        self.assertIsNotNone(res)
        self.assertIn("tôi đi làm bài", pp.shadow_text)
        # Rollback khi UIPI chặn -> khôi phục nguyên trạng 2 chunk trước sửa
        pp.rollback_last_chunk()
        self.assertEqual(pp.shadow_text, "chào bạn hôm nay tôi đi học bài")

        # Áp lại sửa -> chunk 1 vẫn tách biệt để pop_last_chunk_length chỉ xóa chunk 2
        res2 = pp.compute_voice_correction("đi học", "đi làm")
        self.assertIsNotNone(res2)
        popped = pp.pop_last_chunk_length(1)
        self.assertGreater(popped, 5)
        self.assertEqual(pp.shadow_text, "chào bạn hôm nay")

    def test_vad_steady_speech_agc_not_suppressed(self) -> None:
        sr = 16000
        vad = EnergyVADSegmenter(sample_rate=sr, energy_threshold=0.015, silence_sec=0.35, max_phrase_sec=5.0)
        # Mô phỏng câu nói đều năng lượng có AGC nhưng tần số (ZCR) thay đổi liên tục qua các âm tiết
        chunks = []
        for idx in range(75):
            freq = 320.0 if (idx % 3 == 0) else (2400.0 if (idx % 3 == 1) else 1100.0)
            t = np.arange(vad.frame_samples, dtype=np.float64) / sr
            fr = (np.sin(2.0 * math.pi * freq * t) * 4500.0).astype(np.int16)
            chunks.extend(vad.process_chunk(fr))
        tail = vad.flush()
        if tail is not None:
            chunks.append(tail)
        self.assertGreaterEqual(len(chunks), 1)

    def test_format_tk_geometry_negative_coordinates(self) -> None:
        self.assertEqual(format_tk_geometry(210, 210, -1920, -120), "210x210+-1920+-120")
        self.assertEqual(format_tk_geometry(110, 260, 0, 100), "110x260+0+100")

    def test_survey_nan_guard_and_anonymize_sync(self) -> None:
        r_nan = SurveyResponse(participant="P01", condition="a", tlx_mental=float("nan"), tlx_physical=float("inf"))
        val = compute_nasa_tlx(r_nan)
        self.assertTrue(math.isfinite(val))
        self.assertEqual(val, 50.0)

        with tempfile.TemporaryDirectory() as tmp:
            td = Path(tmp)
            p_csv = td / "bad_survey.csv"
            save_survey_csv([SurveyResponse("P01", "a", tlx_mental=30.0)], p_csv)
            text = p_csv.read_text(encoding="utf-8") + "P02,a,1,nan,50,50,50,50,50,50,3,3,3,3,3,3,3,3,3,3,50,OK,\n"
            p_csv.write_text(text, encoding="utf-8")
            loaded = load_survey_csv(p_csv)
            self.assertEqual(len(loaded), 1)
            self.assertEqual(loaded[0].participant, "P01")

        trials = [FittsTrial(1, 200.0, 40.0, 2.58, 0.9, 0, condition="a", participant="Alice")]
        anon_t, mapping = anonymize_trials(trials)
        anon_s, _ = anonymize_surveys([SurveyResponse("Alice", "a")], existing_mapping=mapping)
        self.assertEqual(anon_t[0].participant, anon_s[0].participant)
        self.assertNotEqual(anon_s[0].participant, "Alice")

    def test_multi_session_iso_block_separation(self) -> None:
        trials = [
            FittsTrial(1, 200.0, 40.0, 2.58, 1.0, 0, participant="P01", session=1, signed_dx_px=-5.0),
            FittsTrial(2, 200.0, 40.0, 2.58, 1.1, 0, participant="P01", session=1, signed_dx_px=5.0),
            FittsTrial(3, 200.0, 40.0, 2.58, 0.7, 0, participant="P01", session=2, signed_dx_px=-3.0),
            FittsTrial(4, 200.0, 40.0, 2.58, 0.75, 0, participant="P01", session=2, signed_dx_px=3.0),
        ]
        blocks = compute_iso_block_metrics(trials)
        self.assertEqual(len(blocks), 2)
        self.assertEqual({b.session for b in blocks}, {1, 2})


class TestWave4BranchANewFeatures(unittest.TestCase):
    def test_full_vietnamese_tone_composer_and_keyboard_rows(self) -> None:
        self.assertEqual(compose_vietnamese_tone("a", "sac"), "á")
        self.assertEqual(compose_vietnamese_tone("ă", "nang"), "ặ")
        self.assertEqual(compose_vietnamese_tone("â", "hoi"), "ẩ")
        self.assertEqual(compose_vietnamese_tone("ê", "nga"), "ễ")
        self.assertEqual(compose_vietnamese_tone("ơ", "hoi"), "ở")
        self.assertEqual(compose_vietnamese_tone("ư", "huyen"), "ừ")
        self.assertEqual(compose_vietnamese_tone("Ở", "sac"), "Ớ")
        self.assertEqual(compose_vietnamese_tone("ệ", "clear"), "ệ".replace("ệ", "ê"))
        self.assertIsNone(compose_vietnamese_tone("b", "sac"))
        # Xác nhận có đủ 5 phím dấu thanh trong hàng đầu
        row0_codes = [item[1] for item in KEYBOARD_ROWS[0]]
        for tone in ("tone:sac", "tone:huyen", "tone:hoi", "tone:nga", "tone:nang"):
            self.assertIn(tone, row0_codes)

    def test_row_column_switch_scanner_state_machine(self) -> None:
        sc = RowColumnScanner([3, 4], interval_sec=1.0, max_loops=2)
        sc.start(0.0)
        self.assertEqual(sc.phase, ScanPhase.SCAN_ROW)
        changed, snap = sc.advance(1.0)
        self.assertTrue(changed)
        self.assertEqual(snap.row_index, 1)
        # Chọn hàng 1 -> chuyển sang SCAN_COL
        self.assertIsNone(sc.trigger_select(1.2))
        self.assertEqual(sc.phase, ScanPhase.SCAN_COL)
        sc.advance(2.2)
        sc.advance(3.2)
        chosen = sc.trigger_select(3.4)
        self.assertEqual(chosen, (1, 2))
        self.assertEqual(sc.phase, ScanPhase.SCAN_ROW)
        # Không chọn trong max_loops=2 vòng trên hàng 1 (4 cột -> 8 bước) -> tự quay về SCAN_ROW
        sc.trigger_select(4.0)
        for k in range(1, 9):
            sc.advance(4.0 + k * 1.0)
        self.assertEqual(sc.phase, ScanPhase.SCAN_ROW)

    def test_os_controller_media_keys_macros_and_radial_pages(self) -> None:
        self.assertIn("media_play_pause", VK_MAP)
        self.assertIn("spreadsheet", CONTEXT_RADIAL_PAGES)
        self.assertIn("media", CONTEXT_RADIAL_PAGES)
        ctrl = SafeOSController(dry_run=True)
        ctrl.execute_action("media_play_pause")
        ctrl.execute_action("macro", "select_all;copy;save")
        acts = [r.action for r in ctrl.dry_backend.history]
        self.assertIn("hotkey", acts)
        self.assertEqual(parse_macro_steps("a; b; macro; c; ; d"), ["a", "b", "c", "d"])
        # Kiểm tra batch backspace trên DryRun
        msg = ctrl.execute_action("delete_chars", "4")
        self.assertTrue(ctrl.last_action_ok)
        self.assertIn("delete_chars", msg)


class TestWave4BranchBNewFeaturesAndCLI(unittest.TestCase):
    def test_voice_40_itn_aliases_code_symbols_and_eval_harness(self) -> None:
        self.assertEqual(apply_vietnamese_itn("âm năm độ c"), "-5°C")
        self.assertEqual(apply_vietnamese_itn("âm mười hai phẩy năm"), "-12,5")
        self.assertEqual(apply_vietnamese_itn("ba phần tư"), "3/4")
        self.assertEqual(apply_vietnamese_itn("số điện thoại không chín một hai ba bốn năm sáu bảy tám"), "số điện thoại 0912345678")
        self.assertEqual(apply_vietnamese_itn("âm thanh lớn"), "âm thanh lớn")

        pp = DictationPostProcessor(
            auto_space=True,
            spoken_punctuation=True,
            auto_capitalize=False,
            enable_itn=True,
            code_symbols_enabled=True,
            custom_aliases={"ai": "AI", "hci": "HCI"},
        )
        out = pp.format_chunk("nghiên cứu hci với x bằng bằng 1")
        self.assertIn("HCI", out)
        self.assertIn("==", out)

        ev = run_voice_evaluation(voice_cfg=VoiceConfig())
        self.assertGreaterEqual(ev["itn"]["accuracy"], 0.99)
        self.assertGreaterEqual(ev["commands"]["f1"], 0.95)
        self.assertEqual(compute_wer("a b c", "a b c"), 0.0)
        self.assertAlmostEqual(compute_cer("abcd", "abxd"), 0.25)

    def test_chi_stats_20_apa7_and_html_ols_ci_hourglass(self) -> None:
        self.assertAlmostEqual(kendalls_w(6.0, 3, 3), 1.0, places=3)
        cd, mag = cliffs_delta([1.0, 2.0, 3.0], [10.0, 11.0, 12.0])
        self.assertEqual(cd, 1.0)
        self.assertEqual(mag, "large")
        lo, hi = bootstrap_ci95([1.0, 2.0, 3.0, 4.0, 5.0], n_boot=500, seed=7)
        self.assertLessEqual(lo, 3.0)
        self.assertGreaterEqual(hi, 3.0)
        tost = tost_equivalence_test([2.0, 2.1, 2.0, 2.2], [2.02, 2.08, 2.01, 2.19], delta_bound=0.2)
        self.assertTrue(tost["equivalent"])

        grouped = {
            "base": [
                FittsTrial(i + 1, 200.0 + (i % 4) * 30.0, 40.0, 2.5 + (i % 4) * 0.3, 1.2 + (i % 4) * 0.2, 0, "base", f"P0{(i // 8) + 1}")
                for i in range(16)
            ],
            "adap": [
                FittsTrial(i + 1, 200.0 + (i % 4) * 30.0, 40.0, 2.5 + (i % 4) * 0.3, 0.9 + (i % 4) * 0.15, 0, "adap", f"P0{(i // 8) + 1}")
                for i in range(16)
            ],
        }
        comps = compare_fitts_conditions(grouped)
        self.assertTrue(all(c.cliffs_delta is not None for c in comps))
        apa = generate_apa7_summary(grouped)
        self.assertIn("Effective throughput" if "Effective" in apa else "throughput", apa)
        bundle = generate_fitts_json_bundle(grouped)
        self.assertEqual(bundle["schema"], "sense-fitts-iso9241-9-v2")
        self.assertEqual(bundle["sense_version"], SENSE_VERSION)
        self.assertIn("apa7_summary", bundle)

        md = generate_fitts_markdown_report(grouped)
        self.assertIn("APA 7th", md)
        with tempfile.TemporaryDirectory() as tmp:
            html_p = Path(tmp) / "rep.html"
            generate_fitts_html_report(grouped, html_p)
            content = html_p.read_text(encoding="utf-8")
            self.assertIn("APA 7th Edition Summary", content)
            self.assertIn("sxx", content)  # OLS 95% CI hourglass

    def test_steering_law_and_telemetry_replay_harness(self) -> None:
        st_trials = [
            SteeringTrial(1, 300.0, 60.0, compute_steering_id(300.0, 60.0), 1.0, 0, 4.2, "adap", "P01"),
            SteeringTrial(2, 400.0, 50.0, compute_steering_id(400.0, 50.0), 1.6, 0, 5.1, "adap", "P01"),
            SteeringTrial(3, 500.0, 40.0, compute_steering_id(500.0, 40.0), 2.5, 1, 7.3, "adap", "P01"),
        ]
        reg = compute_steering_regression(st_trials)
        self.assertGreater(reg.r_squared, 0.95)
        self.assertGreater(reg.ip_per_sec, 0.0)

        with tempfile.TemporaryDirectory() as tmp:
            td = Path(tmp)
            st_csv = td / "st.csv"
            save_steering_csv(st_trials, st_csv)
            loaded = load_steering_csv(st_csv)
            self.assertEqual(len(loaded), 3)
            md = generate_steering_markdown_report({"adap": loaded})
            self.assertIn("Steering Law", md)

            # Telemetry Recorder -> Replay -> Evaluation
            jl = td / "session.jsonl"
            rec = TelemetryRecorder(jl)
            for k in range(35):
                rec.record(
                    FaceTelemetry(
                        timestamp=k * 0.033,
                        head_x=0.5, head_y=0.5,
                        left_ear=0.14 if k in (20, 21, 22) else 0.30,
                        right_ear=0.30,
                        mouth_mar=0.08,
                        face_detected=True,
                        source="test",
                        yaw_deg=0.0, pitch_deg=0.0, roll_deg=0.0,
                        tz_mm=600.0, pose_valid=True,
                    )
                )
            rec.close()
            rep_tracker = TelemetryReplayTracker(jl, loop=False)
            rep_tracker.start()
            first = rep_tracker.read()
            self.assertTrue(first.face_detected)
            metrics = evaluate_replay_session(jl)
            self.assertEqual(metrics["n_frames"], 35)
            self.assertGreaterEqual(metrics["dwell_clicks"], 1)

    def test_cli_flags_anonymize_sync_and_profile_parity(self) -> None:
        self.assertEqual(SENSE_VERSION, "5.0.0")
        self.assertEqual(CURRENT_SCHEMA_VERSION, "3.0")
        p_repo = SenseProfile.from_json(ROOT / "config" / "default_profile.json")
        p_pkg = SenseProfile.from_json(ROOT / "src" / "sense" / "data" / "default_profile.json")
        p_def = SenseProfile().validate()
        self.assertEqual(p_repo, p_pkg)
        self.assertEqual(p_repo, p_def)

        parser = build_parser()
        help_text = parser.format_help()
        for flag in ("--switch-scan", "--record-session", "--replay-session", "--eval-voice", "--benchmark-steering", "--analyze-steering"):
            self.assertIn(flag, help_text)

        self.assertEqual(cli_main(["--eval-voice", "--json"]), 0)

        with tempfile.TemporaryDirectory() as tmp:
            td = Path(tmp)
            f_csv = td / "f.csv"
            s_csv = td / "s.csv"
            out_dir = td / "out"
            save_fitts_csv(
                [FittsTrial(i + 1, 200.0, 40.0, 2.58, 0.9 + i * 0.05, 0, "c1", "SecretName") for i in range(4)],
                f_csv,
            )
            save_survey_csv([SurveyResponse("SecretName", "c1")], s_csv)
            rc = cli_main(
                ["--analyze", str(f_csv), "--survey-csv", str(s_csv), "--anonymize", "--json", "--html", "--report-dir", str(out_dir)]
            )
            self.assertEqual(rc, 0)
            self.assertNotIn("SecretName", (out_dir / "fitts_report.html").read_text(encoding="utf-8"))
            self.assertNotIn("SecretName", (out_dir / "fitts_bundle.json").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
