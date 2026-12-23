# PRD & Kiến trúc Kỹ thuật — SENSE v5.1 (End-User Edition & Multimodal HCI)

## 1. Bài toán thực tế & Kiến trúc Đa phương thức (Sensor Fusion)
Eye Tracking đơn thuần qua webcam phổ thông có sai số thực tế khoảng **3°–5°** (~3–6 cm trên màn hình 24 inch) do ánh sáng, kính cận và chuyển động đầu. `SENSE v5.1` kết hợp đa phương thức bền vững cho cả **người dùng cuối Windows** (cài dùng ngay, chạy nền khay hệ thống, hút mục tiêu thông minh) lẫn **nghiên cứu khoa học HCI chuẩn CHI / ASSETS / TOCHI**:

1. **6-DOF Analytical Huber-PnP + Neutral Iris & Auto-Recenter (`head_pose.py`, `vision_tracker.py`, `gestures.py`):** Phân rã `Ry @ Rx @ Rz`, Jacobian giải tích SO(3) 2N×6 + Huber IRLS liên tục (<0.3ms/frame, mất nhảy bậc khi nói), MediaPipe Tasks `VIDEO` mode + `CAP_DSHOW`, Neutral Iris + Blink-Freeze + Roll-Invariant Iris, Smart Auto-Recenter và Điểm chất lượng tín hiệu (0–100).
2. **One-Euro 2D Bất biến FPS + Edge-Relaxed Deadzone + Smooth Sniper (`filters.py`):** Đạo hàm theo mẫu thô, co deadzone về `0px` sát mép/góc, 2-Frame Consistency Spike Gate, xả mượt chống teleport khi thoát Sniper Mode.
3. **Trợ năng không chạm 100% & Đa màn hình Windows (`os_controller.py`, `overlay.py`, `radial_menu.py`, `mini_dock.py`, `virtual_keyboard.py`, `zoom_lens.py`, `audio_feedback.py`, `wellness.py`, `hud.py`):**
   - `EnumDisplayMonitors` + `GetDpiForMonitor` + `SmartMonitorWarper` (khắc phục đa màn hình chữ L & mixed-DPI).
   - **Hot-Corners 4 góc nóng**, **Radial Menu 2.0** (góc đầu tương đối không kẹp biên, tia laser, Context-Aware theo app, F9 toàn cục), **Floating Mini-Dock (`WS_EX_NOACTIVATE`)**, **Bàn phím ảo nội bộ tiếng Việt** (miễn nhiễm UIPI), **Kính lúp Ngắm tinh GDI 2.5x** (`WDA_EXCLUDEFROMCAPTURE`, chữ thập động sát mép).
   - **In-Memory Soft Sine WAV Earcons**, **Ergonomic & Dry-Eye Wellness Monitor (20-20-20)**, Multi-Profile `%APPDATA%` + `.bak` Undo Calibration.
4. **Offline Vietnamese Voice 4.0 & Eval Harness (`voice_engine.py`, `voice_eval.py`):** Blackman-sinc FIR 31-tap 48kHz→16kHz, ZCR theo Hz kết hợp CV năng lượng chống nuốt câu đọc đều có AGC, Vosk non-blocking Grammar rebuild + lọc `[unk]`, lọc hallucination Faster-Whisper, **Vietnamese ITN 4.0** (chặn nhầm `"mười năm"`→`15`, số âm, phân số, chuỗi số điện thoại, từ điển `custom_aliases`, `code_symbols_enabled`), **Shadow Dictation Buffer bảo toàn ranh giới chunk** & bộ đánh giá offline (`WER`, `CER`, `ITN`, `Command F1`).
5. **Bộ Thực nghiệm Chuẩn CHI/TOCHI 2.0 (`fitts_benchmark.py`, `steering_benchmark.py`, `survey.py`, `telemetry_replay.py`, `cli.py`):** ISO 9241-9 đa phiên (`session`), MacKenzie (2001), **Accot-Zhai Steering Law (1997)**, **Kendall's W**, **Cliff's δ**, **Bootstrap 95% CI**, **TOST Equivalence**, **APA 7th summary**, **OLS 95% CI hourglass band** trong HTML report, đồng bộ ẩn danh IRB giữa Fitts CSV & NASA-TLX/SUS CSV, và **Deterministic Telemetry Recorder & Replay**.
6. **Trợ năng Nâng cao v4.5 (`switch_scanner.py`, `virtual_keyboard.py`, `mini_dock.py`, `radial_menu.py`, `os_controller.py`):** Quét công tắc hàng–cột (`RowColumnScanner`), **Bàn phím ảo Tiếng Việt 100% dấu** (`compose_vietnamese_tone` 12 nguyên âm × thường/HOA × 5 thanh + bỏ dấu), Radial 2.0 mở rộng trang `spreadsheet` & `media`, `format_tk_geometry` an toàn tọa độ âm đa màn hình, phím Media + `backspace_many` batch + **Action Macro Engine**, và **Per-App Auto-Rules**.
7. **Sản phẩm hóa Người dùng cuối v5.0 (`target_snap.py`, `system_tray.py`, `device_manager.py`, `onboarding.py`, `packaging/`):**
   - **MSAA Magnetic Target Snapping** (`oleacc.AccessibleObjectFromPoint` thuần Win32 ctypes, hỗ trợ ABI x64/x86, bỏ qua PID của SENSE và khi lướt nhanh).
   - **Windows System Tray** (`Shell_NotifyIconW` trên thread riêng + menu chuột phải tiếng Việt + Auto-start `HKCU\...\Run`).
   - **Device Discovery, Friendly Errors, Crash Log & Profile Auto-Recovery** (`winmm.dll`, xoay vòng log 512 KB, tự khôi phục `.bak`).
   - **Onboarding Wizard 4 bước & Chế độ Đơn giản/Nâng cao** + script đóng gói PyInstaller & Inno Setup.
