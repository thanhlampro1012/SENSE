"""Công cụ đo & phân tích thực nghiệm Fitts's Law chuẩn ISO 9241-9 (Soukoreff & MacKenzie 2004) & MacKenzie (2001).

Cải tiến Wave 2 (Chuẩn bài báo CHI / ASSETS / UIST):
- Toán học ISO 9241-9 chuẩn xác: tính `dx` & `Ae = c + dx` theo Law of Cosines từ điểm click thực tế của trial trước (`prev_click_xy`).
- Xử lý chuẩn `SDx == 0` (không ép sàn `4.0px` gây vọt `TPe` ảo), hồi quy chuẩn ISO `MT = a_e + b_e · ID_e`,
  Student's t 95% CI chính xác (thay vì `1.96` hẹp giả 38% ở df=3).
- Kiểm định thống kê chuẩn within-subjects (Paired t-test + Wilcoxon Signed-Rank + Paired Sign-Flip Permutation + Cohen's dz)
  kèm Holm-Bonferroni & Friedman test khi so sánh >= 3 cấu hình; tự fallback unpaired Welch/permutation khi khác đối tượng.
- 7 chỉ số chất lượng quỹ đạo MacKenzie (2001): TRE, TAC, MDC, ODC, MV, ME, MO tích hợp trực tiếp vào `FittsBenchmarkApp`
  kèm block tập thử, phản hồi khi click trượt và auto-save + `WM_DELETE_WINDOW` không bao giờ mất dữ liệu.
- Xuất đủ 4 định dạng: Markdown (escape `|`), LaTeX `booktabs` (escape đầy đủ 10 ký tự đặc biệt), JSON tái lập (`fitts_bundle.json`)
  và báo cáo HTML tương tác zero-dependency (`fitts_report.html`).
"""

from __future__ import annotations

import csv
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import hashlib
import html
import json
import math
from pathlib import Path
import platform
import random
import statistics
import time
import tkinter as tk
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from . import __version__ as SENSE_VERSION
from .look import CARD, CORAL, GREEN, INK, LINE, PAPER, SUN, font
from .survey import (
    SurveyResponse,
    SusTlxSurveyDialog,
    generate_survey_markdown_section,
    save_survey_csv,
    save_survey_json,
    summarize_surveys_by_condition,
)


@dataclass
class TrajectoryMetrics:
    """7 chỉ số độ chính xác quỹ đạo chuẩn MacKenzie, Kauppinen & Silfverberg (CHI 2001)."""

    tre: int = 0    # Target Re-Entry
    tac: int = 0    # Task Axis Crossing
    mdc: int = 0    # Movement Direction Change
    odc: int = 0    # Orthogonal Direction Change
    mv_px: float = 0.0  # Movement Variability (SD khoảng cách vuông góc tới task axis)
    me_px: float = 0.0  # Movement Error (mean |y_perp|)
    mo_px: float = 0.0  # Movement Offset (mean có dấu y_perp)


@dataclass
class FittsTrial:
    trial_index: int
    distance_px: float
    width_px: float
    id_bits: float
    movement_time_sec: float
    misses: int
    condition: str = "default"
    participant: str = "P01"
    endpoint_error_px: float = 0.0
    signed_dx_px: float = 0.0
    hit: Optional[bool] = None
    effective_distance_px: Optional[float] = None
    # 7 chỉ số quỹ đạo MacKenzie (2001) — tùy chọn cho dữ liệu CSV cũ
    tre: Optional[int] = None
    tac: Optional[int] = None
    mdc: Optional[int] = None
    odc: Optional[int] = None
    mv_px: Optional[float] = None
    me_px: Optional[float] = None
    mo_px: Optional[float] = None
    # Wave 3: Phiên thực nghiệm dọc (Longitudinal Learning Curve) & cờ ngoại lai ISO 9241-9
    session: int = 1
    outlier_reason: str = ""


@dataclass
class FittsBlockMetrics:
    participant: str
    distance_px: float
    width_px: float
    n_trials: int
    mean_mt_sec: float
    nominal_id_bits: float
    effective_distance_px: float
    effective_width_px: float
    effective_id_bits: float
    throughput_bps: float
    effective_throughput_bps: float
    error_rate: float
    degenerate_we: bool = False
    session: int = 1


@dataclass
class FittsRegression:
    condition: str
    n_trials: int
    n_blocks: int
    n_participants: int
    mean_id_bits: float
    mean_mt_sec: float
    sd_mt_sec: float
    ci95_mt_sec: float
    throughput_bps: float
    sd_throughput_bps: float
    ci95_throughput_bps: float
    effective_width_px: float
    effective_id_bits: float
    effective_throughput_bps: float
    sd_effective_tp_bps: float
    ci95_effective_tp_bps: float
    error_rate: float
    intercept_a: float
    slope_b: float
    r_squared: float
    r_squared_mean: float
    ip_bits_per_sec: float
    # Chuẩn ISO 9241-9 mở rộng & MacKenzie (2001)
    intercept_a_ide: float = 0.0
    slope_b_ide: float = 0.0
    r_squared_ide: float = 0.0
    mean_tre: Optional[float] = None
    mean_tac: Optional[float] = None
    mean_mdc: Optional[float] = None
    mean_odc: Optional[float] = None
    mean_mv_px: Optional[float] = None
    mean_me_px: Optional[float] = None
    mean_mo_px: Optional[float] = None
    ci_aggregation_unit: str = "block"
    warnings: Tuple[str, ...] = ()


@dataclass
class FittsPairwiseComparison:
    cond_a: str
    cond_b: str
    metric: str
    mean_a: float
    mean_b: float
    delta_pct: float
    cohens_d: float
    p_value: float
    unit: str
    design: str = "unpaired"
    p_value_adjusted: float = 1.0
    p_value_wilcoxon: Optional[float] = None
    p_value_perm: Optional[float] = None
    t_stat: Optional[float] = None
    n_units: int = 0
    cliffs_delta: Optional[float] = None
    cliffs_magnitude: str = ""


def chord_distance_px(ring_radius_px: float, num_targets: int, stride: int) -> float:
    """Khoảng cách dây cung thực tế giữa 2 mục tiêu liên tiếp trên vòng tròn ISO 9241-9."""
    return 2.0 * float(ring_radius_px) * math.sin(math.pi * float(stride) / max(2, int(num_targets)))


def iso_target_stride(num_targets: int) -> int:
    """Tìm bước nhảy xuyên tâm nguyên tố cùng nhau với num_targets để đi qua đủ 100% mục tiêu."""
    n = max(3, int(num_targets))
    cand = n // 2
    while cand > 1 and math.gcd(cand, n) != 1:
        cand -= 1
    return max(1, cand)


def compute_iso_projected_dx_ae(
    from_xy: Tuple[float, float],
    to_target_xy: Tuple[float, float],
    select_xy: Tuple[float, float],
) -> Tuple[float, float, float]:
    """Tính (c_axis, signed_dx, effective_ae) chuẩn Soukoreff & MacKenzie (2004) bằng Law of Cosines.

    - `from_xy`: điểm click thực tế của trial trước đó.
    - `to_target_xy`: tâm mục tiêu đích của trial hiện tại.
    - `select_xy`: điểm click thực tế của trial hiện tại.
    Trả về: `(c, dx, a_e = c + dx)` với `dx > 0` là overshoot (vượt quá đích), `dx < 0` là undershoot.
    """
    fx, fy = float(from_xy[0]), float(from_xy[1])
    tx, ty = float(to_target_xy[0]), float(to_target_xy[1])
    sx, sy = float(select_xy[0]), float(select_xy[1])

    c = math.hypot(tx - fx, ty - fy)
    if c < 1e-6:
        dist = math.hypot(sx - tx, sy - ty)
        return 0.0, dist, dist

    a = math.hypot(sx - tx, sy - ty)
    b = math.hypot(sx - fx, sy - fy)
    # Định lý Cosin ISO 9241-9: dx = (b^2 - a^2 - c^2) / (2c), a_e = c + dx
    dx = (b * b - a * a - c * c) / (2.0 * c)
    ae = max(1.0, c + dx)
    return c, dx, ae


def compute_mackenzie_trajectory_metrics(
    points: Sequence[Tuple[float, float]],
    from_xy: Tuple[float, float],
    to_target_xy: Tuple[float, float],
    target_radius_px: float,
) -> TrajectoryMetrics:
    """Tính đầy đủ 7 chỉ số độ chính xác quỹ đạo chuẩn MacKenzie, Kauppinen & Silfverberg (CHI 2001)."""
    if len(points) < 2:
        return TrajectoryMetrics()

    fx, fy = float(from_xy[0]), float(from_xy[1])
    tx, ty = float(to_target_xy[0]), float(to_target_xy[1])
    vx, vy = tx - fx, ty - fy
    c = math.hypot(vx, vy)
    if c < 1e-6:
        return TrajectoryMetrics()

    # Hệ trục cục bộ: u dọc theo task axis (from -> to), v vuông góc task axis
    ux, uy = vx / c, vy / c
    px_u = [-uy, ux]  # vector pháp tuyến

    us: List[float] = []
    vs: List[float] = []
    tre = 0
    in_target_prev = False
    has_entered_once = False

    for x, y in points:
        rx, ry = float(x) - fx, float(y) - fy
        u = rx * ux + ry * uy
        v = rx * px_u[0] + ry * px_u[1]
        us.append(u)
        vs.append(v)

        in_target = math.hypot(float(x) - tx, float(y) - ty) <= float(target_radius_px)
        if in_target and not in_target_prev:
            if has_entered_once:
                tre += 1
            has_entered_once = True
        in_target_prev = in_target

    # Task Axis Crossing (TAC): số lần đổi dấu v băng qua đường task axis (v = 0)
    tac = 0
    last_sign = 0
    for v in vs:
        if abs(v) < 1.5:
            continue
        sgn = 1 if v > 0 else -1
        if last_sign != 0 and sgn != last_sign:
            tac += 1
        last_sign = sgn

    # MDC (đổi chiều song song task axis) & ODC (đổi chiều vuông góc task axis) dùng neo cực trị (bất biến polling rate 30–1000Hz)
    mdc = 0
    odc = 0
    u_anchor = us[0]
    v_anchor = vs[0]
    last_du = 0
    last_dv = 0
    for i in range(1, len(us)):
        du = us[i] - u_anchor
        if last_du == 0:
            if abs(du) >= 2.0:
                last_du = 1 if du > 0 else -1
                u_anchor = us[i]
        elif last_du > 0:
            if us[i] > u_anchor:
                u_anchor = us[i]
            elif (u_anchor - us[i]) >= 2.0:
                mdc += 1
                last_du = -1
                u_anchor = us[i]
        else:
            if us[i] < u_anchor:
                u_anchor = us[i]
            elif (us[i] - u_anchor) >= 2.0:
                mdc += 1
                last_du = 1
                u_anchor = us[i]

        dv = vs[i] - v_anchor
        if last_dv == 0:
            if abs(dv) >= 2.0:
                last_dv = 1 if dv > 0 else -1
                v_anchor = vs[i]
        elif last_dv > 0:
            if vs[i] > v_anchor:
                v_anchor = vs[i]
            elif (v_anchor - vs[i]) >= 2.0:
                odc += 1
                last_dv = -1
                v_anchor = vs[i]
        else:
            if vs[i] < v_anchor:
                v_anchor = vs[i]
            elif (vs[i] - v_anchor) >= 2.0:
                odc += 1
                last_dv = 1
                v_anchor = vs[i]

    v_arr = np.asarray(vs, dtype=np.float64)
    mo = float(np.mean(v_arr))
    me = float(np.mean(np.abs(v_arr)))
    mv = float(np.std(v_arr, ddof=1)) if v_arr.size >= 2 else 0.0

    return TrajectoryMetrics(
        tre=tre,
        tac=tac,
        mdc=mdc,
        odc=odc,
        mv_px=round(mv, 2),
        me_px=round(me, 2),
        mo_px=round(mo, 2),
    )


# Bảng phân vị Student's t hai phía alpha=0.05 (t_{0.975, df}) cho df=1..30
_T_CRIT_95: Dict[int, float] = {
    1: 12.7062, 2: 4.3027, 3: 3.1824, 4: 2.7764, 5: 2.5706,
    6: 2.4469, 7: 2.3646, 8: 2.3060, 9: 2.2622, 10: 2.2281,
    11: 2.2010, 12: 2.1788, 13: 2.1604, 14: 2.1448, 15: 2.1314,
    16: 2.1199, 17: 2.1098, 18: 2.1009, 19: 2.0930, 20: 2.0860,
    21: 2.0796, 22: 2.0739, 23: 2.0687, 24: 2.0639, 25: 2.0595,
    26: 2.0555, 27: 2.0518, 28: 2.0484, 29: 2.0452, 30: 2.0423,
}


def student_t_crit_95(df: int) -> float:
    """Giá trị tới hạn Student's t_{0.975, df} chính xác thuần Python (không dùng 1.96 sai lệch ở mẫu nhỏ)."""
    if df <= 0:
        return 0.0
    if df in _T_CRIT_95:
        return _T_CRIT_95[df]
    # Khai triển Cornish-Fisher chính xác < 1e-4 cho df > 30
    z = 1.959963984540054
    return z + (z ** 3 + z) / (4.0 * df) + (5.0 * z ** 5 + 16.0 * z ** 3 + 3.0 * z) / (96.0 * df * df)


def _betacf(a: float, b: float, x: float) -> float:
    """Chuỗi liên phân số Lentz cho hàm Incomplete Beta chuẩn hóa I_x(a, b)."""
    eps = 3.0e-12
    fpmin = 1.0e-30
    qab = a + b
    qap = a + 1.0
    qam = a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    if abs(d) < fpmin:
        d = fpmin
    d = 1.0 / d
    h = d
    for m in range(1, 200):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        if abs(d) < fpmin:
            d = fpmin
        c = 1.0 + aa / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < fpmin:
            d = fpmin
        c = 1.0 + aa / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < eps:
            break
    return h


def _regularized_incomplete_beta(a: float, b: float, x: float) -> float:
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    bt = math.exp(
        math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log(1.0 - x)
    )
    if x < (a + 1.0) / (a + b + 2.0):
        return bt * _betacf(a, b, x) / a
    return 1.0 - bt * _betacf(b, a, 1.0 - x) / b


def student_t_two_sided_p(t_stat: float, df: float) -> float:
    """Tính p-value hai phía chính xác của phân phối Student's t thuần Python."""
    if not (math.isfinite(t_stat) and math.isfinite(df)) or df <= 0.0:
        return 1.0
    x = df / (df + t_stat * t_stat)
    p = _regularized_incomplete_beta(0.5 * df, 0.5, x)
    return max(0.0, min(1.0, p))


def _regularized_upper_gamma(a: float, x: float) -> float:
    """Hàm Gamma không đầy đủ trên chuẩn hóa Q(a, x) cho phân phối Chi-square (chuẩn Numerical Recipes)."""
    if a <= 0.0:
        return 1.0
    if x <= 0.0:
        return 1.0
    gln = math.lgamma(a)
    if x < a + 1.0:
        # Khai triển chuỗi cho P(a, x) rồi lấy 1 - P
        ap = a
        term = 1.0 / a
        total = term
        for _ in range(200):
            ap += 1.0
            term *= x / ap
            total += term
            if abs(term) < abs(total) * 3.0e-12:
                break
        p_lower = total * math.exp(-x + a * math.log(x) - gln)
        return max(0.0, min(1.0, 1.0 - p_lower))
    # Liên phân số Lentz cho Q(a, x)
    fpmin = 1.0e-30
    b = x + 1.0 - a
    c = 1.0 / fpmin
    d = 1.0 / b if abs(b) >= fpmin else 1.0 / fpmin
    h = d
    for i in range(1, 200):
        an = -i * (i - a)
        b += 2.0
        d = an * d + b
        if abs(d) < fpmin:
            d = fpmin
        c = b + an / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < 3.0e-12:
            break
    q_upper = math.exp(-x + a * math.log(x) - gln) * h
    return max(0.0, min(1.0, q_upper))


