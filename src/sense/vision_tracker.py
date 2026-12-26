"""Theo dõi khuôn mặt & mắt từ Webcam (MediaPipe FaceMesh + Tasks FaceLandmarker Adapter + 6-DOF + Iris-Fine).

Cải tiến Wave 2:
- Adapter tự động cho MediaPipe Tasks API (`FaceLandmarker`) trên Python 3.12+/3.13+ (`mediapipe>=0.10.30`),
  fallback liền mạch sang `mp.solutions.face_mesh` ở bản cũ.
- Trích xuất miễn phí độ lệch mống mắt (`iris_offset_x/y`) từ landmarks 468..477 (chi phí suy luận = 0).
- Tự động kết nối lại webcam (auto-reconnect exponential backoff) khi cáp USB lỏng / `webcam-no-frame`.
- Tối ưu CPU: `rgb.flags.writeable = False`, FPS pacing (`target_fps`), đo FPS thực tế, hỗ trợ `mirror_camera`,
  chống rò rỉ handle khi gọi `start()` lại hoặc `close()` timeout.
"""

from __future__ import annotations

import math
import os
from pathlib import Path
import sys
import threading
import time
from dataclasses import dataclass
from typing import Any, Optional, Sequence, Tuple

from .gestures import compute_ear, compute_mar
from .head_pose import HeadPoseEstimator6DOF

# Chỉ số 6 điểm mắt giải phẫu của MediaPipe FaceMesh/FaceLandmarker trên ảnh webcam chưa mirror:
USER_LEFT_EYE_IDX = (362, 385, 387, 263, 373, 380)
USER_RIGHT_EYE_IDX = (33, 160, 158, 133, 153, 144)
LEFT_EYE_IDX = USER_LEFT_EYE_IDX
RIGHT_EYE_IDX = USER_RIGHT_EYE_IDX
MOUTH_IDX = (61, 291, 13, 14)
NOSE_TIP_IDX = 1

# Tâm & viền mống mắt khi refine_landmarks=True (478 landmarks)
USER_LEFT_IRIS_IDX = (473, 474, 475, 476, 477)
USER_RIGHT_IRIS_IDX = (468, 469, 470, 471, 472)


@dataclass
class FaceTelemetry:
    timestamp: float
    head_x: float
    head_y: float
    left_ear: float
    right_ear: float
    mouth_mar: float
    face_detected: bool
    source: str
    # Dữ liệu tư thế đầu 6-DOF
    yaw_deg: Optional[float] = None
    pitch_deg: Optional[float] = None
    roll_deg: Optional[float] = None
    tx_mm: float = 0.0
    ty_mm: float = 0.0
    tz_mm: float = 0.0
    pose_valid: bool = False
    pose_solver: str = "none"
    reprojection_error_px: float = 0.0
    # Wave 2/3: Độ lệch mống mắt chuẩn hóa [-1..1] + Chất lượng & Điểm tín hiệu (0-100) + FPS
    iris_offset_x: Optional[float] = None
    iris_offset_y: Optional[float] = None
    fps: float = 0.0
    tracking_quality: str = "ok"
    quality_score: int = 100
    quality_hint: str = ""


