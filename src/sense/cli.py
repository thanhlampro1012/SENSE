"""Điểm khởi chạy CLI cho SENSE v5.1 — End-User Edition (Mic Wiring, App Icon, Model Manager, MSAA Snap, Tray, Wizard, Device Discovery & CHI Stats 2.0)."""

from __future__ import annotations

import argparse
import ctypes
import io
import json
import os
from pathlib import Path
import sys
from typing import Dict, List, Optional

from .config import SenseProfile, apply_profile_preset, default_profile_path, list_user_profiles
from .device_manager import (
    list_cameras,
    list_microphones,
    load_profile_with_recovery,
    translate_error_friendly,
    write_crash_report,
)
from .doctor import doctor_summary_dict, format_doctor_report, run_doctor
from .model_manager import MODEL_CATALOG, download_model, get_model_statuses, models_dir
from .fitts_benchmark import (
    FittsBenchmarkApp,
    FittsTrial,
    anonymize_trials,
    detect_and_filter_outliers,
    generate_fitts_html_report,
    generate_fitts_json_bundle,
    generate_fitts_latex_table,
    generate_fitts_markdown_report,
    generate_fitts_svg_chart,
    generate_reproducibility_manifest,
    load_fitts_csv,
)
from .hud import SenseHUD
from .os_controller import IS_WINDOWS, SafeOSController, enable_per_monitor_dpi_awareness
from .steering_benchmark import (
    SteeringBenchmarkApp,
    generate_steering_markdown_report,
    load_steering_csv,
)
from .survey import SurveyResponse, anonymize_surveys, load_survey_csv
from .system_tray import SingleInstanceGuard
from .telemetry_replay import TelemetryRecorder, TelemetryReplayTracker
from .vision_tracker import create_tracker
from .voice_eval import format_voice_eval_report, run_voice_evaluation


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sense",
        description="SENSE v5.1 — Điều khiển máy tính Windows không chạm cho người dùng cuối & NCKH HCI (Mic Wiring, App Icon, Model Manager, MSAA Snap, Tray, Wizard & Voice 4.0)",
    )
    parser.add_argument(
        "--doctor",
        action="store_true",
        help="Chạy tự chẩn đoán hệ thống (DPI, Win32 ABI, UIPI/Admin, Webcam, Micro, MediaPipe, Offline ASR).",
    )
    parser.add_argument(
        "--demo",
        action="store_true",
        help="Chạy chế độ giả lập khuôn mặt (test ngay không cần webcam hoặc MediaPipe).",
    )
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--live",
        action="store_true",
        help="Bật điều khiển chuột/phím thật trên Windows (ghi đè dry_run trong profile).",
    )
    mode_group.add_argument(
        "--dry-run",
        action="store_true",
        help="Ép chạy chế độ an toàn DRY-RUN (ghi đè profile).",
    )
    parser.add_argument(
        "--profile",
        type=Path,
        default=None,
        help="Đường dẫn tới file JSON profile thích ứng người dùng (mặc định: config/default_profile.json).",
    )
    parser.add_argument(
        "--preset",
        choices=["balanced", "tremor_assist", "limited_neck", "dwell_only"],
        default=None,
        help="Áp dụng nhanh 1 bộ preset thích ứng (balanced, tremor_assist, limited_neck, dwell_only).",
    )
    parser.add_argument(
        "--camera",
        type=int,
        default=None,
        help="Chỉ số webcam đầu vào (VD: 0 cho camera mặc định, 1 cho webcam USB rời).",
    )
    parser.add_argument(
        "--mirror-camera",
        action="store_true",
        help="Lật ngang khung hình webcam (dùng cho webcam ảo hoặc camera đã lật ngược).",
    )
    parser.add_argument(
        "--pose-mode",
        choices=["pose_6dof", "nose_2d"],
        default=None,
        help="Chọn chế độ ánh xạ đầu: pose_6dof (chống lệch tâm/roll) hoặc nose_2d (fallback 2D).",
    )
    parser.add_argument(
        "--virtual-screen",
        action="store_true",
        help="Mở rộng vùng điều khiển sang toàn bộ màn hình phụ (Virtual Screen).",
    )
    parser.add_argument(
        "--voice-engine",
        choices=["auto", "vosk", "faster_whisper", "google", "manual"],
        default=None,
        help="Chọn bộ nhận diện giọng nói: auto, vosk (offline), faster_whisper (offline), google hoặc manual.",
    )
    parser.add_argument(
        "--vosk-model",
        type=str,
        default=None,
        help="Đường dẫn thư mục model Vosk tiếng Việt offline.",
    )
    parser.add_argument(
        "--no-overlay",
        action="store_true",
        help="Tắt vòng tròn tiến độ Dwell nổi (Win32 Click-through Transparent Overlay).",
    )
    parser.add_argument(
        "--mini-dock",
        action="store_true",
        help="Hiển thị sẵn Thanh nổi Mini-Dock (WS_EX_NOACTIVATE, hỗ trợ giữ Dwell).",
    )
    parser.add_argument(
        "--switch-scan",
        action="store_true",
        help="Bật sẵn chế độ Quét Công Tắc hàng–cột (Switch-Scanning Mode) cho trợ năng vận động nặng.",
    )
    parser.add_argument(
        "--tray",
        action="store_true",
        help="Khởi chạy ẩn xuống khay hệ thống Windows (System Tray).",
    )
    parser.add_argument(
        "--allow-multiple",
        action="store_true",
        help="Cho phép chạy đồng thời nhiều phiên SENSE (tắt khóa đơn tiến trình Windows Mutex).",
    )
    ui_mode_group = parser.add_mutually_exclusive_group()
    ui_mode_group.add_argument(
        "--simple",
        action="store_true",
        help="Mở giao diện Chế độ Đơn giản gọn gàng cho người dùng phổ thông.",
    )
    ui_mode_group.add_argument(
        "--advanced",
        action="store_true",
        help="Mở giao diện Chế độ Nâng cao đầy đủ thông số kỹ thuật.",
    )
    wiz_group = parser.add_mutually_exclusive_group()
    wiz_group.add_argument(
        "--wizard",
        action="store_true",
        help="Mở trình hướng dẫn thiết lập lần đầu (Onboarding Wizard 4 bước).",
    )
    wiz_group.add_argument(
        "--no-wizard",
        action="store_true",
        help="Không tự mở hướng dẫn thiết lập lần đầu.",
    )
    parser.add_argument(
        "--no-snap",
        action="store_true",
        help="Tắt lực hút mục tiêu thông minh Windows MSAA (Magnetic Target Snapping).",
    )
    parser.add_argument(
        "--list-devices",
        action="store_true",
        help="Liệt kê danh sách Camera & Microphone khả dụng trên máy (hỗ trợ --json).",
    )
    parser.add_argument(
        "--list-models",
        action="store_true",
        help="Liệt kê trạng thái các model AI ngoại tuyến (FaceLandmarker, Vosk VN; hỗ trợ --json).",
    )
    parser.add_argument(
        "--download-model",
        choices=sorted(MODEL_CATALOG.keys()),
        default=None,
        help="Tải model AI ngoại tuyến an toàn về thư mục SENSE models.",
    )
    parser.add_argument(
        "--record-session",
        type=Path,
        default=None,
        help="Ghi toàn bộ khung hình FaceTelemetry ra file JSONL để tái lập & phân tích ngoại tuyến.",
    )
    parser.add_argument(
        "--replay-session",
        type=Path,
        default=None,
        help="Phát lại xác định từ file JSONL FaceTelemetry đã ghi (không cần webcam thật).",
    )
    parser.add_argument(
        "--eval-voice",
        nargs="?",
        const="__BUILTIN__",
        default=None,
        help="Chạy đánh giá offline Voice 4.0 (WER/CER, ITN, Command F1) không cần micro; có thể truyền file JSON tùy biến.",
    )
    parser.add_argument(
        "--benchmark-steering",
        action="store_true",
        help="Mở bài đo thực nghiệm Steering Law (Accot & Zhai 1997) cho đường hầm điều hướng.",
    )
    parser.add_argument(
        "--analyze-steering",
        type=Path,
        nargs="+",
        default=None,
        help="Phân tích một hoặc nhiều file CSV Steering Law và xuất báo cáo Markdown.",
    )
    parser.add_argument(
        "--list-profiles",
        action="store_true",
        help="Liệt kê các tệp profile người dùng hiện có (%%APPDATA%%\\SENSE\\profiles và mặc định).",
    )

    # Nhóm lệnh đo & phân tích thực nghiệm Fitts's Law (ISO 9241-9 & MacKenzie 2001)
    parser.add_argument(
        "--benchmark",
        action="store_true",
        help="Mở bài đo thực nghiệm Fitts's Law (ISO 9241-9 + quỹ đạo MacKenzie 2001).",
    )
    parser.add_argument(
        "--condition",
        type=str,
        default="sense_adaptive",
        help="Tên cấu hình thực nghiệm gắn vào CSV (VD: baseline hoặc sense_adaptive).",
    )
    parser.add_argument(
        "--participant",
        type=str,
        default="P01",
        help="Mã người thử nghiệm cho bài đo Fitts's Law (VD: P01, P02).",
    )
    parser.add_argument(
        "--num-targets",
        type=int,
        default=11,
        help="Số mục tiêu trên vòng tròn ISO 9241-9 (khuyến nghị số lẻ >= 11, ISO chuẩn >= 15).",
    )
    parser.add_argument(
        "--practice",
        action="store_true",
        help="Thêm 1 vòng tập thử không ghi điểm trước khi đo chính thức.",
    )
    parser.add_argument(
        "--session",
        type=int,
        default=1,
        help="Số thứ tự phiên thực nghiệm dọc (1, 2, 3...) để phân tích đường cong học tập Power Law of Practice.",
    )
    parser.add_argument(
        "--survey",
        action="store_true",
        help="Tự mở hộp thoại khảo sát NASA-TLX & SUS ngay sau khi hoàn tất phiên --benchmark.",
    )
    parser.add_argument(
        "--iso-single-click",
        action="store_true",
        help="Bật chế độ chuẩn ISO 9241-9 1-click/trial (ghi nhận cả endpoint click hụt để không cắt cụt SDx).",
    )
    parser.add_argument(
        "--randomize-blocks",
        action="store_true",
        help="Đảo ngẫu nhiên thứ tự 4 mức độ khó (counterbalancing) để giảm nhiễu học tập/mệt mỏi.",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=None,
        help="Seed cố định khi dùng --randomize-blocks để tái lập thứ tự thực nghiệm.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Đường dẫn file CSV đầu ra cho --benchmark (mặc định: ./fitts_results.csv).",
    )
    parser.add_argument(
        "--analyze",
        type=Path,
        nargs="+",
        default=None,
        help="Phân tích 1 hoặc nhiều file CSV Fitts's Law, xuất báo cáo Markdown, SVG, LaTeX, JSON & HTML.",
    )
    parser.add_argument(
        "--split-by-file",
        action="store_true",
        help="Ép tách từng file CSV thành 1 cấu hình riêng theo tên file khi chạy --analyze.",
    )
    parser.add_argument(
        "--report-dir",
        type=Path,
        default=None,
        help="Thư mục lưu báo cáo phân tích khi dùng --analyze.",
    )
    parser.add_argument(
        "--latex",
        action="store_true",
        help="Xuất thêm bảng LaTeX booktabs (fitts_table.tex) khi chạy --analyze.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Xuất định dạng JSON chuẩn tái lập (cho --doctor hoặc --analyze -> fitts_bundle.json).",
    )
    parser.add_argument(
        "--html",
        action="store_true",
        help="Xuất thêm báo cáo HTML tương tác 4 biểu đồ tự chứa (fitts_report.html) khi chạy --analyze.",
    )
    parser.add_argument(
        "--outlier-policy",
        choices=["keep", "flag", "exclude"],
        default="keep",
        help="Chính sách xử lý ngoại lai ISO 9241-9 khi chạy --analyze (keep, flag hoặc exclude).",
    )
    parser.add_argument(
        "--anonymize",
        action="store_true",
        help="Ẩn danh một chiều mã participant (SHA-256) khi chạy --analyze phục vụ chuẩn IRB.",
    )
    parser.add_argument(
        "--manifest",
        action="store_true",
        help="Xuất thêm tệp Reproducibility Manifest (fitts_manifest.json) khi chạy --analyze.",
    )
    parser.add_argument(
        "--survey-csv",
        type=Path,
        nargs="+",
        default=None,
        help="Kèm file CSV khảo sát NASA-TLX & SUS vào báo cáo --analyze (MD/JSON/HTML).",
    )
    return parser


