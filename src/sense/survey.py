"""Khảo sát chủ quan chuẩn CHI / ASSETS / TOCHI: NASA-TLX (Raw & Weighted) & SUS (System Usability Scale).

Tích hợp trực tiếp vào cuối phiên `FittsBenchmarkApp` (--survey) với giao diện nút bấm cỡ lớn (hỗ trợ Dwell/đầu),
song ngữ Việt–Anh, lưu CSV/JSON, tính điểm 0–100 + xếp loại Bangor (2009), và xuất bảng Markdown / LaTeX.
"""

from __future__ import annotations

import csv
from dataclasses import asdict, dataclass
import hashlib
import json
import math
from pathlib import Path
import statistics
import tkinter as tk
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

TLX_DIMENSIONS: Tuple[Tuple[str, str, str], ...] = (
    ("tlx_mental", "Tải trí óc (Mental Demand)", "Mức độ tập trung, suy nghĩ & ghi nhớ cần thiết?"),
    ("tlx_physical", "Tải thể chất (Physical Demand)", "Mức độ mỏi cổ, mắt hoặc cơ mặt khi thao tác?"),
    ("tlx_temporal", "Áp lực thời gian (Temporal Demand)", "Cảm giác vội vã hoặc căng thẳng nhịp độ?"),
    ("tlx_performance", "Hiệu suất kém (Performance — thấp=tốt)", "0 = Rất hài lòng kết quả · 100 = Không hài lòng"),
    ("tlx_effort", "Nỗ lực bỏ ra (Effort)", "Bạn phải cố gắng bao nhiêu để đạt kết quả đó?"),
    ("tlx_frustration", "Căng thẳng / Bực bội (Frustration)", "Mức độ bực bội, khó chịu hoặc nản lòng?"),
)

# 10 câu chuẩn Brooke (1996) song ngữ Việt–Anh (câu lẻ thuận: score-1, câu chẵn nghịch: 5-score)
SUS_QUESTIONS: Tuple[Tuple[int, str], ...] = (
    (1, "Tôi muốn sử dụng hệ thống SENSE này thường xuyên."),
    (2, "Tôi thấy hệ thống phức tạp một cách không cần thiết."),
    (3, "Tôi thấy hệ thống dễ sử dụng."),
    (4, "Tôi nghĩ mình cần người hỗ trợ kỹ thuật mới dùng được hệ thống này."),
    (5, "Các chức năng trong hệ thống được tích hợp tốt với nhau."),
    (6, "Tôi thấy có quá nhiều điểm thiếu nhất quán trong hệ thống."),
    (7, "Tôi tin rằng đa số mọi người sẽ học cách dùng hệ thống rất nhanh."),
    (8, "Tôi thấy hệ thống rất cồng kềnh / khó chịu khi sử dụng."),
    (9, "Tôi cảm thấy rất tự tin khi sử dụng hệ thống này."),
    (10, "Tôi phải học quá nhiều thứ trước khi bắt đầu sử dụng được hệ thống."),
)


@dataclass
class SurveyResponse:
    participant: str
    condition: str
    session: int = 1
    tlx_mental: float = 50.0
    tlx_physical: float = 50.0
    tlx_temporal: float = 50.0
    tlx_performance: float = 50.0
    tlx_effort: float = 50.0
    tlx_frustration: float = 50.0
    sus_answers: Tuple[int, ...] = (3, 3, 3, 3, 3, 3, 3, 3, 3, 3)
    tlx_weights: Optional[Dict[str, float]] = None
    notes: str = ""


def _safe_tlx_val(raw: Any, default: float = 50.0) -> float:
    try:
        v = float(raw)
        return max(0.0, min(100.0, v)) if math.isfinite(v) else default
    except (TypeError, ValueError, OverflowError):
        return default


def compute_nasa_tlx(resp: SurveyResponse) -> float:
    """Tính điểm NASA-TLX (0–100, càng thấp càng nhẹ tải nhận thức/thể chất; hỗ trợ Raw & Weighted, chống NaN/Inf)."""
    vals = {
        "tlx_mental": _safe_tlx_val(resp.tlx_mental),
        "tlx_physical": _safe_tlx_val(resp.tlx_physical),
        "tlx_temporal": _safe_tlx_val(resp.tlx_temporal),
        "tlx_performance": _safe_tlx_val(resp.tlx_performance),
        "tlx_effort": _safe_tlx_val(resp.tlx_effort),
        "tlx_frustration": _safe_tlx_val(resp.tlx_frustration),
    }
    if resp.tlx_weights:
        num = 0.0
        den = 0.0
        for k, v in vals.items():
            try:
                w_raw = float(resp.tlx_weights.get(k, 0.0))
            except (TypeError, ValueError, OverflowError):
                w_raw = 0.0
            w = max(0.0, w_raw) if math.isfinite(w_raw) else 0.0
            num += v * w
            den += w
        if den > 1e-6:
            return round(num / den, 2)
    return round(sum(vals.values()) / 6.0, 2)