def _compute_iris_offsets(
    landmarks: Sequence[Any],
    left_pts_px: Sequence[Tuple[float, float]],
    right_pts_px: Sequence[Tuple[float, float]],
    w: float,
    h: float,
    left_ear: float,
    right_ear: float,
    mirrored: bool = False,
) -> Tuple[Optional[float], Optional[float]]:
    """Trích xuất độ lệch mống mắt chuẩn hóa [-1..1] từ 10 mốc mống mắt (468..477), đóng cổng khi chớp mắt."""
    if len(landmarks) < 478 or min(left_ear, right_ear) < 0.19:
        return None, None

    l_iris_ids = USER_RIGHT_IRIS_IDX if mirrored else USER_LEFT_IRIS_IDX
    r_iris_ids = USER_LEFT_IRIS_IDX if mirrored else USER_RIGHT_IRIS_IDX

    def _eye_ratio(
        eye_px: Sequence[Tuple[float, float]],
        iris_ids: Tuple[int, ...],
    ) -> Optional[Tuple[float, float]]:
        p0, p3 = eye_px[0], eye_px[3]
        cx_eye = 0.5 * (p0[0] + p3[0])
        cy_eye = 0.25 * (eye_px[1][1] + eye_px[2][1] + eye_px[4][1] + eye_px[5][1])
        ex, ey = p3[0] - p0[0], p3[1] - p0[1]
        eye_w = math.hypot(ex, ey)
        eye_h = max(
            1.0,
            0.5 * (
                math.hypot(eye_px[1][0] - eye_px[5][0], eye_px[1][1] - eye_px[5][1])
                + math.hypot(eye_px[2][0] - eye_px[4][0], eye_px[2][1] - eye_px[4][1])
            ),
        )
        if eye_w < 8.0:
            return None
        ix = float(landmarks[iris_ids[0]].x) * w
        iy = float(landmarks[iris_ids[0]].y) * h
        if not (math.isfinite(ix) and math.isfinite(iy)):
            return None
        dx_raw, dy_raw = ix - cx_eye, iy - cy_eye
        if abs(dx_raw) > eye_w * 0.8 or abs(dy_raw) > eye_w * 0.8:
            return None
        # Chiếu lên trục 2 khóe mắt chuẩn hóa -> bất biến với góc nghiêng đầu (head roll)
        ux, uy = ex / eye_w, ey / eye_w
        # Đảm bảo trục ngang hướng từ trái sang phải ảnh (+X) và trục dọc hướng xuống dưới ảnh (+Y)
        if ux < 0.0:
            ux, uy = -ux, -uy
        vx, vy = -uy, ux
        local_x = dx_raw * ux + dy_raw * uy
        local_y = dx_raw * vx + dy_raw * vy
        ox = max(-1.0, min(1.0, local_x / (0.30 * eye_w)))
        oy = max(-1.0, min(1.0, local_y / max(3.0, 0.45 * eye_h)))
        return ox, oy

    r_l = _eye_ratio(left_pts_px, l_iris_ids)
    r_r = _eye_ratio(right_pts_px, r_iris_ids)
    if r_l is None and r_r is None:
        return None, None
    if r_l is not None and r_r is not None:
        ox = 0.5 * (r_l[0] + r_r[0])
        oy = 0.5 * (r_l[1] + r_r[1])
    else:
        ox, oy = r_l if r_l is not None else r_r  # type: ignore[misc]
    # Trên ảnh webcam chưa lật gương, liếc sang phải màn hình dịch mống mắt sang trái ảnh (-ox)
    if not mirrored:
        ox = -ox
    return round(ox, 4), round(oy, 4)


