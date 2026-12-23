"""Quản lý thiết bị phần cứng (Camera/Micro thật), dịch lỗi tiếng Việt, Crash Log & Auto-Recovery.

Mục tiêu: giúp người dùng cuối không rành kỹ thuật vẫn tự chọn thiết bị, hiểu thông báo lỗi
đời thường và không bị mất cấu hình khi tệp JSON gặp sự cố.
"""

from __future__ import annotations

from dataclasses import dataclass
import ctypes
from ctypes import wintypes
import datetime as dt
import importlib.util
import json
from pathlib import Path
import shutil
import sys
import traceback
from typing import Any, List, Optional, Sequence, Tuple

from .config import SenseProfile, profile_backup_path, user_profiles_dir

IS_WINDOWS = sys.platform == "win32"
_MAX_CRASH_LOG_BYTES = 512 * 1024  # 512 KB


@dataclass(frozen=True)
class DeviceInfo:
    """Thông tin một thiết bị đầu vào (micro hoặc webcam)."""

    index: int
    name: str
    kind: str  # "microphone" | "camera"
    available: bool = True


if IS_WINDOWS:

    class _WAVEINCAPSW(ctypes.Structure):
        _fields_ = [
            ("wMid", wintypes.WORD),
            ("wPid", wintypes.WORD),
            ("vDriverVersion", wintypes.UINT),
            ("szPname", ctypes.c_wchar * 32),
            ("dwFormats", wintypes.DWORD),
            ("wChannels", wintypes.WORD),
            ("wReserved1", wintypes.WORD),
        ]


def list_microphones() -> List[DeviceInfo]:
    """Liệt kê micro khả dụng. Luôn có mục mặc định hệ thống (``index=-1``) ở đầu danh sách."""
    devices: List[DeviceInfo] = [DeviceInfo(index=-1, name="Mặc định hệ thống", kind="microphone", available=True)]
    if IS_WINDOWS:
        try:
            winmm = ctypes.windll.winmm
            count = int(winmm.waveInGetNumDevs())
            for idx in range(max(0, count)):
                caps = _WAVEINCAPSW()
                res = int(winmm.waveInGetDevCapsW(idx, ctypes.byref(caps), ctypes.sizeof(caps)))
                if res == 0:
                    name = caps.szPname.strip() or f"Microphone {idx}"
                    devices.append(DeviceInfo(index=idx, name=name, kind="microphone", available=True))
            return devices
        except Exception:
            pass

    # Fallback đa nền tảng qua sounddevice nếu có cài
    try:
        import sounddevice as sd  # type: ignore

        for idx, info in enumerate(sd.query_devices()):
            if int(info.get("max_input_channels", 0)) > 0:
                devices.append(
                    DeviceInfo(
                        index=idx,
                        name=str(info.get("name", f"Microphone {idx}")).strip(),
                        kind="microphone",
                        available=True,
                    )
                )
    except Exception:
        pass
    return devices


def list_cameras(max_probe: int = 4, probe_cv2: bool = False) -> List[DeviceInfo]:
    """Liệt kê webcam (hỗ trợ dò nhanh qua OpenCV khi ``probe_cv2=True``)."""
    has_cv2 = importlib.util.find_spec("cv2") is not None
    found: List[DeviceInfo] = []
    if probe_cv2 and has_cv2:
        try:
            import cv2  # type: ignore

            backend = getattr(cv2, "CAP_DSHOW", 0) if IS_WINDOWS else getattr(cv2, "CAP_ANY", 0)
            for idx in range(max(1, int(max_probe))):
                cap = None
                try:
                    cap = cv2.VideoCapture(idx, backend)
                    if cap is not None and cap.isOpened():
                        label = f"Camera {idx} (Mặc định)" if idx == 0 else f"Camera {idx} (Webcam rời)"
                        found.append(DeviceInfo(index=idx, name=label, kind="camera", available=True))
                except Exception:
                    pass
                finally:
                    if cap is not None:
                        try:
                            cap.release()
                        except Exception:
                            pass
        except Exception:
            found = []

    if found:
        return found

    return [
        DeviceInfo(index=0, name="Camera 0 (Mặc định)", kind="camera", available=has_cv2),
        DeviceInfo(index=1, name="Camera 1 (Webcam rời)", kind="camera", available=has_cv2),
        DeviceInfo(index=2, name="Camera 2", kind="camera", available=has_cv2),
    ]


