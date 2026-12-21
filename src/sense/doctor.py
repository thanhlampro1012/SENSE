"""Công cụ tự chẩn đoán hệ thống (`python -m sense --doctor`) kiểm tra phần cứng, Win32 ABI, DPI, Vision & ASR."""

from __future__ import annotations

import ctypes
from dataclasses import dataclass
import importlib.util
import os
from pathlib import Path
import platform
import sys
import tempfile
from typing import Any, Dict, List, Optional

from .config import SenseProfile, default_profile_path, user_profiles_dir
from .os_controller import (
    IS_WINDOWS,
    SafeOSController,
    _INPUT,
    enable_per_monitor_dpi_awareness,
    is_current_process_elevated,
)
from .vision_tracker import resolve_face_landmarker_model_path
from .voice_engine import resolve_vosk_model_path


@dataclass
class DoctorCheckItem:
    name: str
    status: str  # "PASS" | "WARN" | "FAIL"
    detail: str
    hint: str = ""


def _has_module(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except Exception:
        return False


def _probe_profile_writable(target_dir: Path) -> bool:
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".sense_doctor_", suffix=".tmp", dir=str(target_dir))
        os.close(fd)
        Path(tmp).unlink(missing_ok=True)
        return True
    except OSError:
        return False


def run_doctor(profile: Optional[SenseProfile] = None, probe_hardware: bool = True) -> List[DoctorCheckItem]:
    """Chạy toàn bộ danh sách kiểm tra sức khỏe môi trường SENSE."""
    prof = (profile or SenseProfile()).validate()
    checks: List[DoctorCheckItem] = []

    # 1. Python & ABI 64-bit
    ptr_bits = ctypes.sizeof(ctypes.c_void_p) * 8
    input_size = ctypes.sizeof(_INPUT)
    abi_ok = (not IS_WINDOWS) or (ptr_bits == 64 and input_size == 40) or (ptr_bits == 32 and input_size == 28)
    checks.append(
        DoctorCheckItem(
            name="Python & Win32 ABI",
            status="PASS" if abi_ok else "FAIL",
            detail=f"Python {platform.python_version()} ({ptr_bits}-bit, {sys.platform}), sizeof(_INPUT)={input_size}B",
            hint="" if abi_ok else "Kiểm tra lại định nghĩa struct _INPUT cho kiến trúc hiện tại.",
        )
    )

    # 2. DPI & Màn hình / Đa màn hình
    dpi_mode = enable_per_monitor_dpi_awareness()
    ctrl = SafeOSController(dry_run=True, use_virtual_screen=False)
    prim_w, prim_h = ctrl.get_screen_size()
    vx, vy, vw, vh = ctrl.set_use_virtual_screen(True)
    checks.append(
        DoctorCheckItem(
            name="Hiển thị & DPI",
            status="PASS" if (prim_w >= 640 and prim_h >= 480) else "WARN",
            detail=f"DPI={dpi_mode} | Chính: {prim_w}x{prim_h} | Virtual: ({vx},{vy}) {vw}x{vh}",
        )
    )

    # 3. Quyền Admin / UIPI trên Windows
    if IS_WINDOWS:
        elevated = is_current_process_elevated()
        checks.append(
            DoctorCheckItem(
                name="Quyền Windows / UIPI",
                status="PASS" if elevated else "WARN",
                detail="Đang chạy quyền Administrator (điều khiển được mọi cửa sổ)" if elevated else "Đang chạy quyền người dùng thường (cửa sổ Admin như Task Manager sẽ chặn SendInput)",
                hint="" if elevated else "Để điều khiển cả cửa sổ Admin, chạy SENSE bằng Run as Administrator khi cần.",
            )
        )

    # 4. Thư viện cốt lõi (NumPy, Tkinter)
    has_np = _has_module("numpy")
    has_tk = _has_module("tkinter")
    checks.append(
        DoctorCheckItem(
            name="Thư viện lõi (NumPy / Tkinter)",
            status="PASS" if (has_np and has_tk) else "FAIL",
            detail=f"numpy={'OK' if has_np else 'THIẾU'} | tkinter={'OK' if has_tk else 'THIẾU'}",
        )
    )

    # 5. Computer Vision (OpenCV + MediaPipe legacy/Tasks) — thử import cv2 thật để bắt lỗi thiếu DLL trên Windows
    has_cv2_spec = _has_module("cv2")
    has_mp = _has_module("mediapipe")
    cv2_import_ok = False
    cv2_err = ""
    if has_cv2_spec:
        try:
            import cv2 as _cv2_probe  # type: ignore

            cv2_import_ok = hasattr(_cv2_probe, "VideoCapture")
        except Exception as exc:
            cv2_err = str(exc)

    mp_detail = "chưa cài"
    mp_status = "WARN"
    mp_hint = "Cài `pip install opencv-python mediapipe` để dùng webcam thật (hoặc chạy `--demo`)."
    if cv2_import_ok and has_mp:
        try:
            import mediapipe as mp  # type: ignore

            if hasattr(mp, "solutions") and hasattr(mp.solutions, "face_mesh"):
                mp_detail = f"cv2 OK | mediapipe {getattr(mp, '__version__', '?')} (legacy FaceMesh)"
                mp_status = "PASS"
                mp_hint = ""
            else:
                task_model = resolve_face_landmarker_model_path()
                if task_model is not None:
                    mp_detail = f"cv2 OK | mediapipe Tasks FaceLandmarker VIDEO ({task_model.name})"
                    mp_status = "PASS"
                    mp_hint = ""
                else:
                    mp_detail = f"cv2 OK | mediapipe {getattr(mp, '__version__', '?')} (Tasks API — thiếu face_landmarker.task)"
                    mp_status = "WARN"
                    mp_hint = "Tải `face_landmarker.task` vào `models/face_landmarker.task` hoặc đặt SENSE_FACE_LANDMARKER_MODEL."
        except Exception as exc:
            mp_detail = f"Lỗi import mediapipe: {exc}"
            mp_status = "FAIL"
    elif has_cv2_spec and not cv2_import_ok:
        mp_detail = f"cv2 lỗi DLL/import ({cv2_err}) | mediapipe={'OK' if has_mp else 'THIẾU'}"
        mp_status = "FAIL"
        mp_hint = "Cài lại `opencv-python` hoặc Visual C++ Redistributable trên Windows."
    else:
        mp_detail = f"cv2={'OK' if cv2_import_ok else 'THIẾU'} | mediapipe={'OK' if has_mp else 'THIẾU'}"
    checks.append(DoctorCheckItem(name="Vision (OpenCV / MediaPipe)", status=mp_status, detail=mp_detail, hint=mp_hint))

    # 6. Thăm dò Webcam thật (đọc thử 1 frame trong try/finally, chống dương tính giả Privacy/Zoom)
    if probe_hardware and cv2_import_ok:
        cap = None
        try:
            import cv2  # type: ignore

            if IS_WINDOWS and getattr(cv2, "CAP_DSHOW", None) is not None:
                cap = cv2.VideoCapture(prof.camera_index, cv2.CAP_DSHOW)
                if not cap.isOpened():
                    cap.release()
                    cap = cv2.VideoCapture(prof.camera_index)
            else:
                cap = cv2.VideoCapture(prof.camera_index)
            opened = bool(cap.isOpened())
            frame_ok = False
            w_cam = 0
            h_cam = 0
            if opened:
                w_cam = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
                h_cam = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
                ok_f, frm = cap.read()
                frame_ok = bool(ok_f and frm is not None)
                if frame_ok and hasattr(frm, "shape") and len(frm.shape) >= 2:
                    h_cam, w_cam = int(frm.shape[0]), int(frm.shape[1])
            if opened and frame_ok:
                checks.append(
                    DoctorCheckItem(
                        name=f"Webcam (index={prof.camera_index})",
                        status="PASS",
                        detail=f"Mở & đọc frame thành công ({w_cam}x{h_cam})",
                    )
                )
            elif opened and not frame_ok:
                checks.append(
                    DoctorCheckItem(
                        name=f"Webcam (index={prof.camera_index})",
                        status="WARN",
                        detail=f"Mở được camera index={prof.camera_index} nhưng không đọc được frame (có thể đang bị ứng dụng khác/Windows Privacy khóa)",
                        hint="Đóng Zoom/Teams hoặc bật quyền Camera trong Windows Settings -> Privacy -> Camera.",
                    )
                )
            else:
                checks.append(
                    DoctorCheckItem(
                        name=f"Webcam (index={prof.camera_index})",
                        status="WARN",
                        detail=f"Không mở được camera index={prof.camera_index}",
                        hint="Kiểm tra dây USB, quyền Camera Privacy hoặc thử `--camera 1`.",
                    )
                )
        except Exception as exc:
            checks.append(DoctorCheckItem(name="Webcam", status="WARN", detail=f"Lỗi dò webcam: {exc}"))
        finally:
            if cap is not None:
                try:
                    cap.release()
                except Exception:
                    pass

    # 7. Offline Vietnamese ASR & Micro
    has_sd = _has_module("sounddevice")
    has_pa = _has_module("pyaudio")
    has_vosk = _has_module("vosk")
    has_fw = _has_module("faster_whisper")
    has_sr = _has_module("speech_recognition")
    vosk_dir = resolve_vosk_model_path(prof.voice.vosk_model_path)

    asr_ready = (has_vosk and vosk_dir is not None and (has_sd or has_pa)) or (has_fw and (has_sd or has_pa))
    asr_detail = (
        f"audio(sd={'OK' if has_sd else '-'}, pa={'OK' if has_pa else '-'}) | "
        f"vosk={'OK' if has_vosk else '-'} (model={'OK' if vosk_dir else 'thiếu'}) | "
        f"faster-whisper={'OK' if has_fw else '-'} | google_sr={'OK' if has_sr else '-'}"
    )
    checks.append(
        DoctorCheckItem(
            name="Giọng nói Offline Tiếng Việt (ASR)",
            status="PASS" if asr_ready else "WARN",
            detail=asr_detail,
            hint="" if asr_ready else "Cài `sounddevice` + (`vosk` + model tiếng Việt hoặc `faster-whisper`) để nhận giọng nói offline.",
        )
    )

    if probe_hardware and has_sd:
        try:
            import sounddevice as sd  # type: ignore

            default_in = sd.query_devices(kind="input")
            mic_name = default_in.get("name", "unknown") if isinstance(default_in, dict) else str(default_in)
            checks.append(DoctorCheckItem(name="Micro mặc định", status="PASS", detail=f"Sẵn sàng: {mic_name}"))
        except Exception as exc:
            checks.append(
                DoctorCheckItem(
                    name="Micro mặc định",
                    status="WARN",
                    detail=f"Không dò được micro đầu vào: {exc}",
                    hint="Kiểm tra cài đặt Microphone Privacy của Windows.",
                )
            )

    # 8. Trợ năng Windows v5.0: MSAA Target Snapping & System Tray / Microphones
    if IS_WINDOWS:
        try:
            oleacc_ok = hasattr(ctypes.windll.oleacc, "AccessibleObjectFromPoint")
        except Exception:
            oleacc_ok = False
        checks.append(
            DoctorCheckItem(
                name="Hút mục tiêu MSAA (Target Snap)",
                status="PASS" if oleacc_ok else "WARN",
                detail="oleacc.AccessibleObjectFromPoint sẵn sàng" if oleacc_ok else "Không nạp được oleacc.dll",
            )
        )
        try:
            tray_ok = hasattr(ctypes.windll.shell32, "Shell_NotifyIconW")
        except Exception:
            tray_ok = False
        try:
            from .device_manager import list_microphones

            mic_count = max(0, len(list_microphones()) - 1)
        except Exception:
            mic_count = 0
        checks.append(
            DoctorCheckItem(
                name="Khay hệ thống & Micro (winmm)",
                status="PASS" if tray_ok else "WARN",
                detail=f"Shell_NotifyIconW={'OK' if tray_ok else 'thiếu'} | Phát hiện {mic_count} micro phần cứng",
            )
        )

    # 9. Model AI ngoại tuyến & Icon thương hiệu
    try:
        from .config import resolve_app_icon_path
        from .model_manager import get_model_statuses, models_dir

        icon_ok = resolve_app_icon_path() is not None
        m_statuses = get_model_statuses()
        m_summary = " | ".join(
            f"{st.spec.model_id}={'OK' if st.installed else 'thiếu'}" for st in m_statuses
        )
        checks.append(
            DoctorCheckItem(
                name="Tài nguyên Icon & Model AI offline",
                status="PASS" if icon_ok else "WARN",
                detail=f"icon={'OK' if icon_ok else 'thiếu'} | dir={models_dir()} | {m_summary}",
                hint="" if all(st.installed for st in m_statuses) else "Tải model bằng: python -m sense --download-model face_landmarker (hoặc vosk_vn_small).",
            )
        )
    except Exception:
        pass

    # 10. Quyền ghi Profile
    u_dir = user_profiles_dir()
    u_ok = _probe_profile_writable(u_dir)
    d_path = default_profile_path()
    checks.append(
        DoctorCheckItem(
            name="Lưu trữ Profile",
            status="PASS" if u_ok else "WARN",
            detail=f"Thư mục user: {u_dir} ({'ghi OK' if u_ok else 'không ghi được'}) | Mặc định: {d_path.exists()}",
        )
    )

    return checks