def paired_t_test(sample_a: Sequence[float], sample_b: Sequence[float]) -> Tuple[float, float, float]:
    """Kiểm định Paired Student's t-test (within-subjects). Trả về (t_stat, p_value, cohens_dz).

    Khi phương sai hiệu = 0 (mọi đối tượng dịch chuyển đúng bằng 1 hằng số): không bịa t=1e6 / p=0.0 / dz=10.0,
    mà trả xác suất exact sign/permutation 2^(1-n) (VD n=2 -> p=0.5000).
    """
    a = np.asarray(sample_a, dtype=np.float64)
    b = np.asarray(sample_b, dtype=np.float64)
    if a.size < 2 or a.size != b.size:
        return 0.0, 1.0, 0.0
    diff = b - a
    mean_d = float(np.mean(diff))
    sd_d = float(np.std(diff, ddof=1))
    if sd_d <= 1e-12:
        if abs(mean_d) <= 1e-12:
            return 0.0, 1.0, 0.0
        p_exact = min(1.0, 2.0 ** (1 - diff.size))
        return 0.0, round(p_exact, 4), 0.0
    t_stat = mean_d / (sd_d / math.sqrt(diff.size))
    p_val = student_t_two_sided_p(t_stat, float(diff.size - 1))
    dz = mean_d / sd_d
    return round(t_stat, 4), round(p_val, 4), round(dz, 3)


def wilcoxon_signed_rank_test(sample_a: Sequence[float], sample_b: Sequence[float]) -> Tuple[float, float]:
    """Kiểm định Wilcoxon Signed-Rank hai phía thuần NumPy (exact n<=12; normal approx có tie-correction cho n>12)."""
    a = np.asarray(sample_a, dtype=np.float64)
    b = np.asarray(sample_b, dtype=np.float64)
    if a.size < 2 or a.size != b.size:
        return 0.0, 1.0
    diff = b - a
    nz = diff[np.abs(diff) > 1e-12]
    n = int(nz.size)
    if n == 0:
        return 0.0, 1.0

    abs_d = np.abs(nz)
    order = np.argsort(abs_d)
    ranks = np.empty(n, dtype=np.float64)
    tie_corr = 0.0
    i = 0
    while i < n:
        j = i
        while j + 1 < n and abs(abs_d[order[j + 1]] - abs_d[order[i]]) <= 1e-12:
            j += 1
        t_g = j - i + 1
        if t_g > 1:
            tie_corr += float(t_g * (t_g * t_g - 1))
        avg_rank = 0.5 * (i + j) + 1.0
        for k in range(i, j + 1):
            ranks[order[k]] = avg_rank
        i = j + 1

    w_plus = float(np.sum(ranks[nz > 0]))
    w_minus = float(np.sum(ranks[nz < 0]))
    w_stat = min(w_plus, w_minus)

    if n <= 12:
        total = 1 << n
        obs = max(w_plus, w_minus)
        extreme = 0
        for mask in range(total):
            s = 0.0
            for bit in range(n):
                if (mask >> bit) & 1:
                    s += float(ranks[bit])
            if s >= obs - 1e-12 or (float(np.sum(ranks)) - s) >= obs - 1e-12:
                extreme += 1
        p_val = min(1.0, extreme / float(total))
        return round(w_stat, 3), round(p_val, 4)

    mean_w = n * (n + 1.0) / 4.0
    # Phương sai chuẩn có hiệu chỉnh ties: n(n+1)(2n+1)/24 - sum(t_g^3 - t_g)/48
    var_w = max(1e-12, n * (n + 1.0) * (2.0 * n + 1.0) / 24.0 - tie_corr / 48.0)
    sd_w = math.sqrt(var_w)
    z = (abs(w_plus - mean_w) - 0.5) / max(1e-12, sd_w)
    p_val = math.erfc(max(0.0, z) / math.sqrt(2.0))
    return round(w_stat, 3), round(max(0.0, min(1.0, p_val)), 4)


def paired_permutation_test_two_sided(
    sample_a: Sequence[float],
    sample_b: Sequence[float],
    n_resamples: int = 2000,
    seed: int = 42,
) -> float:
    """Kiểm định hoán vị đảo dấu hai phía (within-subjects exact nếu n<=12, Monte Carlo nếu n>12)."""
    a = np.asarray(sample_a, dtype=np.float64)
    b = np.asarray(sample_b, dtype=np.float64)
    if a.size < 2 or a.size != b.size:
        return 1.0
    diff = b - a
    obs = abs(float(np.mean(diff)))
    n = diff.size
    if n <= 12:
        total = 1 << n
        exceed = 0
        for mask in range(total):
            signs = np.array([1.0 if ((mask >> bit) & 1) else -1.0 for bit in range(n)], dtype=np.float64)
            if abs(float(np.mean(diff * signs))) >= obs - 1e-12:
                exceed += 1
        return round(exceed / float(total), 4)

    rng = np.random.default_rng(seed)
    exceed = 0
    for _ in range(n_resamples):
        signs = rng.choice([-1.0, 1.0], size=n)
        if abs(float(np.mean(diff * signs))) >= obs - 1e-12:
            exceed += 1
    return round((exceed + 1.0) / (n_resamples + 1.0), 4)


def friedman_test_within_subjects(matrix_n_by_k: Sequence[Sequence[float]]) -> Tuple[float, float]:
    """Kiểm định phi tham số Friedman có tie-correction & xác suất exact khi concordance hoàn hảo (W=1)."""
    mat = np.asarray(matrix_n_by_k, dtype=np.float64)
    if mat.ndim != 2 or mat.shape[0] < 2 or mat.shape[1] < 3:
        return 0.0, 1.0
    n, k = mat.shape
    rank_sums = np.zeros(k, dtype=np.float64)
    tie_sum_total = 0.0
    for row in mat:
        order = np.argsort(row)
        ranks = np.empty(k, dtype=np.float64)
        i = 0
        while i < k:
            j = i
            while j + 1 < k and abs(row[order[j + 1]] - row[order[i]]) <= 1e-12:
                j += 1
            t_g = j - i + 1
            if t_g > 1:
                tie_sum_total += float(t_g * (t_g * t_g - 1))
            avg_r = 0.5 * (i + j) + 1.0
            for idx in range(i, j + 1):
                ranks[order[idx]] = avg_r
            i = j + 1
        rank_sums += ranks

    tie_denom = float(n * k * (k * k - 1))
    tie_factor = 1.0 - (tie_sum_total / tie_denom) if tie_denom > 0 else 1.0
    if tie_factor <= 1e-12:
        return 0.0, 1.0

    q_raw = (12.0 / (n * k * (k + 1.0))) * float(np.sum(rank_sums ** 2)) - 3.0 * n * (k + 1.0)
    q_stat = max(0.0, q_raw / tie_factor)

    # Khi concordance hoàn hảo (W=1, n*(k-1) - q_stat <= 0): KHÔNG chia cho 1e-9 gây p=0.0 giả ở n=2, k=3!
    denom = n * (k - 1.0) - q_stat
    if denom <= 1e-9:
        if n <= 6 and k <= 5 and tie_sum_total <= 0.0:
            # Xác suất chính xác mọi hàng xếp cùng 1 thứ tự trong (k!)^n hoán vị = (k!)^{1-n}
            p_val = float(math.factorial(k)) ** (1 - n)
        else:
            p_val = _regularized_upper_gamma(0.5 * (k - 1), 0.5 * q_stat)
        return round(q_stat, 4), round(max(0.0, min(1.0, p_val)), 4)

    f_stat = ((n - 1.0) * q_stat) / denom
    df1 = float(k - 1)
    df2 = float((k - 1) * (n - 1))
    x = df2 / (df2 + df1 * max(0.0, f_stat))
    p_val = _regularized_incomplete_beta(0.5 * df2, 0.5 * df1, x)
    return round(q_stat, 4), round(max(0.0, min(1.0, p_val)), 4)


def holm_bonferroni_adjust(p_values: Sequence[float]) -> List[float]:
    """Hiệu chỉnh Holm-Bonferroni cho kiểm định đa cặp (multiple comparisons)."""
    m = len(p_values)
    if m == 0:
        return []
    indexed = sorted(enumerate(p_values), key=lambda item: item[1])
    adjusted = [1.0] * m
    running_max = 0.0
    for rank, (orig_idx, p) in enumerate(indexed):
        adj = min(1.0, max(running_max, float(p) * (m - rank)))
        running_max = adj
        adjusted[orig_idx] = round(adj, 4)
    return adjusted


def kendalls_w(q_stat: float, n: int, k: int) -> float:
    """Hệ số đồng thuận Kendall's W [0..1] — effect size chuẩn cho kiểm định Friedman."""
    denom = float(max(0, int(n)) * max(0, int(k) - 1))
    if denom <= 0.0 or not math.isfinite(q_stat):
        return 0.0
    return round(max(0.0, min(1.0, float(q_stat) / denom)), 4)


def cliffs_delta(sample_a: Sequence[float], sample_b: Sequence[float]) -> Tuple[float, str]:
    """Cliff's Delta [-1..1] & phân loại độ lớn Romano et al. (2006) — effect size phi tham số chuẩn CHI."""
    a = [float(x) for x in sample_a if math.isfinite(float(x))]
    b = [float(x) for x in sample_b if math.isfinite(float(x))]
    if not a or not b:
        return 0.0, "negligible"
    gt = 0
    lt = 0
    for vb in b:
        for va in a:
            if vb > va:
                gt += 1
            elif vb < va:
                lt += 1
    delta = (gt - lt) / float(len(a) * len(b))
    ad = abs(delta)
    if ad < 0.147:
        mag = "negligible"
    elif ad < 0.33:
        mag = "small"
    elif ad < 0.474:
        mag = "medium"
    else:
        mag = "large"
    return round(delta, 4), mag


def bootstrap_ci95(
    values: Sequence[float],
    *,
    n_boot: int = 2000,
    seed: int = 42,
) -> Tuple[float, float]:
    """Khoảng tin cậy 95% Percentile Bootstrap thuần NumPy (không phụ thuộc giả định phân phối chuẩn)."""
    arr = np.asarray([float(v) for v in values if math.isfinite(float(v))], dtype=np.float64)
    if arr.size == 0:
        return 0.0, 0.0
    if arr.size == 1 or float(np.std(arr)) <= 1e-12:
        val = round(float(arr[0]), 4)
        return val, val
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, arr.size, size=(max(200, int(n_boot)), arr.size))
    means = np.mean(arr[idx], axis=1)
    lo, hi = np.percentile(means, [2.5, 97.5])
    return round(float(lo), 4), round(float(hi), 4)


def tost_equivalence_test(
    sample_a: Sequence[float],
    sample_b: Sequence[float],
    delta_bound: float,
    alpha: float = 0.05,
) -> Dict[str, Any]:
    """Kiểm định tương đương hai phía (TOST — Lakens 2017) cho dữ liệu paired within-subjects."""
    a = np.asarray(sample_a, dtype=np.float64)
    b = np.asarray(sample_b, dtype=np.float64)
    bound = abs(float(delta_bound))
    if a.size < 2 or a.size != b.size or bound <= 0.0:
        return {"equivalent": False, "p_tost": 1.0, "p_lower": 1.0, "p_upper": 1.0, "mean_diff": 0.0, "bound": bound}
    diff = b - a
    mean_d = float(np.mean(diff))
    sd_d = float(np.std(diff, ddof=1))
    df = float(diff.size - 1)
    if sd_d <= 1e-12:
        eq = abs(mean_d) < bound
        return {
            "equivalent": bool(eq),
            "p_tost": 0.0 if eq else 1.0,
            "p_lower": 0.0 if mean_d > -bound else 1.0,
            "p_upper": 0.0 if mean_d < bound else 1.0,
            "mean_diff": round(mean_d, 4),
            "bound": round(bound, 4),
        }
    se = sd_d / math.sqrt(diff.size)
    t_lo = (mean_d + bound) / se
    t_hi = (mean_d - bound) / se
    # One-sided p-values from two-sided Student's t
    p2_lo = student_t_two_sided_p(t_lo, df)
    p_lo = (0.5 * p2_lo) if t_lo > 0 else (1.0 - 0.5 * p2_lo)
    p2_hi = student_t_two_sided_p(t_hi, df)
    p_hi = (0.5 * p2_hi) if t_hi < 0 else (1.0 - 0.5 * p2_hi)
    p_tost = max(p_lo, p_hi)
    return {
        "equivalent": bool(p_tost < alpha),
        "p_tost": round(p_tost, 4),
        "p_lower": round(p_lo, 4),
        "p_upper": round(p_hi, 4),
        "mean_diff": round(mean_d, 4),
        "bound": round(bound, 4),
        "t_lower": round(t_lo, 4),
        "t_upper": round(t_hi, 4),
    }


def _mean_sd_ci95(values: Sequence[float]) -> Tuple[float, float, float]:
    """Tính Mean, SD và 95% CI bằng Student's t_{0.975, n-1} (chuẩn khoa học với mọi n >= 2)."""
    if not values:
        return 0.0, 0.0, 0.0
    m = float(sum(values) / len(values))
    if len(values) < 2:
        return m, 0.0, 0.0
    sd = float(statistics.stdev(values))
    t_crit = student_t_crit_95(len(values) - 1)
    ci95 = t_crit * sd / math.sqrt(len(values))
    return m, sd, ci95


def _ols_regression(xs: Sequence[float], ys: Sequence[float]) -> Tuple[float, float, float]:
    n = len(xs)
    if n < 2:
        return (float(ys[0]) if ys else 0.0), 0.0, 0.0
    mx = sum(xs) / n
    my = sum(ys) / n
    ss_xx = sum((x - mx) ** 2 for x in xs)
    ss_yy = sum((y - my) ** 2 for y in ys)
    ss_xy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    if ss_xx <= 1e-12:
        return my, 0.0, 0.0
    slope = ss_xy / ss_xx
    intercept = my - slope * mx
    if ss_yy <= 1e-12:
        return intercept, slope, 0.0
    ss_res = sum((y - (intercept + slope * x)) ** 2 for x, y in zip(xs, ys))
    r2 = max(0.0, min(1.0, 1.0 - ss_res / ss_yy))
    return intercept, slope, r2


def _compute_error_rate(items: Sequence[FittsTrial]) -> float:
    if not items:
        return 0.0
    if any(t.hit is not None for t in items):
        misses_count = sum(1 for t in items if (t.hit is False) or (t.hit is None and t.misses > 0))
        return misses_count / len(items)
    total_misses = sum(int(t.misses) for t in items)
    return total_misses / (len(items) + total_misses) if (len(items) + total_misses) > 0 else 0.0


