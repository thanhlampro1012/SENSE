"""Bộ đánh giá Offline cho Voice 4.0 (WER, CER, ITN Accuracy, Command Routing Precision/Recall/F1).

Hoàn toàn không cần micro hay thư viện ngoài — cho phép chạy kiểm chuẩn hồi quy tức thì qua `python -m sense --eval-voice`.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .config import VoiceConfig
from .voice_engine import DictationPostProcessor, VoiceCommandRouter, apply_vietnamese_itn


def _levenshtein(seq_a: Sequence[str], seq_b: Sequence[str]) -> int:
    na, nb = len(seq_a), len(seq_b)
    if na == 0:
        return nb
    if nb == 0:
        return na
    prev = list(range(nb + 1))
    for i in range(1, na + 1):
        curr = [i] + [0] * nb
        ai = seq_a[i - 1]
        for j in range(1, nb + 1):
            cost = 0 if ai == seq_b[j - 1] else 1
            curr[j] = min(prev[j] + 1, curr[j - 1] + 1, prev[j - 1] + cost)
        prev = curr
    return prev[nb]


def compute_wer(reference: str, hypothesis: str) -> float:
    """Word Error Rate = khoảng cách Levenshtein mức từ / số từ câu gốc."""
    ref_w = reference.strip().lower().split()
    hyp_w = hypothesis.strip().lower().split()
    if not ref_w:
        return 0.0 if not hyp_w else 1.0
    return _levenshtein(ref_w, hyp_w) / float(len(ref_w))


def compute_cer(reference: str, hypothesis: str) -> float:
    """Character Error Rate = khoảng cách Levenshtein mức ký tự / độ dài câu gốc."""
    ref_c = list(reference.strip().lower())
    hyp_c = list(hypothesis.strip().lower())
    if not ref_c:
        return 0.0 if not hyp_c else 1.0
    return _levenshtein(ref_c, hyp_c) / float(len(ref_c))


DEFAULT_ITN_CASES: Tuple[Tuple[str, str], ...] = (
    ("ngày mười lăm tháng ba năm hai nghìn không trăm hai mươi sáu", "15/03/2026"),
    ("tám giờ rưỡi", "8:30"),
    ("bảy giờ kém mười", "6:50"),
    ("năm trăm nghìn đồng", "500.000đ"),
    ("một triệu rưỡi", "1.500.000"),
    ("một trăm hai mươi", "120"),
    ("ba phẩy không năm", "3,05"),
    ("ba mươi bảy phẩy năm độ c", "37,5°C"),
    ("âm năm độ c", "-5°C"),
    ("ba phần tư", "3/4"),
    ("mười năm", "10 năm"),
    ("hai mươi năm", "20 năm"),
    ("một trăm năm", "100 năm"),
    ("mười lăm", "15"),
    ("hai mươi lăm", "25"),
    ("một trăm lẻ năm", "105"),
    ("số điện thoại không chín một hai ba bốn năm sáu bảy tám", "số điện thoại 0912345678"),
    ("âm thanh lớn", "âm thanh lớn"),
)

DEFAULT_COMMAND_CASES: Tuple[Tuple[str, Optional[str]], ...] = (
    ("nhấp trái", "left_click"),
    ("nhấp đúp", "double_click"),
    ("chuột phải", "right_click"),
    ("kéo thả", "toggle_drag"),
    ("cuộn xuống", "scroll_down"),
    ("ngắm tinh", "precision_toggle"),
    ("menu nhanh", "radial_menu"),
    ("kính lúp", "zoom_lens_toggle"),
    ("thanh nổi", "mini_dock_toggle"),
    ("đổi màn hình", "monitor_warp"),
    ("tạm dừng", "pause"),
    ("tiếp tục", "resume"),
    ("sao chép", "copy"),
    ("hoàn tác", "undo"),
    ("phát nhạc", "media_play_pause"),
    ("bài kế tiếp", "media_next"),
    ("quét công tắc", "switch_scan_toggle"),
    ("nhập trái phép", None),
    ("hôm nay trời rất đẹp nên tôi đi dạo ngoài công viên", None),
    ("chúng tôi đang mở rộng thêm phòng thí nghiệm mới", None),
)


def run_voice_evaluation(
    suite_path: Optional[Path] = None,
    voice_cfg: Optional[VoiceConfig] = None,
) -> Dict[str, Any]:
    """Chạy đánh giá toàn diện Voice 4.0 (ITN, Command Precision/Recall/F1, WER/CER Dictation)."""
    cfg = voice_cfg or VoiceConfig()
    itn_cases: List[Tuple[str, str]] = list(DEFAULT_ITN_CASES)
    cmd_cases: List[Tuple[str, Optional[str]]] = list(DEFAULT_COMMAND_CASES)
    wer_pairs: List[Tuple[str, str]] = []

    if suite_path is not None and suite_path.is_file():
        raw = json.loads(suite_path.read_text(encoding="utf-8-sig"))
        if isinstance(raw, dict):
            if isinstance(raw.get("itn"), list):
                itn_cases = [(str(x["input"]), str(x["expected"])) for x in raw["itn"] if "input" in x and "expected" in x]
            if isinstance(raw.get("commands"), list):
                cmd_cases = [
                    (str(x["input"]), (None if x.get("expected") in (None, "") else str(x["expected"])))
                    for x in raw["commands"]
                    if "input" in x
                ]
            if isinstance(raw.get("transcripts"), list):
                wer_pairs = [
                    (str(x["reference"]), str(x["hypothesis"]))
                    for x in raw["transcripts"]
                    if "reference" in x and "hypothesis" in x
                ]

    # 1. Đánh giá ITN
    itn_passed = 0
    itn_failures: List[Dict[str, str]] = []
    for inp, exp in itn_cases:
        got = apply_vietnamese_itn(inp)
        if got == exp:
            itn_passed += 1
        else:
            itn_failures.append({"input": inp, "expected": exp, "got": got})

    # 2. Đánh giá Command Routing
    router = VoiceCommandRouter(cfg)
    tp = fp = fn = tn = 0
    cmd_failures: List[Dict[str, Any]] = []
    for inp, exp_act in cmd_cases:
        got_act = router.match(inp)
        if exp_act is not None:
            if got_act == exp_act:
                tp += 1
            else:
                fn += 1
                if got_act is not None:
                    fp += 1
                cmd_failures.append({"input": inp, "expected": exp_act, "got": got_act})
        else:
            if got_act is None:
                tn += 1
            else:
                fp += 1
                cmd_failures.append({"input": inp, "expected": None, "got": got_act})

    precision = tp / float(tp + fp) if (tp + fp) > 0 else 1.0
    recall = tp / float(tp + fn) if (tp + fn) > 0 else 1.0
    f1 = (2.0 * precision * recall / (precision + recall)) if (precision + recall) > 0 else 0.0

    # 3. Đánh giá WER/CER (mặc định dùng các cặp ITN -> Dictation nếu không truyền transcripts riêng)
    pp = DictationPostProcessor(auto_space=True, spoken_punctuation=True, auto_capitalize=False, enable_itn=True)
    if not wer_pairs:
        wer_pairs = [(exp, apply_vietnamese_itn(inp)) for inp, exp in itn_cases]
    wer_vals = [compute_wer(ref, hyp) for ref, hyp in wer_pairs]
    cer_vals = [compute_cer(ref, hyp) for ref, hyp in wer_pairs]

    return {
        "schema": "sense-voice-eval-v1",
        "itn": {
            "total": len(itn_cases),
            "passed": itn_passed,
            "accuracy": round(itn_passed / max(1, len(itn_cases)), 4),
            "failures": itn_failures,
        },
        "commands": {
            "total": len(cmd_cases),
            "tp": tp,
            "fp": fp,
            "fn": fn,
            "tn": tn,
            "precision": round(precision, 4),
            "recall": round(recall, 4),
            "f1": round(f1, 4),
            "failures": cmd_failures,
        },
        "dictation": {
            "n_samples": len(wer_pairs),
            "mean_wer": round(sum(wer_vals) / max(1, len(wer_vals)), 4),
            "mean_cer": round(sum(cer_vals) / max(1, len(cer_vals)), 4),
            "sample_punctuation_demo": pp.format_chunk("xin chào phẩy đây là SENSE chấm"),
        },
    }


def format_voice_eval_report(result: Dict[str, Any]) -> str:
    itn = result["itn"]
    cmd = result["commands"]
    dic = result["dictation"]
    lines = [
        "=== SENSE VOICE 4.0 OFFLINE EVALUATION ===",
        f"ITN Accuracy : {itn['passed']}/{itn['total']} ({itn['accuracy'] * 100:.1f}%)",
        f"Command F1   : {cmd['f1']:.4f} (Precision={cmd['precision']:.4f}, Recall={cmd['recall']:.4f}, TP={cmd['tp']}, FP={cmd['fp']}, FN={cmd['fn']}, TN={cmd['tn']})",
        f"Dictation    : WER={dic['mean_wer'] * 100:.2f}% | CER={dic['mean_cer'] * 100:.2f}% ({dic['n_samples']} samples)",
    ]
    if itn["failures"]:
        lines.append("ITN lỗi:")
        for f in itn["failures"]:
            lines.append(f"  - '{f['input']}' -> '{f['got']}' (mong đợi '{f['expected']}')")
    if cmd["failures"]:
        lines.append("Command lỗi:")
        for f in cmd["failures"]:
            lines.append(f"  - '{f['input']}' -> {f['got']} (mong đợi {f['expected']})")
    return "\n".join(lines)
