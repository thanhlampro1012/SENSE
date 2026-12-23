# SENSE

Dùng máy tính Windows bằng đầu, mắt và giọng nói tiếng Việt. Dành cho người khó dùng tay: bị liệt, run tay, chấn thương, hoặc chỉ đơn giản là đang mỏi.

[![CI](https://github.com/thanhlampro1012/SENSE/actions/workflows/ci.yml/badge.svg)](https://github.com/thanhlampro1012/SENSE/actions/workflows/ci.yml)

<img src="docs/anh/dieu-khien.png" width="360" alt="Cửa sổ chính của SENSE: chân dung trong gương, nút Tạm dừng, Lấy giữa và chín nút lệnh">

Chỉ cần một camera thường. Xoay đầu để đưa con trỏ, giữ yên hoặc nháy mắt để nhấp, nói để gõ chữ. Chân dung trong gương xoay đầu, chớp mắt theo bạn, nên nhìn vào là biết máy có đang thấy mình không.

## Làm được gì

**Nói hộ.** Chọn một câu trong bảng, SENSE hiện chữ thật to và đọc lên thành tiếng. Có sẵn 27 câu hay dùng, và chỗ cho 9 câu của riêng bạn.

<img src="docs/anh/noi-ho.png" width="640" alt="Bảng Nói hộ với câu Tôi khát nước trong bong bóng lời nói">

**Gõ tiếng Việt bằng đầu.** Gõ `khoe` là hiện `khỏe` để chọn. Từ đã gõ chỉ được nhớ trong lần chạy đó, không ghi ra đĩa, vì có thể bạn đang gõ mật khẩu.

<img src="docs/anh/ban-phim.png" width="640" alt="Bàn phím nổi tiếng Việt có hàng gợi ý từ">

**Hái quả.** Trò chơi ngắn để quen tay. Hái xong mười quả, SENSE xem bạn nhấp nhanh hay chậm, có trượt nhiều không, rồi gợi ý thời gian giữ yên hợp với bạn.

<img src="docs/anh/hai-qua.png" width="520" alt="Trò Hái quả: cây có quả, giỏ ở dưới gốc">

Ngoài ra còn có:

- Menu tròn, thanh nổi, kính lúp, cuộn bằng đầu, kéo thả.
- Con trỏ tự bám vào nút khi ở gần.
- Quét từng hàng từng cột cho người chỉ bấm được một nút hoặc nháy được một mắt.
- Bốn cách điều khiển dựng sẵn: vừa phải, đầu hay rung, cổ xoay ít, không dùng giọng nói.
- Đi được nhiều màn hình, nhắc nghỉ khi cổ và mắt đã mỏi.

## Cài và chạy

Cần Windows 10 hoặc 11 và Python 3.10 trở lên.

```powershell
git clone https://github.com/thanhlampro1012/SENSE.git
cd SENSE
python -m pip install -r requirements.txt
$env:PYTHONPATH = "src"
python -m sense
```

Lần đầu mở, SENSE dẫn bạn qua bốn bước: chọn cách điều khiển, chọn camera và micro, tải hai tệp nhận dạng, rồi đo độ xoay đầu và nháy mắt.

Muốn nghe giọng nói mà không cần mạng thì cài thêm:

```powershell
python -m pip install sounddevice vosk
```

Muốn xem thử trước, không bật camera:

```powershell
python -m sense --demo
```

## Ba điều nên nhớ

- **Dừng ngay:** nhắm cả hai mắt một lúc, nhấn F8, hoặc nói "tạm dừng".
- **Lấy lại chuột:** cứ cầm chuột thật lên, SENSE nhường liền.
- **Lúc đầu là chế độ tập:** chuột thật chưa nhúc nhích. Quen rồi thì bấm **Dùng chuột thật**.

## Vài câu nói được

| Nói | SENSE làm |
| --- | --- |
| nhấp trái, nhấp đúp, chuột phải | nhấp chuột |
| cuộn xuống, cuộn lên | cuộn trang |
| sao chép, dán, lưu lại, quay lại | phím tắt quen thuộc |
| bật gõ chữ, tắt gõ chữ | đọc cho máy gõ |
| sửa X thành Y, xóa hai câu | sửa chữ vừa đọc |
| nói hộ, menu tròn, kính lúp | mở các bảng nổi |

## Riêng tư

- Hình từ camera chỉ được xử lý trên máy bạn, không lưu và không gửi đi.
- Nếu đã cài Vosk hoặc faster-whisper, giọng nói cũng được nhận ngay trên máy. Nếu chỉ cài SpeechRecognition thì âm thanh được gửi tới Google để nhận chữ.
- Bảng Nói hộ dùng giọng đọc có sẵn của Windows.

## Chưa làm được

- Ứng dụng chạy bằng quyền quản trị: Windows chặn chuột và phím giả lập. SENSE báo cho bạn biết khi gặp.
- Theo dõi bằng mắt đơn thuần: camera thường không đủ chính xác, nên con trỏ đi theo đầu, mắt chỉ để nhấp.
- SENSE không phải thiết bị y tế.

## Đo đạc và nghiên cứu

Có sẵn bài đo Fitts's Law (ISO 9241-9), Steering Law, khảo sát NASA-TLX và SUS, cùng công cụ phân tích kết quả. Cách dùng nằm trong [docs/PRD_AND_ARCHITECTURE.md](docs/PRD_AND_ARCHITECTURE.md).

## Dành cho người sửa mã

```powershell
$env:PYTHONPATH = "src"
python -m unittest discover -s tests          # kiểm thử, không cần camera
python -m sense --doctor                      # máy còn thiếu gì
python -m sense --help                        # mọi tùy chọn
powershell -ExecutionPolicy Bypass -File packaging\build_windows.ps1   # đóng gói ra dist\SENSE
```

Muốn có bộ cài thì mở `packaging\sense_installer.iss` bằng Inno Setup sau khi đóng gói.

## Giấy phép

[MIT License](LICENSE). Phông chữ SenseChu rút gọn từ Andika của SIL, theo giấy phép [OFL](src/sense/data/fonts/SenseChu-OFL.txt).