def compute_iso_block_metrics(trials: Sequence[FittsTrial]) -> List[FittsBlockMetrics]:
    """Tính chuẩn ISO 9241-9 riêng cho từng block (participant, session, distance_px, width_px)."""
    blocks: Dict[Tuple[str, int, float, float], List[FittsTrial]] = {}
    for t in trials:
        sess = max(1, int(getattr(t, "session", 1) or 1))
        key = (t.participant, sess, round(float(t.distance_px), 1), round(float(t.width_px), 1))
        blocks.setdefault(key, []).append(t)

    metrics: List[FittsBlockMetrics] = []
    for (part, sess, d_nom, w_nom), items in blocks.items():
        n = len(items)
        mean_mt = sum(float(t.movement_time_sec) for t in items) / n
        mean_id = sum(float(t.id_bits) for t in items) / n
        err_rate = _compute_error_rate(items)

        dxs = [float(t.signed_dx_px) for t in items]
        aes = [float(t.effective_distance_px) for t in items if t.effective_distance_px is not None and t.effective_distance_px > 0]
        degenerate = False

        if n >= 2 and any(abs(v) > 1e-6 for v in dxs):
            sd_x = float(statistics.stdev(dxs))
            if sd_x <= 1e-6:
                # SDx == 0 (mọi click rơi trùng hệt 1 tọa độ): fallback W danh nghĩa thay vì ép 4px tạo TPe ảo
                we = max(1.0, w_nom)
                degenerate = True
            else:
                we = max(1.0, 4.133 * sd_x)
            de = max(10.0, (sum(aes) / len(aes)) if aes else (d_nom + sum(dxs) / n))
        else:
            we = max(1.0, w_nom)
            de = max(10.0, (sum(aes) / len(aes)) if aes else d_nom)

        id_e = math.log2(de / we + 1.0)
        tp = mean_id / mean_mt if mean_mt > 1e-6 else 0.0
        tp_e = id_e / mean_mt if mean_mt > 1e-6 else 0.0
        metrics.append(
            FittsBlockMetrics(
                participant=part,
                distance_px=d_nom,
                width_px=w_nom,
                n_trials=n,
                mean_mt_sec=mean_mt,
                nominal_id_bits=mean_id,
                effective_distance_px=de,
                effective_width_px=we,
                effective_id_bits=id_e,
                throughput_bps=tp,
                effective_throughput_bps=tp_e,
                error_rate=err_rate,
                degenerate_we=degenerate,
                session=sess,
            )
        )
    return metrics


def _opt_mean(values: Sequence[Optional[float]]) -> Optional[float]:
    clean = [float(v) for v in values if v is not None and math.isfinite(float(v))]
    return round(sum(clean) / len(clean), 3) if clean else None


def compute_fitts_regression(
    trials: Sequence[FittsTrial],
    condition: str = "",
) -> FittsRegression:
    """Tính hồi quy OLS MT = a + b·ID, hồi quy ISO MT = a_e + b_e·ID_e, Student's t 95% CI & MacKenzie 2001."""
    label = condition or (trials[0].condition if trials else "default")
    if not trials:
        return FittsRegression(
            label, 0, 0, 0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0
        )

    n = len(trials)
    ids = [float(t.id_bits) for t in trials]
    mts = [float(t.movement_time_sec) for t in trials]
    mean_id = sum(ids) / n
    mean_mt, sd_mt, ci95_mt = _mean_sd_ci95(mts)
    error_rate = _compute_error_rate(trials)

    intercept_a, slope_b, r2_trial = _ols_regression(ids, mts)
    ip_bps = (1.0 / slope_b) if slope_b > 1e-6 else 0.0

    by_id: Dict[float, List[float]] = {}
    for x, y in zip(ids, mts):
        by_id.setdefault(round(x, 3), []).append(y)
    mean_xs = sorted(by_id.keys())
    mean_ys = [sum(by_id[k]) / len(by_id[k]) for k in mean_xs]
    _, _, r2_mean = _ols_regression(mean_xs, mean_ys) if len(mean_xs) >= 2 else (intercept_a, slope_b, r2_trial)

    blocks = compute_iso_block_metrics(trials)
    participants = {t.participant for t in trials}
    warns: List[str] = []

    if all(t.hit is None for t in trials) and error_rate > 0.04:
        warns.append("Retry mode (hit=None) có error_rate > 4%: We/TPe có thể bị lạc quan nhẹ do cắt cụt endpoint.")
    if any(b.n_trials < 15 for b in blocks) and len(blocks) >= 1 and max(b.n_trials for b in blocks) >= 2:
        warns.append("Có block < 15 trial (ISO 9241-9 khuyến nghị >= 15 trial/block để ổn định We).")
    if any(b.degenerate_we for b in blocks):
        warns.append("Phát hiện block có SDx = 0 (degenerate We), đã fallback sang W danh nghĩa.")

    multi_trial_blocks = [b for b in blocks if b.n_trials >= 2]
    use_blocks = multi_trial_blocks if len(multi_trial_blocks) >= 2 else blocks
    ci_unit = "block"

    if multi_trial_blocks:
        we = sum(b.effective_width_px for b in use_blocks) / len(use_blocks)
        id_e = sum(b.effective_id_bits for b in use_blocks) / len(use_blocks)
        ide_xs = [b.effective_id_bits for b in use_blocks]
        ide_ys = [b.mean_mt_sec for b in use_blocks]
        a_ide, b_ide, r2_ide = _ols_regression(ide_xs, ide_ys) if len(use_blocks) >= 2 else (intercept_a, slope_b, r2_trial)

        if len(participants) >= 2:
            # Chống Pseudoreplication (Soukoreff & MacKenzie 2004): gom trung bình theo từng participant trước (df = P - 1)
            ci_unit = "participant"
            p_tp_map: Dict[str, List[float]] = {}
            p_tpe_map: Dict[str, List[float]] = {}
            p_mt_map: Dict[str, List[float]] = {}
            for b in use_blocks:
                p_tp_map.setdefault(b.participant, []).append(b.throughput_bps)
                p_tpe_map.setdefault(b.participant, []).append(b.effective_throughput_bps)
                p_mt_map.setdefault(b.participant, []).append(b.mean_mt_sec)
            p_tps = [sum(v) / len(v) for v in p_tp_map.values()]
            p_tpes = [sum(v) / len(v) for v in p_tpe_map.values()]
            p_mts = [sum(v) / len(v) for v in p_mt_map.values()]
            mean_tp, sd_tp, ci95_tp = _mean_sd_ci95(p_tps)
            mean_tpe, sd_tpe, ci95_tpe = _mean_sd_ci95(p_tpes)
            mean_mt, sd_mt, ci95_mt = _mean_sd_ci95(p_mts)
        else:
            tp_vals = [b.throughput_bps for b in use_blocks]
            tpe_vals = [b.effective_throughput_bps for b in use_blocks]
            mean_tp, sd_tp, ci95_tp = _mean_sd_ci95(tp_vals)
            mean_tpe, sd_tpe, ci95_tpe = _mean_sd_ci95(tpe_vals)
    else:
        mean_tp = mean_id / mean_mt if mean_mt > 1e-6 else 0.0
        sd_tp, ci95_tp = 0.0, 0.0
        dxs = [float(t.signed_dx_px) for t in trials]
        mean_d = sum(float(t.distance_px) for t in trials) / n
        if n >= 2 and any(abs(v) > 1e-6 for v in dxs):
            sd_x = float(statistics.stdev(dxs))
            we = max(1.0, 4.133 * sd_x) if sd_x > 1e-6 else (sum(float(t.width_px) for t in trials) / n)
            id_e = math.log2(mean_d / we + 1.0)
            mean_tpe = id_e / mean_mt if mean_mt > 1e-6 else 0.0
        else:
            we = sum(float(t.width_px) for t in trials) / n
            id_e = mean_id
            mean_tpe = mean_tp
        sd_tpe, ci95_tpe = 0.0, 0.0
        a_ide, b_ide, r2_ide = intercept_a, slope_b, r2_trial
        if len(participants) >= 2:
            ci_unit = "participant"
            p_mt_map2: Dict[str, List[float]] = {}
            for t in trials:
                p_mt_map2.setdefault(t.participant, []).append(float(t.movement_time_sec))
            mean_mt, sd_mt, ci95_mt = _mean_sd_ci95([sum(v) / len(v) for v in p_mt_map2.values()])

    return FittsRegression(
        condition=label,
        n_trials=n,
        n_blocks=len(blocks),
        n_participants=len(participants),
        mean_id_bits=round(mean_id, 4),
        mean_mt_sec=round(mean_mt, 4),
        sd_mt_sec=round(sd_mt, 4),
        ci95_mt_sec=round(ci95_mt, 4),
        throughput_bps=round(mean_tp, 3),
        sd_throughput_bps=round(sd_tp, 3),
        ci95_throughput_bps=round(ci95_tp, 3),
        effective_width_px=round(we, 2),
        effective_id_bits=round(id_e, 4),
        effective_throughput_bps=round(mean_tpe, 3),
        sd_effective_tp_bps=round(sd_tpe, 3),
        ci95_effective_tp_bps=round(ci95_tpe, 3),
        error_rate=round(error_rate, 4),
        intercept_a=round(intercept_a, 4),
        slope_b=round(slope_b, 4),
        r_squared=round(r2_trial, 4),
        r_squared_mean=round(r2_mean, 4),
        ip_bits_per_sec=round(ip_bps, 3),
        intercept_a_ide=round(a_ide, 4),
        slope_b_ide=round(b_ide, 4),
        r_squared_ide=round(r2_ide, 4),
        mean_tre=_opt_mean([float(t.tre) if t.tre is not None else None for t in trials]),
        mean_tac=_opt_mean([float(t.tac) if t.tac is not None else None for t in trials]),
        mean_mdc=_opt_mean([float(t.mdc) if t.mdc is not None else None for t in trials]),
        mean_odc=_opt_mean([float(t.odc) if t.odc is not None else None for t in trials]),
        mean_mv_px=_opt_mean([t.mv_px for t in trials]),
        mean_me_px=_opt_mean([t.me_px for t in trials]),
        mean_mo_px=_opt_mean([t.mo_px for t in trials]),
        ci_aggregation_unit=ci_unit,
        warnings=tuple(warns),
    )


def permutation_test_two_sided(
    sample_a: Sequence[float],
    sample_b: Sequence[float],
    n_resamples: int = 2000,
    seed: int = 42,
) -> Tuple[float, float]:
    """Kiểm định hoán vị hai phía (unpaired) + Cohen's d thuần NumPy."""
    a = np.asarray(sample_a, dtype=np.float64)
    b = np.asarray(sample_b, dtype=np.float64)
    if a.size < 2 or b.size < 2:
        return 1.0, 0.0

    mean_a, mean_b = float(np.mean(a)), float(np.mean(b))
    obs_diff = abs(mean_b - mean_a)

    var_a = float(np.var(a, ddof=1))
    var_b = float(np.var(b, ddof=1))
    pooled_var = ((a.size - 1) * var_a + (b.size - 1) * var_b) / max(1, a.size + b.size - 2)
    cohens_d = (mean_b - mean_a) / math.sqrt(pooled_var) if pooled_var > 1e-12 else 0.0

    combined = np.concatenate([a, b])
    na = a.size
    rng = np.random.default_rng(seed)
    exceed = 0
    for _ in range(n_resamples):
        perm = rng.permutation(combined)
        diff = abs(float(np.mean(perm[na:])) - float(np.mean(perm[:na])))
        if diff >= obs_diff - 1e-12:
            exceed += 1
    p_value = (exceed + 1.0) / (n_resamples + 1.0)
    return round(p_value, 4), round(cohens_d, 3)


def _unrounded_participant_metrics(items: Sequence[FittsTrial]) -> Dict[str, Tuple[float, float]]:
    """Tính `(effective_tp, mean_mt)` chưa làm tròn cho từng participant (tránh lỗi làm tròn & gọi lặp hồi quy)."""
    grouped_p: Dict[str, List[FittsTrial]] = {}
    for t in items:
        grouped_p.setdefault(t.participant, []).append(t)
    out: Dict[str, Tuple[float, float]] = {}
    for p, p_trials in grouped_p.items():
        blocks = compute_iso_block_metrics(p_trials)
        multi = [b for b in blocks if b.n_trials >= 2]
        use_b = multi if len(multi) >= 2 else blocks
        if multi:
            tpe = sum(b.effective_throughput_bps for b in use_b) / len(use_b)
            mt = sum(b.mean_mt_sec for b in use_b) / len(use_b)
        else:
            mt = sum(float(t.movement_time_sec) for t in p_trials) / max(1, len(p_trials))
            mean_id = sum(float(t.id_bits) for t in p_trials) / max(1, len(p_trials))
            tpe = mean_id / mt if mt > 1e-6 else 0.0
        out[p] = (tpe, mt)
    return out


def compare_fitts_conditions(
    grouped_trials: Dict[str, Sequence[FittsTrial]],
    *,
    all_pairs: bool = True,
) -> List[FittsPairwiseComparison]:
    """So sánh thống kê All-Pairs (hoặc so với Baseline) tự nhận diện within-subjects + Holm-Bonferroni."""
    conds = [c for c, items in grouped_trials.items() if items]
    if len(conds) < 2:
        return []

    results: List[FittsPairwiseComparison] = []
    part_maps: Dict[str, Dict[str, Tuple[float, float]]] = {
        c: _unrounded_participant_metrics(grouped_trials[c]) for c in conds
    }

    def _fallback_unit_series(items: Sequence[FittsTrial]) -> Tuple[List[float], List[float]]:
        blocks = compute_iso_block_metrics(items)
        if len(blocks) >= 2:
            return [b.effective_throughput_bps for b in blocks], [b.mean_mt_sec for b in blocks]
        return [t.id_bits / max(0.01, t.movement_time_sec) for t in items], [t.movement_time_sec for t in items]

    pairs: List[Tuple[str, str]] = []
    if all_pairs:
        for i in range(len(conds)):
            for j in range(i + 1, len(conds)):
                pairs.append((conds[i], conds[j]))
    else:
        for other in conds[1:]:
            pairs.append((conds[0], other))

    for base_cond, other in pairs:
        base_trials = grouped_trials[base_cond]
        oth_trials = grouped_trials[other]
        base_map = part_maps[base_cond]
        oth_map = part_maps[other]
        common_parts = sorted(set(base_map.keys()) & set(oth_map.keys()))

        design_label = "unpaired"
        if len(common_parts) >= 2:
            a_tpe = [base_map[p][0] for p in common_parts]
            b_tpe = [oth_map[p][0] for p in common_parts]
            a_mt = [base_map[p][1] for p in common_parts]
            b_mt = [oth_map[p][1] for p in common_parts]
            paired = True
            design_label = "within-subjects (paired)"
        elif len(base_map) >= 2 and len(oth_map) >= 2:
            a_tpe = [base_map[p][0] for p in sorted(base_map.keys())]
            b_tpe = [oth_map[p][0] for p in sorted(oth_map.keys())]
            a_mt = [base_map[p][1] for p in sorted(base_map.keys())]
            b_mt = [oth_map[p][1] for p in sorted(oth_map.keys())]
            paired = False
        else:
            a_tpe, a_mt = _fallback_unit_series(base_trials)
            b_tpe, b_mt = _fallback_unit_series(oth_trials)
            paired = False
            if len(common_parts) == 1:
                design_label = "unpaired (1-participant block-level)"

        for metric_name, unit, sa, sb in (
            ("Effective TP", "bits/s", a_tpe, b_tpe),
            ("Movement Time", "s", a_mt, b_mt),
        ):
            ma = sum(sa) / max(1, len(sa))
            mb = sum(sb) / max(1, len(sb))
            delta_pct = ((mb - ma) / max(1e-6, ma)) * 100.0
            c_del, c_mag = cliffs_delta(sa, sb)
            if paired:
                t_val, p_t, dz = paired_t_test(sa, sb)
                _w, p_wil = wilcoxon_signed_rank_test(sa, sb)
                p_perm = paired_permutation_test_two_sided(sa, sb)
                results.append(
                    FittsPairwiseComparison(
                        cond_a=base_cond,
                        cond_b=other,
                        metric=metric_name,
                        mean_a=round(ma, 3),
                        mean_b=round(mb, 3),
                        delta_pct=round(delta_pct, 1),
                        cohens_d=dz,
                        p_value=p_t,
                        unit=unit,
                        design=design_label,
                        p_value_adjusted=p_t,
                        p_value_wilcoxon=p_wil,
                        p_value_perm=p_perm,
                        t_stat=t_val,
                        n_units=len(sa),
                        cliffs_delta=c_del,
                        cliffs_magnitude=c_mag,
                    )
                )
            else:
                p_perm, d_pool = permutation_test_two_sided(sa, sb)
                results.append(
                    FittsPairwiseComparison(
                        cond_a=base_cond,
                        cond_b=other,
                        metric=metric_name,
                        mean_a=round(ma, 3),
                        mean_b=round(mb, 3),
                        delta_pct=round(delta_pct, 1),
                        cohens_d=d_pool,
                        p_value=p_perm,
                        unit=unit,
                        design=design_label,
                        p_value_adjusted=p_perm,
                        p_value_wilcoxon=None,
                        p_value_perm=p_perm,
                        t_stat=None,
                        n_units=min(len(sa), len(sb)),
                        cliffs_delta=c_del,
                        cliffs_magnitude=c_mag,
                    )
                )

    for metric_name in ("Effective TP", "Movement Time"):
        idxs = [i for i, c in enumerate(results) if c.metric == metric_name]
        if len(idxs) >= 2:
            adj = holm_bonferroni_adjust([results[i].p_value for i in idxs])
            for i, p_adj in zip(idxs, adj):
                results[i].p_value_adjusted = p_adj

    return results