def resolve_input_device_index(
    microphone_index: int,
    *,
    backend: str = "sounddevice",
    devices: Optional[Sequence[Any]] = None,
    mic_list: Optional[Sequence[DeviceInfo]] = None,
) -> Optional[int]:
    """Ánh xạ ``microphone_index`` (từ ``winmm``) sang chỉ số thiết bị thực của ``sounddevice`` / ``pyaudio`` / ``speech_recognition``.

    Trả về ``None`` khi dùng thiết bị mặc định hệ thống (``microphone_index < 0``) hoặc không tìm thấy danh sách.
    """
    if int(microphone_index) < 0:
        return None
    if not devices:
        return None

    mics = list(mic_list) if mic_list is not None else list_microphones()
    target_name = ""
    for dev in mics:
        if dev.index == int(microphone_index) and dev.index >= 0:
            target_name = dev.name.strip().lower()
            break

    kind = str(backend or "sounddevice").strip().lower()
    input_entries: List[Tuple[int, str]] = []
    for idx, entry in enumerate(devices):
        if kind == "speech_recognition":
            name = str(entry or "").strip()
            if name:
                input_entries.append((idx, name))
        elif kind == "pyaudio":
            if isinstance(entry, dict):
                max_in = int(entry.get("maxInputChannels", 0) or 0)
                dev_idx = int(entry.get("index", idx))
                name = str(entry.get("name", "")).strip()
                if max_in > 0:
                    input_entries.append((dev_idx, name))
        else:  # sounddevice
            if isinstance(entry, dict):
                max_in = int(entry.get("max_input_channels", 0) or 0)
                dev_idx = int(entry.get("index", idx))
                name = str(entry.get("name", "")).strip()
                if max_in > 0:
                    input_entries.append((dev_idx, name))

    if not input_entries:
        return None

    if target_name:
        # 1. Khớp chính xác (không phân biệt hoa/thường)
        for dev_idx, name in input_entries:
            if name.strip().lower() == target_name:
                return dev_idx
        # 2. Khớp prefix / substring (xử lý tên winmm.szPname bị cắt ở 31 ký tự)
        for dev_idx, name in input_entries:
            low_name = name.strip().lower()
            if low_name and (low_name.startswith(target_name) or target_name.startswith(low_name) or target_name in low_name or low_name in target_name):
                return dev_idx

    # 3. Fallback theo thứ tự trong danh sách chỉ-thiết-bị-input
    if 0 <= int(microphone_index) < len(input_entries):
        return input_entries[int(microphone_index)][0]
    return None