def extract_telemetry_from_landmarks(
    landmarks: Sequence[Any],
    frame_width: int,
    frame_height: int,
    timestamp: float,
    pose_estimator: HeadPoseEstimator6DOF,
    source: str = "mediapipe-webcam",
    mirror_camera: bool = False,
    fps: float = 0.0,
) -> FaceTelemetry:
    """Trích xuất FaceTelemetry chuẩn pixel (khử lệch 16:9, đúng mắt giải phẫu, kèm Iris-Fine & chất lượng)."""
    w = max(1.0, float(frame_width))
    h = max(1.0, float(frame_height))

    left_idx = USER_RIGHT_EYE_IDX if mirror_camera else USER_LEFT_EYE_IDX
    right_idx = USER_LEFT_EYE_IDX if mirror_camera else USER_RIGHT_EYE_IDX

    left_pts_px = [(float(landmarks[i].x) * w, float(landmarks[i].y) * h) for i in left_idx]
    right_pts_px = [(float(landmarks[i].x) * w, float(landmarks[i].y) * h) for i in right_idx]
    mouth_pts_px = [(float(landmarks[i].x) * w, float(landmarks[i].y) * h) for i in MOUTH_IDX]
    nose = landmarks[NOSE_TIP_IDX]

    left_ear = compute_ear(left_pts_px)
    right_ear = compute_ear(right_pts_px)
    mouth_mar = compute_mar(mouth_pts_px)
    pose = pose_estimator.estimate_from_mediapipe_landmarks(
        landmarks, int(w), int(h), mouth_mar=mouth_mar
    )
    iris_x, iris_y = _compute_iris_offsets(
        landmarks, left_pts_px, right_pts_px, w, h, left_ear, right_ear, mirrored=mirror_camera
    )

    # Tính điểm chất lượng tín hiệu trực tiếp (0–100) từ độ chính xác PnP, khoảng cách ngồi & rõ mắt
    eye_dist_px = max(
        10.0,
        math.hypot(
            (float(landmarks[263].x) - float(landmarks[33].x)) * w,
            (float(landmarks[263].y) - float(landmarks[33].y)) * h,
        ),
    )
    quality = "ok"
    hints: list[str] = []
    score = 100
    if not pose.valid:
        quality = "fallback-2d"
        score -= 45
        hints.append("mất 6-DOF (dùng 2D)")
    else:
        reproj_norm = pose.reprojection_error_px / eye_dist_px
        if reproj_norm > 0.10:
            score -= min(35, int((reproj_norm - 0.10) * 280))
            if reproj_norm > 0.14:
                quality = "noisy-pose"
                hints.append("nhiễu landmark/lóa kính")
        if pose.tz_mm < 320.0:
            quality = "too-close"
            score -= 22
            hints.append("ngồi quá gần camera")
        elif pose.tz_mm > 980.0:
            quality = "too-far"
            score -= 22
            hints.append("ngồi hơi xa camera")
        elif pose.reprojection_error_px > 14.0 and quality == "ok":
            quality = "noisy-pose"
            hints.append("nhiễu tư thế")
    if min(left_ear, right_ear) < 0.08 and max(left_ear, right_ear) < 0.12:
        score -= 10
    quality_score = max(0, min(100, int(score)))
    quality_hint = ", ".join(hints) if hints else "Tín hiệu tốt"

    return FaceTelemetry(
        timestamp=float(timestamp),
        head_x=float(nose.x),
        head_y=float(nose.y),
        left_ear=left_ear,
        right_ear=right_ear,
        mouth_mar=mouth_mar,
        face_detected=True,
        source=source,
        yaw_deg=pose.yaw_deg if pose.valid else None,
        pitch_deg=pose.pitch_deg if pose.valid else None,
        roll_deg=pose.roll_deg if pose.valid else None,
        tx_mm=pose.tx_mm if pose.valid else 0.0,
        ty_mm=pose.ty_mm if pose.valid else 0.0,
        tz_mm=pose.tz_mm if pose.valid else 0.0,
        pose_valid=pose.valid,
        pose_solver=pose.solver,
        reprojection_error_px=pose.reprojection_error_px if pose.valid else 0.0,
        iris_offset_x=iris_x,
        iris_offset_y=iris_y,
        fps=round(float(fps), 1),
        tracking_quality=quality,
        quality_score=quality_score,
        quality_hint=quality_hint,
    )


def resolve_face_landmarker_model_path(explicit_path: str = "") -> Optional[Path]:
    """Tìm file model `face_landmarker.task` cho MediaPipe Tasks API (>=0.10.30)."""
    candidates = []
    if explicit_path:
        candidates.append(Path(explicit_path))
    env_p = os.environ.get("SENSE_FACE_LANDMARKER_MODEL", "").strip()
    if env_p:
        candidates.append(Path(env_p))
    root = Path(__file__).resolve().parents[2]
    candidates.extend(
        [
            root / "models" / "face_landmarker.task",
            Path.cwd() / "models" / "face_landmarker.task",
            Path.home() / ".sense" / "models" / "face_landmarker.task",
        ]
    )
    try:
        from .model_manager import models_dir

        candidates.append(models_dir() / "face_landmarker.task")
    except Exception:
        pass
    for p in candidates:
        if p.is_file():
            return p
    return None