def compute_fitts_summary(trials: Sequence[FittsTrial]) -> dict[str, float]:
    """Tóm tắt chỉ số Fitts's Law (tương thích ngược v1 + bổ sung hồi quy R² & TPe)."""
    reg = compute_fitts_regression(trials)
    return {
        "mean_mt_sec": reg.mean_mt_sec,
        "throughput_bps": reg.throughput_bps,
        "effective_throughput_bps": reg.effective_throughput_bps,
        "error_rate": reg.error_rate,
        "intercept_a": reg.intercept_a,
        "slope_b": reg.slope_b,
        "r_squared": reg.r_squared,
        "r_squared_mean": reg.r_squared_mean,
        "r_squared_ide": reg.r_squared_ide,
    }


def save_fitts_csv(trials: Sequence[FittsTrial], output_csv: Path) -> Path:
    output_csv.parent.mkdir(parents=True, exist_ok=True)
    with output_csv.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(
            [
                "trial",
                "condition",
                "participant",
                "distance_px",
                "width_px",
                "id_bits",
                "movement_time_sec",
                "misses",
                "endpoint_error_px",
                "signed_dx_px",
                "hit",
                "effective_distance_px",
                "tre",
                "tac",
                "mdc",
                "odc",
                "mv_px",
                "me_px",
                "mo_px",
                "session",
                "outlier_reason",
            ]
        )
        for t in trials:
            hit_str = "" if t.hit is None else ("1" if t.hit else "0")
            writer.writerow(
                [
                    t.trial_index,
                    t.condition,
                    t.participant,
                    round(t.distance_px, 2),
                    round(t.width_px, 2),
                    round(t.id_bits, 4),
                    round(t.movement_time_sec, 4),
                    int(t.misses),
                    round(t.endpoint_error_px, 2),
                    round(t.signed_dx_px, 2),
                    hit_str,
                    "" if t.effective_distance_px is None else round(t.effective_distance_px, 2),
                    "" if t.tre is None else int(t.tre),
                    "" if t.tac is None else int(t.tac),
                    "" if t.mdc is None else int(t.mdc),
                    "" if t.odc is None else int(t.odc),
                    "" if t.mv_px is None else round(t.mv_px, 2),
                    "" if t.me_px is None else round(t.me_px, 2),
                    "" if t.mo_px is None else round(t.mo_px, 2),
                    int(getattr(t, "session", 1) or 1),
                    str(getattr(t, "outlier_reason", "") or ""),
                ]
            )
    return output_csv


def _opt_float_cell(row: Dict[str, Any], key: str) -> Optional[float]:
    raw = (row.get(key) or "").strip()
    if not raw:
        return None
    try:
        v = float(raw)
        return v if math.isfinite(v) else None
    except ValueError:
        return None


def _opt_int_cell(row: Dict[str, Any], key: str) -> Optional[int]:
    v = _opt_float_cell(row, key)
    return int(round(v)) if v is not None else None


