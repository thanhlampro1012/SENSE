# SENSE hoạt động thế nào

Tài liệu cho người sửa mã và người làm nghiên cứu. Người dùng chỉ cần đọc [README](../README.md).

## Vì sao đi theo đầu, không theo mắt

Theo dõi ánh mắt bằng camera thường lệch chừng 3 đến 5 độ, tức vài xăng-ti-mét trên màn hình 24 inch. Con trỏ như vậy không nhấp nổi một nút nhỏ. Vì thế SENSE lấy hướng đầu làm chính, mắt chỉ dùng để nhấp và bù nhẹ.

## Đường đi của một khung hình

```text
camera hoặc khuôn mặt giả lập          vision_tracker.py
   │  10 điểm trên sọ, mống mắt, độ mở mắt và miệng
   ▼
hướng đầu 6 chiều                      head_pose.py
   ▼
vị trí trên màn hình                   gestures.py (HeadPoseMapper)
   ▼
lọc rung, ngắm chậm                    filters.py
   ▼
bám vào nút ở gần                      target_snap.py
   ▼
giữ yên, nháy mắt, há miệng            gestures.py
   ▼
chuột và phím của Windows              os_controller.py
```

Giọng nói chạy ở luồng riêng (`voice_engine.py`) và gửi lệnh về cùng `os_controller.py`.

## Các tệp chính

| Tệp | Làm gì |
| --- | --- |
| `hud.py` | Cửa sổ chính và vòng lặp nối mọi thứ lại |
| `panel.py` | Năm trang của cửa sổ chính, câu chữ mô tả trạng thái |
| `mirror.py` | Vẽ chân dung trong gương |
| `look.py` | Màu, phông chữ, nút bấm, công tắc, vẽ hình khử răng cưa bằng NumPy |
| `floating.py` | Nền chung của các bảng nổi: không cướp focus, nhấp bằng cách giữ yên |
| `speak_board.py`, `speech.py` | Bảng Nói hộ và giọng đọc của Windows |
| `virtual_keyboard.py`, `words.py` | Bàn phím nổi và gợi ý từ |
| `fruit_game.py` | Trò Hái quả và lời gợi ý sau khi chơi |
| `radial_menu.py`, `mini_dock.py`, `zoom_lens.py`, `overlay.py` | Menu tròn, thanh nổi, kính lúp, vòng quanh con trỏ |
| `switch_scanner.py` | Quét từng hàng từng cột |
| `calibration.py` | Đo ngưỡng nháy mắt |
| `config.py` | Hồ sơ người dùng, kiểm tra giá trị, bốn cách dựng sẵn |
| `model_manager.py` | Tải tệp nhận dạng, kiểm tra tệp nén trước khi giải |
| `device_manager.py` | Tìm camera và micro, đổi lỗi kỹ thuật thành lời dễ hiểu |

## Những chỗ cần cẩn thận khi sửa

- **Chế độ tập là mặc định.** Mọi lệnh ra Windows đi qua `SafeOSController`. Đừng gọi thẳng Win32 từ giao diện.
- **Chữ người dùng gõ không được ghi vào nhật ký hay đĩa.** Có thể đó là mật khẩu.
- **Khi SENSE đang nói, micro tạm bỏ qua âm thanh** (`VoiceListener.hush`), nếu không nó sẽ nghe lệnh từ chính mình.
- **Quy tắc theo ứng dụng chỉ giữ tạm một mức khác.** Giá trị người dùng chọn được lưu riêng, tệp hồ sơ luôn ghi giá trị đó.
- **Hai tệp `default_profile.json`** (trong `config/` và `src/sense/data/`) phải khớp với giá trị mặc định trong mã. CI kiểm tra điều này.
- **Bảng nổi không được cướp focus**, nếu không chữ gõ ra sẽ rơi vào chính bảng đó.

## Bài đo cho nghiên cứu

Đo một người với hai cấu hình, thứ tự độ khó xáo ngẫu nhiên, có tập thử và khảo sát cuối phiên:

```powershell
python -m sense --benchmark --condition baseline --participant P01 --session 1 --iso-single-click --practice --randomize-blocks --seed 42 --survey --output results\p01_baseline.csv
python -m sense --benchmark --condition sense_adaptive --participant P01 --session 1 --iso-single-click --practice --randomize-blocks --seed 42 --survey --output results\p01_adaptive.csv
```

Phân tích cả hai, ẩn mã người tham gia và đánh dấu số đo bất thường:

```powershell
python -m sense --analyze results\p01_baseline.csv results\p01_adaptive.csv --report-dir results --latex --json --html --manifest --anonymize --outlier-policy flag --survey-csv results\p01_baseline_survey.csv results\p01_adaptive_survey.csv
```

| Tệp | Nội dung |
| --- | --- |
| `fitts_report.md` | Bảng ISO 9241-9, chỉ số đường đi MacKenzie 2001, kiểm định từng cặp và Friedman, NASA-TLX, SUS |
| `fitts_report.html` | Bốn biểu đồ xem được trên trình duyệt, tải về SVG hoặc PNG |
| `fitts_table.tex` | Bảng LaTeX kiểu booktabs |
| `fitts_regression.svg` | Biểu đồ hồi quy |
| `fitts_bundle.json`, `fitts_manifest.json` | Toàn bộ số liệu và mã SHA-256 để lặp lại phép đo |

Khoảng tin cậy 95% tính trên trung bình của từng người tham gia, không tính trên từng lượt nhấp, để không phóng đại cỡ mẫu.

Bài đo Steering Law và chấm phần hiểu tiếng Việt:

```powershell
python -m sense --benchmark-steering --condition sense_adaptive --participant P01 --output results\steering.csv
python -m sense --analyze-steering results\steering.csv --report-dir results
python -m sense --eval-voice --json
```

Ghi lại số đo khuôn mặt (không ghi hình) rồi phát lại để so sánh các bộ lọc trên cùng một phiên:

```powershell
python -m sense --record-session results\phien1.jsonl
python -m sense --replay-session results\phien1.jsonl
```