class BaseVisionTracker:
    def start(self) -> None:
        raise NotImplementedError

    def read(self) -> FaceTelemetry:
        raise NotImplementedError

    def close(self) -> None:
        raise NotImplementedError


class SyntheticDemoTracker(BaseVisionTracker):
    """Bộ phát dữ liệu khuôn mặt giả lập mượt mà (6-DOF + 2D + nháy mắt định kỳ) để test không cần webcam."""

    def __init__(self) -> None:
        self._t0 = time.perf_counter()

    def start(self) -> None:
        self._t0 = time.perf_counter()

    def read(self) -> FaceTelemetry:
        now = time.perf_counter()
        t = now - self._t0
        yaw_deg = 16.0 * math.sin(t * 0.75)
        pitch_deg = 11.0 * math.sin(t * 1.5)
        roll_deg = 3.5 * math.sin(t * 0.5)
        tx_mm = 35.0 * math.sin(t * 0.35)
        ty_mm = 12.0 * math.cos(t * 0.4)
        tz_mm = 600.0 + 25.0 * math.sin(t * 0.3)

        head_x = 0.5 - 0.11 * math.sin(t * 0.75)
        head_y = 0.49 + 0.08 * math.sin(t * 1.5)

        phase = t % 5.0
        left_ear = 0.14 if 4.75 <= phase <= 4.92 else 0.31
        right_ear = 0.31
        return FaceTelemetry(
            timestamp=now,
            head_x=head_x,
            head_y=head_y,
            left_ear=left_ear,
            right_ear=right_ear,
            mouth_mar=0.08,
            face_detected=True,
            source="synthetic-demo",
            yaw_deg=yaw_deg,
            pitch_deg=pitch_deg,
            roll_deg=roll_deg,
            tx_mm=tx_mm,
            ty_mm=ty_mm,
            tz_mm=tz_mm,
            pose_valid=True,
            pose_solver="synthetic-6dof",
            reprojection_error_px=0.0,
            iris_offset_x=0.0,
            iris_offset_y=0.0,
            fps=30.0,
            tracking_quality="ok",
        )

    def close(self) -> None:
        return None