8. **Hoàn thiện Vận hành v5.1 (`model_manager.py`, `device_manager.py`, `voice_engine.py`, `system_tray.py`, `target_snap.py`):**
   - Ánh xạ `microphone_index` thật xuống `sounddevice`, `pyaudio`, `speech_recognition` kèm hot-restart `VoiceListener` trên HUD.
   - Icon đa kích thước `src/sense/data/sense.ico`, giải phóng GDI handle (`DestroyIcon`), tooltip System Tray theo trạng thái động.
   - `model_manager.py` thuần stdlib tải model AI nguyên tử (`.part`) và chặn Zip-Slip; tích hợp `--list-models` / `--download-model` & tự dò trong `models_dir()`.
   - MSAA Snap hysteresis ở mép nút, ghim tâm khử micro-jitter, hỗ trợ thêm role `57`/`58`, và sửa UTF-8 BOM cho `packaging/build_windows.ps1`.

## 2. Sơ đồ luồng xử lý (`src/sense/`)
```text
Webcam (CAP_DSHOW + FaceMesh / Tasks VIDEO) / Demo (vision_tracker.py)
        │  10 Rigid Landmarks + Roll-Invariant Iris ──► Analytical Huber-PnP (head_pose.py)
        │  FaceTelemetry (6-DOF, tz, EAR, MAR, iris, fps, quality_score)
        ▼
HeadPoseMapper + Blink-Freeze Iris + Auto-Recenter (gestures.py) ──► CursorSmoother2D + Smooth Sniper (filters.py)
        │                                                                      │
        ├──► EarAutoCalibrator (Quality 0-100, Hyst)   ├──► DwellClickDetector + HotCorner + MouthMAR
        ├──► BlinkGestureDetector (Pose-EAR + Fatigue) ├──► DwellOverlayWindow (Taskbar-flip + Mixed-DPI)
        ├──► ProportionalScrollController (2D + Exit)  ├──► RadialQuickMenu 2.0 (Unclamped Aim + Context-Aware)
        └──► ErgonomicWellnessMonitor (wellness.py)    ├──► FloatingMiniDock & AssistiveVirtualKeyboard (UIPI-free)
                                                       └──► AssistiveZoomLens (GDI BitBlt + WDA_EXCLUDEFROMCAPTURE)
        ▼                                                                      ▼
VoiceListener 4.0 (voice_engine.py: ITN 4.0, Shadow Buffer, FIR 48kHz) ──► SafeOSController (os_controller.py)
        │                                                                      ├── MonitorInfo & SmartMonitorWarper
        └──────────────────────────────────────────────────────────────────────└── AudioFeedbackPlayer (In-Memory WAV)
```

## 3. Quy trình Thực nghiệm Chuẩn CHI / ISO 9241-9, MacKenzie (2001) & NASA-TLX/SUS
1. Đo chuẩn ISO 9241-9 (1-click/trial + tập thử + counterbalancing + ghi quỹ đạo + khảo sát chủ quan cuối phiên):
   ```powershell
   python -m sense --benchmark --condition baseline --participant P01 --session 1 --iso-single-click --practice --randomize-blocks --seed 42 --survey --output results\p01_baseline.csv
   python -m sense --benchmark --condition sense_adaptive --participant P01 --session 1 --iso-single-click --practice --randomize-blocks --seed 42 --survey --output results\p01_adaptive.csv
   ```
2. Phân tích đa định dạng kèm lọc ngoại lai, ẩn danh IRB, khảo sát NASA-TLX/SUS & Reproducibility Manifest:
   ```powershell
   python -m sense --analyze results\p01_baseline.csv results\p01_adaptive.csv --report-dir results --latex --json --html --manifest --anonymize --outlier-policy flag --survey-csv results\p01_baseline_survey.csv results\p01_adaptive_survey.csv
   ```
3. Đầu ra khoa học:
   - `fitts_report.md`: Bảng ISO 9241-9 ($TP, TP_e \pm CI_{95}$ cấp participant chống pseudoreplication), bảng **MacKenzie 2001**, kiểm định All-Pairs/Friedman và bảng **NASA-TLX & SUS**.
   - `fitts_table.tex`: Bảng LaTeX `booktabs` escape đầy đủ 10 ký tự đặc biệt.
   - `fitts_regression.svg`: Đồ thị hồi quy vector cắt chuẩn Liang–Barsky.
   - `fitts_bundle.json` & `fitts_manifest.json`: Gói dữ liệu số liệu + chữ ký SHA-256 tái lập thực nghiệm.
   - `fitts_report.html`: Báo cáo HTML tương tác tự chứa gồm **4 biểu đồ vector (Scatter+95%CI, Paired Slopegraph, Speed–Accuracy Trade-off, MacKenzie Profile)** hỗ trợ tải SVG/PNG.