def translate_error_friendly(raw_error: str) -> str:
    """Chuyển mã lỗi kỹ thuật thành hướng dẫn tiếng Việt dễ hiểu cho người dùng cuối."""
    text = str(raw_error or "").strip()
    low = text.lower()
    if not text:
        return "Đã xảy ra lỗi không xác định. Vui lòng thử khởi động lại SENSE."
    if "no-cv2" in low or "opencv" in low:
        return "Chưa cài thư viện camera (opencv-python). Chạy chế độ Demo hoặc cài gói vision để dùng webcam thật."
    if "no-mediapipe" in low or "mediapipe" in low:
        return "Chưa cài bộ nhận diện khuôn mặt (mediapipe). Hãy cài gói 'opencv-python mediapipe' để dùng webcam thật."
    if "busy" in low or "in use" in low or "occupied" in low:
        return "Webcam đang được ứng dụng khác (Zoom/Teams/Meet) sử dụng. Hãy tắt camera ở app kia rồi thử lại."
    if "webcam-err" in low or "camera" in low or "video capture" in low:
        return "Không mở được webcam. Hãy kiểm tra dây cắm, quyền riêng tư Camera trong Windows Settings hoặc đổi chỉ số Camera."
    if "uipi" in low or "access is denied" in low or "elevated" in low:
        return "Windows đang bảo vệ cửa sổ quyền Admin (UIPI). SENSE tạm không gửi thao tác vào cửa sổ đó để đảm bảo an toàn."
    if "permission" in low or "quyền" in low:
        return "Thiếu quyền truy cập thiết bị/tệp tin. Vui lòng kiểm tra quyền Camera/Micro trong Windows Settings."
    if "vosk" in low:
        return "Chưa tìm thấy model giọng nói tiếng Việt Vosk. Hãy kiểm tra đường dẫn model hoặc chuyển sang chế độ giọng nói tự động."
    if "model" in low and ("missing" in low or "not found" in low or "không tìm thấy" in low):
        return "Thiếu tệp model AI cần thiết. Vui lòng tải model hoặc kiểm tra lại đường dẫn trong cấu hình."
    if "mic" in low or "audio" in low or "sounddevice" in low or "pyaudio" in low:
        return "Không truy cập được micro. Hãy kiểm tra micro đã cắm chưa, quyền Microphone trên Windows hoặc chọn micro khác."
    if "json" in low or "decode" in low:
        return "Tệp cấu hình bị hỏng định dạng JSON. SENSE sẽ tự khôi phục từ bản sao lưu gần nhất hoặc mặc định."
    return f"Sự cố kỹ thuật: {text}"


def crash_log_path(base_dir: Optional[Path] = None) -> Path:
    """Đường dẫn tệp nhật ký lỗi (``sense_crash.log``) trong thư mục dữ liệu người dùng."""
    root = base_dir if base_dir is not None else user_profiles_dir()
    return Path(root) / "sense_crash.log"


def write_crash_report(
    exc: BaseException,
    context: str = "",
    log_path: Optional[Path] = None,
) -> Optional[Path]:
    """Ghi lỗi nghiêm trọng ra tệp UTF-8 (tự xoay vòng khi vượt 512 KB)."""
    target = log_path if log_path is not None else crash_log_path()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists() and target.stat().st_size > _MAX_CRASH_LOG_BYTES:
            rotated = target.with_suffix(".log.old")
            try:
                if rotated.exists():
                    rotated.unlink()
                target.replace(rotated)
            except OSError:
                pass
        stamp = dt.datetime.now().isoformat(timespec="seconds")
        tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
        entry = f"\n=== [{stamp}] context={context or 'runtime'} ===\n{tb}\n"
        with target.open("a", encoding="utf-8") as handle:
            handle.write(entry)
        return target
    except OSError:
        return None


def load_profile_with_recovery(path: Path) -> Tuple[SenseProfile, Optional[str]]:
    """Nạp profile JSON an toàn, tự động khôi phục từ ``.bak`` hoặc tạo mới nếu bị hỏng."""
    if not path.is_file():
        return SenseProfile().validate(), None

    try:
        return SenseProfile.from_json(path), None
    except (OSError, ValueError, json.JSONDecodeError) as first_err:
        bak = profile_backup_path(path)
        if bak.is_file():
            try:
                recovered = SenseProfile.from_json(bak)
                recovered.to_json(path)
                return (
                    recovered,
                    f"Cấu hình '{path.name}' bị lỗi ({first_err}). Đã tự động khôi phục từ bản sao lưu (.bak).",
                )
            except Exception:
                pass

        # Nếu cả bản chính lẫn bản sao lưu đều không dùng được -> cất file lỗi và tạo mặc định sạch
        corrupt_path = path.with_name(f"{path.name}.corrupt.bak")
        try:
            shutil.copy2(path, corrupt_path)
        except OSError:
            pass
        fresh = SenseProfile().validate()
        try:
            fresh.to_json(path)
        except OSError:
            pass
        return (
            fresh,
            f"Cấu hình '{path.name}' bị hỏng không thể đọc. Đã lưu bản cũ tại '{corrupt_path.name}' và đặt lại mặc định an toàn.",
        )