def _ensure_valid_stdio(*, attach_console: bool = True) -> None:
    """Bảo vệ ``sys.stdout`` / ``sys.stderr`` khi đóng gói PyInstaller ``console=False`` hoặc ``pythonw.exe``.

    Khi thiếu stream, ưu tiên gắn console cha (nếu chạy từ cmd/PowerShell ``SENSE.exe --help/--doctor``),
    nếu không có console cha thì chuyển sang stream UTF-8 an toàn để ``argparse`` không bao giờ crash ``AttributeError``.
    """
    if sys.stdout is not None and sys.stderr is not None:
        return
    attached = False
    if attach_console and IS_WINDOWS:
        try:
            ATTACH_PARENT_PROCESS = -1
            if ctypes.windll.kernel32.AttachConsole(ATTACH_PARENT_PROCESS):
                attached = True
        except Exception:
            attached = False

    if attached:
        for attr in ("stdout", "stderr"):
            if getattr(sys, attr, None) is None:
                try:
                    setattr(sys, attr, open("CONOUT$", "w", encoding="utf-8", errors="replace", buffering=1))
                except OSError:
                    setattr(sys, attr, io.StringIO())
    else:
        for attr in ("stdout", "stderr"):
            if getattr(sys, attr, None) is None:
                try:
                    setattr(sys, attr, open(os.devnull, "w", encoding="utf-8", errors="replace"))
                except OSError:
                    setattr(sys, attr, io.StringIO())


