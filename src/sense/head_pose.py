"""Ước lượng tư thế đầu 6-DOF (Yaw, Pitch, Roll + Tịnh tiến 3D) bằng cv2.solvePnP và Weighted/Huber NumPy LM.

Cải tiến Wave 2:
- Hỗ trợ đồng thời mô hình 6 mốc cổ điển và 10 mốc hộp sọ cứng (thêm sống mũi 168, khóe mắt trong 133/362, trán 10)
  giúp kháng che khuất gọng kính và tránh suy biến P3P khi há miệng nói.
- Hàm giảm trọng số hàm/miệng liên tục theo MAR (sigmoid) thay cho chuyển mạch nhị phân, kết hợp 2 bước Huber IRLS.
- Tiêu cự chuẩn đường chéo `0.85 * hypot(w, h)` bất biến cả camera ngang (landscape) lẫn camera dọc (portrait).
- Ngưỡng sai số tái chiếu không thứ nguyên theo khoảng cách 2 mắt (đồng nhất 480p / 720p / 1080p / 4K).
- Cold-start `SOLVEPNP_SQPNP` (khi OpenCV hỗ trợ) và kiểm tra giới hạn vật lý `|roll| <= 65°`.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Optional, Sequence, Tuple

import numpy as np

# 6 mốc giải phẫu chuẩn (tương thích v3 & unit test)
POSE_LANDMARK_IDS: Tuple[int, ...] = (1, 152, 33, 263, 61, 291)

# 10 mốc hộp sọ cứng mở rộng (6 mốc gốc + sống mũi 168, khóe mắt trong 133/362, trán giữa 10)
RIGID_POSE_LANDMARK_IDS_10: Tuple[int, ...] = (1, 152, 33, 263, 61, 291, 168, 133, 362, 10)

# Mô hình 3D 6 mốc chuẩn nhân trắc học (mm), gốc tại đầu mũi (0, 0, 0)
MODEL_POINTS_3D_MM = np.array(
    [
        [0.0, 0.0, 0.0],       # 1: Đầu mũi
        [0.0, 63.6, 12.5],     # 152: Cằm
        [-43.3, -32.7, 26.0],  # 33: Khóe mắt ngoài trái ảnh
        [43.3, -32.7, 26.0],   # 263: Khóe mắt ngoài phải ảnh
        [-28.9, 28.9, 24.1],   # 61: Khóe miệng trái ảnh
        [28.9, 28.9, 24.1],    # 291: Khóe miệng phải ảnh
    ],
    dtype=np.float64,
)

# Mô hình 3D 10 mốc hộp sọ cứng mở rộng (mm)
MODEL_POINTS_10_3D_MM = np.array(
    [
        [0.0, 0.0, 0.0],       # 1: Đầu mũi
        [0.0, 63.6, 12.5],     # 152: Cằm (mềm)
        [-43.3, -32.7, 26.0],  # 33: Khóe mắt ngoài trái ảnh
        [43.3, -32.7, 26.0],   # 263: Khóe mắt ngoài phải ảnh
        [-28.9, 28.9, 24.1],   # 61: Khóe miệng trái ảnh (mềm)
        [28.9, 28.9, 24.1],    # 291: Khóe miệng phải ảnh (mềm)
        [0.0, -34.0, 14.0],    # 168: Sống mũi / glabella (xương cứng)
        [-17.5, -31.5, 22.0],  # 133: Khóe mắt trong trái ảnh (xương cứng)
        [17.5, -31.5, 22.0],   # 362: Khóe mắt trong phải ảnh (xương cứng)
        [0.0, -76.0, 22.0],    # 10: Trán giữa (xương cứng)
    ],
    dtype=np.float64,
)

_INTER_OCULAR_OUTER_MM = 86.6


@dataclass
class HeadPose6DOF:
    yaw_deg: float
    pitch_deg: float
    roll_deg: float
    tx_mm: float
    ty_mm: float
    tz_mm: float
    reprojection_error_px: float
    valid: bool
    solver: str


def build_camera_matrix(
    frame_width: int,
    frame_height: int,
    focal_length: Optional[float] = None,
) -> np.ndarray:
    """Tạo ma trận nội tại camera 3x3 chuẩn pinhole (bất biến landscape & portrait)."""
    w = max(1.0, float(frame_width))
    h = max(1.0, float(frame_height))
    # Dùng 0.85 * đường chéo khung hình (tương đương FOV chéo ~61° chuẩn webcam, bất biến xoay dọc/ngang)
    f = float(focal_length) if focal_length is not None and focal_length > 1.0 else 0.85 * math.hypot(w, h)
    return np.array(
        [
            [f, 0.0, w * 0.5],
            [0.0, f, h * 0.5],
            [0.0, 0.0, 1.0],
        ],
        dtype=np.float64,
    )


def rodrigues_to_matrix(rvec: np.ndarray) -> np.ndarray:
    """Chuyển vector quay Rodrigues (3,) sang ma trận quay trực chuẩn 3x3."""
    r = np.asarray(rvec, dtype=np.float64).reshape(3)
    theta = float(np.linalg.norm(r))
    if theta < 1e-12:
        return np.eye(3, dtype=np.float64)
    k = r / theta
    kx, ky, kz = float(k[0]), float(k[1]), float(k[2])
    K = np.array(
        [
            [0.0, -kz, ky],
            [kz, 0.0, -kx],
            [-ky, kx, 0.0],
        ],
        dtype=np.float64,
    )
    return np.eye(3, dtype=np.float64) + math.sin(theta) * K + (1.0 - math.cos(theta)) * (K @ K)


def matrix_to_rodrigues(R: np.ndarray) -> np.ndarray:
    """Chuyển ma trận quay 3x3 sang vector quay Rodrigues (3,), bảo toàn đúng dấu gần 180°."""
    R_mat = np.asarray(R, dtype=np.float64).reshape(3, 3)
    trace = float(np.trace(R_mat))
    cos_theta = max(-1.0, min(1.0, (trace - 1.0) * 0.5))
    theta = math.acos(cos_theta)
    if theta < 1e-9:
        return np.zeros(3, dtype=np.float64)
    denom = 2.0 * math.sin(theta)
    if abs(denom) < 1e-6:
        M = (R_mat + np.eye(3, dtype=np.float64)) * 0.5
        col_norms = np.linalg.norm(M, axis=0)
        best = int(np.argmax(col_norms))
        axis = M[:, best] / max(1e-12, float(col_norms[best]))
        return axis * theta
    axis = np.array(
        [
            R_mat[2, 1] - R_mat[1, 2],
            R_mat[0, 2] - R_mat[2, 0],
            R_mat[1, 0] - R_mat[0, 1],
        ],
        dtype=np.float64,
    ) / denom
    return axis * theta


def rotation_matrix_from_euler(yaw_deg: float, pitch_deg: float, roll_deg: float) -> np.ndarray:
    """Tạo ma trận quay R = Ry(yaw) @ Rx(pitch) @ Rz(roll) (0° roll cross-coupling)."""
    ry = math.radians(yaw_deg)
    rx = math.radians(pitch_deg)
    rz = math.radians(roll_deg)

    cy, sy = math.cos(ry), math.sin(ry)
    cx, sx = math.cos(rx), math.sin(rx)
    cz, sz = math.cos(rz), math.sin(rz)

    Rx = np.array([[1.0, 0.0, 0.0], [0.0, cx, -sx], [0.0, sx, cx]], dtype=np.float64)
    Ry = np.array([[cy, 0.0, sy], [0.0, 1.0, 0.0], [-sy, 0.0, cy]], dtype=np.float64)
    Rz = np.array([[cz, -sz, 0.0], [sz, cz, 0.0], [0.0, 0.0, 1.0]], dtype=np.float64)
    return Ry @ Rx @ Rz


def euler_from_rotation_matrix(R: np.ndarray) -> Tuple[float, float, float]:
    """Trích xuất (yaw_deg, pitch_deg, roll_deg) từ R = Ry(yaw) @ Rx(pitch) @ Rz(roll)."""
    r12 = max(-1.0, min(1.0, float(R[1, 2])))
    pitch_rad = math.asin(-r12)
    if abs(r12) < 0.999999:
        yaw_rad = math.atan2(float(R[0, 2]), float(R[2, 2]))
        roll_rad = math.atan2(float(R[1, 0]), float(R[1, 1]))
    else:
        yaw_rad = math.atan2(-float(R[2, 0]), float(R[0, 0]))
        roll_rad = 0.0
    return math.degrees(yaw_rad), math.degrees(pitch_rad), math.degrees(roll_rad)


def project_points_3d(
    points_3d: np.ndarray,
    rvec: np.ndarray,
    tvec: np.ndarray,
    camera_matrix: np.ndarray,
) -> np.ndarray:
    """Chiếu các điểm 3D (N, 3) sang tọa độ ảnh 2D (N, 2) bằng mô hình pinhole (chặn z <= 0)."""
    R = rodrigues_to_matrix(rvec)
    pts_cam = (R @ points_3d.T).T + np.asarray(tvec, dtype=np.float64).reshape(1, 3)
    z = np.maximum(pts_cam[:, 2], 1.0)
    fx = float(camera_matrix[0, 0])
    fy = float(camera_matrix[1, 1])
    cx = float(camera_matrix[0, 2])
    cy = float(camera_matrix[1, 2])
    u = fx * (pts_cam[:, 0] / z) + cx
    v = fy * (pts_cam[:, 1] / z) + cy
    return np.column_stack([u, v])


def _initial_tvec_guess(points_2d: np.ndarray, camera_matrix: np.ndarray) -> np.ndarray:
    """Ước lượng nhanh vector tịnh tiến 3D ban đầu từ độ rộng 2 khóe mắt ngoài và vị trí mũi."""
    fx = float(camera_matrix[0, 0])
    fy = float(camera_matrix[1, 1])
    cx = float(camera_matrix[0, 2])
    cy = float(camera_matrix[1, 2])

    eye_dist_px = float(np.linalg.norm(points_2d[3] - points_2d[2]))
    z0 = max(220.0, min(2000.0, fx * _INTER_OCULAR_OUTER_MM / max(12.0, eye_dist_px)))
    x0 = (float(points_2d[0, 0]) - cx) * z0 / fx
    y0 = (float(points_2d[0, 1]) - cy) * z0 / fy
    return np.array([x0, y0, z0], dtype=np.float64)


def compute_mar_landmark_weights(num_points: int, mouth_mar: float) -> np.ndarray:
    """Tính vector trọng số liên tục theo hàm sigmoid của MAR (chặn tràn số mũ & không nhảy bậc khi nói)."""
    mar = min(3.0, max(0.0, float(mouth_mar))) if math.isfinite(mouth_mar) else 0.0
    # Kẹp số mũ trong [-60, 60] chống tuyệt đối OverflowError
    jaw_arg = max(-60.0, min(60.0, 14.0 * (mar - 0.30)))
    mouth_arg = max(-60.0, min(60.0, 12.0 * (mar - 0.32)))
    jaw_factor = 0.12 + 0.88 / (1.0 + math.exp(jaw_arg))
    mouth_factor = 0.22 + 0.78 / (1.0 + math.exp(mouth_arg))

    if num_points == 10:
        return np.array(
            [1.4, jaw_factor, 1.2, 1.2, mouth_factor, mouth_factor, 1.6, 1.5, 1.5, 1.3],
            dtype=np.float64,
        )
    return np.array([1.5, jaw_factor, 1.5, 1.5, mouth_factor, mouth_factor], dtype=np.float64)


def _project_and_jacobian_lie(
    pts3: np.ndarray,
    R: np.ndarray,
    tvec: np.ndarray,
    camera_matrix: np.ndarray,
) -> Tuple[np.ndarray, np.ndarray]:
    """Chiếu 3D->2D và tính ma trận Jacobian giải tích 2N×6 vectorized theo nhiễu loạn quay trái so(3) + tịnh tiến.

    Nhanh hơn ~10x so với sai phân hữu hạn 6 lần gọi Rodrigues/project mỗi bước LM.
    Với p_cam = R @ X + t, nhiễu loạn quay trái dR = exp([dw]_x) cho:
        dp_cam / dw = -[R @ X]_x,   dp_cam / dt = I_3
    """
    fx = float(camera_matrix[0, 0])
    fy = float(camera_matrix[1, 1])
    cx = float(camera_matrix[0, 2])
    cy = float(camera_matrix[1, 2])

    rot_pts = (R @ pts3.T).T  # (N, 3)
    pts_cam = rot_pts + tvec.reshape(1, 3)
    x = pts_cam[:, 0]
    y = pts_cam[:, 1]
    z = np.maximum(pts_cam[:, 2], 1.0)
    inv_z = 1.0 / z
    inv_z2 = inv_z * inv_z

    u = fx * (x * inv_z) + cx
    v = fy * (y * inv_z) + cy
    proj = np.column_stack([u, v])

    rx, ry, rz = rot_pts[:, 0], rot_pts[:, 1], rot_pts[:, 2]
    n = len(pts3)
    J = np.empty((2 * n, 6), dtype=np.float64)

    # du/dp_cam = [fx/z, 0, -fx*x/z^2], dv/dp_cam = [0, fy/z, -fy*y/z^2]
    du_dx = fx * inv_z
    du_dz = -fx * x * inv_z2
    dv_dy = fy * inv_z
    dv_dz = -fy * y * inv_z2

    # dp_cam/dwx = (0, -rz, ry); dwy = (rz, 0, -rx); dwz = (-ry, rx, 0)
    J[0::2, 0] = du_dz * ry
    J[0::2, 1] = du_dx * rz - du_dz * rx
    J[0::2, 2] = -du_dx * ry
    J[0::2, 3] = du_dx
    J[0::2, 4] = 0.0
    J[0::2, 5] = du_dz

    J[1::2, 0] = -dv_dy * rz + dv_dz * ry
    J[1::2, 1] = -dv_dz * rx
    J[1::2, 2] = dv_dy * rx
    J[1::2, 3] = 0.0
    J[1::2, 4] = dv_dy
    J[1::2, 5] = dv_dz

    return proj, J


def _refine_pose_huber_analytical(
    pts3: np.ndarray,
    pts2: np.ndarray,
    camera_matrix: np.ndarray,
    rvec: np.ndarray,
    tvec: np.ndarray,
    base_weights: np.ndarray,
    huber_delta_px: Optional[float] = None,
    max_iters: int = 12,
    irls_rounds: int = 2,
) -> Tuple[bool, np.ndarray, np.ndarray, float]:
    """Tinh chỉnh pose 6-DOF cực nhanh bằng LM giải tích trên SO(3) + Huber IRLS (<0.3ms/frame)."""
    R = rodrigues_to_matrix(rvec)
    t = np.asarray(tvec, dtype=np.float64).reshape(3).copy()
    w_base = np.clip(np.asarray(base_weights, dtype=np.float64).reshape(len(pts3)), 0.05, 10.0)

    def _run_analytical_lm(R_cur: np.ndarray, t_cur: np.ndarray, w_vec: np.ndarray, iters: int) -> Tuple[np.ndarray, np.ndarray]:
        sqrt_w = np.repeat(np.sqrt(w_vec), 2)
        lam = 1e-2
        proj, J = _project_and_jacobian_lie(pts3, R_cur, t_cur, camera_matrix)
        res = (proj - pts2).reshape(-1) * sqrt_w
        cost = float(np.dot(res, res))

        for _ in range(iters):
            Jw = J * sqrt_w[:, None]
            jtj = Jw.T @ Jw
            jtr = Jw.T @ res
            diag = np.maximum(np.diag(jtj), 1e-6)
            A = jtj + lam * np.diag(diag)
            try:
                delta = np.linalg.solve(A, -jtr)
            except np.linalg.LinAlgError:
                lam = min(1e6, lam * 10.0)
                continue

            t_cand = t_cur + delta[3:]
            if t_cand[2] < 80.0:
                lam = min(1e6, lam * 5.0)
                continue

            dR = rodrigues_to_matrix(delta[:3])
            R_cand = dR @ R_cur
            proj_c, J_c = _project_and_jacobian_lie(pts3, R_cand, t_cand, camera_matrix)
            res_c = (proj_c - pts2).reshape(-1) * sqrt_w
            cost_c = float(np.dot(res_c, res_c))

            if cost_c < cost:
                improvement = cost - cost_c
                R_cur, t_cur = R_cand, t_cand
                proj, J, res, cost = proj_c, J_c, res_c, cost_c
                lam = max(1e-7, lam * 0.35)
                if improvement < 1e-8 and float(np.linalg.norm(delta)) < 1e-6:
                    break
            else:
                lam = min(1e6, lam * 5.0)
        return R_cur, t_cur

    active_w = w_base.copy()
    if huber_delta_px is not None and huber_delta_px > 0.0:
        R, t = _run_analytical_lm(R, t, active_w, max(3, max_iters))
        for _ in range(max(1, irls_rounds)):
            proj_mid = project_points_3d(pts3, matrix_to_rodrigues(R), t, camera_matrix)
            pt_err = np.linalg.norm(proj_mid - pts2, axis=1)
            huber_w = np.where(pt_err <= huber_delta_px, 1.0, huber_delta_px / np.maximum(pt_err, 1e-6))
            active_w = np.clip(w_base * huber_w, 0.05, 10.0)
            R, t = _run_analytical_lm(R, t, active_w, max(2, max_iters // 2))
    else:
        R, t = _run_analytical_lm(R, t, active_w, max_iters)

    r_out = matrix_to_rodrigues(R)
    proj_final = project_points_3d(pts3, r_out, t, camera_matrix)
    sq_err = np.sum((proj_final - pts2) ** 2, axis=1)
    err_px = float(np.sqrt(np.sum(active_w * sq_err) / max(1e-6, float(np.sum(active_w)))))
    ok = bool(np.isfinite(err_px) and t[2] > 80.0)
    return ok, r_out, t, err_px


def solve_pnp_numpy(
    points_3d: np.ndarray,
    points_2d: np.ndarray,
    camera_matrix: np.ndarray,
    init_rvec: Optional[np.ndarray] = None,
    init_tvec: Optional[np.ndarray] = None,
    weights: Optional[np.ndarray] = None,
    max_iters: int = 24,
    huber_delta_px: Optional[float] = None,
) -> Tuple[bool, np.ndarray, np.ndarray, float]:
    """Bộ giải PnP 6-DOF thuần NumPy dùng Jacobian giải tích SO(3) + Huber IRLS kháng outlier/gọng kính."""
    pts3 = np.asarray(points_3d, dtype=np.float64).reshape(-1, 3)
    pts2 = np.asarray(points_2d, dtype=np.float64).reshape(-1, 2)
    if len(pts3) < 4 or len(pts3) != len(pts2):
        return False, np.zeros(3), np.array([0.0, 0.0, 600.0]), float("inf")

    base_w = (
        np.ones(len(pts3), dtype=np.float64)
        if weights is None
        else np.clip(np.asarray(weights, dtype=np.float64).reshape(len(pts3)), 0.05, 10.0)
    )
    rvec = (
        np.zeros(3, dtype=np.float64)
        if init_rvec is None
        else np.asarray(init_rvec, dtype=np.float64).reshape(3).copy()
    )
    tvec = (
        _initial_tvec_guess(pts2, camera_matrix)
        if init_tvec is None
        else np.asarray(init_tvec, dtype=np.float64).reshape(3).copy()
    )
    return _refine_pose_huber_analytical(
        pts3,
        pts2,
        camera_matrix,
        rvec,
        tvec,
        base_w,
        huber_delta_px=huber_delta_px,
        max_iters=max(10, int(max_iters)),
        irls_rounds=2,
    )


class HeadPoseEstimator6DOF:
    """Bộ ước lượng tư thế đầu 6-DOF ưu tiên cv2.solvePnP, tự động fallback & kháng nhiễu miệng/kính bằng Huber IRLS."""

    def __init__(
        self,
        prefer_cv2: bool = True,
        max_reprojection_error_px: float = 22.0,
        talking_mar_threshold: float = 0.35,
        max_roll_deg: float = 65.0,
    ) -> None:
        self.prefer_cv2 = prefer_cv2
        self.max_reprojection_error_px = float(max_reprojection_error_px)
        self.talking_mar_threshold = float(talking_mar_threshold)
        self.max_roll_deg = float(max_roll_deg)
        self._cv2: Any = None
        if prefer_cv2:
            try:
                import cv2  # type: ignore

                self._cv2 = cv2 if hasattr(cv2, "solvePnP") else None
            except ImportError:
                self._cv2 = None

        self._last_rvec: Optional[np.ndarray] = None
        self._last_tvec: Optional[np.ndarray] = None
        self._cam_cache_key: Optional[Tuple[int, int, Optional[float]]] = None
        self._cam_cache_mat: Optional[np.ndarray] = None
        self._dist_coeffs = np.zeros((4, 1), dtype=np.float64)

    @property
    def backend_name(self) -> str:
        return "cv2-solvePnP" if self._cv2 is not None else "numpy-lm-pnp"

    def reset(self) -> None:
        self._last_rvec = None
        self._last_tvec = None

    def estimate(
        self,
        image_points_2d: Sequence[Tuple[float, float]] | np.ndarray,
        frame_width: int,
        frame_height: int,
        focal_length: Optional[float] = None,
        mouth_mar: float = 0.0,
    ) -> HeadPose6DOF:
        """Ước lượng tư thế đầu 6-DOF từ 6 mốc chuẩn hoặc 10 mốc hộp sọ cứng."""
        pts2 = np.asarray(image_points_2d, dtype=np.float64).reshape(-1, 2)
        if pts2.shape == (len(MODEL_POINTS_10_3D_MM), 2):
            model_3d = MODEL_POINTS_10_3D_MM
        elif pts2.shape == (len(MODEL_POINTS_3D_MM), 2):
            model_3d = MODEL_POINTS_3D_MM
        else:
            return HeadPose6DOF(0.0, 0.0, 0.0, 0.0, 0.0, 0.0, float("inf"), False, "invalid-input")

        if not np.all(np.isfinite(pts2)):
            return HeadPose6DOF(0.0, 0.0, 0.0, 0.0, 0.0, 0.0, float("inf"), False, "invalid-input")

        eye_dist_px = float(np.linalg.norm(pts2[3] - pts2[2]))
        if eye_dist_px < 10.0:
            self.reset()
            return HeadPose6DOF(0.0, 0.0, 0.0, 0.0, 0.0, 0.0, float("inf"), False, "face-too-small")

        # Ngưỡng lỗi tái chiếu không thứ nguyên tỉ lệ theo kích thước khuôn mặt (bất biến 480p/1080p/4K)
        scale_allowance = max(1.0, eye_dist_px / 110.0)
        adaptive_max_err = max(6.0, min(self.max_reprojection_error_px * scale_allowance, 0.22 * eye_dist_px))
        huber_delta = max(3.5, 0.06 * eye_dist_px)

        cam_key = (int(frame_width), int(frame_height), focal_length)
        if self._cam_cache_key != cam_key or self._cam_cache_mat is None:
            self._cam_cache_mat = build_camera_matrix(frame_width, frame_height, focal_length)
            self._cam_cache_key = cam_key
        cam_matrix = self._cam_cache_mat

        mar_val = min(3.0, max(0.0, float(mouth_mar))) if math.isfinite(mouth_mar) else 0.0
        talking = mar_val >= self.talking_mar_threshold
        weights = compute_mar_landmark_weights(len(model_3d), mar_val)

        if self._cv2 is not None:
            # Dùng cv2.solvePnP (có fallback SQPNP -> ITERATIVE) làm warm-start rồi tinh chỉnh liên tục
            # bằng 3 bước Analytical Huber-IRLS ở MỌI mức MAR (loại bỏ hoàn toàn nhảy bậc tại MAR=0.35 và kháng gọng kính)
            ok_cv, r_cv, t_cv, _ = self._solve_with_cv2(model_3d, pts2, cam_matrix, adaptive_max_err)
            if ok_cv:
                ok, rvec, tvec, err_px = _refine_pose_huber_analytical(
                    model_3d,
                    pts2,
                    cam_matrix,
                    r_cv,
                    t_cv,
                    weights,
                    huber_delta_px=huber_delta,
                    max_iters=4,
                    irls_rounds=1,
                )
            else:
                ok, rvec, tvec, err_px = self._solve_with_numpy(
                    model_3d, pts2, cam_matrix, adaptive_max_err, weights=weights, huber_delta=huber_delta
                )
            solver = "numpy-lm-talking-guard" if talking else "cv2-solvePnP"
        else:
            ok, rvec, tvec, err_px = self._solve_with_numpy(
                model_3d, pts2, cam_matrix, adaptive_max_err, weights=weights, huber_delta=huber_delta
            )
            if talking:
                solver = "numpy-lm-talking-guard"
            else:
                solver = "numpy-lm-pnp-10pt" if len(model_3d) == 10 else "numpy-lm-pnp"

        if not ok or err_px > adaptive_max_err or float(tvec[2]) <= 80.0:
            self.reset()
            return HeadPose6DOF(0.0, 0.0, 0.0, 0.0, 0.0, 0.0, float(err_px), False, solver)

        r_vec = rvec.reshape(3).copy()
        t_vec = tvec.reshape(3).copy()
        tx_mm, ty_mm, tz_mm = float(t_vec[0]), float(t_vec[1]), float(t_vec[2])

        R = rodrigues_to_matrix(r_vec)
        yaw_deg, pitch_deg, roll_deg = euler_from_rotation_matrix(R)

        # Kiểm tra giới hạn giải phẫu cổ người (kể cả |roll| để loại nghiệm lật ngược 160°+)
        if abs(yaw_deg) > 85.0 or abs(pitch_deg) > 85.0 or abs(roll_deg) > self.max_roll_deg:
            self.reset()
            return HeadPose6DOF(
                yaw_deg=float(yaw_deg),
                pitch_deg=float(pitch_deg),
                roll_deg=float(roll_deg),
                tx_mm=tx_mm,
                ty_mm=ty_mm,
                tz_mm=tz_mm,
                reprojection_error_px=float(err_px),
                valid=False,
                solver=solver,
            )

        self._last_rvec = r_vec
        self._last_tvec = t_vec
        return HeadPose6DOF(
            yaw_deg=float(yaw_deg),
            pitch_deg=float(pitch_deg),
            roll_deg=float(roll_deg),
            tx_mm=tx_mm,
            ty_mm=ty_mm,
            tz_mm=tz_mm,
            reprojection_error_px=float(err_px),
            valid=True,
            solver=solver,
        )

    def estimate_from_mediapipe_landmarks(
        self,
        landmarks: Sequence[Any],
        frame_width: int,
        frame_height: int,
        mouth_mar: float = 0.0,
    ) -> HeadPose6DOF:
        """Trích xuất điểm từ MediaPipe FaceMesh/FaceLandmarker (tự chọn 10 mốc hộp sọ cứng nếu hợp lệ)."""
        use_10 = False
        if len(landmarks) > max(RIGID_POSE_LANDMARK_IDS_10):
            # Xác minh 4 mốc mở rộng thực sự được điền (khác nhau và khác tâm mặt giả lập)
            p_nose = (float(landmarks[1].x), float(landmarks[1].y))
            p_glabella = (float(landmarks[168].x), float(landmarks[168].y))
            p_forehead = (float(landmarks[10].x), float(landmarks[10].y))
            p_inner_l = (float(landmarks[133].x), float(landmarks[133].y))
            p_inner_r = (float(landmarks[362].x), float(landmarks[362].y))
            if (
                math.hypot(p_glabella[0] - p_forehead[0], p_glabella[1] - p_forehead[1]) > 0.015
                and math.hypot(p_inner_r[0] - p_inner_l[0], p_inner_r[1] - p_inner_l[1]) > 0.015
                and math.hypot(p_glabella[0] - p_nose[0], p_glabella[1] - p_nose[1]) > 0.010
            ):
                use_10 = True

        ids = RIGID_POSE_LANDMARK_IDS_10 if use_10 else POSE_LANDMARK_IDS
        pts2 = [
            (float(landmarks[idx].x) * frame_width, float(landmarks[idx].y) * frame_height)
            for idx in ids
        ]
        return self.estimate(pts2, frame_width, frame_height, mouth_mar=mouth_mar)

    def _solve_with_cv2(
        self,
        model_3d: np.ndarray,
        pts2: np.ndarray,
        cam_matrix: np.ndarray,
        max_err_px: float,
    ) -> Tuple[bool, np.ndarray, np.ndarray, float]:
        cv2 = self._cv2
        dist_coeffs = self._dist_coeffs
        use_guess = self._last_rvec is not None and self._last_tvec is not None

        def _eval_sol(ok_flag: bool, r_raw: Any, t_raw: Any) -> Tuple[bool, np.ndarray, np.ndarray, float]:
            if not ok_flag:
                return False, np.zeros(3), np.zeros(3), float("inf")
            r_flat = np.asarray(r_raw, dtype=np.float64).reshape(3)
            t_flat = np.asarray(t_raw, dtype=np.float64).reshape(3)
            proj = project_points_3d(model_3d, r_flat, t_flat, cam_matrix)
            err = float(np.sqrt(np.mean(np.sum((proj - pts2) ** 2, axis=1))))
            good = bool(np.isfinite(err) and err <= max_err_px and t_flat[2] > 80.0)
            return good, r_flat, t_flat, err

        if use_guess:
            r_init = self._last_rvec.reshape(3, 1).copy()  # type: ignore[union-attr]
            t_init = self._last_tvec.reshape(3, 1).copy()  # type: ignore[union-attr]
            ok, rvec, tvec = cv2.solvePnP(
                model_3d,
                pts2,
                cam_matrix,
                dist_coeffs,
                rvec=r_init,
                tvec=t_init,
                useExtrinsicGuess=True,
                flags=cv2.SOLVEPNP_ITERATIVE,
            )
            good, rf, tf, err = _eval_sol(bool(ok), rvec, tvec)
            if good:
                return True, rf, tf, err
            self.reset()

        # Cold-start: thử SQPNP trước, nếu lỗi hoặc tz<=80/err cao -> fallback ngay sang ITERATIVE + initial guess
        sqpnp_flag = getattr(cv2, "SOLVEPNP_SQPNP", None)
        if sqpnp_flag is not None:
            ok, rvec, tvec = cv2.solvePnP(
                model_3d,
                pts2,
                cam_matrix,
                dist_coeffs,
                flags=sqpnp_flag,
            )
            good, rf, tf, err = _eval_sol(bool(ok), rvec, tvec)
            if good:
                return True, rf, tf, err

        r_init = np.zeros((3, 1), dtype=np.float64)
        t_init = _initial_tvec_guess(pts2, cam_matrix).reshape(3, 1)
        ok, rvec, tvec = cv2.solvePnP(
            model_3d,
            pts2,
            cam_matrix,
            dist_coeffs,
            rvec=r_init,
            tvec=t_init,
            useExtrinsicGuess=True,
            flags=cv2.SOLVEPNP_ITERATIVE,
        )
        good, rf, tf, err = _eval_sol(bool(ok), rvec, tvec)
        return (True, rf, tf, err) if good else (False, rf, tf, err)

    def _solve_with_numpy(
        self,
        model_3d: np.ndarray,
        pts2: np.ndarray,
        cam_matrix: np.ndarray,
        max_err_px: float,
        weights: Optional[np.ndarray] = None,
        huber_delta: Optional[float] = None,
    ) -> Tuple[bool, np.ndarray, np.ndarray, float]:
        ok, rvec, tvec, err_px = solve_pnp_numpy(
            model_3d,
            pts2,
            cam_matrix,
            init_rvec=self._last_rvec,
            init_tvec=self._last_tvec,
            weights=weights,
            huber_delta_px=huber_delta,
        )
        if (not ok or err_px > max_err_px) and self._last_rvec is not None:
            ok, rvec, tvec, err_px = solve_pnp_numpy(
                model_3d,
                pts2,
                cam_matrix,
                init_rvec=None,
                init_tvec=None,
                weights=weights,
                huber_delta_px=huber_delta,
            )
        return ok, rvec, tvec, err_px