def load_fitts_csv(path: Path, default_condition: Optional[str] = None) -> List[FittsTrial]:
    """Đọc CSV kết quả Fitts's Law (hỗ trợ UTF-8 BOM từ Excel, bỏ qua dòng lỗi/NaN/<=0, đọc đủ cột MacKenzie)."""
    fallback_cond = default_condition or path.stem
    trials: List[FittsTrial] = []
    required = {"distance_px", "width_px", "id_bits", "movement_time_sec"}
    with path.open("r", newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        if not reader.fieldnames or not required.issubset(set(reader.fieldnames)):
            raise ValueError(f"CSV thiếu cột bắt buộc {sorted(required)}: {path}")
        for row in reader:
            if not row:
                continue
            try:
                dist = float(row["distance_px"])
                width = float(row["width_px"])
                id_bits = float(row["id_bits"])
                mt = float(row["movement_time_sec"])
                raw_misses = _opt_int_cell(row, "misses")
                misses = max(0, raw_misses if raw_misses is not None else 0)
                err_px = float(row.get("endpoint_error_px") or 0.0)
                sdx_px = float(row.get("signed_dx_px") or 0.0)
            except (TypeError, ValueError, OverflowError):
                continue

            if not all(math.isfinite(v) for v in (dist, width, id_bits, mt, err_px, sdx_px)):
                continue
            if dist <= 0.0 or width <= 0.0 or id_bits <= 0.0 or mt <= 0.0:
                continue

            raw_hit = (row.get("hit") or "").strip().lower()
            parsed_hit: Optional[bool] = None
            if raw_hit in ("1", "true", "yes"):
                parsed_hit = True
            elif raw_hit in ("0", "false", "no"):
                parsed_hit = False

            trials.append(
                FittsTrial(
                    trial_index=_opt_int_cell(row, "trial") or (len(trials) + 1),
                    distance_px=dist,
                    width_px=width,
                    id_bits=id_bits,
                    movement_time_sec=mt,
                    misses=misses,
                    condition=(row.get("condition") or fallback_cond).strip() or fallback_cond,
                    participant=(row.get("participant") or "P01").strip() or "P01",
                    endpoint_error_px=err_px,
                    signed_dx_px=sdx_px,
                    hit=parsed_hit,
                    effective_distance_px=_opt_float_cell(row, "effective_distance_px"),
                    tre=_opt_int_cell(row, "tre"),
                    tac=_opt_int_cell(row, "tac"),
                    mdc=_opt_int_cell(row, "mdc"),
                    odc=_opt_int_cell(row, "odc"),
                    mv_px=_opt_float_cell(row, "mv_px"),
                    me_px=_opt_float_cell(row, "me_px"),
                    mo_px=_opt_float_cell(row, "mo_px"),
                    session=max(1, _opt_int_cell(row, "session") or 1),
                    outlier_reason=(row.get("outlier_reason") or "").strip(),
                )
            )
    return trials


def detect_and_filter_outliers(
    trials: Sequence[FittsTrial],
    policy: str = "flag",
) -> Tuple[List[FittsTrial], Dict[str, Any]]:
    """Phát hiện và xử lý ngoại lai chuẩn ISO 9241-9 (double-click <120ms, Ae < 0.5A, |dx| > 3*SDx, MT > med+3.5*MAD).

    `policy`: `"keep"` (giữ nguyên), `"flag"` (gắn cờ `outlier_reason` & giữ), `"exclude"` (loại khỏi phân tích).
    """
    pol = (policy or "flag").strip().lower()
    if pol not in ("keep", "flag", "exclude"):
        pol = "flag"

    blocks: Dict[Tuple[str, str, float, float], List[FittsTrial]] = {}
    for t in trials:
        k = (t.condition, t.participant, round(float(t.distance_px), 1), round(float(t.width_px), 1))
        blocks.setdefault(k, []).append(t)

    block_stats: Dict[Tuple[str, str, float, float], Tuple[float, float, float, float]] = {}
    for k, items in blocks.items():
        dxs = [float(t.signed_dx_px) for t in items]
        mts = [float(t.movement_time_sec) for t in items]
        mean_dx = sum(dxs) / len(dxs)
        sd_dx = float(statistics.stdev(dxs)) if len(dxs) >= 3 else 0.0
        med_mt = float(statistics.median(mts))
        mad_mt = float(statistics.median(abs(m - med_mt) for m in mts)) * 1.4826 if len(mts) >= 3 else 0.0
        block_stats[k] = (mean_dx, sd_dx, med_mt, mad_mt)

    out_trials: List[FittsTrial] = []
    flagged_count = 0
    excluded_count = 0
    reasons_hist: Dict[str, int] = {}

    for t in trials:
        k = (t.condition, t.participant, round(float(t.distance_px), 1), round(float(t.width_px), 1))
        mean_dx, sd_dx, med_mt, mad_mt = block_stats[k]
        reasons: List[str] = []
        if float(t.movement_time_sec) < 0.12:
            reasons.append("mt<120ms")
        if t.effective_distance_px is not None and float(t.effective_distance_px) < 0.5 * float(t.distance_px):
            reasons.append("ae<0.5A")
        if sd_dx > 1e-6 and abs(float(t.signed_dx_px) - mean_dx) > 3.0 * sd_dx:
            reasons.append("|dx|>3SD")
        if mad_mt > 0.02 and float(t.movement_time_sec) > med_mt + max(1.0, 3.5 * mad_mt):
            reasons.append("mt_high")

        reason_str = ";".join(reasons)
        if reasons:
            flagged_count += 1
            for r in reasons:
                reasons_hist[r] = reasons_hist.get(r, 0) + 1

        cloned = FittsTrial(**asdict(t))
        if pol == "flag":
            cloned.outlier_reason = reason_str
            out_trials.append(cloned)
        elif pol == "exclude":
            if reasons:
                excluded_count += 1
            else:
                cloned.outlier_reason = ""
                out_trials.append(cloned)
        else:
            out_trials.append(cloned)

    stats = {
        "policy": pol,
        "total_input": len(trials),
        "flagged": flagged_count,
        "excluded": excluded_count,
        "kept": len(out_trials),
        "reasons": reasons_hist,
    }
    return out_trials, stats


def anonymize_trials(
    trials: Sequence[FittsTrial],
    *,
    salt: str = "sense-irb-v4",
) -> Tuple[List[FittsTrial], Dict[str, str]]:
    """Ẩn danh một chiều mã participant (SHA-256 salted -> S01_<hash6>) phục vụ đạo đức nghiên cứu IRB."""
    mapping: Dict[str, str] = {}
    out: List[FittsTrial] = []
    for t in trials:
        orig = str(t.participant)
        if orig not in mapping:
            digest = hashlib.sha256(f"{salt}:{orig}".encode("utf-8")).hexdigest()[:6].upper()
            mapping[orig] = f"S{len(mapping) + 1:02d}_{digest}"
        cloned = FittsTrial(**asdict(t))
        cloned.participant = mapping[orig]
        out.append(cloned)
    return out, mapping


def fit_power_law_of_practice(trials: Sequence[FittsTrial]) -> Optional[Dict[str, Any]]:
    """Khớp đường cong học tập dọc Power Law of Practice: TPe(s) = TP_max - c * s^(-alpha) qua nhiều session."""
    by_session: Dict[int, List[FittsTrial]] = {}
    for t in trials:
        s = max(1, int(getattr(t, "session", 1) or 1))
        by_session.setdefault(s, []).append(t)
    sessions = sorted(by_session.keys())
    if len(sessions) < 3:
        return None

    xs = np.array(sessions, dtype=np.float64)
    ys = np.array(
        [compute_fitts_regression(by_session[s]).effective_throughput_bps for s in sessions],
        dtype=np.float64,
    )
    if float(np.std(ys)) <= 1e-9:
        return {
            "sessions": [{"session": int(s), "effective_tp_bps": round(float(y), 3)} for s, y in zip(sessions, ys)],
            "tp_max": round(float(ys[-1]), 3),
            "c": 0.0,
            "alpha": 0.0,
            "r_squared": 0.0,
        }

    best_sse = float("inf")
    best_params = (float(np.max(ys)), 0.0, 0.3)
    for alpha in np.linspace(0.05, 2.0, 80):
        basis = -(xs ** (-float(alpha)))
        A = np.column_stack([np.ones_like(basis), basis])
        try:
            coef, *_ = np.linalg.lstsq(A, ys, rcond=None)
        except np.linalg.LinAlgError:
            continue
        tp_max_cand, c_cand = float(coef[0]), float(coef[1])
        pred = tp_max_cand + c_cand * basis
        sse = float(np.sum((ys - pred) ** 2))
        if sse < best_sse:
            best_sse = sse
            best_params = (tp_max_cand, c_cand, float(alpha))

    tp_max, c_val, alpha_val = best_params
    ss_tot = float(np.sum((ys - float(np.mean(ys))) ** 2))
    r2 = max(0.0, min(1.0, 1.0 - best_sse / max(1e-12, ss_tot)))
    return {
        "sessions": [{"session": int(s), "effective_tp_bps": round(float(y), 3)} for s, y in zip(sessions, ys)],
        "tp_max": round(tp_max, 3),
        "c": round(c_val, 3),
        "alpha": round(alpha_val, 3),
        "r_squared": round(r2, 4),
    }


def _sanitize_json_value(obj: Any) -> Any:
    """Chuyển NaN/Infinity thành None để `json.dumps(..., allow_nan=False)` không bao giờ crash."""
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {str(k): _sanitize_json_value(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_sanitize_json_value(v) for v in obj]
    return obj


def generate_reproducibility_manifest(
    output_manifest: Path,
    *,
    input_csvs: Sequence[Path] = (),
    profile_path: Optional[Path] = None,
    outlier_stats: Optional[Dict[str, Any]] = None,
    anonymized: bool = False,
    seed: Optional[int] = None,
    extra: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Tạo file Reproducibility Manifest (`fitts_manifest.json`) phục vụ kiểm định & tái lập bài báo CHI/TOCHI."""
    def _sha256_file(p: Path) -> Optional[str]:
        if not p.is_file():
            return None
        try:
            return hashlib.sha256(p.read_bytes()).hexdigest()
        except OSError:
            return None

    manifest: Dict[str, Any] = {
        "schema": "sense-reproducibility-manifest-v1",
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "sense_version": SENSE_VERSION,
        "environment": {
            "python_version": platform.python_version(),
            "platform": platform.platform(),
            "numpy_version": getattr(np, "__version__", "unknown"),
        },
        "profile": {
            "path": str(profile_path) if profile_path else None,
            "sha256": _sha256_file(profile_path) if profile_path else None,
        },
        "inputs": [
            {"file": p.name, "sha256": _sha256_file(p)} for p in input_csvs
        ],
        "outlier_processing": outlier_stats or {"policy": "keep"},
        "anonymized": bool(anonymized),
        "random_seed": seed,
    }
    if extra:
        manifest["extra"] = extra

    clean = _sanitize_json_value(manifest)
    output_manifest.parent.mkdir(parents=True, exist_ok=True)
    output_manifest.write_text(json.dumps(clean, indent=2, ensure_ascii=False, allow_nan=False), encoding="utf-8")
    return clean


def group_trials_by_condition(trials: Sequence[FittsTrial]) -> Dict[str, List[FittsTrial]]:
    grouped: Dict[str, List[FittsTrial]] = {}
    for t in trials:
        grouped.setdefault(t.condition, []).append(t)
    return grouped


def _escape_md_cell(text: str) -> str:
    return str(text).replace("|", r"\|").replace("\n", " ")


def _escape_latex(text: str) -> str:
    """Escape đầy đủ 10 ký tự đặc biệt của LaTeX trong 1 lượt duyệt (không double-escape)."""
    mapping = {
        "\\": r"\textbackslash{}",
        "&": r"\&",
        "%": r"\%",
        "$": r"\$",
        "#": r"\#",
        "_": r"\_",
        "{": r"\{",
        "}": r"\}",
        "~": r"\textasciitilde{}",
        "^": r"\textasciicircum{}",
    }
    return "".join(mapping.get(ch, ch) for ch in str(text))


def generate_apa7_summary(
    grouped_trials: Dict[str, Sequence[FittsTrial]],
    *,
    survey_responses: Optional[Sequence[SurveyResponse]] = None,
) -> str:
    """Sinh đoạn văn tường thuật thống kê chuẩn APA 7th Edition sẵn sàng trích dẫn vào bài báo CHI/TOCHI."""
    conds = [c for c, items in grouped_trials.items() if items]
    if not conds:
        return ""
    regs = [compute_fitts_regression(grouped_trials[c], condition=c) for c in conds]
    sentences: List[str] = []

    desc_parts = [
        f"{r.condition} (M = {r.effective_throughput_bps:.2f} bits/s, SD = {r.sd_effective_tp_bps:.2f}, R² = {r.r_squared:.2f})"
        for r in regs
    ]
    sentences.append("Descriptive ISO 9241-9 effective throughput across conditions was: " + "; ".join(desc_parts) + ".")

    if len(conds) >= 3:
        part_sets = [{t.participant for t in grouped_trials[c]} for c in conds]
        common = sorted(set.intersection(*part_sets)) if part_sets else []
        if len(common) >= 2:
            mat = [
                [_unrounded_participant_metrics([t for t in grouped_trials[c] if t.participant == p])[p][0] for c in conds]
                for p in common
            ]
            q_stat, p_val = friedman_test_within_subjects(mat)
            w_val = kendalls_w(q_stat, len(common), len(conds))
            verdict = "a statistically significant" if p_val < 0.05 else "no statistically significant"
            p_str = "< .001" if p_val < 0.001 else f"= {p_val:.3f}"
            sentences.append(
                f"A Friedman test revealed {verdict} effect of condition on effective throughput, "
                f"χ²({len(conds) - 1}, N = {len(common)}) = {q_stat:.2f}, p {p_str}, Kendall's W = {w_val:.2f}."
            )

    comps = [c for c in compare_fitts_conditions(grouped_trials) if c.metric == "Effective TP"]
    for c in comps:
        p_adj = "< .001" if c.p_value_adjusted < 0.001 else f"= {c.p_value_adjusted:.3f}"
        if c.t_stat is not None and c.n_units >= 2:
            sentences.append(
                f"Post-hoc paired comparison ({c.cond_b} vs. {c.cond_a}): "
                f"t({c.n_units - 1}) = {c.t_stat:.2f}, p_Holm {p_adj}, d_z = {c.cohens_d:.2f}, "
                f"Cliff's δ = {c.cliffs_delta or 0.0:.2f} ({c.cliffs_magnitude})."
            )
        else:
            sentences.append(
                f"Unpaired comparison ({c.cond_b} vs. {c.cond_a}): "
                f"Δ = {c.delta_pct:+.1f}%, p_Holm {p_adj}, d = {c.cohens_d:.2f}, "
                f"Cliff's δ = {c.cliffs_delta or 0.0:.2f} ({c.cliffs_magnitude})."
            )

    if survey_responses:
        s_summ = summarize_surveys_by_condition(survey_responses)
        s_parts = [
            f"{cond} (NASA-TLX M = {v['nasa_tlx_mean']:.1f}, SUS M = {v['sus_mean']:.1f})"
            for cond, v in s_summ.items()
        ]
        sentences.append("Subjective evaluations: " + "; ".join(s_parts) + ".")

    return " ".join(sentences)


def generate_fitts_markdown_report(
    grouped_trials: Dict[str, Sequence[FittsTrial]],
    output_md: Optional[Path] = None,
    *,
    survey_responses: Optional[Sequence[SurveyResponse]] = None,
) -> str:
    """Tạo báo cáo Markdown chuẩn NCKH (Student's t 95% CI, Paired t/Wilcoxon/Holm-Bonferroni, MacKenzie 2001 & NASA-TLX/SUS)."""
    regs = [compute_fitts_regression(items, condition=cond) for cond, items in grouped_trials.items() if items]
    lines = [
        "# Báo cáo đo Fitts's Law (ISO 9241-9, MacKenzie 2001)",
        "",
        "| Cấu hình | N (Blocks) | MT TB ± SD (s) | Throughput (bits/s) | Effective TP ± 95% CI | Error Rate | Hồi quy `MT = a + b·ID` | $R^2$ (Mean / $ID_e$) |",
        "| :--- | ---: | ---: | ---: | ---: | ---: | :--- | ---: |",
    ]
    for r in regs:
        eq = f"`MT = {r.intercept_a:+.3f} + {r.slope_b:.3f}·ID`"
        lines.append(
            f"| {_escape_md_cell(r.condition)} | {r.n_trials} ({r.n_blocks}) | {r.mean_mt_sec:.3f} ± {r.sd_mt_sec:.3f} | "
            f"**{r.throughput_bps:.3f}** | {r.effective_throughput_bps:.3f} ± {r.ci95_effective_tp_bps:.3f} | "
            f"{r.error_rate * 100:.1f}% | {eq} | {r.r_squared:.3f} ({r.r_squared_mean:.3f} / {r.r_squared_ide:.3f}) |"
        )

    if any(r.mean_mv_px is not None for r in regs):
        lines.extend(
            [
                "",
                "## Chất lượng đường đi (MacKenzie, Kauppinen & Silfverberg, CHI 2001)",
                "",
                "| Cấu hình | TRE | TAC | MDC | ODC | MV (px) | ME (px) | MO (px) |",
                "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
            ]
        )
        for r in regs:
            fmt = lambda v: f"{v:.2f}" if v is not None else "-"
            lines.append(
                f"| {_escape_md_cell(r.condition)} | {fmt(r.mean_tre)} | {fmt(r.mean_tac)} | "
                f"{fmt(r.mean_mdc)} | {fmt(r.mean_odc)} | {fmt(r.mean_mv_px)} | {fmt(r.mean_me_px)} | {fmt(r.mean_mo_px)} |"
            )

    comparisons = compare_fitts_conditions(grouped_trials)
    if comparisons:
        lines.extend(
            [
                "",
                "## Kiểm định thống kê so sánh A/B (Student's t / Wilcoxon / Permutation & Holm-Bonferroni)",
                "",
                "| So sánh | Chỉ số | Thiết kế | Baseline | Đối chiếu | Thay đổi | Cohen's $d / d_z$ | $p$ ($p_{\\text{Holm}}$) |",
                "| :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: |",
            ]
        )
        for c in comparisons:
            sig = " *" if c.p_value_adjusted < 0.05 else ""
            lines.append(
                f"| `{_escape_md_cell(c.cond_b)}` vs `{_escape_md_cell(c.cond_a)}` | {c.metric} ({c.unit}) | {c.design} | "
                f"{c.mean_a:.3f} | {c.mean_b:.3f} | `{c.delta_pct:+.1f}%` | {c.cohens_d:+.3f} | "
                f"{c.p_value:.4f} ({c.p_value_adjusted:.4f}){sig} |"
            )

    if survey_responses:
        lines.extend(["", generate_survey_markdown_section(survey_responses).rstrip()])

    apa_text = generate_apa7_summary(grouped_trials, survey_responses=survey_responses)
    if apa_text:
        lines.extend(["", "## Tóm tắt trích dẫn chuẩn APA 7th Edition", "", f"> {apa_text}"])

    content = "\n".join(lines) + "\n"
    if output_md is not None:
        output_md.parent.mkdir(parents=True, exist_ok=True)
        output_md.write_text(content, encoding="utf-8")
    return content


def generate_fitts_latex_table(
    grouped_trials: Dict[str, Sequence[FittsTrial]],
    output_tex: Optional[Path] = None,
) -> str:
    """Xuất bảng LaTeX chuẩn `booktabs` escape đầy đủ 10 ký tự đặc biệt cho bài báo CHI/ASSETS."""
    regs = [compute_fitts_regression(items, condition=cond) for cond, items in grouped_trials.items() if items]
    lines = [
        r"\begin{table}[htbp]",
        r"\centering",
        r"\caption{Kết quả đánh giá thực nghiệm Fitts's Law (ISO 9241-9) trên hệ thống SENSE}",
        r"\label{tab:sense_fitts}",
        r"\begin{tabular}{lrrrrrrr}",
        r"\toprule",
        r"Condition & $N$ & MT (s) & $TP$ (bits/s) & $TP_e \pm CI_{95}$ & Error (\%) & $R^2$ & $R^2_{ID_e}$ \\",
        r"\midrule",
    ]
    for r in regs:
        safe = _escape_latex(r.condition)
        lines.append(
            f"{safe} & {r.n_trials} & {r.mean_mt_sec:.3f} $\\pm$ {r.sd_mt_sec:.3f} & "
            f"{r.throughput_bps:.3f} & {r.effective_throughput_bps:.3f} $\\pm$ {r.ci95_effective_tp_bps:.3f} & "
            f"{r.error_rate * 100:.1f} & {r.r_squared:.3f} & {r.r_squared_ide:.3f} \\\\"
        )
    lines.extend([r"\bottomrule", r"\end{tabular}", r"\end{table}"])
    content = "\n".join(lines) + "\n"
    if output_tex is not None:
        output_tex.parent.mkdir(parents=True, exist_ok=True)
        output_tex.write_text(content, encoding="utf-8")
    return content


def generate_fitts_json_bundle(
    grouped_trials: Dict[str, Sequence[FittsTrial]],
    output_json: Optional[Path] = None,
    *,
    survey_responses: Optional[Sequence[SurveyResponse]] = None,
    outlier_stats: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Xuất gói dữ liệu JSON tái lập nghiên cứu (đã sanitize NaN/Inf, kèm Friedman, Learning Curve & NASA-TLX/SUS)."""
    regs = {
        cond: asdict(compute_fitts_regression(items, condition=cond))
        for cond, items in grouped_trials.items()
        if items
    }
    blocks = {
        cond: [asdict(b) for b in compute_iso_block_metrics(items)]
        for cond, items in grouped_trials.items()
        if items
    }
    comparisons = [asdict(c) for c in compare_fitts_conditions(grouped_trials)]
    learning_curves = {
        cond: lc
        for cond, items in grouped_trials.items()
        if items and (lc := fit_power_law_of_practice(items)) is not None
    }

    friedman_tp: Optional[Dict[str, Any]] = None
    conds = [c for c, items in grouped_trials.items() if items]
    if len(conds) >= 3:
        part_sets = [{t.participant for t in grouped_trials[c]} for c in conds]
        common = sorted(set.intersection(*part_sets)) if part_sets else []
        if len(common) >= 2:
            mat = []
            for p in common:
                row = [
                    _unrounded_participant_metrics([t for t in grouped_trials[c] if t.participant == p])[p][0]
                    for c in conds
                ]
                mat.append(row)
            q_stat, p_val = friedman_test_within_subjects(mat)
            friedman_tp = {
                "q_stat": q_stat,
                "p_value": p_val,
                "kendalls_w": kendalls_w(q_stat, len(common), len(conds)),
                "n_participants": len(common),
                "k_conditions": len(conds),
            }

    apa_text = generate_apa7_summary(grouped_trials, survey_responses=survey_responses)
    bundle: Dict[str, Any] = _sanitize_json_value(
        {
            "schema": "sense-fitts-iso9241-9-v2",
            "sense_version": SENSE_VERSION,
            "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "conditions": regs,
            "blocks": blocks,
            "pairwise_comparisons": comparisons,
            "friedman_effective_tp": friedman_tp,
            "learning_curves": learning_curves,
            "outlier_processing": outlier_stats,
            "survey_summary": summarize_surveys_by_condition(survey_responses) if survey_responses else None,
            "apa7_summary": apa_text,
        }
    )
    if output_json is not None:
        output_json.parent.mkdir(parents=True, exist_ok=True)
        output_json.write_text(json.dumps(bundle, indent=2, ensure_ascii=False, allow_nan=False), encoding="utf-8")
    return bundle


def generate_fitts_html_report(
    grouped_trials: Dict[str, Sequence[FittsTrial]],
    output_html: Path,
    *,
    survey_responses: Optional[Sequence[SurveyResponse]] = None,
    outlier_stats: Optional[Dict[str, Any]] = None,
) -> Path:
    """Xuất báo cáo HTML tương tác 4 biểu đồ tự chứa (Inline SVG + Vanilla JS, Export SVG/PNG, MacKenzie, Friedman & SUS/TLX)."""
    bundle = generate_fitts_json_bundle(
        grouped_trials,
        output_json=None,
        survey_responses=survey_responses,
        outlier_stats=outlier_stats,
    )
    regs = [compute_fitts_regression(items, condition=cond) for cond, items in grouped_trials.items() if items]
    comps = compare_fitts_conditions(grouped_trials)

    chart_payload: Dict[str, Any] = _sanitize_json_value(
        {
            "conditions": [
                {
                    "name": r.condition,
                    "a": r.intercept_a,
                    "b": r.slope_b,
                    "r2": r.r_squared,
                    "a_ide": r.intercept_a_ide,
                    "b_ide": r.slope_b_ide,
                    "r2_ide": r.r_squared_ide,
                    "tp": r.throughput_bps,
                    "tpe": r.effective_throughput_bps,
                    "ci_tpe": r.ci95_effective_tp_bps,
                    "mt": r.mean_mt_sec,
                    "sd_mt": r.sd_mt_sec,
                    "err": r.error_rate,
                    "mackenzie": {
                        "TRE": r.mean_tre,
                        "TAC": r.mean_tac,
                        "MDC": r.mean_mdc,
                        "ODC": r.mean_odc,
                        "MV": r.mean_mv_px,
                        "ME": r.mean_me_px,
                        "MO": r.mean_mo_px,
                    },
                    "trials": [
                        {
                            "id": round(float(t.id_bits), 4),
                            "mt": round(float(t.movement_time_sec), 4),
                            "p": t.participant,
                            "dx": round(float(t.signed_dx_px), 2),
                            "w": round(float(t.width_px), 1),
                        }
                        for t in grouped_trials[r.condition]
                    ],
                    "blocks": [
                        {
                            "ide": round(b.effective_id_bits, 4),
                            "mt": round(b.mean_mt_sec, 4),
                            "tpe": round(b.effective_throughput_bps, 3),
                            "we_ratio": round(b.effective_width_px / max(1.0, b.width_px), 3),
                            "p": b.participant,
                        }
                        for b in compute_iso_block_metrics(grouped_trials[r.condition])
                    ],
                }
                for r in regs
            ],
            "participants": sorted({t.participant for items in grouped_trials.values() for t in items}),
            "participant_tpe": {
                r.condition: {
                    p: round(vals[0], 3)
                    for p, vals in _unrounded_participant_metrics(grouped_trials[r.condition]).items()
                }
                for r in regs
            },
        }
    )

    rows_iso = []
    all_warnings: List[str] = []
    for r in regs:
        for w_msg in r.warnings:
            all_warnings.append(f"[{r.condition}] {w_msg}")
        rows_iso.append(
            "<tr>"
            f"<td><strong>{html.escape(r.condition)}</strong></td>"
            f"<td>{r.n_trials} ({r.n_blocks})</td>"
            f"<td>{r.mean_mt_sec:.3f} &plusmn; {r.sd_mt_sec:.3f}</td>"
            f"<td>{r.throughput_bps:.3f}</td>"
            f"<td><strong>{r.effective_throughput_bps:.3f}</strong> &plusmn; {r.ci95_effective_tp_bps:.3f} <span class=\"unit\">({r.ci_aggregation_unit})</span></td>"
            f"<td>{r.error_rate * 100:.1f}%</td>"
            f"<td><code>MT = {r.intercept_a:+.3f} + {r.slope_b:.3f}&middot;ID</code></td>"
            f"<td>{r.r_squared:.3f} / {r.r_squared_ide:.3f}</td>"
            "</tr>"
        )

    mackenzie_section = ""
    if any(r.mean_mv_px is not None for r in regs):
        m_rows = []
        fmt = lambda v: f"{v:.2f}" if v is not None else "-"
        for r in regs:
            m_rows.append(
                "<tr>"
                f"<td><strong>{html.escape(r.condition)}</strong></td>"
                f"<td>{fmt(r.mean_tre)}</td><td>{fmt(r.mean_tac)}</td><td>{fmt(r.mean_mdc)}</td><td>{fmt(r.mean_odc)}</td>"
                f"<td>{fmt(r.mean_mv_px)}</td><td>{fmt(r.mean_me_px)}</td><td>{fmt(r.mean_mo_px)}</td>"
                "</tr>"
            )
        mackenzie_section = (
            "<h2>Chất lượng đường đi (MacKenzie, Kauppinen &amp; Silfverberg, CHI 2001)</h2>"
            "<table><thead><tr><th>Cấu hình</th><th>TRE</th><th>TAC</th><th>MDC</th><th>ODC</th>"
            "<th>MV (px)</th><th>ME (px)</th><th>MO (px)</th></tr></thead>"
            f"<tbody>{''.join(m_rows)}</tbody></table>"
        )

    rows_stats = []
    for c in comps:
        badge = '<span class="sig">p &lt; 0.05</span>' if c.p_value_adjusted < 0.05 else '<span class="ns">n.s.</span>'
        wil_str = f"{c.p_value_wilcoxon:.4f}" if c.p_value_wilcoxon is not None else "-"
        cd_str = f"{c.cliffs_delta:+.3f} ({html.escape(c.cliffs_magnitude)})" if c.cliffs_delta is not None else "-"
        rows_stats.append(
            "<tr>"
            f"<td>{html.escape(c.cond_b)} vs {html.escape(c.cond_a)}</td>"
            f"<td>{html.escape(c.metric)} ({html.escape(c.unit)})</td>"
            f"<td>{html.escape(c.design)}</td>"
            f"<td>{c.mean_a:.3f} &rarr; {c.mean_b:.3f} ({c.delta_pct:+.1f}%)</td>"
            f"<td>{c.cohens_d:+.3f}</td>"
            f"<td>{cd_str}</td>"
            f"<td>{c.p_value:.4f} (Holm: {c.p_value_adjusted:.4f}) {badge}</td>"
            f"<td>{wil_str}</td>"
            "</tr>"
        )

    friedman_banner = ""
    fr = bundle.get("friedman_effective_tp")
    if fr:
        sig_fr = '<span class="sig">p &lt; 0.05</span>' if fr["p_value"] < 0.05 else '<span class="ns">n.s.</span>'
        kw_val = fr.get("kendalls_w", 0.0)
        friedman_banner = (
            f'<div class="banner"><strong>Friedman Omnibus (Within-Subjects, k={fr["k_conditions"]}, n={fr["n_participants"]}):</strong> '
            f'&chi;&sup2; = {fr["q_stat"]:.3f}, p = {fr["p_value"]:.4f}, Kendall&apos;s W = {kw_val:.3f} {sig_fr}</div>'
        )

    apa_box = ""
    apa_val = bundle.get("apa7_summary") or ""
    if apa_val:
        apa_box = (
            '<div class="banner">'
            '<strong>APA 7th Edition Summary:</strong> '
            f'<span id="apaText">{html.escape(apa_val)}</span> '
            '<button onclick="navigator.clipboard&&navigator.clipboard.writeText(document.getElementById(\'apaText\').textContent)">Chép</button>'
            '</div>'
        )

    stats_section = ""
    if rows_stats or friedman_banner or apa_box:
        stats_section = (
            "<h2>So sánh từng cặp và Friedman</h2>"
            f"{friedman_banner}"
            f"{apa_box}"
            "<table><thead><tr><th>So sánh</th><th>Chỉ số</th><th>Thiết kế</th>"
            "<th>Baseline &rarr; Đối chiếu</th><th>Cohen&apos;s d / dz</th><th>Cliff&apos;s &delta;</th><th>p-value</th><th>Wilcoxon p</th></tr></thead>"
            f"<tbody>{''.join(rows_stats)}</tbody></table>"
        )

    warnings_html = ""
    if all_warnings:
        w_items = "".join(f"<li>{html.escape(w)}</li>" for w in all_warnings)
        warnings_html = f'<div class="warn-box"><strong>Cảnh báo ISO 9241-9:</strong><ul>{w_items}</ul></div>'

    survey_html = ""
    if survey_responses:
        s_summ = summarize_surveys_by_condition(survey_responses)
        s_rows = "".join(
            f"<tr><td><strong>{html.escape(c)}</strong></td><td>{v['n']}</td>"
            f"<td>{v['nasa_tlx_mean']:.1f} &plusmn; {v['nasa_tlx_sd']:.1f}</td>"
            f"<td><strong>{v['sus_mean']:.1f}</strong> &plusmn; {v['sus_sd']:.1f}</td>"
            f"<td>{html.escape(v['sus_grade'])}</td></tr>"
            for c, v in s_summ.items()
        )
        survey_html = (
            '<div class="card"><h2>Cảm nhận của người tham gia (NASA-TLX, SUS)</h2>'
            "<table><thead><tr><th>Cấu hình</th><th>N</th><th>NASA-TLX (thấp=tốt)</th><th>SUS (0–100)</th><th>Xếp loại</th></tr></thead>"
            f"<tbody>{s_rows}</tbody></table></div>"
        )

    lc_html = ""
    lcs = bundle.get("learning_curves") or {}
    if lcs:
        lc_rows = "".join(
            f"<tr><td><strong>{html.escape(c)}</strong></td><td>{len(v['sessions'])}</td>"
            f"<td>{v['tp_max']:.3f}</td><td>{v['c']:.3f}</td><td>{v['alpha']:.3f}</td><td>{v['r_squared']:.3f}</td></tr>"
            for c, v in lcs.items()
        )
        lc_html = (
            '<div class="card"><h2>Tiến bộ qua các phiên: TPe(s) = TP_max - c&middot;s<sup>-&alpha;</sup></h2>'
            "<table><thead><tr><th>Cấu hình</th><th>Số phiên</th><th>TP_max (bits/s)</th><th>c</th><th>&alpha;</th><th>R&sup2;</th></tr></thead>"
            f"<tbody>{lc_rows}</tbody></table></div>"
        )

    json_script = json.dumps(chart_payload, ensure_ascii=False, allow_nan=False).replace("</", "<\\/")

    doc = f"""<!doctype html>
<html lang="vi">
<head>
<meta charset="utf-8">
<title>SENSE v{html.escape(SENSE_VERSION)} | Báo cáo đo Fitts&apos;s Law</title>
<style>
  body {{ font-family: 'Segoe UI', system-ui, sans-serif; background: #e2ede8; color: #14302a; margin: 0; padding: 24px; line-height: 1.5; }}
  .wrap {{ max-width: 1180px; margin: 0 auto; }}
  h1 {{ font-size: 26px; line-height: 1.25; margin: 0 0 6px; }}
  h2 {{ margin-top: 22px; font-size: 18px; }}
  .card > h2:first-child {{ margin-top: 0; }}
  .meta {{ color: #456159; font-size: 13px; margin-bottom: 18px; }}
  .card {{ background: #ffffff; border-radius: 14px; padding: 18px; margin-bottom: 18px; overflow-x: auto; }}
  .grid2 {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(min(480px, 100%), 1fr)); gap: 16px; }}
  .toolbar {{ display: flex; flex-wrap: wrap; gap: 10px; align-items: center; margin-bottom: 12px; }}
  button, select {{ background: #ffffff; color: #14302a; border: 1px solid #456159; border-radius: 10px; padding: 9px 14px; font: inherit; font-size: 14px; cursor: pointer; }}
  button:hover {{ background: #fce9bd; }}
  button:focus-visible, select:focus-visible {{ outline: 3px solid #1f6b57; outline-offset: 2px; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
  th, td {{ padding: 8px 10px; border-bottom: 1px solid #cfdcd6; text-align: left; font-variant-numeric: tabular-nums; }}
  th {{ color: #456159; }}
  code {{ background: #e2ede8; padding: 2px 5px; border-radius: 4px; }}
  .sig {{ font-weight: 700; }}
  .ns {{ color: #456159; }}
  .legend {{ display: flex; flex-wrap: wrap; gap: 6px 18px; font-size: 14px; margin-bottom: 8px; }}
  .legend i {{ display: inline-block; width: 12px; height: 12px; border-radius: 3px; margin-right: 7px; }}
  .unit {{ color: #456159; font-size: 11px; }}
  .banner {{ background: #e2ede8; padding: 12px 14px; border-radius: 10px; margin-bottom: 10px; font-size: 14px; }}
  .warn-box {{ background: #fce9bd; padding: 12px 16px; border-radius: 10px; margin-bottom: 16px; font-size: 14px; }}
  .warn-box ul {{ margin: 6px 0 0 18px; padding: 0; }}
  svg {{ max-width: 100%; height: auto; display: block; margin: 0 auto; }}
  .tip {{ position: fixed; pointer-events: none; background: #14302a; color: #ffffff; padding: 6px 9px; border-radius: 6px; font-size: 12px; display: none; z-index: 99; }}
</style>
</head>
<body>
<div class="wrap">
  <h1>Báo cáo đo Fitts&apos;s Law</h1>
  <div class="meta">SENSE {html.escape(SENSE_VERSION)}, lập lúc {datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")}. Theo ISO 9241-9 và MacKenzie 2001. Khoảng tin cậy 95% dùng Student&apos;s t, tính theo từng người tham gia.</div>
  {warnings_html}
  <div class="card">
    <h2>Tổng hợp theo ISO 9241-9</h2>
    <table>
      <thead><tr><th>Cấu hình</th><th>N (Blocks)</th><th>MT &plusmn; SD (s)</th><th>TP (bits/s)</th><th>TPe &plusmn; 95% CI</th><th>Error</th><th>Hồi quy</th><th>R&sup2; / R&sup2;(IDe)</th></tr></thead>
      <tbody>{''.join(rows_iso)}</tbody>
    </table>
    {mackenzie_section}
    {stats_section}
  </div>
  {survey_html}
  {lc_html}
  <div class="card">
    <h2>Hồi quy Fitts&apos;s Law và vùng tin cậy 95%</h2>
    <div class="toolbar">
      <label>Trục X: <select id="axisMode"><option value="id">Nominal ID (bits)</option><option value="ide">Effective IDe (bits)</option></select></label>
      <label>Đối tượng: <select id="partFilter"><option value="ALL">Tất cả</option></select></label>
      <button onclick="downloadSvg('chartReg','fitts_regression.svg')">Tải SVG</button>
      <button onclick="downloadPng('chartReg','fitts_regression.png')">Tải PNG</button>
    </div>
    <div class="legend"></div>
    <div id="chartReg"></div>
  </div>
  <div class="grid2">
    <div class="card">
      <h2>TPe của từng người qua các cấu hình (bits/s)</h2>
      <div class="toolbar"><button onclick="downloadSvg('chartSlope','fitts_slopegraph.svg')">Tải SVG</button></div>
      <div id="chartSlope"></div>
    </div>
    <div class="card">
      <h2>Nhanh và chính xác: W<sub>e</sub>/W theo MT</h2>
      <div class="toolbar"><button onclick="downloadSvg('chartTradeoff','fitts_tradeoff.svg')">Tải SVG</button></div>
      <div class="legend"></div>
      <div id="chartTradeoff"></div>
    </div>
  </div>
  <div class="card">
    <h2>Đường đi của con trỏ (MacKenzie 2001): TRE, TAC, MDC, ODC, MV, ME</h2>
    <div class="toolbar"><button onclick="downloadSvg('chartMac','mackenzie_metrics.svg')">Tải SVG</button></div>
    <div class="legend"></div>
    <div id="chartMac"></div>
  </div>
</div>
<div id="tooltip" class="tip"></div>
<script>
const DATA = {json_script};
const PAL = ['#257de0','#f47230','#00b894','#f2a600','#ee7fac','#008a17'];
const tip = document.getElementById('tooltip');
function escXml(s) {{ return String(s ?? '').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;').replace(/'/g,'&#39;'); }}
function showTip(ev, text) {{ tip.style.display='block'; tip.textContent=text; tip.style.left=(ev.clientX+12)+'px'; tip.style.top=(ev.clientY+12)+'px'; }}
function hideTip() {{ tip.style.display='none'; }}
document.addEventListener('mousemove', ev => {{
  const el = ev.target && ev.target.closest ? ev.target.closest('[data-tip]') : null;
  if (el) showTip(ev, el.getAttribute('data-tip') || '');
  else hideTip();
}});

const pf = document.getElementById('partFilter');
DATA.participants.forEach(p => {{ const o = document.createElement('option'); o.value=p; o.textContent=p; pf.appendChild(o); }});

function renderRegression() {{
  const mode = document.getElementById('axisMode').value;
  const pSel = pf.value;
  const W=860, H=400, pl=68, pr=28, pt=28, pb=52, pw=W-pl-pr, ph=H-pt-pb;
  let pts = [];
  DATA.conditions.forEach((c, ci) => {{
    const src = (mode === 'ide' ? c.blocks : c.trials).filter(d => pSel === 'ALL' || d.p === pSel);
    src.forEach(d => pts.push({{ x: mode==='ide'?d.ide:d.id, y: d.mt, ci, cname: c.name, p: d.p }}));
  }});
  const xmin = pts.length ? Math.max(0, Math.floor(Math.min(...pts.map(p=>p.x))*2)/2 - 0.3) : 1;
  const xmax = pts.length ? Math.ceil(Math.max(...pts.map(p=>p.x))*2)/2 + 0.3 : 5;
  const ymax = pts.length ? Math.max(0.8, Math.ceil(Math.max(...pts.map(p=>p.y))*5)/5 + 0.2) : 2;
  const sx = v => pl + ((v - xmin) / Math.max(0.1, xmax - xmin)) * pw;
  const sy = v => pt + ph - (v / Math.max(0.1, ymax)) * ph;

  let s = `<svg xmlns="http://www.w3.org/2000/svg" width="${{W}}" height="${{H}}" viewBox="0 0 ${{W}} ${{H}}">`;
  s += `<rect width="100%" height="100%" fill="#ffffff"/><rect x="${{pl}}" y="${{pt}}" width="${{pw}}" height="${{ph}}" fill="#ffffff" stroke="#8aa39a"/>`;
  for (let i=0;i<=5;i++) {{
    const xv = xmin + (xmax-xmin)*i/5, yv = ymax*i/5;
    s += `<line x1="${{sx(xv).toFixed(1)}}" y1="${{pt}}" x2="${{sx(xv).toFixed(1)}}" y2="${{pt+ph}}" stroke="#dbe5e0"/>`;
    s += `<text x="${{sx(xv).toFixed(1)}}" y="${{pt+ph+18}}" fill="#456159" font-size="11" text-anchor="middle">${{xv.toFixed(2)}}</text>`;
    s += `<line x1="${{pl}}" y1="${{sy(yv).toFixed(1)}}" x2="${{pl+pw}}" y2="${{sy(yv).toFixed(1)}}" stroke="#dbe5e0"/>`;
    s += `<text x="${{pl-8}}" y="${{(sy(yv)+4).toFixed(1)}}" fill="#456159" font-size="11" text-anchor="end">${{yv.toFixed(2)}}</text>`;
  }}
  s += `<text x="${{pl+pw/2}}" y="${{H-10}}" fill="#14302a" font-size="12" font-weight="bold" text-anchor="middle">${{mode==='ide'?'Effective IDe (bits)':'Nominal ID (bits)'}}</text>`;
  s += `<text x="18" y="${{pt+ph/2}}" fill="#14302a" font-size="12" font-weight="bold" text-anchor="middle" transform="rotate(-90 18 ${{pt+ph/2}})">Movement Time (s)</text>`;

  DATA.conditions.forEach((c, ci) => {{
    const col = PAL[ci % PAL.length];
    const cpts = pts.filter(p=>p.ci===ci);
    if (cpts.length >= 2) {{
      // Tự khớp OLS trên tập điểm đang lọc (hỗ trợ cả chế độ ALL lẫn từng participant)
      const n = cpts.length;
      const mx = cpts.reduce((acc,p)=>acc+p.x, 0) / n;
      const my = cpts.reduce((acc,p)=>acc+p.y, 0) / n;
      const sxx = cpts.reduce((acc,p)=>acc+(p.x-mx)*(p.x-mx), 0);
      const sxy = cpts.reduce((acc,p)=>acc+(p.x-mx)*(p.y-my), 0);
      const b = sxx > 1e-9 ? sxy / sxx : (mode==='ide'?c.b_ide:c.b);
      const a = sxx > 1e-9 ? (my - b*mx) : (mode==='ide'?c.a_ide:c.a);
      const sse = cpts.reduce((acc,p)=>{{ const e = p.y - (a + b*p.x); return acc + e*e; }}, 0);
      const seRes = n > 2 ? Math.sqrt(sse / (n - 2)) : 0;
      const tCrit = n <= 3 ? 4.30 : (n <= 5 ? 2.78 : (n <= 10 ? 2.26 : (n <= 20 ? 2.09 : 1.98)));
      const gx0 = Math.min(...cpts.map(p=>p.x)), gx1 = Math.max(...cpts.map(p=>p.x));
      if (n > 2 && sxx > 1e-9 && seRes > 0) {{
        const upper = [], lower = [];
        for (let k=0;k<=24;k++) {{
          const xv = gx0 + (gx1 - gx0) * k / 24;
          const yv = a + b*xv;
          const ci = tCrit * seRes * Math.sqrt(1/n + ((xv - mx)*(xv - mx))/sxx);
          upper.push(`${{sx(xv).toFixed(1)}},${{sy(Math.min(ymax, yv + ci)).toFixed(1)}}`);
          lower.unshift(`${{sx(xv).toFixed(1)}},${{sy(Math.max(0, yv - ci)).toFixed(1)}}`);
        }}
        s += `<polygon points="${{upper.concat(lower).join(' ')}}" fill="${{col}}" fill-opacity="0.16"/>`;
      }}
      const y0 = Math.max(0, Math.min(ymax, a + b*gx0)), y1 = Math.max(0, Math.min(ymax, a + b*gx1));
      s += `<line x1="${{sx(gx0).toFixed(1)}}" y1="${{sy(y0).toFixed(1)}}" x2="${{sx(gx1).toFixed(1)}}" y2="${{sy(y1).toFixed(1)}}" stroke="${{col}}" stroke-width="2.5"/>`;
    }}
    cpts.forEach(p => {{
      const lbl = `${{c.name}} (${{p.p}}): ID=${{p.x.toFixed(2)}}, MT=${{p.y.toFixed(3)}}s`;
      s += `<circle cx="${{sx(p.x).toFixed(1)}}" cy="${{sy(p.y).toFixed(1)}}" r="4.5" fill="${{col}}" fill-opacity="0.78" stroke="#ffffff" data-tip="${{escXml(lbl)}}"/>`;
    }});
  }});
  s += '</svg>';
  document.getElementById('chartReg').innerHTML = s;
}}

document.querySelectorAll('.legend').forEach(el => {{
  el.innerHTML = DATA.conditions.map((c, i) => `<span><i style="background:${{PAL[i % PAL.length]}}"></i>${{escXml(c.name)}}</span>`).join('');
}});

function renderSlopegraph() {{
  const W=500, H=280, pl=54, pr=30, pt=24, pb=42, pw=W-pl-pr, ph=H-pt-pb;
  const conds = DATA.conditions.map(c=>c.name);
  const allV = [];
  conds.forEach(c => Object.values(DATA.participant_tpe[c]||{{}}).forEach(v=>allV.push(v)));
  DATA.conditions.forEach(c=>allV.push(c.tpe + c.ci_tpe));
  const ymax = Math.max(1.0, Math.ceil((Math.max(...allV, 1)*1.15)*2)/2);
  const sx = i => conds.length <= 1 ? pl + pw/2 : pl + (i/(conds.length-1))*pw;
  const sy = v => pt + ph - (v/ymax)*ph;
  let s = `<svg xmlns="http://www.w3.org/2000/svg" width="${{W}}" height="${{H}}" viewBox="0 0 ${{W}} ${{H}}"><rect width="100%" height="100%" fill="#ffffff"/>`;
  for (let i=0;i<=4;i++) {{
    const yv = ymax*i/4;
    s += `<line x1="${{pl}}" y1="${{sy(yv).toFixed(1)}}" x2="${{pl+pw}}" y2="${{sy(yv).toFixed(1)}}" stroke="#dbe5e0"/>`;
    s += `<text x="${{pl-8}}" y="${{(sy(yv)+4).toFixed(1)}}" fill="#456159" font-size="10" text-anchor="end">${{yv.toFixed(1)}}</text>`;
  }}
  DATA.participants.forEach((p, pi) => {{
    let prev = null;
    conds.forEach((c, ci) => {{
      const v = (DATA.participant_tpe[c]||{{}})[p];
      if (v === undefined) return;
      const cx = sx(ci), cy = sy(v);
      if (prev) s += `<line x1="${{prev[0].toFixed(1)}}" y1="${{prev[1].toFixed(1)}}" x2="${{cx.toFixed(1)}}" y2="${{cy.toFixed(1)}}" stroke="#8aa39a" stroke-width="1.5" stroke-opacity="0.7"/>`;
      s += `<circle cx="${{cx.toFixed(1)}}" cy="${{cy.toFixed(1)}}" r="3.5" fill="#456159" data-tip="${{escXml(`${{p}} @ ${{c}}: TPe=${{v}} bits/s`)}}"/>`;
      prev = [cx, cy];
    }});
  }});
  DATA.conditions.forEach((c, ci) => {{
    const col = PAL[ci % PAL.length], cx = sx(ci), cy = sy(c.tpe);
    const yLo = sy(Math.max(0, c.tpe - c.ci_tpe)), yHi = sy(Math.min(ymax, c.tpe + c.ci_tpe));
    s += `<line x1="${{cx.toFixed(1)}}" y1="${{yLo.toFixed(1)}}" x2="${{cx.toFixed(1)}}" y2="${{yHi.toFixed(1)}}" stroke="${{col}}" stroke-width="3"/>`;
    s += `<circle cx="${{cx.toFixed(1)}}" cy="${{cy.toFixed(1)}}" r="6" fill="${{col}}" stroke="#fff" stroke-width="1.5"/>`;
    s += `<text x="${{cx.toFixed(1)}}" y="${{H-12}}" fill="#14302a" font-size="11" text-anchor="middle">${{escXml(c.name.slice(0,18))}}</text>`;
  }});
  s += '</svg>';
  document.getElementById('chartSlope').innerHTML = s;
}}

function renderTradeoff() {{
  const W=500, H=280, pl=54, pr=24, pt=24, pb=42, pw=W-pl-pr, ph=H-pt-pb;
  const pts = [];
  DATA.conditions.forEach((c, ci) => c.blocks.forEach(b => pts.push({{ x: b.mt, y: b.we_ratio, ci, name: c.name }})));
  const xmax = Math.max(1.0, Math.ceil((Math.max(...pts.map(p=>p.x), 1)*1.1)*2)/2);
  const ymax = Math.max(1.5, Math.ceil((Math.max(...pts.map(p=>p.y), 1.2)*1.15)*2)/2);
  const sx = v => pl + (v/xmax)*pw, sy = v => pt + ph - (v/ymax)*ph;
  let s = `<svg xmlns="http://www.w3.org/2000/svg" width="${{W}}" height="${{H}}" viewBox="0 0 ${{W}} ${{H}}"><rect width="100%" height="100%" fill="#ffffff"/>`;
  s += `<line x1="${{pl}}" y1="${{sy(1.0).toFixed(1)}}" x2="${{pl+pw}}" y2="${{sy(1.0).toFixed(1)}}" stroke="#456159" stroke-dasharray="4 4"/>`;
  s += `<text x="${{pl+6}}" y="${{(sy(1.0)-4).toFixed(1)}}" fill="#456159" font-size="10">We = W (chuẩn 4% lỗi)</text>`;
  pts.forEach(p => {{
    const col = PAL[p.ci % PAL.length];
    s += `<circle cx="${{sx(p.x).toFixed(1)}}" cy="${{sy(p.y).toFixed(1)}}" r="5" fill="${{col}}" fill-opacity="0.8" data-tip="${{escXml(`${{p.name}}: MT=${{p.x}}s, We/W=${{p.y}}`)}}"/>`;
  }});
  s += `<text x="${{pl+pw/2}}" y="${{H-10}}" fill="#14302a" font-size="11" text-anchor="middle">Movement Time (s)</text>`;
  s += `<text x="16" y="${{pt+ph/2}}" fill="#14302a" font-size="11" text-anchor="middle" transform="rotate(-90 16 ${{pt+ph/2}})">We / W</text></svg>`;
  document.getElementById('chartTradeoff').innerHTML = s;
}}

function renderMacKenzie() {{
  const keys = ['TRE','TAC','MDC','ODC','MV','ME'];
  const hasAny = DATA.conditions.some(c => keys.some(k => c.mackenzie[k] !== null && c.mackenzie[k] !== undefined));
  if (!hasAny) {{ document.getElementById('chartMac').innerHTML = '<p style="color:#456159;font-size:13px">CSV không chứa cột quỹ đạo MacKenzie 2001 (chạy benchmark v3.5+ để thu dữ liệu quỹ đạo).</p>'; return; }}
  const W=860, H=250, pl=54, pr=20, pt=22, pb=38, pw=W-pl-pr, ph=H-pt-pb;
  const maxVal = Math.max(1, ...DATA.conditions.flatMap(c => keys.map(k => Math.abs(c.mackenzie[k]||0))));
  const grpW = pw / keys.length, barW = Math.max(10, (grpW - 18) / Math.max(1, DATA.conditions.length));
  let s = `<svg xmlns="http://www.w3.org/2000/svg" width="${{W}}" height="${{H}}" viewBox="0 0 ${{W}} ${{H}}"><rect width="100%" height="100%" fill="#ffffff"/>`;
  keys.forEach((k, ki) => {{
    const gx = pl + ki * grpW + 9;
    DATA.conditions.forEach((c, ci) => {{
      const v = Math.abs(c.mackenzie[k]||0), bh = (v/maxVal)*ph, bx = gx + ci*barW, by = pt + ph - bh;
      const col = PAL[ci % PAL.length];
      s += `<rect x="${{bx.toFixed(1)}}" y="${{by.toFixed(1)}}" width="${{(barW-2).toFixed(1)}}" height="${{bh.toFixed(1)}}" fill="${{col}}" rx="2" data-tip="${{escXml(`${{c.name}} · ${{k}} = ${{v.toFixed(2)}}`)}}"/>`;
    }});
    s += `<text x="${{(pl + ki*grpW + grpW/2).toFixed(1)}}" y="${{H-12}}" fill="#14302a" font-size="11" text-anchor="middle">${{k}}</text>`;
  }});
  s += '</svg>';
  document.getElementById('chartMac').innerHTML = s;
}}

function downloadSvg(id, fname) {{
  const svg = document.querySelector('#'+id+' svg'); if (!svg) return;
  const blob = new Blob([svg.outerHTML], {{type:'image/svg+xml;charset=utf-8'}});
  const a = document.createElement('a'); a.href = URL.createObjectURL(blob); a.download = fname; a.click();
}}
function downloadPng(id, fname) {{
  const svg = document.querySelector('#'+id+' svg'); if (!svg) return;
  const img = new Image();
  img.onload = () => {{
    const c = document.createElement('canvas'); c.width = svg.viewBox.baseVal.width*2; c.height = svg.viewBox.baseVal.height*2;
    const ctx = c.getContext('2d'); ctx.scale(2,2); ctx.drawImage(img,0,0);
    const a = document.createElement('a'); a.href = c.toDataURL('image/png'); a.download = fname; a.click();
  }};
  img.src = 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(svg.outerHTML);
}}

document.getElementById('axisMode').addEventListener('change', renderRegression);
pf.addEventListener('change', renderRegression);
renderRegression(); renderSlopegraph(); renderTradeoff(); renderMacKenzie();
</script>
</body>
</html>
"""
    output_html.parent.mkdir(parents=True, exist_ok=True)
    output_html.write_text(doc, encoding="utf-8")
    return output_html


def _clip_line_liang_barsky(
    x0: float,
    y0: float,
    x1: float,
    y1: float,
    xmin: float,
    ymin: float,
    xmax: float,
    ymax: float,
) -> Optional[Tuple[float, float, float, float]]:
    dx = x1 - x0
    dy = y1 - y0
    t0, t1 = 0.0, 1.0
    for p, q in (
        (-dx, x0 - xmin),
        (dx, xmax - x0),
        (-dy, y0 - ymin),
        (dy, ymax - y0),
    ):
        if abs(p) < 1e-12:
            if q < 0:
                return None
        else:
            t = q / p
            if p < 0:
                if t > t1:
                    return None
                if t > t0:
                    t0 = t
            else:
                if t < t0:
                    return None
                if t < t1:
                    t1 = t
    return x0 + t0 * dx, y0 + t0 * dy, x0 + t1 * dx, y0 + t1 * dy


def _render_fitts_svg_markup(grouped_trials: Dict[str, Sequence[FittsTrial]]) -> str:
    palette = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17"]
    valid_groups = [(c, list(items)) for c, items in grouped_trials.items() if items]
    all_trials = [t for _, items in valid_groups for t in items]

    legend_rows = max(1, len(valid_groups))
    legend_h = 22 * legend_rows + 18
    width = 840
    height = 470 + legend_h
    pad_l, pad_r, pad_t, pad_b = 78, 36, 54, 62 + legend_h
    plot_w = width - pad_l - pad_r
    plot_h = height - pad_t - pad_b

    if not all_trials:
        x_min, x_max, y_min, y_max = 1.0, 5.0, 0.0, 2.0
    else:
        xs = [t.id_bits for t in all_trials]
        ys = [t.movement_time_sec for t in all_trials]
        x_min = max(0.0, math.floor(min(xs) * 2.0) / 2.0 - 0.3)
        x_max = math.ceil(max(xs) * 2.0) / 2.0 + 0.3
        if x_max - x_min < 0.8:
            x_max = x_min + 1.0
        y_min = 0.0
        y_max = max(1.0, math.ceil(max(ys) * 5.0) / 5.0 + 0.2)

    def sx(val: float) -> float:
        return pad_l + ((val - x_min) / (x_max - x_min)) * plot_w

    def sy(val: float) -> float:
        return pad_t + plot_h - ((val - y_min) / (y_max - y_min)) * plot_h

    parts: List[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
        '<rect width="100%" height="100%" fill="#ffffff"/>',
        f'<rect x="{pad_l}" y="{pad_t}" width="{plot_w}" height="{plot_h}" fill="#ffffff" stroke="#8aa39a" stroke-width="1"/>',
        f'<text x="{width / 2:.1f}" y="30" fill="#14302a" font-family="Segoe UI, Arial, sans-serif" font-size="16" font-weight="bold" text-anchor="middle">'
        "Fitts&apos;s Law: MT = a + b × ID</text>",
    ]

    for step in range(6):
        xv = x_min + (x_max - x_min) * (step / 5.0)
        xp = sx(xv)
        parts.append(f'<line x1="{xp:.1f}" y1="{pad_t}" x2="{xp:.1f}" y2="{pad_t + plot_h}" stroke="#dbe5e0"/>')
        parts.append(f'<text x="{xp:.1f}" y="{pad_t + plot_h + 18}" fill="#456159" font-family="Segoe UI, Arial, sans-serif" font-size="11" text-anchor="middle">{xv:.2f}</text>')

        yv = y_min + (y_max - y_min) * (step / 5.0)
        yp = sy(yv)
        parts.append(f'<line x1="{pad_l}" y1="{yp:.1f}" x2="{pad_l + plot_w}" y2="{yp:.1f}" stroke="#dbe5e0"/>')
        parts.append(f'<text x="{pad_l - 10}" y="{yp + 4:.1f}" fill="#456159" font-family="Segoe UI, Arial, sans-serif" font-size="11" text-anchor="end">{yv:.2f}</text>')

    axis_label_y = pad_t + plot_h + 40
    parts.append(
        f'<text x="{pad_l + plot_w / 2:.1f}" y="{axis_label_y}" fill="#14302a" font-family="Segoe UI, Arial, sans-serif" font-size="12" font-weight="bold" text-anchor="middle">'
        "Index of Difficulty, ID (bits)</text>"
    )
    parts.append(
        f'<text x="22" y="{pad_t + plot_h / 2:.1f}" fill="#14302a" font-family="Segoe UI, Arial, sans-serif" font-size="12" font-weight="bold" text-anchor="middle" '
        f'transform="rotate(-90 22 {pad_t + plot_h / 2:.1f})">Movement Time, MT (s)</text>'
    )

    legend_y = axis_label_y + 24
    for idx, (cond, items) in enumerate(valid_groups):
        color = palette[idx % len(palette)]
        reg = compute_fitts_regression(items, condition=cond)

        for t in items:
            cx, cy = sx(t.id_bits), sy(t.movement_time_sec)
            parts.append(
                f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="4.2" fill="{color}" fill-opacity="0.74" stroke="#ffffff" stroke-width="1"/>'
            )

        g_x0 = min(t.id_bits for t in items)
        g_x1 = max(t.id_bits for t in items)
        if abs(g_x1 - g_x0) < 0.05:
            g_x0, g_x1 = x_min + 0.1, x_max - 0.1
        clipped = _clip_line_liang_barsky(
            g_x0,
            reg.intercept_a + reg.slope_b * g_x0,
            g_x1,
            reg.intercept_a + reg.slope_b * g_x1,
            x_min,
            y_min,
            x_max,
            y_max,
        )
        if clipped is not None:
            cx0, cy0, cx1, cy1 = clipped
            parts.append(
                f'<line x1="{sx(cx0):.1f}" y1="{sy(cy0):.1f}" x2="{sx(cx1):.1f}" y2="{sy(cy1):.1f}" '
                f'stroke="{color}" stroke-width="2.6"/>'
            )

        short_cond = cond if len(cond) <= 28 else f"{cond[:25]}..."
        safe_cond = html.escape(short_cond, quote=True)
        label = (
            f"{safe_cond}: MT = {reg.intercept_a:+.2f} + {reg.slope_b:.2f}×ID "
            f"(R²={reg.r_squared:.3f}, TP={reg.throughput_bps:.2f}, TPe={reg.effective_throughput_bps:.2f} bits/s)"
        )
        lx = pad_l + 6
        parts.append(f'<rect x="{lx}" y="{legend_y - 10}" width="12" height="12" rx="2" fill="{color}"/>')
        parts.append(
            f'<text x="{lx + 18}" y="{legend_y}" fill="#14302a" font-family="Segoe UI, Arial, sans-serif" font-size="11">{label}</text>'
        )
        legend_y += 22

    parts.append("</svg>")
    return "\n".join(parts)


def generate_fitts_svg_chart(
    grouped_trials: Dict[str, Sequence[FittsTrial]],
    output_svg: Path,
) -> Path:
    """Xuất đồ thị hồi quy Fitts's Law MT = a + b * ID (R²) dạng vector SVG (clip chuẩn Liang-Barsky)."""
    markup = _render_fitts_svg_markup(grouped_trials)
    output_svg.parent.mkdir(parents=True, exist_ok=True)
    output_svg.write_text(markup, encoding="utf-8")
    return output_svg


class FittsBenchmarkApp:
    """Ứng dụng đo thực nghiệm Fitts's Law chuẩn ISO 9241-9 + ghi quỹ đạo MacKenzie 2001 + Auto-Save."""

    DEFAULT_CONFIGS: List[Tuple[float, float]] = [
        (150.0, 64.0),
        (190.0, 48.0),
        (220.0, 36.0),
        (250.0, 26.0),
    ]

    def __init__(
        self,
        output_csv: Path,
        num_targets: int = 11,
        condition: str = "sense_adaptive",
        participant: str = "P01",
        configs: Optional[List[Tuple[float, float]]] = None,
        iso_single_click: bool = False,
        randomize_blocks: bool = False,
        seed: Optional[int] = None,
        practice_block: bool = False,
        session: int = 1,
        run_survey: bool = False,
    ) -> None:
        self.output_csv = output_csv
        self.num_targets = max(5, int(num_targets))
        self.stride = iso_target_stride(self.num_targets)
        self.condition = condition
        self.participant = participant
        self.session = max(1, int(session))
        self.run_survey = bool(run_survey)
        self.iso_single_click = bool(iso_single_click)
        self.practice_block = bool(practice_block)
        self.seed = seed
        self.configs = list(configs) if configs else list(self.DEFAULT_CONFIGS)
        if randomize_blocks:
            rng = random.Random(seed)
            rng.shuffle(self.configs)

        self._in_practice = self.practice_block
        self.config_idx = 0
        self.step_idx = 0
        self.misses = 0
        self.trial_start: float | None = None
        self.prev_click_pos: Optional[Tuple[float, float]] = None
        self._motion_points: List[Tuple[float, float]] = []
        self._miss_flash_after_id: Optional[str] = None
        self._miss_border_id: Optional[int] = None
        self.trials: List[FittsTrial] = []
        self.survey_response: Optional[SurveyResponse] = None

        self.root = tk.Tk()
        self.root.title(f"Bài đo Fitts's Law: {condition}, {participant}, phiên {self.session}")
        self.root.configure(bg=PAPER)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

        self.lbl_info = tk.Label(
            self.root,
            text=f"Nhấp vào vòng tròn vàng để bắt đầu.",
            fg=INK,
            bg=PAPER,
            font=font(self.root, 17, True),
            pady=8,
            wraplength=700,
        )
        self.lbl_info.pack()

        self.canvas = tk.Canvas(self.root, width=720, height=600, bg=CARD, highlightthickness=0)
        self.canvas.pack(padx=12, pady=(0, 12))
        self.canvas.bind("<Button-1>", self._on_click)
        self.canvas.bind("<Motion>", self._on_motion)

        self.root.update_idletasks()
        req_w = max(750, self.root.winfo_reqwidth())
        req_h = max(670, self.root.winfo_reqheight())
        scr_h = self.root.winfo_screenheight()
        self.root.geometry(f"{req_w}x{min(req_h, max(580, scr_h - 60))}")
        self._draw_ring()

    def _target_order(self) -> List[int]:
        order = []
        idx = 0
        for _ in range(self.num_targets + 1):
            order.append(idx)
            idx = (idx + self.stride) % self.num_targets
        return order

    def _target_pos(self, index: int, radius: float) -> Tuple[float, float]:
        cx, cy = 360.0, 300.0
        angle = (index / self.num_targets) * math.tau - math.pi / 2
        return cx + math.cos(angle) * radius, cy + math.sin(angle) * radius

    def _current_ring_spec(self) -> Tuple[float, float]:
        if self._in_practice:
            return (160.0, 56.0)
        return self.configs[self.config_idx]

    def _on_motion(self, event: tk.Event) -> None:  # type: ignore[type-arg]
        if self.trial_start is not None:
            pt = (float(event.x), float(event.y))
            if not self._motion_points or math.hypot(pt[0] - self._motion_points[-1][0], pt[1] - self._motion_points[-1][1]) >= 1.2:
                if len(self._motion_points) >= 4000:
                    self._motion_points = self._motion_points[::2]
                self._motion_points.append(pt)

    def _clear_miss_border(self) -> None:
        self._miss_flash_after_id = None
        if self._miss_border_id is not None:
            try:
                self.canvas.delete(self._miss_border_id)
            except tk.TclError:
                pass
            self._miss_border_id = None

    def _draw_ring(self, flash_miss: bool = False) -> None:
        if self._miss_flash_after_id is not None:
            try:
                self.root.after_cancel(self._miss_flash_after_id)
            except Exception:
                pass
            self._miss_flash_after_id = None
        self._miss_border_id = None
        self.canvas.delete("all")
        if not self._in_practice and self.config_idx >= len(self.configs):
            self._finish()
            return

        ring_r, target_w = self._current_ring_spec()
        order = self._target_order()
        active_idx = order[self.step_idx]
        d_chord = chord_distance_px(ring_r, self.num_targets, self.stride)
        id_bits = math.log2(d_chord / target_w + 1.0)
        mode_str = "ISO 1-click" if self.iso_single_click else "Retry"

        if self._in_practice:
            self.lbl_info.configure(
                text=f"Tập thử, chưa ghi kết quả. Vòng {self.step_idx}/{self.num_targets}",
                fg=GREEN,
            )
        else:
            self.lbl_info.configure(
                text=(
                    f"{self.condition}, {self.participant}, {mode_str}. Mức {self.config_idx + 1}/{len(self.configs)} "
                    f"(ID={id_bits:.2f} bits), vòng {self.step_idx}/{self.num_targets}"
                ),
                fg=INK,
            )
            if not self.trials and self.step_idx == 0:
                self.lbl_info.configure(text="Nhấp vào vòng tròn vàng để bắt đầu.")

        for i in range(self.num_targets):
            x, y = self._target_pos(i, ring_r)
            r = target_w / 2.0
            is_active = i == active_idx
            self.canvas.create_oval(
                x - r,
                y - r,
                x + r,
                y + r,
                fill=SUN if is_active else PAPER,
                outline=INK if is_active else LINE,
                width=2,
            )

        if flash_miss:
            self._miss_border_id = self.canvas.create_rectangle(
                3, 3, 717, 597, outline=CORAL, width=5
            )
            self._miss_flash_after_id = self.root.after(180, self._clear_miss_border)

    def _on_click(self, event: tk.Event) -> None:  # type: ignore[type-arg]
        if not self._in_practice and self.config_idx >= len(self.configs):
            return
        ring_r, target_w = self._current_ring_spec()
        order = self._target_order()
        active_idx = order[self.step_idx]
        tx, ty = self._target_pos(active_idx, ring_r)
        click_xy = (float(event.x), float(event.y))
        dist = math.hypot(click_xy[0] - tx, click_xy[1] - ty)
        hit = dist <= target_w / 2.0

        if self.trial_start is None:
            if not hit:
                self._draw_ring(flash_miss=True)
                return
            self.prev_click_pos = click_xy
            self._motion_points = [click_xy]
            self.trial_start = time.perf_counter()
            self.misses = 0
            self.step_idx = 1
            self._draw_ring()
            return

        if hit or self.iso_single_click:
            now = time.perf_counter()
            mt = max(0.01, now - self.trial_start)
            d_chord = chord_distance_px(ring_r, self.num_targets, self.stride)

            from_xy = self.prev_click_pos if self.prev_click_pos is not None else (tx - d_chord, ty)
            _c_axis, signed_dx, actual_ae = compute_iso_projected_dx_ae(from_xy, (tx, ty), click_xy)
            self._motion_points.append(click_xy)
            traj = compute_mackenzie_trajectory_metrics(self._motion_points, from_xy, (tx, ty), target_w / 2.0)

            if not self._in_practice:
                id_bits = math.log2(d_chord / target_w + 1.0)
                trial_misses = self.misses if hit else (self.misses + 1)
                self.trials.append(
                    FittsTrial(
                        trial_index=len(self.trials) + 1,
                        distance_px=round(d_chord, 2),
                        width_px=target_w,
                        id_bits=round(id_bits, 4),
                        movement_time_sec=round(mt, 4),
                        misses=trial_misses,
                        condition=self.condition,
                        participant=self.participant,
                        endpoint_error_px=round(dist, 2),
                        signed_dx_px=round(signed_dx, 2),
                        hit=hit if self.iso_single_click else None,
                        effective_distance_px=round(actual_ae, 2),
                        tre=traj.tre,
                        tac=traj.tac,
                        mdc=traj.mdc,
                        odc=traj.odc,
                        mv_px=traj.mv_px,
                        me_px=traj.me_px,
                        mo_px=traj.mo_px,
                        session=self.session,
                    )
                )

            self.prev_click_pos = click_xy
            self._motion_points = [click_xy]
            self.trial_start = now
            self.misses = 0
            self.step_idx += 1
            if self.step_idx >= len(order):
                self.step_idx = 0
                self.trial_start = None
                self.prev_click_pos = None
                self._motion_points.clear()
                if self._in_practice:
                    self._in_practice = False
                else:
                    self.config_idx += 1
                    # Tự lưu tăng dần sau mỗi block để không mất dữ liệu nếu tắt sớm
                    if self.trials:
                        try:
                            save_fitts_csv(self.trials, self.output_csv)
                        except OSError:
                            pass
            self._draw_ring(flash_miss=(not hit))
        else:
            self.misses += 1
            self._draw_ring(flash_miss=True)

    def _on_close(self) -> None:
        if self._miss_flash_after_id is not None:
            try:
                self.root.after_cancel(self._miss_flash_after_id)
            except Exception:
                pass
            self._miss_flash_after_id = None
        if self.trials:
            try:
                save_fitts_csv(self.trials, self.output_csv)
            except OSError:
                pass
        try:
            self.root.destroy()
        except tk.TclError:
            pass

    def _on_survey_submitted(self, resp: SurveyResponse) -> None:
        self.survey_response = resp
        survey_csv = self.output_csv.with_name(f"{self.output_csv.stem}_survey.csv")
        survey_json = self.output_csv.with_name(f"{self.output_csv.stem}_survey.json")
        try:
            save_survey_csv([resp], survey_csv)
            save_survey_json([resp], survey_json)
        except OSError:
            pass

    def _finish(self) -> None:
        save_fitts_csv(self.trials, self.output_csv)
        grouped = group_trials_by_condition(self.trials)
        svg_path = self.output_csv.with_name(f"{self.output_csv.stem}_regression.svg")
        generate_fitts_svg_chart(grouped, svg_path)
        manifest_path = self.output_csv.with_name(f"{self.output_csv.stem}_manifest.json")
        generate_reproducibility_manifest(
            manifest_path,
            input_csvs=[self.output_csv],
            seed=self.seed,
            extra={"condition": self.condition, "participant": self.participant, "session": self.session},
        )
        reg = compute_fitts_regression(self.trials, condition=self.condition)

        self.lbl_info.configure(
            text=(
                f"Xong rồi. TP={reg.throughput_bps}, TPe={reg.effective_throughput_bps} bits/s, "
                f"R²={reg.r_squared}, lỗi {reg.error_rate * 100:.1f}%. Đã lưu kết quả cạnh tệp CSV."
            ),
            fg=GREEN,
        )
        if self.run_survey:
            SusTlxSurveyDialog(
                self.root,
                participant=self.participant,
                condition=self.condition,
                session=self.session,
                on_submit=self._on_survey_submitted,
            )

    def run(self) -> None:
        self.root.mainloop()