def compute_sus_score(answers: Sequence[int]) -> Tuple[float, str]:
    """Tính điểm SUS chuẩn Brooke (1996) [0..100] kèm xếp loại Bangor, Kortum & Miller (2009)."""
    if len(answers) != 10:
        raise ValueError("Khảo sát SUS yêu cầu đúng 10 câu trả lời (thang 1..5).")
    total = 0.0
    for idx, raw_v in enumerate(answers):
        v = max(1, min(5, int(raw_v)))
        # Câu lẻ (idx 0,2,4,6,8) -> v - 1; câu chẵn (idx 1,3,5,7,9) -> 5 - v
        total += (v - 1) if (idx % 2 == 0) else (5 - v)
    score = round(total * 2.5, 2)
    if score >= 85.0:
        rating = "Xuất sắc (Best Imaginable / A+)"
    elif score >= 72.0:
        rating = "Tốt (Good / B)"
    elif score >= 52.0:
        rating = "Chấp nhận được (OK / C)"
    elif score >= 39.0:
        rating = "Kém (Poor / D)"
    else:
        rating = "Rất kém (Awful / F)"
    return score, rating


def save_survey_csv(responses: Sequence[SurveyResponse], path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    header = [
        "participant",
        "condition",
        "session",
        "tlx_mental",
        "tlx_physical",
        "tlx_temporal",
        "tlx_performance",
        "tlx_effort",
        "tlx_frustration",
        "tlx_score",
        *[f"sus_{i}" for i in range(1, 11)],
        "sus_score",
        "sus_rating",
        "notes",
    ]
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(header)
        for r in responses:
            tlx = compute_nasa_tlx(r)
            sus, rating = compute_sus_score(r.sus_answers)
            w.writerow(
                [
                    r.participant,
                    r.condition,
                    int(r.session),
                    round(r.tlx_mental, 1),
                    round(r.tlx_physical, 1),
                    round(r.tlx_temporal, 1),
                    round(r.tlx_performance, 1),
                    round(r.tlx_effort, 1),
                    round(r.tlx_frustration, 1),
                    tlx,
                    *[int(x) for x in r.sus_answers],
                    sus,
                    rating,
                    r.notes,
                ]
            )
    return path


def load_survey_csv(path: Path) -> List[SurveyResponse]:
    out: List[SurveyResponse] = []
    with path.open("r", newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        for row in reader:
            if not row:
                continue
            try:
                tlx_vals = [
                    float(row.get(dim) or 50.0)
                    for dim, _, _ in TLX_DIMENSIONS
                ]
                if not all(math.isfinite(v) for v in tlx_vals):
                    continue
                sess_f = float(row.get("session") or 1)
                if not math.isfinite(sess_f):
                    continue
                sus_raw = [float(row.get(f"sus_{i}") or 3) for i in range(1, 11)]
                if not all(math.isfinite(v) for v in sus_raw):
                    continue
                sus = tuple(max(1, min(5, int(v))) for v in sus_raw)
                out.append(
                    SurveyResponse(
                        participant=(row.get("participant") or "P01").strip() or "P01",
                        condition=(row.get("condition") or "default").strip() or "default",
                        session=max(1, int(sess_f)),
                        tlx_mental=tlx_vals[0],
                        tlx_physical=tlx_vals[1],
                        tlx_temporal=tlx_vals[2],
                        tlx_performance=tlx_vals[3],
                        tlx_effort=tlx_vals[4],
                        tlx_frustration=tlx_vals[5],
                        sus_answers=sus,
                        notes=(row.get("notes") or "").strip(),
                    )
                )
            except (TypeError, ValueError, OverflowError):
                continue
    return out


def summarize_surveys_by_condition(responses: Sequence[SurveyResponse]) -> Dict[str, Dict[str, Any]]:
    grouped: Dict[str, List[SurveyResponse]] = {}
    for r in responses:
        grouped.setdefault(r.condition, []).append(r)
    summary: Dict[str, Dict[str, Any]] = {}
    for cond, items in grouped.items():
        tlx_vals = [compute_nasa_tlx(r) for r in items]
        sus_vals = [compute_sus_score(r.sus_answers)[0] for r in items]
        tlx_mean = sum(tlx_vals) / len(tlx_vals)
        sus_mean = sum(sus_vals) / len(sus_vals)
        tlx_sd = statistics.stdev(tlx_vals) if len(tlx_vals) >= 2 else 0.0
        sus_sd = statistics.stdev(sus_vals) if len(sus_vals) >= 2 else 0.0
        if sus_mean >= 85.0:
            rating = "Xuất sắc (A+)"
        elif sus_mean >= 72.0:
            rating = "Tốt (B)"
        elif sus_mean >= 52.0:
            rating = "Chấp nhận được (C)"
        else:
            rating = "Cần cải thiện (D/F)"
        summary[cond] = {
            "n": len(items),
            "nasa_tlx_mean": round(tlx_mean, 2),
            "nasa_tlx_sd": round(tlx_sd, 2),
            "sus_mean": round(sus_mean, 2),
            "sus_sd": round(sus_sd, 2),
            "sus_grade": rating,
            "tlx_subscales": {
                dim: round(sum(getattr(r, dim) for r in items) / len(items), 1)
                for dim, _, _ in TLX_DIMENSIONS
            },
        }
    return summary


def generate_survey_markdown_section(responses: Sequence[SurveyResponse]) -> str:
    if not responses:
        return ""
    summ = summarize_surveys_by_condition(responses)
    lines = [
        "## Đánh giá Chủ quan NASA-TLX & SUS (CHI / ASSETS Subjective Workload & Usability)",
        "",
        "| Cấu hình | N | NASA-TLX TB ± SD (thấp=tốt) | SUS TB ± SD (0–100) | Xếp loại SUS |",
        "| :--- | ---: | ---: | ---: | :--- |",
    ]
    for cond, s in summ.items():
        safe_c = str(cond).replace("|", r"\|")
        lines.append(
            f"| {safe_c} | {s['n']} | {s['nasa_tlx_mean']:.1f} ± {s['nasa_tlx_sd']:.1f} | "
            f"**{s['sus_mean']:.1f}** ± {s['sus_sd']:.1f} | {s['sus_grade']} |"
        )
    return "\n".join(lines) + "\n"


def anonymize_surveys(
    responses: Sequence[SurveyResponse],
    *,
    existing_mapping: Optional[Dict[str, str]] = None,
    salt: str = "sense-irb-v4",
) -> Tuple[List[SurveyResponse], Dict[str, str]]:
    """Ẩn danh một chiều mã participant cho khảo sát NASA-TLX/SUS (đồng bộ sơ đồ SHA-256 với Fitts CSV)."""
    mapping: Dict[str, str] = dict(existing_mapping or {})
    out: List[SurveyResponse] = []
    for r in responses:
        orig = str(r.participant)
        if orig not in mapping:
            digest = hashlib.sha256(f"{salt}:{orig}".encode("utf-8")).hexdigest()[:6].upper()
            mapping[orig] = f"S{len(mapping) + 1:02d}_{digest}"
        cloned = SurveyResponse(**asdict(r))
        cloned.participant = mapping[orig]
        out.append(cloned)
    return out, mapping


def save_survey_json(responses: Sequence[SurveyResponse], path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema": "sense-nasa-tlx-sus-v1",
        "summary": summarize_surveys_by_condition(responses),
        "responses": [
            {
                **asdict(r),
                "tlx_score": compute_nasa_tlx(r),
                "sus_score": compute_sus_score(r.sus_answers)[0],
                "sus_rating": compute_sus_score(r.sus_answers)[1],
            }
            for r in responses
        ],
    }
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    return path


class SusTlxSurveyDialog:
    """Hộp thoại khảo sát NASA-TLX (6 thang) & SUS (10 câu) nút lớn thân thiện Dwell/đầu."""

    def __init__(
        self,
        master: tk.Misc,
        *,
        participant: str,
        condition: str,
        session: int = 1,
        on_submit: Optional[Callable[[SurveyResponse], None]] = None,
    ) -> None:
        self.participant = participant
        self.condition = condition
        self.session = int(session)
        self._on_submit = on_submit
        self.result: Optional[SurveyResponse] = None

        self.win = tk.Toplevel(master)
        self.win.title(f"Khảo sát NASA-TLX & SUS — {condition} ({participant})")
        self.win.configure(bg="#0b1120")
        self.win.geometry("740x680")
        self.win.attributes("-topmost", True)

        outer = tk.Frame(self.win, bg="#0b1120")
        outer.pack(fill="both", expand=True)
        canvas = tk.Canvas(outer, bg="#0b1120", highlightthickness=0)
        scroll = tk.Scrollbar(outer, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)

        body = tk.Frame(canvas, bg="#0b1120", padx=16, pady=12)
        win_id = canvas.create_window((0, 0), window=body, anchor="nw")
        body.bind("<Configure>", lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda e: canvas.itemconfigure(win_id, width=e.width))
        def _on_wheel(e: Any) -> None:
            delta = getattr(e, "delta", 0)
            if delta:
                direction = -1 if delta > 0 else 1
                steps = max(1, abs(int(delta / 120)))
                canvas.yview_scroll(direction * steps, "units")

        self.win.bind("<MouseWheel>", _on_wheel)

        tk.Label(
            body,
            text=f"Phần 1/2 — NASA-TLX (Tải công việc 0–100) [{condition} / {participant}]",
            fg="#7dd3fc",
            bg="#0b1120",
            font=("Segoe UI", 11, "bold"),
        ).pack(anchor="w", pady=(0, 8))

        self._tlx_vars: Dict[str, tk.IntVar] = {}
        for key, title, desc in TLX_DIMENSIONS:
            var = tk.IntVar(value=50)
            self._tlx_vars[key] = var
            card = tk.Frame(body, bg="#0f172a", padx=10, pady=6)
            card.pack(fill="x", pady=3)
            tk.Label(card, text=f"{title} — {desc}", fg="#f1f5f9", bg="#0f172a", font=("Segoe UI", 9, "bold")).pack(anchor="w")
            row = tk.Frame(card, bg="#0f172a")
            row.pack(fill="x", pady=(4, 0))
            for val in (0, 20, 40, 50, 60, 80, 100):
                tk.Radiobutton(
                    row,
                    text=str(val),
                    variable=var,
                    value=val,
                    indicatoron=False,
                    width=5,
                    pady=4,
                    bg="#1e293b",
                    fg="#f8fafc",
                    selectcolor="#0284c7",
                    font=("Segoe UI", 9, "bold"),
                ).pack(side="left", padx=3)

        tk.Label(
            body,
            text="Phần 2/2 — SUS (1 = Rất không đồng ý · 5 = Rất đồng ý)",
            fg="#7dd3fc",
            bg="#0b1120",
            font=("Segoe UI", 11, "bold"),
        ).pack(anchor="w", pady=(14, 8))

        self._sus_vars: List[tk.IntVar] = []
        for q_num, q_text in SUS_QUESTIONS:
            var = tk.IntVar(value=3)
            self._sus_vars.append(var)
            card = tk.Frame(body, bg="#0f172a", padx=10, pady=6)
            card.pack(fill="x", pady=3)
            tk.Label(card, text=f"Câu {q_num}: {q_text}", fg="#f1f5f9", bg="#0f172a", font=("Segoe UI", 9)).pack(anchor="w")
            row = tk.Frame(card, bg="#0f172a")
            row.pack(fill="x", pady=(4, 0))
            for val in (1, 2, 3, 4, 5):
                tk.Radiobutton(
                    row,
                    text=str(val),
                    variable=var,
                    value=val,
                    indicatoron=False,
                    width=6,
                    pady=4,
                    bg="#1e293b",
                    fg="#f8fafc",
                    selectcolor="#15803d",
                    font=("Segoe UI", 9, "bold"),
                ).pack(side="left", padx=4)

        btn_row = tk.Frame(body, bg="#0b1120", pady=12)
        btn_row.pack(fill="x")
        tk.Button(
            btn_row,
            text="Lưu khảo sát NASA-TLX & SUS",
            command=self._submit,
            bg="#15803d",
            fg="#ffffff",
            font=("Segoe UI", 10, "bold"),
            padx=16,
            pady=8,
            relief="flat",
        ).pack(side="left", padx=(0, 8))
        tk.Button(
            btn_row,
            text="Bỏ qua",
            command=self.win.destroy,
            bg="#334155",
            fg="#f8fafc",
            font=("Segoe UI", 10),
            padx=14,
            pady=8,
            relief="flat",
        ).pack(side="left")

    def _submit(self) -> None:
        resp = SurveyResponse(
            participant=self.participant,
            condition=self.condition,
            session=self.session,
            tlx_mental=float(self._tlx_vars["tlx_mental"].get()),
            tlx_physical=float(self._tlx_vars["tlx_physical"].get()),
            tlx_temporal=float(self._tlx_vars["tlx_temporal"].get()),
            tlx_performance=float(self._tlx_vars["tlx_performance"].get()),
            tlx_effort=float(self._tlx_vars["tlx_effort"].get()),
            tlx_frustration=float(self._tlx_vars["tlx_frustration"].get()),
            sus_answers=tuple(int(v.get()) for v in self._sus_vars),
        )
        self.result = resp
        if self._on_submit is not None:
            self._on_submit(resp)
        try:
            self.win.destroy()
        except tk.TclError:
            pass