def format_doctor_report(checks: List[DoctorCheckItem]) -> str:
    """Định dạng kết quả `--doctor` thành báo cáo dễ đọc cho terminal / hỗ trợ kỹ thuật."""
    lines = ["=== SENSE SYSTEM DOCTOR — KIỂM TRA MÔI TRƯỜNG ===", ""]
    n_pass = sum(1 for c in checks if c.status == "PASS")
    n_warn = sum(1 for c in checks if c.status == "WARN")
    n_fail = sum(1 for c in checks if c.status == "FAIL")

    for c in checks:
        icon = {"PASS": "[OK]  ", "WARN": "[WARN]", "FAIL": "[FAIL]"}.get(c.status, "[INFO]")
        lines.append(f"{icon} {c.name}: {c.detail}")
        if c.hint:
            lines.append(f"       -> Gợi ý: {c.hint}")

    lines.append("")
    lines.append(f"Tổng kết: {n_pass} PASS | {n_warn} WARN | {n_fail} FAIL")
    return "\n".join(lines)


def doctor_summary_dict(checks: List[DoctorCheckItem]) -> Dict[str, Any]:
    return {
        "passed": sum(1 for c in checks if c.status == "PASS"),
        "warnings": sum(1 for c in checks if c.status == "WARN"),
        "failures": sum(1 for c in checks if c.status == "FAIL"),
        "checks": [
            {"name": c.name, "status": c.status, "detail": c.detail, "hint": c.hint}
            for c in checks
        ],
    }