class WebcamFaceTracker(BaseVisionTracker):
    """Theo dõi khuôn mặt thật bằng OpenCV + MediaPipe (Legacy FaceMesh hoặc Tasks FaceLandmarker) trên background thread."""

    def __init__(
        self,
        camera_index: int = 0,
        frame_width: int = 640,
        frame_height: int = 480,
        threaded: bool = True,
        mirror_camera: bool = False,
        target_fps: float = 35.0,
        landmarker_model_path: str = "",
        auto_reconnect: bool = True,
    ) -> None:
        self.camera_index = int(camera_index)
        self.frame_width = max(320, int(frame_width))
        self.frame_height = max(240, int(frame_height))
        self.threaded = bool(threaded)
        self.mirror_camera = bool(mirror_camera)
        self.target_fps = max(10.0, min(120.0, float(target_fps)))
        self.landmarker_model_path = str(landmarker_model_path or "")
        self.auto_reconnect = bool(auto_reconnect)

        self._cap: Any = None
        self._face_mesh: Any = None
        self._landmarker: Any = None
        self._mp_mode: str = "none"  # "solutions" | "tasks"
        self._cv2: Any = None
        self._mp: Any = None
        self._pose_estimator = HeadPoseEstimator6DOF(prefer_cv2=True)

        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._latest: Optional[FaceTelemetry] = None
        self._last_capture_ts: Optional[float] = None
        self._fps_ema: float = 0.0
        self._consecutive_no_frames: int = 0
        self._reconnect_backoff: float = 0.5
        self._tasks_use_video_mode: bool = False
        self._last_tasks_ts_ms: int = 0

    def _open_camera(self, cv2: Any) -> Any:
        # Trên Windows ưu tiên DirectShow (CAP_DSHOW) để mở camera <1s & tôn trọng BUFFERSIZE; fallback mặc định/MSMF
        cap = None
        if sys.platform == "win32":
            dshow = getattr(cv2, "CAP_DSHOW", None)
            if dshow is not None:
                try:
                    c = cv2.VideoCapture(self.camera_index, dshow)
                    if c.isOpened():
                        cap = c
                    else:
                        c.release()
                except Exception:
                    cap = None
        if cap is None:
            cap = cv2.VideoCapture(self.camera_index)
        if not cap.isOpened():
            try:
                cap.release()
            except Exception:
                pass
            return None
        try:
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.frame_width)
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.frame_height)
        except Exception:
            pass
        return cap

    def _init_mediapipe_detector(self, mp: Any) -> None:
        """Tự chọn MediaPipe legacy FaceMesh hoặc Tasks FaceLandmarker (ưu tiên VIDEO mode giúp giảm 2–3x CPU)."""
        solutions = getattr(mp, "solutions", None)
        face_mesh_mod = getattr(solutions, "face_mesh", None) if solutions is not None else None
        if face_mesh_mod is not None:
            self._face_mesh = face_mesh_mod.FaceMesh(
                max_num_faces=1,
                refine_landmarks=True,
                min_detection_confidence=0.55,
                min_tracking_confidence=0.55,
            )
            self._landmarker = None
            self._mp_mode = "solutions"
            self._tasks_use_video_mode = False
            return

        # MediaPipe >= 0.10.30 (Tasks API)
        tasks_mod = getattr(mp, "tasks", None)
        vision_mod = getattr(tasks_mod, "vision", None) if tasks_mod is not None else None
        base_opts_mod = getattr(tasks_mod, "BaseOptions", None) if tasks_mod is not None else None
        if vision_mod is None or base_opts_mod is None:
            try:
                if vision_mod is None:
                    from mediapipe.tasks.python import vision as vision_mod  # type: ignore
                if base_opts_mod is None:
                    try:
                        from mediapipe.tasks.python import BaseOptions as base_opts_mod  # type: ignore
                    except Exception:
                        from mediapipe.tasks.python.core import base_options as base_opts_mod  # type: ignore
            except Exception as exc:
                raise RuntimeError(
                    "Bản mediapipe hiện tại không có `mp.solutions.face_mesh` lẫn `mediapipe.tasks.vision`. "
                    "Hãy cài lại mediapipe tương thích hoặc chạy chế độ thử nghiệm: python -m sense --demo"
                ) from exc

        model_path = resolve_face_landmarker_model_path(self.landmarker_model_path)
        if model_path is None:
            raise RuntimeError(
                "MediaPipe phiên bản mới đã bỏ `mp.solutions.face_mesh` và cần tệp model `face_landmarker.task`. "
                "Hãy tải `face_landmarker.task` vào thư mục `models/face_landmarker.task` "
                "(hoặc đặt biến môi trường SENSE_FACE_LANDMARKER_MODEL)."
            )

        base_options_cls = (
            base_opts_mod
            if callable(base_opts_mod)
            else getattr(base_opts_mod, "BaseOptions", None)
        )
        running_mode_enum = getattr(vision_mod, "RunningMode", None)
        video_mode = getattr(running_mode_enum, "VIDEO", None) if running_mode_enum is not None else None
        opt_kwargs: dict[str, Any] = {
            "base_options": base_options_cls(model_asset_path=str(model_path)),
            "num_faces": 1,
            "min_face_detection_confidence": 0.55,
            "min_face_presence_confidence": 0.55,
            "min_tracking_confidence": 0.55,
        }
        if video_mode is not None:
            opt_kwargs["running_mode"] = video_mode

        try:
            options = vision_mod.FaceLandmarkerOptions(**opt_kwargs)
            self._landmarker = vision_mod.FaceLandmarker.create_from_options(options)
            self._tasks_use_video_mode = bool(video_mode is not None and hasattr(self._landmarker, "detect_for_video"))
        except TypeError:
            # Fallback tương thích mock/stub chỉ nhận tham số cơ bản không có running_mode
            opt_kwargs.pop("running_mode", None)
            options = vision_mod.FaceLandmarkerOptions(**opt_kwargs)
            self._landmarker = vision_mod.FaceLandmarker.create_from_options(options)
            self._tasks_use_video_mode = False
        self._face_mesh = None
        self._mp_mode = "tasks"
        self._last_tasks_ts_ms = 0

    def start(self) -> None:
        # Chống rò rỉ luồng/handle nếu start() được gọi lại
        if self._thread is not None or self._cap is not None:
            self.close()
        if self._thread is not None and self._thread.is_alive():
            raise RuntimeError("Luồng webcam cũ chưa dừng hẳn; hãy thử lại sau giây lát.")

        try:
            import cv2  # type: ignore
            import mediapipe as mp  # type: ignore
        except ImportError as exc:
            raise RuntimeError(
                "Chưa cài opencv-python hoặc mediapipe. Chạy: pip install -r requirements.txt "
                "hoặc chạy chế độ thử nghiệm: python -m sense --demo"
            ) from exc

        self._cv2 = cv2
        self._mp = mp
        cap = self._open_camera(cv2)
        if cap is None:
            raise RuntimeError(f"Không mở được webcam index={self.camera_index}.")

        try:
            self._init_mediapipe_detector(mp)
        except Exception:
            try:
                cap.release()
            except Exception:
                pass
            raise

        self._cap = cap
        self._pose_estimator = HeadPoseEstimator6DOF(prefer_cv2=True)
        self._last_capture_ts = None
        self._fps_ema = 0.0
        self._consecutive_no_frames = 0
        self._consecutive_mp_errors = 0
        self._reconnect_backoff = 0.5
        self._latest = FaceTelemetry(
            time.perf_counter(), 0.5, 0.5, 0.3, 0.3, 0.1, False, "webcam-starting", tracking_quality="starting"
        )

        if self.threaded:
            session_stop = threading.Event()
            self._stop_event = session_stop
            self._thread = threading.Thread(
                target=self._capture_loop, args=(session_stop,), daemon=True, name="sense-webcam"
            )
            self._thread.start()

    def _detect_landmarks(self, rgb: Any, timestamp: float = 0.0) -> Optional[Sequence[Any]]:
        if self._mp_mode == "solutions" and self._face_mesh is not None:
            # Chỉ đặt read-only cho nhánh legacy mp.solutions (tránh ValueError ở pybind11 Tasks API)
            try:
                rgb.flags.writeable = False
            except Exception:
                pass
            res = self._face_mesh.process(rgb)
            if not getattr(res, "multi_face_landmarks", None):
                return None
            return res.multi_face_landmarks[0].landmark

        if self._mp_mode == "tasks" and self._landmarker is not None and self._mp is not None:
            mp_img = self._mp.Image(image_format=self._mp.ImageFormat.SRGB, data=rgb)
            if self._tasks_use_video_mode and hasattr(self._landmarker, "detect_for_video"):
                ts_ms = int(round((timestamp if timestamp > 0.0 else time.perf_counter()) * 1000.0))
                if ts_ms <= self._last_tasks_ts_ms:
                    ts_ms = self._last_tasks_ts_ms + 1
                self._last_tasks_ts_ms = ts_ms
                res = self._landmarker.detect_for_video(mp_img, ts_ms)
            else:
                res = self._landmarker.detect(mp_img)
            face_list = getattr(res, "face_landmarks", None)
            if not face_list:
                return None
            return face_list[0]

        return None

    def _close_mediapipe_detector(self) -> None:
        if self._face_mesh is not None:
            try:
                self._face_mesh.close()
            except Exception:
                pass
            self._face_mesh = None
        if self._landmarker is not None:
            try:
                self._landmarker.close()
            except Exception:
                pass
            self._landmarker = None
        self._last_tasks_ts_ms = 0

    def _attempt_reconnect(self, *, reinit_detector: bool = False, stop_event: Optional[threading.Event] = None) -> bool:
        ev = stop_event if stop_event is not None else self._stop_event
        if not self.auto_reconnect or self._cv2 is None or ev.is_set():
            return False
        if self._cap is not None:
            try:
                self._cap.release()
            except Exception:
                pass
            self._cap = None
        if reinit_detector or (self._face_mesh is None and self._landmarker is None):
            self._close_mediapipe_detector()
        wait = self._reconnect_backoff
        self._reconnect_backoff = min(4.0, self._reconnect_backoff * 1.6)
        ev.wait(timeout=wait)
        if ev.is_set():
            return False
        new_cap = self._open_camera(self._cv2)
        if new_cap is not None:
            if (reinit_detector or (self._face_mesh is None and self._landmarker is None)) and self._mp is not None:
                try:
                    self._init_mediapipe_detector(self._mp)
                except Exception:
                    try:
                        new_cap.release()
                    except Exception:
                        pass
                    return False
            self._cap = new_cap
            self._consecutive_no_frames = 0
            self._consecutive_mp_errors = 0
            self._reconnect_backoff = 0.5
            self._pose_estimator.reset()
            return True
        return False

    def _capture_once(self) -> FaceTelemetry:
        if self._cap is None or self._cv2 is None or (self._face_mesh is None and self._landmarker is None):
            self._consecutive_no_frames += 1
            return FaceTelemetry(
                time.perf_counter(), 0.5, 0.5, 0.3, 0.3, 0.1, False, "webcam-offline", tracking_quality="offline"
            )

        ok, frame = self._cap.read()
        now = time.perf_counter()
        if not ok or frame is None:
            self._consecutive_no_frames += 1
            return FaceTelemetry(
                now, 0.5, 0.5, 0.3, 0.3, 0.1, False, "webcam-no-frame", tracking_quality="no-frame"
            )

        self._consecutive_no_frames = 0
        self._reconnect_backoff = 0.5
        if self._last_capture_ts is not None and now > self._last_capture_ts:
            inst_fps = min(120.0, 1.0 / max(1e-4, now - self._last_capture_ts))
            self._fps_ema = inst_fps if self._fps_ema <= 0.0 else 0.85 * self._fps_ema + 0.15 * inst_fps
        self._last_capture_ts = now

        if self.mirror_camera:
            frame = self._cv2.flip(frame, 1)

        frame_h, frame_w = frame.shape[:2]
        rgb = self._cv2.cvtColor(frame, self._cv2.COLOR_BGR2RGB)

        lms = self._detect_landmarks(rgb, timestamp=now)
        if not lms:
            self._pose_estimator.reset()
            return FaceTelemetry(
                now, 0.5, 0.5, 0.3, 0.3, 0.1, False, "webcam-no-face", fps=round(self._fps_ema, 1), tracking_quality="no-face", quality_score=0, quality_hint="Không thấy khuôn mặt"
            )

        src_name = "mediapipe-tasks" if self._mp_mode == "tasks" else "mediapipe-webcam"
        # Khi mirror_camera=True ta đã cv2.flip(frame, 1) để đưa webcam ảo bị lật về ảnh chuẩn không lật,
        # nên truyền mirror_camera=False vào extract_telemetry_from_landmarks để không bị đảo ngược mắt & iris lần 2.
        return extract_telemetry_from_landmarks(
            landmarks=lms,
            frame_width=frame_w,
            frame_height=frame_h,
            timestamp=now,
            pose_estimator=self._pose_estimator,
            source=src_name,
            mirror_camera=False,
            fps=self._fps_ema,
        )

    def _release_native_resources(self) -> None:
        self._pose_estimator.reset()
        self._close_mediapipe_detector()
        if self._cap is not None:
            try:
                self._cap.release()
            except Exception:
                pass
            self._cap = None

    def _capture_loop(self, stop_event: Optional[threading.Event] = None) -> None:
        ev = stop_event if stop_event is not None else self._stop_event
        min_period = 1.0 / self.target_fps
        try:
            while not ev.is_set():
                t_start = time.perf_counter()
                had_mp_err = False
                try:
                    tel = self._capture_once()
                    if tel.face_detected or tel.source == "webcam-no-face":
                        self._consecutive_mp_errors = 0
                except Exception as exc:
                    had_mp_err = True
                    self._consecutive_mp_errors = getattr(self, "_consecutive_mp_errors", 0) + 1
                    tel = FaceTelemetry(
                        time.perf_counter(), 0.5, 0.5, 0.3, 0.3, 0.1, False, f"webcam-err:{exc}", tracking_quality="error"
                    )
                    self._consecutive_no_frames += 1
                    ev.wait(timeout=0.05)

                with self._lock:
                    self._latest = tel

                reinit_needed = had_mp_err or tel.source.startswith("webcam-err:") or tel.source == "webcam-offline"
                needs_reconnect = (
                    (had_mp_err and getattr(self, "_consecutive_mp_errors", 0) >= 5)
                    or (tel.source == "webcam-offline" and self.auto_reconnect and self._cv2 is not None)
                    or (tel.source == "webcam-no-frame" and self._consecutive_no_frames >= 15)
                )
                if needs_reconnect:
                    with self._lock:
                        self._latest = FaceTelemetry(
                            time.perf_counter(), 0.5, 0.5, 0.3, 0.3, 0.1, False, "webcam-reconnecting", tracking_quality="reconnecting", quality_score=0
                        )
                    reconnected = self._attempt_reconnect(reinit_detector=reinit_needed, stop_event=ev)
                    if not reconnected:
                        self._consecutive_no_frames = max(self._consecutive_no_frames, 15)
                    continue

                if not tel.face_detected and tel.source == "webcam-no-frame":
                    ev.wait(timeout=0.025)
                    continue

                # Điều tiết FPS để không đốt 100% CPU trên webcam 60/120 FPS
                spent = time.perf_counter() - t_start
                sleep_sec = min_period - spent
                if sleep_sec > 0.002:
                    ev.wait(timeout=sleep_sec)
        finally:
            self._release_native_resources()

    def read(self) -> FaceTelemetry:
        if not self.threaded:
            return self._capture_once()
        with self._lock:
            if self._latest is not None:
                return self._latest
        return FaceTelemetry(time.perf_counter(), 0.5, 0.5, 0.3, 0.3, 0.1, False, "webcam-offline", tracking_quality="offline")

    def close(self) -> None:
        self._stop_event.set()
        th = self._thread
        if th is not None and th.is_alive() and threading.current_thread() is not th:
            th.join(timeout=1.5)
        if th is None or not th.is_alive():
            self._thread = None
            self._release_native_resources()
        with self._lock:
            self._latest = None
        self._last_capture_ts = None
        self._consecutive_no_frames = 0
        self._consecutive_mp_errors = 0


def create_tracker(
    demo_mode: bool,
    camera_index: int = 0,
    mirror_camera: bool = False,
    target_fps: float = 35.0,
) -> BaseVisionTracker:
    if demo_mode:
        return SyntheticDemoTracker()
    return WebcamFaceTracker(
        camera_index=camera_index,
        mirror_camera=mirror_camera,
        target_fps=target_fps,
    )
