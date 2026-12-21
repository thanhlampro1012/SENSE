# SENSE v5.1 — Multimodal Hands-Free Windows Accessibility & HCI Research System

[![CI](https://github.com/thanhlampro1012/SENSE/actions/workflows/ci.yml/badge.svg)](https://github.com/thanhlampro1012/SENSE/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

Hệ thống điều khiển máy tính Windows không chạm toàn diện dành cho **người dùng cuối & hỗ trợ người khuyết tật vận động** (Accessibility / ALS / Dwell-only / Switch-Scanning) đồng thời phục vụ nghiên cứu khoa học HCI chuẩn bài báo CHI/ASSETS/TOCHI: kết hợp **Windows MSAA Magnetic Target Snapping**, **System Tray chạy nền & Auto-start**, **Onboarding Wizard 4 bước & Chế độ Đơn giản/Nâng cao**, **Chọn Camera/Micro thật & Auto-Recovery**, **6-DOF Analytical Huber-PnP**, **Bàn phím ảo Tiếng Việt 100% dấu**, **Voice 4.0 (ITN 4.0)**, **Accot-Zhai Steering Law**, và **CHI Stats 2.0**.

## Điểm nổi bật mới (v5.1.0 — End-User Polish & Reliability)
- **Nối thật chọn Microphone (`device_manager.py`, `voice_engine.py`, `hud.py`):** Ánh xạ tên/chỉ số micro từ `winmm` sang đúng `device=` của `sounddevice`, `pyaudio` và `speech_recognition` (xử lý cắt tên 31 ký tự, fallback mặc định an toàn), tự khởi động lại `VoiceListener` khi đổi micro trên HUD hoặc nạp profile.
- **Icon thương hiệu & Quản lý GDI sạch (`sense.ico`, `system_tray.py`, `hud.py`, `onboarding.py`, `packaging/`):** Icon đa kích thước `16–256px` cho cửa sổ HUD, Wizard, System Tray (`LoadImageW` + `DestroyIcon` không rò handle) và tệp cài `.exe`/Installer.
- **Quản lý & tải Model AI ngoại tuyến (`model_manager.py`, `cli.py`):** `--list-models` và `--download-model {face_landmarker,vosk_vn_small}` thuần stdlib, tải nguyên tử `.part`, chống Zip-Slip, tự động dò trong `%APPDATA%\SENSE\models`.
- **MSAA Snap mượt hơn (`target_snap.py`):** Bổ sung role menu/dropdown (`57`, `58`), hysteresis giữ mục tiêu ở mép nút, và ghim êm tâm nút (`<1.5px`) khử micro-jitter.

## Điểm nổi bật (v5.0.0 — End-User Edition)
- **Hút mục tiêu thông minh (`target_snap.py`):** Truy vấn bounding box control tương tác Windows qua **MSAA (`oleacc.AccessibleObjectFromPoint`)** thuần ctypes (0 dependency mới), hút nhẹ con trỏ về tâm nút bấm/tab/ô nhập liệu khi di chuyển chậm, tự bỏ qua cửa sổ SENSE và khi lướt nhanh.
- **Khay hệ thống & Tự khởi động (`system_tray.py`):** Thu gọn SENSE chạy nền trên **System Tray (`Shell_NotifyIconW`)** với menu chuột phải tiếng Việt, thông báo balloon, và tùy chọn tự khởi động cùng Windows (`HKCU\...\Run`).
- **Onboarding Wizard 4 bước & Chế độ Đơn giản/Nâng cao (`onboarding.py`, `hud.py`):** Hướng dẫn chọn nhu cầu (preset), webcam/micro, hiệu chuẩn và tùy chọn an toàn ngay lần mở đầu; chuyển đổi 1 chạm giữa giao diện Đơn giản và Nâng cao.
- **Quản lý Thiết bị, Dịch lỗi thân thiện & Auto-Recovery (`device_manager.py`):** Dò danh sách micro thật qua `winmm.dll`, chọn Camera/Micro ngay trên UI (`--list-devices`), dịch mã lỗi kỹ thuật sang tiếng Việt dễ hiểu, tự ghi crash log (xoay vòng 512 KB) và tự khôi phục profile hỏng từ bản `.bak`.
- **Đóng gói Windows 1 chạm (`packaging/`):** Kèm `packaging/sense.spec`, `packaging/build_windows.ps1` (PyInstaller) và `packaging/sense_installer.iss` (Inno Setup).

## Nền tảng cốt lõi (v4.5.0 → v5.0.0)
- **Thị giác & Lọc tín hiệu (`head_pose.py`, `vision_tracker.py`, `filters.py`, `gestures.py`, `calibration.py`):**
  - **Analytical 2N×6 SO(3) Huber-IRLS PnP** trên 10 mốc hộp sọ cứng (loại bỏ hoàn toàn nhảy bậc tại MAR=0.35 và CPU spike), fallback `SQPNP -> ITERATIVE`, và **Điểm chất lượng tín hiệu & hiệu chuẩn (0–100)**.
  - **MediaPipe Tasks `FaceLandmarker` (`RunningMode.VIDEO`)** giảm 2–3× CPU + ưu tiên Windows `CAP_DSHOW` + tự kết nối lại trên cả `webcam-err:*`.
  - **Blink-Freeze + Neutral Iris Calibration + Roll-Invariant Iris** (không giật con trỏ khi nháy click), tùy chọn **Smart Auto-Recenter** chống trôi tư thế, xả mượt khi thoát Sniper Mode, **Hot-Corners 4 góc nóng** & cử chỉ há miệng `MAR` giúp chế độ `dwell_only` 100% không chạm.
  - Tự hiệu chuẩn EAR nhận cả nháy chặt (`>=0.001`), co `hysteresis_margin` thích ứng mắt hẹp, và **Cuộn đầu tỷ lệ** có fallback 2D + lối thoát không chạm (giữ trung tính hoặc quay ngang).
- **Trợ năng Windows, Đa màn hình & Trải nghiệm (`os_controller.py`, `overlay.py`, `radial_menu.py`, `mini_dock.py`, `virtual_keyboard.py`, `zoom_lens.py`, `audio_feedback.py`, `wellness.py`, `hud.py`, `config.py`, `doctor.py`):**
  - Động cơ đa màn hình thực (`EnumDisplayMonitors` + `GetDpiForMonitor` + kẹp vùng chữ L) và **Smart Monitor Warp** (đẩy cạnh chung hoặc `"đổi màn hình"`).
  - **Radial Menu 2.0**: điều khiển góc đầu tương đối không kẹp biên (với tới đủ 8/8 ô ngay cả từ góc `top_left`), tia laser chỉ hướng, đa trang **Context-Aware** tự đổi theo app đang focus (Web/Soạn thảo/Cửa sổ), phím tắt `F9` toàn cục.
  - **Floating Mini-Dock (`WS_EX_NOACTIVATE`)** + **Bàn phím ảo nội bộ tiếng Việt** (miễn nhiễm 100% Windows UIPI, hỗ trợ Dwell hover) + **Kính lúp Ngắm tinh GDI 2.5x** (`WDA_EXCLUDEFROMCAPTURE`, tâm ngắm động tại mép màn hình).
  - **Âm báo Earcons sóng sin mềm (In-Memory WAV)**, **Giám sát Sức khỏe Cổ & Mắt (`wellness.py`, 20-20-20)**, Overlay tự lật badge khỏi Taskbar, **Multi-Profile `%APPDATA%`** + sao lưu/hoàn tác hiệu chuẩn `.bak`.
- **Vietnamese Voice 4.0 & DSP 48kHz (`voice_engine.py`, `voice_eval.py`):**
  - **Vietnamese ITN 4.0** thuần Python: chặn nhầm `"mười năm"`→`"15"`, hỗ trợ số phức hợp (`120`, `250.000đ`, `1.500.000`, `1995`, `2005`), số âm (`-5°C`, `-12,5`), phân số (`3/4`), thập phân bảo toàn số 0 (`3,05`), chuỗi số điện thoại (`0912345678`), ngày/giờ (`15/03/2026`, `8:30`), Email/URL, từ điển `custom_aliases`, `code_symbols_enabled`, và bộ đánh giá offline (`WER`/`CER`/`ITN`/`Command F1`).
  - **Shadow Dictation Buffer & Tự sửa bằng giọng nói**: `"sửa X thành Y"`, `"xóa hai câu"`, `"viết hoa từ cuối"`, `"chọn từ cuối"`, **Hybrid Command-in-Dictation** (`"lệnh nhấp trái"`), rollback đồng bộ khi OS pause/UIPI.
  - **DSP 48kHz chuẩn xác**: bộ lọc FIR Blackman-sinc 31-tap, ZCR chuẩn hóa theo Hz (`1400..4800 Hz`), triệt tiêu đoạn nhiễu quạt phẳng, lọc `[unk]` Vosk không block UI & lọc hallucination Faster-Whisper.
- **Bộ Nghiên cứu CHI/TOCHI ISO 9241-9, MacKenzie 2001 & NASA-TLX/SUS (`fitts_benchmark.py`, `survey.py`, `cli.py`):**
  - Toán học thống kê chuẩn xác tuyệt đối: Participant-level 95% CI (chống Pseudoreplication), Friedman exact + tie-correction, Wilcoxon tie-correction, Paired t-test zero-variance an toàn, All-Pairs + Holm-Bonferroni, MacKenzie `MDC/ODC` bất biến polling rate 30–1000Hz.
  - Tích hợp **Khảo sát NASA-TLX & SUS** (`--survey`, `--survey-csv`), **ISO Outlier Engine** (`--outlier-policy`), **Participant Anonymization** (`--anonymize`), **Power Law of Practice** (`--session`), **Reproducibility Manifest** (`--manifest`) và **Báo cáo HTML tương tác 4 biểu đồ vector** (Scatter+95%CI, Paired Slopegraph, Speed-Accuracy Trade-off, MacKenzie Profile, tải SVG/PNG).

## Chạy nhanh

### 1. Chẩn đoán môi trường & Chạy Demo an toàn ngay lập tức
```powershell
$env:PYTHONPATH = "src"
python -m sense --doctor
python -m sense --demo --mini-dock
```

### 2. Chạy với Webcam thật, Preset thích ứng & Offline Vietnamese ASR
```powershell
python -m pip install -r requirements.txt
# Tùy chọn bật Offline ASR tiếng Việt:
# python -m pip install sounddevice vosk
# hoặc: python -m pip install sounddevice faster-whisper

$env:PYTHONPATH = "src"
python -m sense --pose-mode pose_6dof --voice-engine auto --preset balanced
# Liệt kê profile người dùng / chọn webcam rời / model Vosk:
# python -m sense --list-profiles
# python -m sense --camera 1 --mirror-camera --voice-engine vosk --vosk-model models\vosk-model-vn-0.4
```

### 3. Đo, Khảo sát NASA-TLX/SUS & Phân tích CHI/ISO 9241-9 + Chạy toàn bộ Unit Test
```powershell
$env:PYTHONPATH = "src"
python -m sense --benchmark --condition baseline --participant P01 --session 1 --iso-single-click --practice --survey --num-targets 15 --output results\baseline.csv
python -m sense --benchmark --condition sense_adaptive --participant P01 --session 1 --iso-single-click --practice --survey --num-targets 15 --output results\adaptive.csv

# Xuất trọn bộ CHI/TOCHI: Markdown + SVG + LaTeX + JSON + HTML 4 biểu đồ + Manifest (kèm ẩn danh IRB & lọc ngoại lai)
python -m sense --analyze results\baseline.csv results\adaptive.csv --report-dir results --latex --json --html --manifest --anonymize --outlier-policy flag

# Đánh giá Voice 4.0 offline (không cần micro) & chạy Steering Law
python -m sense --eval-voice --json
python -m sense --benchmark-steering --condition sense_adaptive --participant P01 --output results\steering.csv
python -m sense --analyze-steering results\steering.csv --report-dir results

# Ghi / phát lại phiên FaceTelemetry xác định
python -m sense --demo --record-session results\demo.jsonl
python -m sense --replay-session results\demo.jsonl --switch-scan

# Chạy toàn bộ unit & E2E tests (core + v3 + deep audit + Wave 2 + Wave 3 + Wave 4)
python -m unittest discover -s tests -v
```

### 4. Đóng gói Windows `.exe` / Bộ cài Installer & Giấy phép
```powershell
# Đóng gói tệp chạy độc lập dist\SENSE\SENSE.exe (cần cài pyinstaller)
python -m pip install pyinstaller
powershell -ExecutionPolicy Bypass -File packaging\build_windows.ps1
# Sau đó mở packaging\sense_installer.iss bằng Inno Setup để tạo SENSE-Setup-5.1.0.exe
```

Liệt kê nhanh Camera/Micro thật, quản lý model AI ngoại tuyến hoặc chạy ẩn xuống khay hệ thống:
```powershell
$env:PYTHONPATH = "src"
python -m sense --list-devices
python -m sense --list-models
python -m sense --download-model face_landmarker
python -m sense --tray --simple
python -m sense --demo --wizard
```

Xem chi tiết kiến trúc kỹ thuật & quy trình thực nghiệm tại [`docs/PRD_AND_ARCHITECTURE.md`](docs/PRD_AND_ARCHITECTURE.md).

## Giấy phép
Phát hành theo giấy phép **MIT License** — xem chi tiết tại [`LICENSE`](LICENSE).