def _safe_print(text: str, *, err: bool = False) -> None:
    stream = sys.stderr if err else sys.stdout
    if stream is None:
        _ensure_valid_stdio(attach_console=False)
        stream = sys.stderr if err else sys.stdout
    if stream is None:
        return
    try:
        print(text, file=stream)
    except UnicodeEncodeError:
        enc = getattr(stream, "encoding", None) or "utf-8"
        print(text.encode(enc, errors="replace").decode(enc, errors="replace"), file=stream)


def _run_fitts_analysis(
    csv_paths: List[Path],
    report_dir: Path,
    *,
    write_latex: bool = False,
    write_json: bool = False,
    write_html: bool = False,
    write_manifest: bool = False,
    force_split_by_file: bool = False,
    outlier_policy: str = "keep",
    anonymize: bool = False,
    survey_csvs: Optional[List[Path]] = None,
    profile_path: Optional[Path] = None,
) -> int:
    loaded_per_file: List[tuple[Path, List[FittsTrial]]] = []
    for p in csv_paths:
        if not p.is_file():
            _safe_print(f"[Lỗi] Không tìm thấy file CSV hợp lệ: {p}", err=True)
            return 2
        try:
            trials = load_fitts_csv(p, default_condition=p.stem)
        except (OSError, ValueError) as exc:
            _safe_print(f"[Lỗi] Không đọc được CSV '{p}': {exc}", err=True)
            return 2
        if not trials:
            _safe_print(f"[Lỗi] File CSV không có trial hợp lệ nào: {p}", err=True)
            return 2
        loaded_per_file.append((p, trials))

    all_unique_conds = {t.condition for _, items in loaded_per_file for t in items}
    part_file_counts: Dict[str, int] = {}
    for _, items in loaded_per_file:
        for part in {t.participant for t in items}:
            part_file_counts[part] = part_file_counts.get(part, 0) + 1
    has_duplicate_participant = any(cnt >= 2 for cnt in part_file_counts.values())
    split_by_filename = force_split_by_file or (
        len(loaded_per_file) >= 2 and len(all_unique_conds) == 1 and has_duplicate_participant
    )

    flat_trials: List[FittsTrial] = []
    for p, items in loaded_per_file:
        for t in items:
            if split_by_filename:
                t.condition = f"{t.condition} ({p.stem})"
            flat_trials.append(t)

    outlier_stats = None
    if outlier_policy != "keep":
        flat_trials, outlier_stats = detect_and_filter_outliers(flat_trials, policy=outlier_policy)
        if not flat_trials:
            _safe_print("[Lỗi] Toàn bộ trial đã bị loại bởi bộ lọc ngoại lai.", err=True)
            return 2

    anon_map: Dict[str, str] = {}
    if anonymize:
        flat_trials, anon_map = anonymize_trials(flat_trials)

    grouped: Dict[str, List[FittsTrial]] = {}
    for t in flat_trials:
        grouped.setdefault(t.condition, []).append(t)

    surveys: List[SurveyResponse] = []
    if survey_csvs:
        for sp in survey_csvs:
            if not sp.is_file():
                _safe_print(f"[Lỗi] Không tìm thấy file survey CSV: {sp}", err=True)
                return 2
            surveys.extend(load_survey_csv(sp))
        if anonymize and surveys:
            surveys, _ = anonymize_surveys(surveys, existing_mapping=anon_map)

    try:
        report_dir.mkdir(parents=True, exist_ok=True)
        md_path = report_dir / "fitts_report.md"
        svg_path = report_dir / "fitts_regression.svg"
        report_text = generate_fitts_markdown_report(grouped, output_md=md_path, survey_responses=surveys or None)
        generate_fitts_svg_chart(grouped, output_svg=svg_path)
        tex_path = None
        if write_latex:
            tex_path = report_dir / "fitts_table.tex"
            generate_fitts_latex_table(grouped, output_tex=tex_path)
        json_path = None
        if write_json:
            json_path = report_dir / "fitts_bundle.json"
            generate_fitts_json_bundle(
                grouped,
                output_json=json_path,
                survey_responses=surveys or None,
                outlier_stats=outlier_stats,
            )
        html_path = None
        if write_html:
            html_path = report_dir / "fitts_report.html"
            generate_fitts_html_report(
                grouped,
                output_html=html_path,
                survey_responses=surveys or None,
                outlier_stats=outlier_stats,
            )
        manifest_path = None
        if write_manifest:
            manifest_path = report_dir / "fitts_manifest.json"
            generate_reproducibility_manifest(
                manifest_path,
                input_csvs=csv_paths,
                profile_path=profile_path,
                outlier_stats=outlier_stats,
                anonymized=anonymize,
            )
    except OSError as exc:
        _safe_print(f"[Lỗi] Không thể ghi báo cáo vào '{report_dir}': {exc}", err=True)
        return 1

    _safe_print(report_text)
    _safe_print(f"Đã lưu báo cáo Markdown: {md_path}")
    _safe_print(f"Đã lưu biểu đồ hồi quy SVG: {svg_path}")
    if tex_path is not None:
        _safe_print(f"Đã lưu bảng LaTeX: {tex_path}")
    if json_path is not None:
        _safe_print(f"Đã lưu gói dữ liệu JSON: {json_path}")
    if html_path is not None:
        _safe_print(f"Đã lưu báo cáo HTML tương tác: {html_path}")
    if manifest_path is not None:
        _safe_print(f"Đã lưu Reproducibility Manifest: {manifest_path}")
    return 0


def _configure_stdio_utf8() -> None:
    _ensure_valid_stdio(attach_console=True)
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def main(argv: list[str] | None = None) -> int:
    _configure_stdio_utf8()
    args = build_parser().parse_args(argv)

    if args.list_profiles:
        profs = list_user_profiles()
        for p in profs:
            _safe_print(str(p))
        return 0

    if args.eval_voice is not None:
        suite_p = None if args.eval_voice == "__BUILTIN__" else Path(args.eval_voice)
        if suite_p is not None and not suite_p.is_file():
            _safe_print(f"[Lỗi] Không tìm thấy file suite đánh giá giọng nói: {suite_p}", err=True)
            return 2
        res = run_voice_evaluation(suite_path=suite_p)
        if args.json:
            _safe_print(json.dumps(res, indent=2, ensure_ascii=False))
        else:
            _safe_print(format_voice_eval_report(res))
        return 0

    if args.analyze_steering:
        grouped_st: Dict[str, list] = {}
        for sp in args.analyze_steering:
            if not sp.is_file():
                _safe_print(f"[Lỗi] Không tìm thấy file Steering CSV: {sp}", err=True)
                return 2
            items = load_steering_csv(sp, default_condition=sp.stem)
            if not items:
                _safe_print(f"[Lỗi] File Steering CSV rỗng hoặc không hợp lệ: {sp}", err=True)
                return 2
            for it in items:
                grouped_st.setdefault(it.condition, []).append(it)
        out_dir = args.report_dir or Path.cwd()
        md_out = out_dir / "steering_report.md"
        rep = generate_steering_markdown_report(grouped_st, output_md=md_out)
        _safe_print(rep)
        _safe_print(f"Đã lưu báo cáo Steering Law: {md_out}")
        return 0

    if args.benchmark_steering:
        enable_per_monitor_dpi_awareness()
        out_csv = args.output or (Path.cwd() / "steering_results.csv")
        if out_csv.exists() and out_csv.is_dir():
            _safe_print(f"[Lỗi] Đường dẫn --output là thư mục: {out_csv}", err=True)
            return 2
        SteeringBenchmarkApp(
            output_csv=out_csv,
            condition=args.condition,
            participant=args.participant,
            session=max(1, int(args.session)),
        ).run()
        return 0

    if args.list_models:
        statuses = get_model_statuses()
        if args.json:
            payload = {
                "models_dir": str(models_dir()),
                "models": [
                    {
                        "id": st.spec.model_id,
                        "name": st.spec.display_name,
                        "installed": st.installed,
                        "approx_mb": st.spec.approx_mb,
                        "size_bytes": st.size_bytes,
                        "path": str(st.path) if st.path else None,
                    }
                    for st in statuses
                ],
            }
            _safe_print(json.dumps(payload, indent=2, ensure_ascii=False))
        else:
            _safe_print(f"=== Model AI ngoại tuyến ({models_dir()}) ===")
            for st in statuses:
                flag = "ĐÃ TẢI" if st.installed else "CHƯA TẢI"
                extra = f" -> {st.path}" if st.path else f" (~{st.spec.approx_mb:.1f} MB)"
                _safe_print(f"  [{flag}] {st.spec.model_id}: {st.spec.display_name}{extra}")
        return 0

    if args.download_model:
        _safe_print(f"Đang tải model '{args.download_model}' về {models_dir()} ...")
        last_pct = {"val": -1}

        def _prog(done: int, total: int) -> None:
            if total > 0:
                pct = int(done * 100 / total)
                if pct >= last_pct["val"] + 10 or pct == 100:
                    last_pct["val"] = pct
                    _safe_print(f"  Tiến độ: {pct}% ({done // 1024} / {total // 1024} KB)")

        try:
            dest = download_model(args.download_model, progress_cb=_prog)
            _safe_print(f"Hoàn tất! Model đã sẵn sàng tại: {dest}")
            return 0
        except Exception as exc:
            _safe_print(f"[Lỗi tải model]: {exc}", err=True)
            return 1

    if args.list_devices:
        cams = list_cameras(probe_cv2=False)
        mics = list_microphones()
        if args.json:
            payload = {
                "cameras": [{"index": d.index, "name": d.name, "available": d.available} for d in cams],
                "microphones": [{"index": d.index, "name": d.name, "available": d.available} for d in mics],
            }
            _safe_print(json.dumps(payload, indent=2, ensure_ascii=False))
        else:
            _safe_print("=== Camera ===")
            for d in cams:
                _safe_print(f"  [{d.index}] {d.name} ({'sẵn sàng' if d.available else 'chưa cài cv2'})")
            _safe_print("=== Microphone ===")
            for d in mics:
                _safe_print(f"  [{d.index}] {d.name}")
        return 0

    if args.doctor:
        # Tôn trọng --profile, default_profile_path(), --camera và --vosk-model trong --doctor
        if args.profile is not None:
            if not args.profile.is_file():
                _safe_print(f"[Lỗi] Không tìm thấy file profile: {args.profile}", err=True)
                return 2
            try:
                prof = SenseProfile.from_json(args.profile)
            except (OSError, ValueError, json.JSONDecodeError) as exc:
                _safe_print(f"[Lỗi] File profile không hợp lệ '{args.profile}': {exc}", err=True)
                return 2
        else:
            d_path = default_profile_path()
            try:
                prof = SenseProfile.from_json(d_path) if d_path.is_file() else SenseProfile().validate()
            except Exception:
                prof = SenseProfile().validate()
        if args.camera is not None:
            prof.camera_index = args.camera
        if args.vosk_model:
            prof.voice.vosk_model_path = args.vosk_model
        prof.validate()
        checks = run_doctor(profile=prof, probe_hardware=True)
        if args.json:
            _safe_print(json.dumps(doctor_summary_dict(checks), indent=2, ensure_ascii=False))
        else:
            _safe_print(format_doctor_report(checks))
        return 1 if any(c.status == "FAIL" for c in checks) else 0

    if args.analyze:
        target_dir = args.report_dir or Path.cwd()
        return _run_fitts_analysis(
            args.analyze,
            target_dir,
            write_latex=bool(args.latex),
            write_json=bool(args.json),
            write_html=bool(args.html),
            write_manifest=bool(args.manifest),
            force_split_by_file=bool(args.split_by_file),
            outlier_policy=str(args.outlier_policy),
            anonymize=bool(args.anonymize),
            survey_csvs=args.survey_csv,
            profile_path=args.profile or default_profile_path(),
        )

    if args.benchmark:
        enable_per_monitor_dpi_awareness()
        out_csv = args.output or (Path.cwd() / "fitts_results.csv")
        if out_csv.exists() and out_csv.is_dir():
            _safe_print(f"[Lỗi] Đường dẫn --output là thư mục, cần đường dẫn file CSV: {out_csv}", err=True)
            return 2
        try:
            out_csv.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            _safe_print(f"[Lỗi] Không thể tạo thư mục đầu ra '{out_csv.parent}': {exc}", err=True)
            return 2
        FittsBenchmarkApp(
            output_csv=out_csv,
            num_targets=max(5, int(args.num_targets)),
            condition=args.condition,
            participant=args.participant,
            iso_single_click=bool(args.iso_single_click),
            randomize_blocks=bool(args.randomize_blocks),
            seed=args.seed,
            practice_block=bool(args.practice),
            session=max(1, int(args.session)),
            run_survey=bool(args.survey),
        ).run()
        return 0

    profile_path = args.profile if args.profile is not None else default_profile_path()
    if args.profile is not None:
        if not profile_path.is_file():
            _safe_print(f"[Lỗi] Không tìm thấy file profile: {profile_path}", err=True)
            return 2
        try:
            profile = SenseProfile.from_json(profile_path)
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            _safe_print(f"[Lỗi] File profile không hợp lệ '{profile_path}': {exc}", err=True)
            return 2
    else:
        profile, recovery_msg = load_profile_with_recovery(profile_path)
        if recovery_msg:
            _safe_print(f"[Khôi phục] {recovery_msg}", err=True)

    if args.preset:
        apply_profile_preset(profile, args.preset)
    if args.camera is not None:
        profile.camera_index = args.camera
    if args.mirror_camera:
        profile.head_mapping.mirror_camera = True
    if args.pose_mode:
        profile.head_mapping.mode = args.pose_mode
    if args.virtual_screen:
        profile.head_mapping.use_virtual_screen = True
    if args.voice_engine:
        profile.voice.engine = args.voice_engine
    if args.vosk_model:
        if not Path(args.vosk_model).expanduser().is_dir():
            _safe_print(f"[Cảnh báo] Thư mục --vosk-model chưa tồn tại: {args.vosk_model}", err=True)
        profile.voice.vosk_model_path = args.vosk_model
    if args.no_overlay:
        profile.overlay.enabled = False
    if args.mini_dock:
        profile.accessibility.mini_dock_enabled = True
    if args.switch_scan:
        profile.accessibility.switch_scan_enabled = True
    if args.simple:
        profile.accessibility.simple_mode = True
    elif args.advanced:
        profile.accessibility.simple_mode = False
    if args.no_snap:
        profile.accessibility.magnetic_snap_enabled = False
    profile.validate()

    show_wizard = bool(args.wizard) or (
        not args.no_wizard
        and not args.demo
        and not args.tray
        and args.replay_session is None
        and not profile.accessibility.onboarding_completed
    )

    if args.live:
        dry_run = False
    elif args.dry_run:
        dry_run = True
    else:
        dry_run = profile.dry_run

    enable_per_monitor_dpi_awareness()
    instance_guard: Optional[SingleInstanceGuard] = None
    if not args.allow_multiple:
        instance_guard = SingleInstanceGuard()
        if not instance_guard.acquire():
            instance_guard.notify_existing_instance()
            _safe_print(
                "[SENSE] Một phiên SENSE khác đang chạy (đã gửi tín hiệu hiện cửa sổ đang hoạt động)."
            )
            return 0

    controller = SafeOSController(
        dry_run=dry_run,
        use_virtual_screen=profile.head_mapping.use_virtual_screen,
        manual_override_enabled=profile.safety.manual_override_enabled,
        manual_override_px=profile.safety.manual_override_px,
        manual_override_sec=profile.safety.manual_override_sec,
        manual_override_min_px=profile.safety.manual_override_min_px,
        manual_override_vel_px_s=profile.safety.manual_override_vel_px_s,
    )
    if args.replay_session is not None:
        if not args.replay_session.is_file():
            _safe_print(f"[Lỗi] Không tìm thấy file replay JSONL: {args.replay_session}", err=True)
            return 2
        tracker = TelemetryReplayTracker(args.replay_session, loop=True, realtime=True)
    else:
        tracker = create_tracker(
            demo_mode=args.demo,
            camera_index=profile.camera_index,
            mirror_camera=profile.head_mapping.mirror_camera,
            target_fps=profile.head_mapping.target_fps,
        )
    recorder = TelemetryRecorder(args.record_session) if args.record_session is not None else None
    hud = None
    try:
        hud = SenseHUD(
            profile=profile,
            tracker=tracker,
            controller=controller,
            profile_path=profile_path,
            enable_overlay=profile.overlay.enabled,
            telemetry_recorder=recorder,
            start_in_tray=bool(args.tray),
            show_wizard_on_start=show_wizard,
        )
        hud.run()
    except KeyboardInterrupt:
        return 0
    except Exception as exc:
        crash_file = write_crash_report(exc, context="cli.main")
        _safe_print(f"[Lỗi khởi chạy SENSE]: {translate_error_friendly(str(exc))}", err=True)
        if crash_file is not None:
            _safe_print(f"[Nhật ký lỗi]: {crash_file}", err=True)
        return 1
    finally:
        # Bảo vệ chống kẹt nút chuột trái tuyệt đối kể cả khi Ctrl+C hoặc lỗi ngoại lệ
        controller.release_all_inputs()
        if recorder is not None:
            recorder.close()
        if hud is not None and getattr(hud, "_running", False):
            hud._on_close()
        if instance_guard is not None:
            instance_guard.release()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
