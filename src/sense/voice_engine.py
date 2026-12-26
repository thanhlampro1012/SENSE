"""Bộ nhận diện giọng nói tiếng Việt / Anh 3.0 (Offline Vosk / faster-whisper, Google, Manual).

Cải tiến Wave 3 (v4.0):
- Sửa triệt để `canonicalize_vietnamese_tone` chỉ áp cho vần mở (không phá `"hoàn tác, cắt đoạn, quý khách"`).
- **Vietnamese ITN 3.0 (Thuần Python)**: chuẩn hóa số/thập phân (`"ba phẩy năm"` -> `3,5`, `"một triệu rưỡi"` -> `1.500.000`),
  ngày/giờ (`"ngày mười lăm tháng ba"` -> `15/03`, `"tám giờ rưỡi"` -> `8:30`), tiền tệ/đơn vị (`500.000đ`, `37,5°C`),
  và parser Email/URL chuẩn hóa (giữ nguyên `https://`, `((a))`, tên miền mở rộng, không phá nội dung Macro).
- **Shadow Dictation Buffer & Tự sửa bằng giọng nói**: `"sửa X thành Y"`, `"xóa N câu"`, `"viết hoa từ cuối"`,
  `"chọn từ cuối"`, rollback khi OS bị pause/UIPI, và Hybrid Command-in-Dictation (`"lệnh <tên lệnh>"`).
- **DSP 48kHz chuẩn xác**: bộ lọc FIR windowed-sinc Blackman 31-tap thuần NumPy, ZCR quy đổi theo Hz (`1400..4800 Hz`),
  triệt tiêu hoàn toàn đoạn nhiễu quạt phẳng khi VAD thích ứng, và khử DC ngay trên PCM đầu ra.
- Sửa toàn bộ lỗi đa luồng/Vosk/Whisper: non-blocking rebuild `KaldiRecognizer` (không đơ UI), lọc `[unk]` & hallucination
  tiếng Việt của Whisper, chống leak thread `_worker` khi rút mic lúc queue đầy, chống đồng âm cụm >=2 từ.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import importlib.util
import json
import os
from pathlib import Path
import queue
import re
import threading
import unicodedata
from typing import Any, Callable, Deque, Dict, List, Optional, Sequence, Tuple

import numpy as np

from .config import VoiceConfig

_PUNCT_RE = re.compile(r"[^\w\s]", flags=re.UNICODE)
_DICTATION_CONTROL_ACTIONS = frozenset(
    {
        "dictation_off",
        "pause",
        "resume",
        "enter",
        "backspace",
        "delete_word",
        "delete_last_chunk",
        "delete_line",
        "select_all",
        "select_last_word",
        "undo",
        "redo",
        "save",
    }
)

# Chuẩn hóa biến thể dấu cũ/mới CHỈ trên âm tiết mở (không đụng vần khép "hoàn/đoạn" và âm "quý/quỳ")
_OLD_NEW_TONE_CHAR_MAP: Dict[str, str] = {
    "oá": "óa", "oà": "òa", "oả": "ỏa", "oã": "õa", "oạ": "ọa",
    "oé": "óe", "oè": "òe", "oẻ": "ỏe", "oẽ": "õe", "oẹ": "ọe",
    "uý": "úy", "uỳ": "ùy", "uỷ": "ủy", "uỹ": "ũy", "uỵ": "ụy",
}
_OPEN_SYLLABLE_TONE_RE = re.compile(
    r"(?<![qQ])(o[áàảãạéèẻẽẹ]|u[ýỳỷỹỵ])(?![^\W_0-9])",
    flags=re.IGNORECASE | re.UNICODE,
)

# Khẩu lệnh dấu câu tiếng Việt: (cụm không dấu, cụm chuẩn có dấu, ký hiệu, dính sát từ trước)
_SPOKEN_PUNCTUATION_RULES: Tuple[Tuple[str, str, str, bool], ...] = (
    ("xuong dong moi", "xuống dòng mới", "\n", False),
    ("dau cham than", "dấu chấm than", "!", True),
    ("cham than", "chấm than", "!", True),
    ("dau hoi cham", "dấu hỏi chấm", "?", True),
    ("hoi cham", "hỏi chấm", "?", True),
    ("dau hoi", "dấu hỏi", "?", True),
    ("dau cham phay", "dấu chấm phẩy", ";", True),
    ("cham phay", "chấm phẩy", ";", True),
    ("dau hai cham", "dấu hai chấm", ":", True),
    ("hai cham", "hai chấm", ":", True),
    ("dau ba cham", "dấu ba chấm", "...", True),
    ("ba cham", "ba chấm", "...", True),
    ("dau phay", "dấu phẩy", ",", True),
    ("phay", "phẩy", ",", True),
    ("dau cham", "dấu chấm", ".", True),
    ("cham", "chấm", ".", True),
    ("mo ngoac", "mở ngoặc", "(", False),
    ("dong ngoac", "đóng ngoặc", ")", True),
)

_CHAM_PREV_NOUNS = frozenset({"nước", "mắm", "muối", "đồ", "tương", "xốt", "sốt", "món", "bát", "chén", "cái", "dấu"})
_CHAM_NEXT_VERBS = frozenset({"bài", "điểm", "công", "dứt", "hết", "mứt", "muối", "mắm", "nước", "phá", "sửa", "thi"})
_PHAY_NEXT_WORDS = frozenset({"tay", "quạt", "nhẹ", "bụi", "lên"})

_ITN_SYMBOL_RULES: Tuple[Tuple[str, str, str, bool], ...] = (
    ("a cong", "a còng", "@", True),
    ("phan tram", "phần trăm", "%", True),
    ("gach duoi", "gạch dưới", "_", True),
    ("gach cheo", "gạch chéo", "/", True),
)

_CODE_SYMBOL_RULES: Tuple[Tuple[str, str, str, bool], ...] = (
    ("mo ngoac vuong", "mở ngoặc vuông", "[", False),
    ("dong ngoac vuong", "đóng ngoặc vuông", "]", True),
    ("mo ngoac nhon", "mở ngoặc nhọn", "{", False),
    ("dong ngoac nhon", "đóng ngoặc nhọn", "}", True),
    ("lon hon bang", "lớn hơn bằng", ">=", False),
    ("nho hon bang", "nhỏ hơn bằng", "<=", False),
    ("bang bang", "bằng bằng", "==", False),
    ("khac bang", "khác bằng", "!=", False),
    ("mui ten", "mũi tên", "->", False),
    ("lon hon", "lớn hơn", ">", False),
    ("nho hon", "nhỏ hơn", "<", False),
    ("dau thang", "dấu thăng", "#", False),
    ("dau sao", "dấu sao", "*", False),
    ("dau bang", "dấu bằng", "=", False),
)

_EMAIL_URL_TLDS = frozenset(
    {"com", "vn", "net", "org", "edu", "gov", "io", "ai", "co", "dev", "app", "uk", "info", "me", "xyz", "tech", "gg"}
)

_PROPER_NOUNS_VI: Dict[str, str] = {
    "việt nam": "Việt Nam",
    "hà nội": "Hà Nội",
    "sài gòn": "Sài Gòn",
    "đà nẵng": "Đà Nẵng",
    "hải phòng": "Hải Phòng",
    "cần thơ": "Cần Thơ",
    "huế": "Huế",
    "tp hcm": "TP.HCM",
    "thành phố hồ chí minh": "Thành phố Hồ Chí Minh",
    "sense": "SENSE",
    "windows": "Windows",
}

# Danh sách cụm hallucination phổ biến của Faster-Whisper tiếng Việt khi gặp tiếng quạt/im lặng
_WHISPER_HALLUCINATION_PHRASES = frozenset(
    {
        "hãy subscribe cho kênh ghiền mì gõ để không bỏ lỡ những video hấp dẫn",
        "hãy subscribe cho kênh để không bỏ lỡ những video hấp dẫn",
        "cảm ơn các bạn đã theo dõi và hẹn gặp lại",
        "cảm ơn các bạn đã xem video",
        "hãy đăng ký kênh để ủng hộ mình nhé",
        "đăng ký kênh để không bỏ lỡ video mới nhất",
        "subcribe cho kênh",
        "ghiền mì gõ",
        "amara org",
        "thank you for watching",
        "thanks for watching",
    }
)


def filter_whisper_hallucination(text: str) -> str:
    """Lọc các câu phụ đề ảo (hallucination) của Faster-Whisper khi gặp nhiễu nền nhẹ."""
    raw = unicodedata.normalize("NFC", text or "").strip()
    if not raw:
        return ""
    norm = _normalize_for_matching(raw)
    if not norm:
        return ""
    for phrase in _WHISPER_HALLUCINATION_PHRASES:
        p_norm = _normalize_for_matching(phrase)
        if norm == p_norm or (len(p_norm) >= 12 and p_norm in norm and len(norm) <= len(p_norm) + 18):
            return ""
    # Chặn vòng lặp vô nghĩa (VD "à à à à à" hoặc "vâng vâng vâng vâng")
    words = norm.split()
    if len(words) >= 5 and len(set(words)) == 1:
        return ""
    return raw


def canonicalize_vietnamese_tone(text: str) -> str:
    """Đưa biến thể bỏ dấu cũ/mới (xoá/xóa, hoà/hòa) về dạng chuẩn NFC mà KHÔNG phá vần khép ('hoàn', 'đoạn', 'quý')."""
    nfc = unicodedata.normalize("NFC", text)

    def _repl(m: re.Match[str]) -> str:
        seg = m.group(1)
        mapped = _OLD_NEW_TONE_CHAR_MAP.get(seg.lower())
        if not mapped:
            return seg
        if seg.isupper():
            return mapped.upper()
        if seg[0].isupper():
            return mapped[0].upper() + mapped[1:]
        return mapped

    return _OPEN_SYLLABLE_TONE_RE.sub(_repl, nfc)


def strip_vietnamese_accents(text: str) -> str:
    """Chuẩn hóa tiếng Việt về chữ thường không dấu để khớp lệnh ổn định trước sai số STT."""
    normalized = unicodedata.normalize("NFD", text.lower().strip())
    without_marks = "".join(ch for ch in normalized if unicodedata.category(ch) != "Mn")
    replaced = without_marks.replace("đ", "d")
    return " ".join(replaced.split())


def _has_diacritics(text: str) -> bool:
    low = text.lower()
    if "đ" in low:
        return True
    norm = unicodedata.normalize("NFD", low)
    return any(unicodedata.category(ch) == "Mn" for ch in norm)


def _normalize_keep_accents(text: str) -> str:
    cleaned = canonicalize_vietnamese_tone(text.lower().strip())
    cleaned = _PUNCT_RE.sub(" ", cleaned)
    return " ".join(cleaned.split())


def _normalize_for_matching(text: str) -> str:
    cleaned = strip_vietnamese_accents(text)
    cleaned = _PUNCT_RE.sub(" ", cleaned)
    return " ".join(cleaned.split())


def _has_whole_phrase(haystack: str, phrase: str) -> bool:
    if not haystack or not phrase:
        return False
    return f" {phrase} " in f" {haystack} "


# ---------------------------------------------------------------------------
# Vietnamese ITN 3.0 Engine (Số, Thập phân, Ngày/Giờ, Tiền tệ, Đơn vị — Pure Python)
# ---------------------------------------------------------------------------

_VI_DIGITS: Dict[str, int] = {
    "khong": 0, "linh": 0, "le": 0,
    "mot": 1, "mốt": 1,
    "hai": 2,
    "ba": 3,
    "bon": 4, "tu": 4,
    "nam": 5, "lam": 5,
    "sau": 6,
    "bay": 7,
    "tam": 8,
    "chin": 9,
}

_VI_NUM_TOKENS = frozenset(
    set(_VI_DIGITS.keys())
    | {"muoi", "tram", "nghin", "ngan", "trieu", "ty", "ti", "ruoi"}
)


def parse_vietnamese_number_tokens(tokens_ascii: Sequence[str], tokens_keep: Sequence[str]) -> Optional[float]:
    """Giải mã cụm số tiếng Việt sang giá trị số (hỗ trợ đầy đủ >=120, 'không trăm', 'hai nghìn không trăm hai mươi sáu')."""
    if not tokens_ascii:
        return None
    total = 0.0
    cur = 0.0
    last_scale = 0.0
    saw_any = False
    prev_was_zero = False
    saw_linh_le = False

    i = 0
    n = len(tokens_ascii)
    while i < n:
        t = tokens_ascii[i]
        tk = tokens_keep[i] if i < len(tokens_keep) else t

        if t == "ruoi":
            if last_scale >= 100.0:
                total += last_scale * 0.5
                last_scale = 0.0
                saw_any = True
                prev_was_zero = False
                i += 1
                continue
            return None

        if t in ("ty", "ti"):
            if tk in ("tỷ", "tỉ", "ty", "ti"):
                mult = cur if cur > 0 else 1.0
                total += mult * 1_000_000_000.0
                cur = 0.0
                last_scale = 1_000_000_000.0
                saw_any = True
                prev_was_zero = False
                i += 1
                continue
            return None

        if t == "trieu":
            if tk in ("triệu", "trieu"):
                mult = cur if cur > 0 else 1.0
                total += mult * 1_000_000.0
                cur = 0.0
                last_scale = 1_000_000.0
                saw_any = True
                prev_was_zero = False
                i += 1
                continue
            return None

        if t in ("nghin", "ngan"):
            if tk in ("nghìn", "ngàn", "nghin", "ngan"):
                mult = cur if cur > 0 else 1.0
                total += mult * 1_000.0
                cur = 0.0
                last_scale = 1_000.0
                saw_any = True
                prev_was_zero = False
                i += 1
                continue
            return None

        if t == "tram":
            if tk in ("trăm", "tram"):
                # "không trăm" (VD: hai nghìn không trăm lẻ năm / 2026) -> hàng trăm bằng 0, KHÔNG ép 1*100!
                if prev_was_zero and cur == 0.0:
                    cur = 0.0
                else:
                    mult = cur if cur > 0 else 1.0
                    cur = mult * 100.0
                last_scale = 100.0
                saw_any = True
                prev_was_zero = False
                i += 1
                continue
            return None

        if t == "muoi":
            # "mươi": hỗ trợ cả <100 (hai mươi) lẫn >=100 (một trăm hai mươi -> 120, 1995)
            cur_int = int(round(cur))
            rem100 = cur_int % 100
            if tk in ("mươi", "muoi") and 0 < rem100 < 10:
                cur = float((cur_int // 100) * 100 + rem100 * 10)
            elif tk in ("mười", "muoi") and rem100 == 0:
                cur += 10.0
            else:
                return None
            saw_any = True
            prev_was_zero = False
            i += 1
            continue

        if t in ("linh", "le"):
            if tk in ("linh", "lẻ", "le") and (int(round(cur)) % 100 == 0) and (cur >= 100 or last_scale >= 100.0):
                saw_any = True
                prev_was_zero = False
                saw_linh_le = True
                i += 1
                continue
            return None

        if t in _VI_DIGITS:
            if _has_diacritics(tk):
                valid_accented = {
                    "khong": ("không",), "mot": ("một", "mốt"), "hai": ("hai",), "ba": ("ba",),
                    "bon": ("bốn",), "tu": ("tư",), "nam": ("năm",), "lam": ("lăm",),
                    "sau": ("sáu",), "bay": ("bảy",), "tam": ("tám",), "chin": ("chín",),
                }.get(t, ())
                if tk not in valid_accented:
                    return None
            # Chống nhầm danh từ "năm" (year) ở cuối sau "mười/mươi/trăm/nghìn" ("mười năm" -> 10 năm, không phải 15!)
            if t == "nam" and tk == "năm" and (cur > 0.0 or total > 0.0) and not saw_linh_le:
                next_is_scale = (i + 1 < n) and (
                    tokens_ascii[i + 1] in ("muoi", "tram", "nghin", "ngan", "trieu", "ty", "ti")
                )
                if not next_is_scale:
                    return None
            d = _VI_DIGITS[t]
            if d == 0 and t == "khong":
                prev_was_zero = True
                saw_any = True
                saw_linh_le = False
                i += 1
                continue
            prev_was_zero = False
            saw_linh_le = False
            if (int(round(cur)) % 10) != 0:
                return None
            cur += d
            saw_any = True
            i += 1
            continue

        return None

    if not saw_any:
        return None
    return total + cur


def _format_vi_integer(val: int, use_thousands_sep: bool = True) -> str:
    if use_thousands_sep and abs(val) >= 10_000:
        return f"{val:,}".replace(",", ".")
    return str(val)


def apply_vietnamese_itn(text: str) -> str:
    """Chuẩn hóa ngược tiếng Việt 3.0: Ngày/Giờ, Tiền tệ, Độ C, Số thập phân & Số phức hợp (an toàn ngữ cảnh)."""
    words = text.split()
    if len(words) < 2:
        return text
    norm_w = [_normalize_for_matching(w) for w in words]
    keep_w = [_normalize_keep_accents(w) for w in words]

    def _consume_num(start: int, allow_single: bool = False) -> Tuple[Optional[int], int]:
        """Đọc số nguyên tiếng Việt dài nhất bắt đầu từ `start` (chặn phá 'năm' khi đứng làm danh từ năm học)."""
        best_val: Optional[int] = None
        best_end = start
        for end in range(start + 1, min(len(words), start + 9) + 1):
            sub_a = norm_w[start:end]
            sub_k = keep_w[start:end]
            if not all(t in _VI_NUM_TOKENS for t in sub_a):
                break
            # "năm" chỉ là danh từ năm lịch khi theo sau là "một/hai" (VD "năm hai nghìn..."), KHÔNG chặn "năm trăm/nghìn/triệu/mươi"!
            if (
                len(sub_a) == 1
                and sub_a[0] == "nam"
                and end < len(words)
                and norm_w[end] in ("mot", "hai")
            ):
                break
            val = parse_vietnamese_number_tokens(sub_a, sub_k)
            if val is not None:
                # Nếu chỉ có 1 từ nhỏ (0..9) và không cho phép single -> bỏ qua
                if (end - start) == 1 and val < 10 and not allow_single:
                    continue
                best_val = int(round(val))
                best_end = end
        return best_val, best_end

    out: List[str] = []
    i = 0
    n = len(words)
    _single_digit_map = {
        "không": "0", "một": "1", "hai": "2", "ba": "3", "bốn": "4",
        "tư": "4", "năm": "5", "sáu": "6", "bảy": "7", "tám": "8", "chín": "9",
        "khong": "0", "mot": "1", "bon": "4", "tu": "4", "nam": "5", "sau": "6",
        "bay": "7", "tam": "8", "chin": "9",
    }
    while i < n:
        # 0. Chuỗi số điện thoại / mã số (>= 6 chữ số rời) sau từ khóa "số điện thoại" / "mã số"
        kw_len = 0
        if i + 3 < n and keep_w[i] == "số" and keep_w[i + 1] == "điện" and keep_w[i + 2] == "thoại":
            kw_len = 3
        elif i + 2 < n and keep_w[i] == "mã" and keep_w[i + 1] == "số":
            kw_len = 2
        if kw_len > 0:
            j = i + kw_len
            digits: List[str] = []
            while j < n:
                tok_k = keep_w[j]
                if tok_k in _single_digit_map:
                    digits.append(_single_digit_map[tok_k])
                    j += 1
                elif tok_k.isdigit():
                    digits.append(tok_k)
                    j += 1
                else:
                    break
            if len(digits) >= 6:
                out.extend(words[i : i + kw_len])
                out.append("".join(digits))
                i = j
                continue

        # 0b. Số âm an toàn ngữ cảnh ("âm năm độ c" -> "-5°C", "âm mười hai phẩy năm" -> "-12,5")
        if keep_w[i] == "âm" and i + 1 < n and keep_w[i + 1] not in ("thanh", "nhạc", "lượng", "điệu", "bản", "tiết", "thầm"):
            neg_val, neg_end = _consume_num(i + 1, allow_single=True)
            if neg_val is not None:
                # Âm thập phân
                if neg_end + 1 < n and keep_w[neg_end] == "phẩy":
                    f_start = neg_end + 1
                    lz = 0
                    while f_start + lz < n and keep_w[f_start + lz] == "không":
                        lz += 1
                    f_val, f_end = _consume_num(f_start + lz, allow_single=True) if (f_start + lz < n) else (0, f_start + lz)
                    if f_val is not None and f_val >= 0:
                        neg_str = f"-{neg_val},{'0' * lz}{f_val}"
                        if f_end + 1 < n and keep_w[f_end] == "độ" and norm_w[f_end + 1] in ("c", "xe"):
                            out.append(f"{neg_str}°C")
                            i = f_end + 2
                            continue
                        if f_end + 1 < n and keep_w[f_end] == "phần" and keep_w[f_end + 1] == "trăm":
                            out.append(f"{neg_str}%")
                            i = f_end + 2
                            continue
                        out.append(neg_str)
                        i = f_end
                        continue
                if neg_end + 1 < n and keep_w[neg_end] == "độ" and norm_w[neg_end + 1] in ("c", "xe"):
                    out.append(f"-{neg_val}°C")
                    i = neg_end + 2
                    continue
                if neg_end + 1 < n and keep_w[neg_end] == "phần" and keep_w[neg_end + 1] == "trăm":
                    out.append(f"-{neg_val}%")
                    i = neg_end + 2
                    continue
                if neg_end - (i + 1) >= 2 or neg_val >= 10:
                    out.append(f"-{_format_vi_integer(neg_val, use_thousands_sep=(neg_val >= 10_000))}")
                    i = neg_end
                    continue

        # 1. Ngày tháng năm: "ngày <D> tháng <M> [năm <Y>]" -> 15/03 hoặc 15/03/2026
        if keep_w[i] == "ngày" and i + 3 < n:
            d_val, d_end = _consume_num(i + 1, allow_single=True)
            if d_val is not None and 1 <= d_val <= 31 and d_end < n and keep_w[d_end] == "tháng":
                m_val, m_end = _consume_num(d_end + 1, allow_single=True)
                if m_val is not None and 1 <= m_val <= 12:
                    if m_end < n and keep_w[m_end] == "năm":
                        y_val, y_end = _consume_num(m_end + 1, allow_single=False)
                        if y_val is not None and 1900 <= y_val <= 2100:
                            out.append(f"{d_val:02d}/{m_val:02d}/{y_val}")
                            i = y_end
                            continue
                    out.append(f"{d_val:02d}/{m_val:02d}")
                    i = m_end
                    continue

        # 2. Giờ phút: "<H> giờ rưỡi" -> 8:30, "<H> giờ kém <M>" -> (H-1):(60-M), "<H> giờ <M> [phút]" -> H:MM
        h_val, h_end = _consume_num(i, allow_single=True)
        if h_val is not None and 0 <= h_val <= 24 and h_end < n and keep_w[h_end] == "giờ":
            nxt = h_end + 1
            if nxt < n and keep_w[nxt] == "rưỡi":
                out.append(f"{h_val}:30")
                i = nxt + 1
                continue
            if nxt < n and keep_w[nxt] == "kém":
                m_val, m_end = _consume_num(nxt + 1, allow_single=True)
                if m_val is not None and 1 <= m_val < 60:
                    adj_h = (h_val - 1) if h_val > 0 else 23
                    if m_end < n and keep_w[m_end] == "phút":
                        m_end += 1
                    out.append(f"{adj_h}:{60 - m_val:02d}")
                    i = m_end
                    continue
            if nxt < n:
                m_val, m_end = _consume_num(nxt, allow_single=True)
                if m_val is not None and 0 <= m_val < 60:
                    if m_end < n and keep_w[m_end] == "phút":
                        m_end += 1
                    out.append(f"{h_val}:{m_val:02d}")
                    i = m_end
                    continue

        # 3. Số thập phân: "<A> phẩy [không...] <B>" -> bảo toàn chữ số 0 dẫn đầu ("ba phẩy không năm" -> "3,05")
        if h_val is not None and h_end + 1 < n and keep_w[h_end] == "phẩy":
            frac_start = h_end + 1
            lead_zeros = 0
            while frac_start + lead_zeros < n and keep_w[frac_start + lead_zeros] == "không":
                lead_zeros += 1
            if frac_start + lead_zeros < n:
                frac_val, frac_end = _consume_num(frac_start + lead_zeros, allow_single=True)
            else:
                frac_val, frac_end = (0, frac_start + lead_zeros) if lead_zeros > 0 else (None, frac_start)
                lead_zeros = max(0, lead_zeros - 1)
            if frac_val is not None and frac_val >= 0:
                dec_str = f"{h_val},{'0' * lead_zeros}{frac_val}"
                if frac_end + 1 < n and keep_w[frac_end] == "độ" and norm_w[frac_end + 1] in ("c", "xe"):
                    out.append(f"{dec_str}°C")
                    i = frac_end + 2
                    continue
                if frac_end + 1 < n and keep_w[frac_end] == "phần" and keep_w[frac_end + 1] == "trăm":
                    out.append(f"{dec_str}%")
                    i = frac_end + 2
                    continue
                out.append(dec_str)
                i = frac_end
                continue

        # 4. Tiền tệ & Đơn vị với số bất kỳ (kể cả số 1 từ như "năm độ c", "năm trăm nghìn đồng")
        if h_val is not None:
            # Tiền tệ: "... đồng" / "... vnđ"
            if h_end < n and keep_w[h_end] in ("đồng", "vnđ", "vnd") and (h_end - i >= 2 or h_val >= 10):
                out.append(f"{_format_vi_integer(h_val, use_thousands_sep=True)}đ")
                i = h_end + 1
                continue
            # Nhiệt độ: "... độ c"
            if h_end + 1 < n and keep_w[h_end] == "độ" and norm_w[h_end + 1] == "c":
                out.append(f"{h_val}°C")
                i = h_end + 2
                continue
            # Phần trăm: "... phần trăm"
            if h_end + 1 < n and keep_w[h_end] == "phần" and keep_w[h_end + 1] == "trăm":
                out.append(f"{h_val}%")
                i = h_end + 2
                continue
            # Phân số: "<tử> phần <mẫu>" (VD "ba phần tư" -> "3/4", "hai phần ba" -> "2/3")
            if h_end + 1 < n and keep_w[h_end] == "phần" and keep_w[h_end + 1] != "trăm" and 1 <= h_val <= 99:
                den_val, den_end = _consume_num(h_end + 1, allow_single=True)
                if den_val is not None and 2 <= den_val <= 100:
                    out.append(f"{h_val}/{den_val}")
                    i = den_end
                    continue

        # 5. Số phức hợp (>= 10 hoặc >= 2 từ như "hai mươi lăm", "một triệu rưỡi")
        comp_val, comp_end = _consume_num(i, allow_single=False)
        if comp_val is not None and comp_end > i:
            # Không tách "mười" nếu người dùng đang đọc "xóa hai câu" (đã xử lý trước)
            out.append(_format_vi_integer(comp_val, use_thousands_sep=(comp_val >= 10_000)))
            i = comp_end
            continue

        out.append(words[i])
        i += 1

    return " ".join(out)


def _extract_dictation_prefix(raw_text: str, prefixes: List[str]) -> Optional[str]:
    """Tách tiền tố gõ 1 phát (hỗ trợ cả tiền tố nhiều từ dính ':' như 'nhập chữ:xin chào' và giữ 'gõ :)')."""
    stripped = raw_text.strip()
    if not stripped:
        return None

    parsed_prefixes: List[Tuple[List[str], List[str], bool]] = []
    for p in prefixes:
        p_keep = _normalize_keep_accents(p).split()
        p_ascii = _normalize_for_matching(p).split()
        if p_ascii:
            parsed_prefixes.append((p_keep, p_ascii, _has_diacritics(p)))
    parsed_prefixes.sort(key=lambda item: len(item[1]), reverse=True)

    # Xử lý trường hợp tiền tố (1 hoặc nhiều từ) dính liền ':' hoặc ',' (VD "nhập chữ:xin chào", "Gõ:Xin chào")
    m_colon = re.match(r"^([^:,]+)([:,])\s*(.+)$", stripped)
    if m_colon:
        head_part = m_colon.group(1).strip()
        tail_part = m_colon.group(3).strip()
        # Không nuốt dấu ':' đứng sau khoảng trắng như "gõ :)" (head_part kết thúc bằng khoảng trắng -> m_colon.group(1)[-1] == ' ')
        if head_part and tail_part and not m_colon.group(1).endswith((" ", "\t")):
            head_ascii = _normalize_for_matching(head_part).split()
            head_keep = _normalize_keep_accents(head_part).split()
            for p_keep, p_ascii, prefix_has_accents in parsed_prefixes:
                if head_ascii == p_ascii:
                    if prefix_has_accents and _has_diacritics(head_part) and head_keep != p_keep:
                        continue
                    return tail_part

    tokens = stripped.split()
    if len(tokens) < 2:
        return None
    tok_keep = [_normalize_keep_accents(w) for w in tokens]
    tok_ascii = [_normalize_for_matching(w) for w in tokens]

    for p_keep, p_ascii, prefix_has_accents in parsed_prefixes:
        k = len(p_ascii)
        if len(tokens) <= k:
            continue
        if tok_ascii[:k] != p_ascii:
            continue

        head_raw = " ".join(tokens[:k])
        if prefix_has_accents and _has_diacritics(head_raw):
            if tok_keep[:k] != p_keep:
                continue

        rest = " ".join(tokens[k:]).strip()
        if rest.startswith((": ", ", ")):
            rest = rest[2:].strip()
        elif len(rest) >= 2 and rest[0] == ":" and rest[1].isalnum():
            rest = rest[1:].strip()
        if rest:
            return rest
    return None


def _attach_punctuation_dedup(prev_token: str, symbol: str) -> str:
    """Gắn dấu câu mà không tạo nhân đôi '..' hoặc ',.'; KHÔNG dedup '/', ')', '_' để giữ https:// và ((a))."""
    if not prev_token:
        return symbol
    if symbol == "...":
        return prev_token.rstrip(".,;:!?") + "..."
    if symbol in ".,;:!?":
        if prev_token.endswith(symbol):
            return prev_token
        if prev_token[-1] in ".,;:!?":
            return prev_token[:-1] + symbol
    return prev_token + symbol


class DictationPostProcessor:
    """Hậu xử lý đọc chính tả tiếng Việt 3.0: NFC, ITN 3.0, Email/URL, Shadow Buffer & Tự sửa bằng giọng nói."""

    def __init__(
        self,
        auto_space: bool = True,
        spoken_punctuation: bool = True,
        auto_capitalize: bool = True,
        auto_proper_nouns: bool = False,
        enable_itn: bool = True,
        code_symbols_enabled: bool = False,
        custom_aliases: Optional[Dict[str, str]] = None,
    ) -> None:
        self.auto_space = bool(auto_space)
        self.spoken_punctuation = bool(spoken_punctuation)
        self.auto_capitalize = bool(auto_capitalize)
        self.auto_proper_nouns = bool(auto_proper_nouns)
        self.enable_itn = bool(enable_itn)
        self.code_symbols_enabled = bool(code_symbols_enabled)
        self.custom_aliases: Dict[str, str] = {
            str(k).strip().lower(): str(v).strip()
            for k, v in (custom_aliases or {}).items()
            if k is not None and v is not None and str(k).strip() and str(v).strip()
        }
        self._has_typed_any = False
        self._ended_with_sentence_punct = True
        self._ended_with_open_bracket = False
        # Shadow Buffer: lưu (chuỗi_đã_gõ, prev_typed, prev_sent, prev_open)
        self._history_stack: List[Tuple[str, bool, bool, bool]] = []
        self._last_edit_backup: Optional[List[Tuple[str, bool, bool, bool]]] = None

    def reset(self) -> None:
        self._has_typed_any = False
        self._ended_with_sentence_punct = True
        self._ended_with_open_bracket = False
        self._history_stack.clear()
        self._last_edit_backup = None

    @property
    def shadow_text(self) -> str:
        return "".join(item[0] for item in self._history_stack)

    def pop_last_chunk_length(self, count: int = 1) -> int:
        """Lấy tổng độ dài `count` đoạn vừa gõ gần nhất (cho 'xóa câu vừa nói' / 'xóa hai câu') và khôi phục trạng thái."""
        n_pop = max(1, int(count))
        total_len = 0
        for _ in range(n_pop):
            if not self._history_stack:
                self.reset()
                break
            chunk_text, prev_typed, prev_sent, prev_open = self._history_stack.pop()
            total_len += len(chunk_text)
            self._has_typed_any = prev_typed
            self._ended_with_sentence_punct = prev_sent
            self._ended_with_open_bracket = prev_open
        return total_len

    def _apply_tail_edit(self, chars_from_end: int, new_tail: str) -> None:
        """Cập nhật đuôi Shadow Buffer mà VẪN bảo toàn ranh giới các chunk trước đó cho lệnh 'xóa câu vừa nói'."""
        self._last_edit_backup = list(self._history_stack)
        remain = max(0, int(chars_from_end))
        new_stack = list(self._history_stack)
        last_prev = (False, True, False)
        prefix_kept = ""
        while remain > 0 and new_stack:
            txt, pt, ps, po = new_stack.pop()
            last_prev = (pt, ps, po)
            if len(txt) > remain:
                prefix_kept = txt[:-remain]
                remain = 0
                break
            remain -= len(txt)
        merged_tail = prefix_kept + new_tail
        if merged_tail:
            new_stack.append((merged_tail, last_prev[0], last_prev[1], last_prev[2]))
        self._history_stack = new_stack
        full_now = self.shadow_text
        self._has_typed_any = bool(full_now)
        self._ended_with_sentence_punct = (
            (not full_now)
            or (full_now.endswith((".", "!", "?")) and not full_now.endswith("..."))
            or full_now.endswith("\n")
        )
        self._ended_with_open_bracket = full_now.endswith("(")

    def rollback_last_chunk(self) -> None:
        """Hoàn tác shadow buffer nếu OS Controller không gõ được (do Paused / UIPI / Grace)."""
        if self._last_edit_backup is not None:
            self._history_stack = self._last_edit_backup
            self._last_edit_backup = None
            full_now = self.shadow_text
            self._has_typed_any = bool(full_now)
            self._ended_with_sentence_punct = (
                (not full_now)
                or (full_now.endswith((".", "!", "?")) and not full_now.endswith("..."))
                or full_now.endswith("\n")
            )
            self._ended_with_open_bracket = full_now.endswith("(")
            return
        if not self._history_stack:
            return
        _chunk, prev_typed, prev_sent, prev_open = self._history_stack.pop()
        self._has_typed_any = prev_typed
        self._ended_with_sentence_punct = prev_sent
        self._ended_with_open_bracket = prev_open

    def compute_voice_correction(self, wrong_phrase: str, right_phrase: str) -> Optional[Tuple[int, str]]:
        """Tìm cụm `<wrong_phrase>` gần nhất trong Shadow Buffer và trả `(backspace_count, replacement_tail)`."""
        if not self._history_stack or not wrong_phrase.strip():
            return None
        tail_buf = self.shadow_text
        if not tail_buf:
            return None
        w_nfc = unicodedata.normalize("NFC", wrong_phrase.strip())
        r_nfc = unicodedata.normalize("NFC", right_phrase.strip())

        # Tìm khớp chính xác không phân biệt hoa thường trước; fallback khớp không dấu
        idx = tail_buf.lower().rfind(w_nfc.lower())
        match_len = len(w_nfc)
        if idx < 0:
            # Tìm theo từ không dấu trong 200 ký tự cuối
            window_start = max(0, len(tail_buf) - 200)
            sub = tail_buf[window_start:]
            target_ascii = _normalize_for_matching(w_nfc)
            toks = list(re.finditer(r"[^\s.,!?;:()]+", sub))
            t_words = target_ascii.split()
            k = len(t_words)
            found_span = None
            if k > 0 and len(toks) >= k:
                for pos in range(len(toks) - k, -1, -1):
                    cand_ascii = [_normalize_for_matching(toks[pos + j].group(0)) for j in range(k)]
                    if cand_ascii == t_words:
                        found_span = (window_start + toks[pos].start(), window_start + toks[pos + k - 1].end())
                        break
            if found_span is None:
                return None
            idx, end_idx = found_span
            match_len = end_idx - idx

        # Bảo toàn chữ hoa đầu từ nếu từ gốc đang viết hoa
        orig_seg = tail_buf[idx : idx + match_len]
        if orig_seg and orig_seg[0].isupper() and r_nfc and r_nfc[0].islower():
            r_nfc = r_nfc[0].upper() + r_nfc[1:]

        chars_from_end = len(tail_buf) - idx
        if chars_from_end > 240:
            return None
        new_tail = r_nfc + tail_buf[idx + match_len :]
        # Bảo toàn ranh giới các chunk trước đó trong shadow buffer (VN-02)
        self._apply_tail_edit(chars_from_end, new_tail)
        return chars_from_end, new_tail

    def compute_capitalize_last_word(self) -> Optional[Tuple[int, str]]:
        """Trả `(backspace_count, capitalized_tail)` để viết hoa chữ cái đầu từ cuối cùng trong Shadow Buffer."""
        tail_buf = self.shadow_text
        if not tail_buf:
            return None
        matches = list(re.finditer(r"[^\s.,!?;:()]+", tail_buf))
        if not matches:
            return None
        m = matches[-1]
        word = m.group(0)
        cap = self._capitalize_first_letter(word)
        if cap == word:
            cap = word.upper()
        chars_from_end = len(tail_buf) - m.start()
        new_tail = cap + tail_buf[m.end() :]
        self._apply_tail_edit(chars_from_end, new_tail)
        return chars_from_end, new_tail

    def on_external_edit(self, action: str) -> None:
        """Đồng bộ Shadow Buffer sau khi người dùng gọi undo/backspace/delete_word/delete_line/enter."""
        if action in ("enter", "select_all", "delete_line"):
            self.reset()
        elif action == "undo":
            self._ended_with_sentence_punct = False
            self._ended_with_open_bracket = False
            if self._history_stack:
                self._history_stack.pop()
                if not self._history_stack:
                    self._has_typed_any = False
                    self._ended_with_sentence_punct = True
        elif action == "backspace":
            self._ended_with_sentence_punct = False
            if self._history_stack:
                txt, pt, ps, po = self._history_stack[-1]
                if len(txt) > 1:
                    self._history_stack[-1] = (txt[:-1], pt, ps, po)
                else:
                    self._history_stack.pop()
        elif action == "delete_word":
            self._ended_with_sentence_punct = False
            self._ended_with_open_bracket = False
            if self._history_stack:
                txt, pt, ps, po = self._history_stack[-1]
                trimmed = re.sub(r"\s*\S+\s*$", "", txt)
                if trimmed:
                    self._history_stack[-1] = (trimmed, pt, ps, po)
                else:
                    self._history_stack.pop()

    def format_chunk(self, text: str, apply_auto_space: bool = True, *, is_macro: bool = False) -> str:
        raw = " ".join(unicodedata.normalize("NFC", text).strip().split())
        if not raw:
            return ""

        prev_state = (self._has_typed_any, self._ended_with_sentence_punct, self._ended_with_open_bracket)

        if is_macro:
            # Macro đã do người dùng soạn sẵn chuẩn xác -> KHÔNG chạy spoken punctuation / ITN phá chữ!
            out = raw
        else:
            pre = apply_vietnamese_itn(raw) if self.enable_itn else raw
            out = (
                self._apply_spoken_punctuation(
                    pre,
                    enable_itn=self.enable_itn,
                    code_symbols_enabled=self.code_symbols_enabled,
                )
                if self.spoken_punctuation
                else pre
            )
            if self.custom_aliases and out:
                out = self._apply_custom_aliases(out, self.custom_aliases)
            if self.auto_proper_nouns and out:
                out = self._apply_proper_nouns(out)
            is_url = out.lower().startswith(("http://", "https://", "www."))
            if self.auto_capitalize and self._ended_with_sentence_punct and out and not is_url:
                out = self._capitalize_first_letter(out)

        starts_with_closing_punct = out[0] in ".,!?;:)\n"
        prefix_space = ""
        if (
            apply_auto_space
            and self.auto_space
            and self._has_typed_any
            and not starts_with_closing_punct
            and not self._ended_with_open_bracket
        ):
            prefix_space = " "

        final_out = unicodedata.normalize("NFC", prefix_space + out)
        self._has_typed_any = True
        self._ended_with_sentence_punct = (
            (final_out.endswith((".", "!", "?")) and not final_out.endswith("..."))
            or final_out.endswith("\n")
        )
        self._ended_with_open_bracket = final_out.endswith("(")
        self._last_edit_backup = None
        self._history_stack.append((final_out, prev_state[0], prev_state[1], prev_state[2]))
        if len(self._history_stack) > 40:
            self._history_stack.pop(0)
        return final_out

    @staticmethod
    def _capitalize_first_letter(text: str) -> str:
        for idx, ch in enumerate(text):
            if ch.isalpha():
                return text[:idx] + ch.upper() + text[idx + 1 :]
        return text

    @staticmethod
    def _apply_proper_nouns(text: str) -> str:
        out = text
        for lower_key, proper in _PROPER_NOUNS_VI.items():
            pattern = re.compile(rf"(?<!\w){re.escape(lower_key)}(?!\w)", flags=re.IGNORECASE | re.UNICODE)
            out = pattern.sub(proper, out)
        return out

    @staticmethod
    def _apply_custom_aliases(text: str, aliases: Dict[str, str]) -> str:
        out = text
        # Khớp cụm dài trước để không bị alias ngắn đè mất
        for key in sorted(aliases.keys(), key=len, reverse=True):
            val = aliases[key]
            pattern = re.compile(rf"(?<!\w){re.escape(key)}(?!\w)", flags=re.IGNORECASE | re.UNICODE)
            out = pattern.sub(lambda _m, v=val: v, out)
        return out

    @staticmethod
    def _apply_spoken_punctuation(
        text: str,
        enable_itn: bool = True,
        code_symbols_enabled: bool = False,
    ) -> str:
        words = text.split()
        norm_words = [_normalize_for_matching(w) for w in words]
        keep_words = [_normalize_keep_accents(w) for w in words]

        rules = list(_SPOKEN_PUNCTUATION_RULES)
        if enable_itn:
            rules.extend(_ITN_SYMBOL_RULES)
        if code_symbols_enabled:
            rules = list(_CODE_SYMBOL_RULES) + rules

        out_tokens: List[str] = []
        i = 0
        n = len(words)
        while i < n:
            matched_rule: Optional[Tuple[int, str, bool]] = None
            for rule_ascii, rule_accented, symbol, attach_prev in rules:
                r_parts = rule_ascii.split()
                r_keep = _normalize_keep_accents(rule_accented).split()
                k = len(r_parts)
                if i + k > n:
                    continue
                if norm_words[i : i + k] != r_parts:
                    continue

                span_raw = " ".join(words[i : i + k])
                if _has_diacritics(span_raw):
                    if keep_words[i : i + k] != r_keep:
                        continue

                if k == 1 and rule_ascii == "cham":
                    prev_k = keep_words[i - 1] if i > 0 else ""
                    next_k = keep_words[i + 1] if (i + 1) < n else ""
                    if prev_k in _CHAM_PREV_NOUNS or next_k in _CHAM_NEXT_VERBS:
                        continue
                elif k == 1 and rule_ascii == "phay":
                    next_k = keep_words[i + 1] if (i + 1) < n else ""
                    if next_k in _PHAY_NEXT_WORDS:
                        continue

                matched_rule = (k, symbol, attach_prev)
                break

            if matched_rule is not None:
                k, symbol, attach_prev = matched_rule
                if symbol == "\n":
                    out_tokens.append("\n")
                elif symbol == "(" and out_tokens and out_tokens[-1].endswith("("):
                    # Ngoặc mở lồng nhau "((" -> ghép dính nhau, không cách khoảng
                    out_tokens[-1] = out_tokens[-1] + "("
                elif attach_prev and out_tokens:
                    out_tokens[-1] = _attach_punctuation_dedup(out_tokens[-1], symbol)
                else:
                    out_tokens.append(symbol)
                i += k
            else:
                if out_tokens and out_tokens[-1].endswith("("):
                    out_tokens[-1] = out_tokens[-1] + words[i]
                elif out_tokens and out_tokens[-1].endswith(("@", "_", "/")):
                    out_tokens[-1] = out_tokens[-1] + words[i]
                elif (
                    enable_itn
                    and out_tokens
                    and out_tokens[-1].endswith(".")
                    and (
                        "@" in out_tokens[-1]
                        or "://" in out_tokens[-1]
                        or out_tokens[-1].lower().startswith("www.")
                        or keep_words[i] in _EMAIL_URL_TLDS
                    )
                ):
                    out_tokens[-1] = out_tokens[-1] + words[i].lower()
                else:
                    out_tokens.append(words[i])
                i += 1

        # Ghép phần local-part email có dấu chấm trước '@' (VD "thanh. nguyễn@gmail.com" -> "thanh.nguyễn@gmail.com")
        if enable_itn and len(out_tokens) >= 2:
            merged_email: List[str] = []
            for tok in out_tokens:
                if "@" in tok and merged_email and merged_email[-1].endswith(".") and not merged_email[-1].endswith("..."):
                    merged_email[-1] = merged_email[-1] + tok
                else:
                    merged_email.append(tok)
            out_tokens = merged_email

        # Viết hoa chữ cái ngay sau '.', '!', '?' (không viết hoa sau '...', URL, hoặc phần trước của email)
        result: List[str] = []
        cap_next = False
        for tok in out_tokens:
            if tok == "\n":
                result.append("\n")
                cap_next = True
                continue
            is_url_or_email = ("@" in tok) or ("://" in tok) or tok.lower().startswith("www.")
            if cap_next and tok and not is_url_or_email:
                tok = DictationPostProcessor._capitalize_first_letter(tok)
                cap_next = False
            result.append(tok)
            if tok.endswith((".", "!", "?")) and not tok.endswith("...") and not is_url_or_email:
                cap_next = True

        joined = " ".join(result)
        return joined.replace(" \n ", "\n").replace(" \n", "\n").replace("\n ", "\n")


@dataclass
class VoiceIntent:
    kind: str  # "command" | "dictation" | "mode_change" | "none"
    action: Optional[str]
    text: str
    raw_text: str
    is_macro: bool = False


@dataclass(frozen=True)
class _PhraseEntry:
    action: str
    keep_accents: str
    ascii_norm: str
    word_count: int
    has_accents: bool


_SMALL_VI_COUNT = {
    "một": 1, "mot": 1, "1": 1,
    "hai": 2, "2": 2,
    "ba": 3, "3": 3,
    "bốn": 4, "bon": 4, "4": 4,
    "năm": 5, "nam": 5, "5": 5,
}


class VoiceCommandRouter:
    """Phân tích câu nói thành lệnh, macro, tự sửa giọng nói hoặc đọc chính tả (chống đồng âm cho MỌI cụm từ)."""

    def __init__(self, cfg: VoiceConfig) -> None:
        self.cfg = cfg
        self._entries_by_action: Dict[str, List[_PhraseEntry]] = {}
        for action, phrases in cfg.commands.items():
            items: List[_PhraseEntry] = []
            for p in phrases:
                ascii_p = _normalize_for_matching(p)
                keep_p = _normalize_keep_accents(p)
                if not ascii_p:
                    continue
                items.append(
                    _PhraseEntry(
                        action=action,
                        keep_accents=keep_p,
                        ascii_norm=ascii_p,
                        word_count=len(ascii_p.split()),
                        has_accents=_has_diacritics(p),
                    )
                )
            self._entries_by_action[action] = items

        self._macro_map: List[Tuple[str, str, str]] = []
        for trigger, expansion in (cfg.macros or {}).items():
            t_ascii = _normalize_for_matching(trigger)
            t_keep = _normalize_keep_accents(trigger)
            if t_ascii and expansion:
                self._macro_map.append((t_ascii, t_keep, str(expansion)))
        self._macro_map.sort(key=lambda item: len(item[0]), reverse=True)

    def all_command_phrases(self) -> List[str]:
        phrases: List[str] = []
        seen = set()
        for items in self._entries_by_action.values():
            for e in items:
                if e.keep_accents not in seen:
                    seen.add(e.keep_accents)
                    phrases.append(e.keep_accents)
        for _t_ascii, t_keep, _ in self._macro_map:
            if t_keep not in seen:
                seen.add(t_keep)
                phrases.append(t_keep)
        for p in self.cfg.dictation_prefixes:
            pk = _normalize_keep_accents(p)
            if pk and pk not in seen:
                seen.add(pk)
                phrases.append(pk)
        if (self.cfg.wake_word or "").strip():
            wk = _normalize_keep_accents(self.cfg.wake_word)
            if wk and wk not in seen:
                seen.add(wk)
                phrases.append(wk)
        return phrases

    def _strip_wake_word(self, text: str) -> Optional[str]:
        """Tách wake-word đúng ranh giới từ (chặn 'sensei' khớp 'sense', xử lý 'Sense:nhấp trái' sạch)."""
        wake = (self.cfg.wake_word or "").strip()
        if not wake:
            return text
        w_ascii_parts = _normalize_for_matching(wake).split()
        w_keep_parts = _normalize_keep_accents(wake).split()
        if not w_ascii_parts:
            return text

        # Hỗ trợ dấu ':' hoặc ',' dính ngay sau wake-word (VD "Sense:nhấp trái")
        stripped = text.strip()
        m_sep = re.match(r"^([^:,]+)([:,])\s*(.*)$", stripped)
        if m_sep and not m_sep.group(1).endswith((" ", "\t")):
            head_raw = m_sep.group(1).strip()
            if _normalize_for_matching(head_raw).split() == w_ascii_parts:
                if _has_diacritics(wake) and _has_diacritics(head_raw):
                    if _normalize_keep_accents(head_raw).split() != w_keep_parts:
                        return None
                return m_sep.group(3).strip()

        parts = stripped.split()
        k = len(w_ascii_parts)
        if len(parts) < k:
            return None
        head_parts = parts[:k]
        if [_normalize_for_matching(p) for p in head_parts] != w_ascii_parts:
            return None
        if _has_diacritics(wake) and _has_diacritics(" ".join(head_parts)):
            if [_normalize_keep_accents(p) for p in head_parts] != w_keep_parts:
                return None
        rest = " ".join(parts[k:]).strip()
        if rest.startswith((":", ",")):
            rest = rest[1:].strip()
        return rest

    def _entry_matches(
        self,
        spoken_keep: str,
        spoken_ascii: str,
        spoken_has_accents: bool,
        spoken_word_count: int,
        entry: _PhraseEntry,
    ) -> bool:
        if not _has_whole_phrase(spoken_ascii, entry.ascii_norm):
            return False

        # Chống kích nhầm lệnh 1 âm tiết ('mở', 'lên', 'xuống', 'bấm', 'chọn') trong câu hội thoại dài
        max_short = max(1, int(getattr(self.cfg, "max_short_command_words", 5)))
        if entry.word_count == 1 and spoken_word_count > max_short:
            return False

        # Áp kiểm tra dấu tiếng Việt cho MỌI độ dài cụm (kể cả word_count >= 2: chặn 'nhập trái phép' -> left_click!)
        if entry.has_accents and spoken_has_accents:
            return _has_whole_phrase(spoken_keep, entry.keep_accents)

        if not entry.has_accents and spoken_has_accents:
            siblings_accented = [
                e for e in self._entries_by_action.get(entry.action, [])
                if e.has_accents and e.ascii_norm == entry.ascii_norm
            ]
            if siblings_accented:
                return any(_has_whole_phrase(spoken_keep, s.keep_accents) for s in siblings_accented)

        return True

    def match(self, spoken_text: str) -> Optional[str]:
        spoken_ascii = _normalize_for_matching(spoken_text)
        if not spoken_ascii:
            return None
        spoken_keep = _normalize_keep_accents(spoken_text)
        spoken_has_accents = _has_diacritics(spoken_text)
        spoken_wc = len(spoken_ascii.split())

        candidates: List[Tuple[int, int, str]] = []
        for action, entries in self._entries_by_action.items():
            for entry in entries:
                if self._entry_matches(spoken_keep, spoken_ascii, spoken_has_accents, spoken_wc, entry):
                    exact_bonus = 1 if (spoken_has_accents and _has_whole_phrase(spoken_keep, entry.keep_accents)) else 0
                    candidates.append((len(entry.ascii_norm), exact_bonus, action))
        if not candidates:
            return None
        candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
        return candidates[0][2]

    def match_macro(self, spoken_text: str) -> Optional[str]:
        spoken_ascii = _normalize_for_matching(spoken_text)
        if not spoken_ascii or not self._macro_map:
            return None
        spoken_keep = _normalize_keep_accents(spoken_text)
        spoken_has_accents = _has_diacritics(spoken_text)
        for t_ascii, t_keep, expansion in self._macro_map:
            if spoken_ascii == t_ascii:
                if spoken_has_accents and _has_diacritics(t_keep) and spoken_keep != t_keep:
                    continue
                return expansion
        return None

    def _match_dictation_control(self, spoken_text: str) -> Optional[str]:
        """Trong Dictation Mode, chỉ nhận lệnh khớp chính xác toàn câu + kiểm tra dấu cho MỌI độ dài cụm."""
        spoken_ascii = _normalize_for_matching(spoken_text)
        if not spoken_ascii:
            return None
        spoken_keep = _normalize_keep_accents(spoken_text)
        spoken_has_accents = _has_diacritics(spoken_text)

        candidates: List[Tuple[int, str]] = []
        for action in _DICTATION_CONTROL_ACTIONS:
            for entry in self._entries_by_action.get(action, []):
                if spoken_ascii == entry.ascii_norm:
                    if entry.has_accents and spoken_has_accents:
                        if spoken_keep != entry.keep_accents:
                            continue
                    elif (not entry.has_accents) and spoken_has_accents:
                        siblings = [
                            e for e in self._entries_by_action.get(action, [])
                            if e.has_accents and e.ascii_norm == entry.ascii_norm
                        ]
                        if siblings and not any(spoken_keep == s.keep_accents for s in siblings):
                            continue
                    candidates.append((len(entry.ascii_norm), action))
        if not candidates:
            return None
        candidates.sort(key=lambda item: item[0], reverse=True)
        return candidates[0][1]

    def _match_dictation_self_correction(self, raw: str) -> Optional[VoiceIntent]:
        """Nhận diện các lệnh tự sửa văn bản thông minh ngay trong Dictation Mode (Voice 3.0)."""
        keep = _normalize_keep_accents(raw)
        asc = _normalize_for_matching(raw)

        # 1. Hybrid Command-in-Dictation: "lệnh <tên lệnh>" hoặc "lệnh:<tên lệnh>" (chống IndexError W3-06)
        m_hybrid = re.match(r"^(lệnh|lenh)[\s:,.;-]+(.+)$", raw.strip(), flags=re.IGNORECASE)
        if m_hybrid:
            head_cmd = m_hybrid.group(1)
            sub_cmd = m_hybrid.group(2).strip()
            if (not _has_diacritics(head_cmd) or _normalize_keep_accents(head_cmd) == "lệnh") and sub_cmd:
                matched = self.match(sub_cmd)
                if matched is not None and matched not in ("dictation_on", "dictation_off"):
                    return VoiceIntent(kind="command", action=matched, text=sub_cmd, raw_text=raw)

        # 2. "viết hoa từ cuối" / "chọn từ cuối"
        if asc in ("viet hoa tu cuoi", "capitalize last word"):
            return VoiceIntent(kind="command", action="capitalize_last_word", text=raw, raw_text=raw)
        if asc in ("chon tu cuoi", "select last word"):
            return VoiceIntent(kind="command", action="select_last_word", text=raw, raw_text=raw)

        # 3. "xóa <N> câu" (VD "xóa hai câu", "xóa 3 câu")
        m_del_n = re.match(r"^(?:xóa|xoa)\s+(\S+)\s+(?:câu|cau)$", keep)
        if m_del_n:
            cnt = _SMALL_VI_COUNT.get(m_del_n.group(1))
            if cnt is not None:
                return VoiceIntent(kind="command", action="delete_last_n_chunks", text=str(cnt), raw_text=raw)

        # 4. "sửa <X> thành <Y>" hoặc "đổi <X> thành <Y>"
        m_corr = re.match(r"^(?:sửa|sua|đổi|doi)\s+(.+?)\s+(?:thành|thanh)\s+(.+)$", raw.strip(), flags=re.IGNORECASE)
        if m_corr:
            first_w = raw.strip().split()[0]
            if not _has_diacritics(first_w) or _normalize_keep_accents(first_w) in ("sửa", "đổi"):
                wrong_s = m_corr.group(1).strip()
                right_s = m_corr.group(2).strip()
                if wrong_s and right_s:
                    return VoiceIntent(
                        kind="command",
                        action="voice_correct",
                        text=f"{wrong_s}|||{right_s}",
                        raw_text=raw,
                    )
        return None

    def _match_multimodal_target_intent(self, effective_raw: str, raw: str) -> Optional[VoiceIntent]:
        """Nhận diện khẩu lệnh đa phương thức gắn với mục tiêu MSAA ('Bấm cái này', 'Nhấp đúp cái này', 'Gõ vào đây [...]').

        Chạy trước `_extract_dictation_prefix` để câu 'gõ vào đây' không bị nuốt thành tiền tố gõ chữ thường.
        """
        spoken_ascii = _normalize_for_matching(effective_raw)
        if not spoken_ascii:
            return None
        spoken_keep = _normalize_keep_accents(effective_raw)
        spoken_has_accents = _has_diacritics(effective_raw)

        # Ưu tiên cụm dài nhất trong nhóm target_focus_dictate (hỗ trợ cả 'gõ vào đây <nội dung>')
        focus_entries = sorted(
            self._entries_by_action.get("target_focus_dictate", []),
            key=lambda e: len(e.ascii_norm),
            reverse=True,
        )
        raw_words = effective_raw.strip().split()
        for entry in focus_entries:
            if spoken_ascii == entry.ascii_norm:
                if entry.has_accents and spoken_has_accents and spoken_keep != entry.keep_accents:
                    continue
                return VoiceIntent(kind="command", action="target_focus_dictate", text="", raw_text=raw)
            if spoken_ascii.startswith(entry.ascii_norm + " ") and len(raw_words) > entry.word_count:
                head_raw = " ".join(raw_words[: entry.word_count])
                if _normalize_for_matching(head_raw) == entry.ascii_norm:
                    if entry.has_accents and _has_diacritics(head_raw):
                        if _normalize_keep_accents(head_raw) != entry.keep_accents:
                            continue
                    tail = " ".join(raw_words[entry.word_count :]).strip()
                    if tail.startswith((":", ",")):
                        tail = tail[1:].strip()
                    return VoiceIntent(kind="command", action="target_focus_dictate", text=tail, raw_text=raw)

        for action in ("target_double_click", "target_click"):
            for entry in self._entries_by_action.get(action, []):
                if spoken_ascii == entry.ascii_norm:
                    if entry.has_accents and spoken_has_accents and spoken_keep != entry.keep_accents:
                        continue
                    return VoiceIntent(kind="command", action=action, text=effective_raw, raw_text=raw)
        return None

    def route(self, spoken_text: str, dictation_mode: bool = False) -> VoiceIntent:
        raw = unicodedata.normalize("NFC", spoken_text.strip())
        if not raw:
            return VoiceIntent(kind="none", action=None, text="", raw_text=spoken_text)

        if dictation_mode:
            ctrl_action = self._match_dictation_control(raw)
            if ctrl_action == "dictation_off":
                return VoiceIntent(kind="mode_change", action="dictation_off", text=raw, raw_text=raw)
            if ctrl_action is not None:
                return VoiceIntent(kind="command", action=ctrl_action, text=raw, raw_text=raw)

            corr_intent = self._match_dictation_self_correction(raw)
            if corr_intent is not None:
                return corr_intent

            macro_val = self.match_macro(raw)
            if macro_val is not None:
                return VoiceIntent(kind="dictation", action="type_text", text=macro_val, raw_text=raw, is_macro=True)
            return VoiceIntent(kind="dictation", action="type_text", text=raw, raw_text=raw)

        # Command Mode: kiểm tra wake-word nếu cấu hình (luôn cho phép pause khẩn cấp)
        effective_raw = raw
        if (self.cfg.wake_word or "").strip():
            stripped_wake = self._strip_wake_word(raw)
            if stripped_wake is None:
                if self.match(raw) == "pause":
                    return VoiceIntent(kind="command", action="pause", text=raw, raw_text=raw)
                return VoiceIntent(kind="none", action=None, text="", raw_text=raw)
            effective_raw = stripped_wake
            if not effective_raw:
                return VoiceIntent(kind="none", action=None, text="", raw_text=raw)

        spoken_ascii = _normalize_for_matching(effective_raw)
        spoken_keep = _normalize_keep_accents(effective_raw)
        spoken_has_accents = _has_diacritics(effective_raw)
        for mode_act in ("dictation_on", "dictation_off"):
            if mode_act == "dictation_on" and not self.cfg.dictation_enabled:
                continue
            for entry in self._entries_by_action.get(mode_act, []):
                if spoken_ascii == entry.ascii_norm:
                    if entry.has_accents and spoken_has_accents and spoken_keep != entry.keep_accents:
                        continue
                    return VoiceIntent(kind="mode_change", action=mode_act, text=effective_raw, raw_text=raw)

        mm_intent = self._match_multimodal_target_intent(effective_raw, raw)
        if mm_intent is not None:
            return mm_intent

        if self.cfg.dictation_enabled:
            macro_val = self.match_macro(effective_raw)
            if macro_val is not None:
                return VoiceIntent(kind="dictation", action="type_text", text=macro_val, raw_text=raw, is_macro=True)

            inline_text = _extract_dictation_prefix(effective_raw, self.cfg.dictation_prefixes)
            if inline_text is not None:
                return VoiceIntent(
                    kind="dictation",
                    action="type_text",
                    text=inline_text,
                    raw_text=raw,
                )

        matched = self.match(effective_raw)
        if matched == "dictation_on" and not self.cfg.dictation_enabled:
            return VoiceIntent(kind="none", action=None, text="", raw_text=raw)
        if matched in ("dictation_on", "dictation_off"):
            return VoiceIntent(kind="mode_change", action=matched, text=effective_raw, raw_text=raw)
        if matched is not None:
            return VoiceIntent(kind="command", action=matched, text=effective_raw, raw_text=raw)

        return VoiceIntent(kind="none", action=None, text="", raw_text=raw)


_FIR_CACHE: Dict[Tuple[int, int], np.ndarray] = {}


def _get_antialias_fir(src_sr: int, dst_sr: int = 16000, num_taps: int = 31) -> np.ndarray:
    """Bộ lọc thông thấp FIR windowed-sinc Blackman thuần NumPy (~-50dB stopband, chống aliasing 48kHz->16kHz)."""
    key = (src_sr, dst_sr)
    cached = _FIR_CACHE.get(key)
    if cached is not None:
        return cached
    fc = min(0.45, 0.44 * float(dst_sr) / max(1.0, float(src_sr)))
    m = num_taps - 1
    n = np.arange(num_taps, dtype=np.float64) - 0.5 * m
    # sinc(2 * fc * n) chuẩn hóa (np.sinc(x) = sin(pi*x)/(pi*x))
    h = 2.0 * fc * np.sinc(2.0 * fc * n)
    w = np.blackman(num_taps)
    hw = h * w
    hw /= max(1e-12, float(np.sum(hw)))
    kernel = hw.astype(np.float32)
    _FIR_CACHE[key] = kernel
    return kernel


def resample_pcm_to_16k(pcm_int16: np.ndarray, src_sample_rate: int) -> np.ndarray:
    """Chuyển đổi chuẩn PCM int16 (44.1/48kHz WASAPI) về float32 16kHz bằng FIR Blackman-sinc chống aliasing."""
    arr = np.asarray(pcm_int16, dtype=np.float32).reshape(-1) / 32768.0
    sr = max(1, int(src_sample_rate))
    if sr == 16000 or arr.size < 2:
        return arr
    if sr > 16000 and arr.size >= 31:
        kernel = _get_antialias_fir(sr, 16000, num_taps=31)
        arr = np.convolve(arr, kernel, mode="same")
    elif sr > 24000 and arr.size >= 3:
        kernel = np.array([0.25, 0.5, 0.25], dtype=np.float32)
        arr = np.convolve(arr, kernel, mode="same")
    target_len = max(1, int(round(arr.size * 16000.0 / float(sr))))
    if target_len == 1:
        return arr[:1].astype(np.float32)
    step = float(sr) / 16000.0
    x_old = np.arange(arr.size, dtype=np.float64)
    x_new = np.minimum(arr.size - 1.0, np.arange(target_len, dtype=np.float64) * step)
    return np.interp(x_new, x_old, arr).astype(np.float32)


class EnergyVADSegmenter:
    """VAD tiếng Việt 3.0: khử DC ngay trên PCM xuất + Minimum-Statistics chặn quạt + ZCR chuẩn hóa theo Hz."""

    def __init__(
        self,
        sample_rate: int = 16000,
        frame_ms: int = 30,
        energy_threshold: float = 0.015,
        silence_sec: float = 0.75,
        min_speech_sec: float = 0.2,
        max_phrase_sec: float = 8.0,
        pre_roll_sec: float = 0.24,
        adaptive_noise: bool = True,
    ) -> None:
        self.sample_rate = max(8000, int(sample_rate))
        safe_frame_ms = max(10, int(frame_ms))
        self.frame_samples = max(160, int(self.sample_rate * safe_frame_ms / 1000))
        self.energy_threshold = max(1e-4, float(energy_threshold))
        self.silence_frames = max(1, int(round(silence_sec / (safe_frame_ms / 1000.0))))
        self.min_speech_frames = max(1, int(round(min_speech_sec / (safe_frame_ms / 1000.0))))
        self.max_phrase_frames = max(
            self.min_speech_frames + 1, int(round(max_phrase_sec / (safe_frame_ms / 1000.0)))
        )
        pre_roll_frames = max(2, int(round(pre_roll_sec / (safe_frame_ms / 1000.0))))
        self._split_tail_frames = max(4, int(round(0.24 / (safe_frame_ms / 1000.0))))
        self._keep_trailing_silence = max(2, int(round(0.24 / (safe_frame_ms / 1000.0))))
        self.adaptive_noise = bool(adaptive_noise)

        self._pre_roll: Deque[np.ndarray] = deque(maxlen=pre_roll_frames)
        self._rms_window: Deque[float] = deque(maxlen=150)
        self._zcr_window: Deque[float] = deque(maxlen=150)
        self._active_frames: List[np.ndarray] = []
        self._in_speech = False
        self._speech_frame_count = 0
        self._silence_count = 0
        self._flat_noise_adapted = False
        self._noise_floor = self.energy_threshold * 0.35
        self._residual = np.empty(0, dtype=np.int16)
        self._odd_byte = b""

    @staticmethod
    def _remove_dc(samples_f32: np.ndarray) -> np.ndarray:
        if samples_f32.size == 0:
            return samples_f32
        return samples_f32 - float(np.mean(samples_f32))

    @classmethod
    def frame_rms(cls, samples_int16: np.ndarray) -> float:
        if samples_int16.size == 0:
            return 0.0
        norm = cls._remove_dc(samples_int16.astype(np.float32) / 32768.0)
        return float(np.sqrt(np.mean(norm * norm)))

    @classmethod
    def frame_zcr(cls, samples_int16: np.ndarray) -> float:
        if samples_int16.size < 2:
            return 0.0
        norm = cls._remove_dc(samples_int16.astype(np.float32) / 32768.0)
        signs = np.signbit(norm)
        crossings = int(np.count_nonzero(signs[1:] != signs[:-1]))
        return crossings / float(samples_int16.size - 1)

    def frame_zcr_hz(self, samples_int16: np.ndarray) -> float:
        """Tần số cắt không ước lượng theo Hz (bất biến sample_rate 16kHz / 44.1kHz / 48kHz)."""
        return 0.5 * self.frame_zcr(samples_int16) * float(self.sample_rate)

    @property
    def effective_threshold(self) -> float:
        if not self.adaptive_noise:
            return self.energy_threshold
        return max(self.energy_threshold, min(0.28, self._noise_floor * 2.3))

    def reset(self) -> None:
        self._pre_roll.clear()
        self._rms_window.clear()
        self._zcr_window.clear()
        self._active_frames.clear()
        self._in_speech = False
        self._speech_frame_count = 0
        self._silence_count = 0
        self._flat_noise_adapted = False
        self._noise_floor = self.energy_threshold * 0.35
        self._residual = np.empty(0, dtype=np.int16)
        self._odd_byte = b""

    def _update_noise_floor(self, rms: float) -> None:
        if not self.adaptive_noise:
            return
        self._rms_window.append(rms)
        if not self._in_speech:
            if rms < self.effective_threshold:
                self._noise_floor = 0.94 * self._noise_floor + 0.06 * rms
            elif len(self._rms_window) >= 15:
                p15 = float(np.percentile(np.fromiter(self._rms_window, dtype=np.float64), 15.0))
                self._noise_floor = 0.92 * self._noise_floor + 0.08 * p15
            return

        # Phát hiện tiếng quạt/máy lạnh phẳng kéo dài: kết hợp CV năng lượng + độ biến thiên ZCR (tránh nuốt câu đọc đều có AGC!)
        if len(self._rms_window) >= 45 and len(self._active_frames) >= 45:
            recent = np.fromiter(self._rms_window, dtype=np.float64)[-45:]
            mean_r = float(np.mean(recent))
            std_r = float(np.std(recent))
            cv = std_r / max(1e-6, mean_r)
            zcr_std = 0.0
            if len(self._zcr_window) >= 45:
                recent_z = np.fromiter(self._zcr_window, dtype=np.float64)[-45:]
                zcr_std = float(np.std(recent_z))
            is_flat_noise = cv < 0.24 and zcr_std < 320.0
            if is_flat_noise and mean_r > self._noise_floor:
                p15 = float(np.percentile(recent, 15.0))
                self._noise_floor = 0.88 * self._noise_floor + 0.12 * p15
                self._flat_noise_adapted = True

    def process_chunk(self, pcm_int16: bytes | np.ndarray) -> List[np.ndarray]:
        if isinstance(pcm_int16, (bytes, bytearray, memoryview)):
            raw_bytes = self._odd_byte + bytes(pcm_int16)
            if len(raw_bytes) % 2 == 1:
                self._odd_byte = raw_bytes[-1:]
                raw_bytes = raw_bytes[:-1]
            else:
                self._odd_byte = b""
            if not raw_bytes:
                return []
            arr = np.frombuffer(raw_bytes, dtype=np.int16)
        else:
            arr = np.asarray(pcm_int16, dtype=np.int16).reshape(-1)

        if self._residual.size > 0:
            arr = np.concatenate([self._residual, arr])

        n_full = arr.size // self.frame_samples
        cut = n_full * self.frame_samples
        self._residual = arr[cut:].copy()

        segments: List[np.ndarray] = []
        for idx in range(n_full):
            frame = arr[idx * self.frame_samples : (idx + 1) * self.frame_samples]
            rms = self.frame_rms(frame)
            zcr_hz = self.frame_zcr_hz(frame)
            self._zcr_window.append(zcr_hz)
            self._update_noise_floor(rms)
            thr = self.effective_threshold

            # Kết hợp ZCR chuẩn hóa theo Hz (1400..4800 Hz) bắt phụ âm vô thanh tiếng Việt ở MỌI tần số mẫu (16/44.1/48kHz)
            is_speech = rms >= thr
            if not is_speech and rms >= thr * 0.72 and rms >= self.energy_threshold * 0.8:
                if 1400.0 <= zcr_hz <= 4800.0:
                    is_speech = True

            if not self._in_speech:
                self._pre_roll.append(frame)
                if is_speech:
                    self._in_speech = True
                    self._flat_noise_adapted = False
                    self._active_frames = list(self._pre_roll)
                    self._speech_frame_count = 1
                    self._silence_count = 0
            else:
                self._active_frames.append(frame)
                if is_speech:
                    self._speech_frame_count += 1
                    self._silence_count = 0
                else:
                    self._silence_count += 1

                if self._silence_count >= self.silence_frames:
                    seg = self._emit_active(keep_tail_preroll=False)
                    if seg is not None:
                        segments.append(seg)
                elif len(self._active_frames) >= self.max_phrase_frames:
                    seg = self._emit_active(keep_tail_preroll=True)
                    if seg is not None:
                        segments.append(seg)
        return segments

    def flush(self) -> Optional[np.ndarray]:
        if not self._in_speech:
            return None
        return self._emit_active(keep_tail_preroll=False)

    def _emit_active(self, keep_tail_preroll: bool = False) -> Optional[np.ndarray]:
        seg: Optional[np.ndarray] = None
        if keep_tail_preroll:
            tail_frames = self._active_frames[-self._split_tail_frames :]
        else:
            tail_frames = self._active_frames[-2:]

        # Nếu đoạn kết thúc do phát hiện tiếng quạt phẳng (cv < 0.28) -> hủy emit, không đẩy rác sang Whisper!
        if (not self._flat_noise_adapted) and self._speech_frame_count >= self.min_speech_frames and self._active_frames:
            frames_out = self._active_frames
            if not keep_tail_preroll and self._silence_count > self._keep_trailing_silence:
                trim = self._silence_count - self._keep_trailing_silence
                if len(frames_out) > trim + self.min_speech_frames:
                    frames_out = frames_out[:-trim]
            raw_seg = np.concatenate(frames_out).astype(np.float32)
            # Khử DC offset trực tiếp trên PCM đầu ra
            raw_seg -= float(np.mean(raw_seg))
            seg = np.clip(np.round(raw_seg), -32768.0, 32767.0).astype(np.int16)

        self._active_frames.clear()
        self._pre_roll.clear()
        for f in tail_frames:
            self._pre_roll.append(f)
        self._in_speech = False
        self._flat_noise_adapted = False
        self._speech_frame_count = 0
        self._silence_count = 0
        return seg


def _looks_like_vosk_model_dir(path: Path) -> bool:
    """Kiểm tra thư mục model Vosk thật (bỏ marker 'README' để tránh nhận nhầm thư mục docs)."""
    if not path.is_dir():
        return False
    markers = ("conf", "am", "graph", "ivector", "final.mdl")
    return any((path / m).exists() for m in markers)


def resolve_vosk_model_path(configured_path: str = "") -> Optional[Path]:
    candidates: List[Path] = []
    if configured_path.strip():
        candidates.append(Path(configured_path.strip()).expanduser())
    env_path = os.environ.get("SENSE_VOSK_MODEL", "").strip()
    if env_path:
        candidates.append(Path(env_path).expanduser())

    project_models = Path(__file__).resolve().parents[2] / "models"
    model_dirs = [project_models, Path.cwd() / "models"]
    try:
        from .model_manager import models_dir

        model_dirs.append(models_dir())
    except Exception:
        pass
    for m_dir in model_dirs:
        if m_dir.is_dir():
            for child in sorted(m_dir.iterdir()):
                if child.is_dir() and "vosk" in child.name.lower():
                    candidates.append(child)

    for path in candidates:
        if _looks_like_vosk_model_dir(path):
            return path
    return None


def _has_module(name: str) -> bool:
    return importlib.util.find_spec(name) is not None


def _language_short_code(lang: str) -> str:
    return (lang or "vi").split("-")[0].strip().lower() or "vi"


class BaseSpeechBackend:
    name: str = "base"

    def set_dictation_mode(self, enabled: bool) -> None:
        return None

    def run_loop(
        self,
        stop_event: threading.Event,
        on_transcript: Callable[[str], None],
        on_partial: Optional[Callable[[str], None]] = None,
        on_status: Optional[Callable[[str], None]] = None,
    ) -> None:
        raise NotImplementedError


def _iterate_audio_blocks(
    sample_rate: int,
    block_size: int,
    stop_event: threading.Event,
    on_block: Callable[[bytes], None],
    microphone_index: int = -1,
) -> None:
    """Thu âm PCM 16-bit mono đa nền tảng: ưu tiên sounddevice, fallback PyAudio (hỗ trợ chọn ``microphone_index``)."""
    from .device_manager import resolve_input_device_index

    if _has_module("sounddevice"):
        import sounddevice as sd  # type: ignore

        dev_idx: Optional[int] = None
        if int(microphone_index) >= 0:
            try:
                dev_idx = resolve_input_device_index(
                    int(microphone_index),
                    backend="sounddevice",
                    devices=list(sd.query_devices()),
                )
            except Exception:
                dev_idx = None

        stream_kwargs = {
            "samplerate": sample_rate,
            "blocksize": block_size,
            "dtype": "int16",
            "channels": 1,
        }
        if dev_idx is not None:
            stream_kwargs["device"] = dev_idx

        try:
            stream_ctx = sd.RawInputStream(**stream_kwargs)
            stream_ctx.__enter__()
        except Exception:
            if "device" not in stream_kwargs:
                raise
            # Thiết bị đã lưu không còn khả dụng -> tự fallback về micro mặc định hệ thống
            stream_kwargs.pop("device", None)
            stream_ctx = sd.RawInputStream(**stream_kwargs)
            stream_ctx.__enter__()

        try:
            while not stop_event.is_set():
                data, _overflowed = stream_ctx.read(block_size)
                if stop_event.is_set():
                    break
                if data:
                    on_block(bytes(data))
        finally:
            stream_ctx.__exit__(None, None, None)
        return

    if _has_module("pyaudio"):
        import pyaudio  # type: ignore

        pa = pyaudio.PyAudio()
        stream = None
        dev_idx = None
        if int(microphone_index) >= 0:
            try:
                pa_devs = [pa.get_device_info_by_index(i) for i in range(int(pa.get_device_count()))]
                dev_idx = resolve_input_device_index(
                    int(microphone_index),
                    backend="pyaudio",
                    devices=pa_devs,
                )
            except Exception:
                dev_idx = None
        try:
            open_kwargs = {
                "format": pyaudio.paInt16,
                "channels": 1,
                "rate": sample_rate,
                "input": True,
                "frames_per_buffer": block_size,
            }
            if dev_idx is not None:
                open_kwargs["input_device_index"] = dev_idx
            try:
                stream = pa.open(**open_kwargs)
            except Exception:
                if "input_device_index" not in open_kwargs:
                    raise
                open_kwargs.pop("input_device_index", None)
                stream = pa.open(**open_kwargs)
            while not stop_event.is_set():
                data = stream.read(block_size, exception_on_overflow=False)
                if stop_event.is_set():
                    break
                if data:
                    on_block(data)
        finally:
            if stream is not None:
                try:
                    stream.stop_stream()
                except Exception:
                    pass
                try:
                    stream.close()
                except Exception:
                    pass
            try:
                pa.terminate()
            except Exception:
                pass
        return

    raise RuntimeError("Cần cài sounddevice hoặc PyAudio để thu âm micro cho Offline ASR.")


def _clean_vosk_text(raw_text: str) -> str:
    """Lọc bỏ token `[unk]` của Vosk Grammar Mode và chuẩn hóa khoảng trắng."""
    tokens = [w for w in str(raw_text or "").strip().split() if w.lower() != "[unk]"]
    return " ".join(tokens).strip()


class VoskOfflineBackend(BaseSpeechBackend):
    """Nhận diện giọng nói tiếng Việt 100% offline streaming bằng Vosk (non-blocking Grammar rebuild + lọc [unk])."""

    name = "vosk"

    def __init__(
        self,
        cfg: VoiceConfig,
        model_path: Path,
        recognizer: Any = None,
        grammar_phrases: Optional[Sequence[str]] = None,
    ) -> None:
        self.cfg = cfg
        self.model_path = model_path
        self._recognizer = recognizer
        self._model: Any = None
        self._dictation_mode: bool = False
        self._dirty_mode: bool = False
        self._grammar_phrases = list(grammar_phrases or [])
        self._rec_lock = threading.RLock()

    def _ensure_recognizer(self) -> Any:
        with self._rec_lock:
            if self._recognizer is not None:
                if self._dirty_mode and self._model is not None:
                    self._dirty_mode = False
                    try:
                        self._recognizer = self._build_recognizer_for_mode(self._dictation_mode)
                    except Exception:
                        pass
                return self._recognizer
            import vosk  # type: ignore

            vosk.SetLogLevel(-1)
            self._model = vosk.Model(str(self.model_path))
            self._dirty_mode = False
            self._recognizer = self._build_recognizer_for_mode(self._dictation_mode)
            return self._recognizer

    def _build_recognizer_for_mode(self, dictation_mode: bool) -> Any:
        import vosk  # type: ignore

        allow_grammar = (
            self.cfg.vosk_grammar_enabled
            and (not dictation_mode)
            and (
                getattr(self.cfg, "vosk_command_grammar_override", False)
                or (not self.cfg.dictation_enabled)
            )
            and bool(self._grammar_phrases)
        )
        if allow_grammar:
            grammar = json.dumps(list(self._grammar_phrases) + ["[unk]"], ensure_ascii=False)
            return vosk.KaldiRecognizer(self._model, float(self.cfg.sample_rate), grammar)
        return vosk.KaldiRecognizer(self._model, float(self.cfg.sample_rate))

    def set_dictation_mode(self, enabled: bool) -> None:
        """Chuyển chế độ không block UI thread: đặt cờ dirty cho luồng audio tự tái tạo KaldiRecognizer."""
        with self._rec_lock:
            self._dictation_mode = bool(enabled)
            if not self.cfg.vosk_grammar_enabled:
                return
            if self._model is not None:
                # Đánh dấu dirty để audio thread tự tái tạo KaldiRecognizer -> không block UI & không tạo FST rỗng
                self._dirty_mode = True
                return
            # Nhánh mock/injected recognizer không có self._model
            rec = self._recognizer
            if rec is None or not hasattr(rec, "SetGrammar"):
                return
            try:
                if self._dictation_mode or not self._grammar_phrases:
                    rec.SetGrammar("[]")
                else:
                    grammar = list(self._grammar_phrases) + ["[unk]"]
                    rec.SetGrammar(json.dumps(grammar, ensure_ascii=False))
            except Exception:
                pass

    def process_pcm_bytes(
        self,
        pcm_bytes: bytes,
        on_transcript: Callable[[str], None],
        on_partial: Optional[Callable[[str], None]] = None,
    ) -> Optional[str]:
        with self._rec_lock:
            rec = self._ensure_recognizer()
            accepted = rec.AcceptWaveform(pcm_bytes)
            if accepted:
                raw_res = rec.Result() or "{}"
            elif on_partial is not None:
                raw_partial = rec.PartialResult() or "{}"
            else:
                return None

        if accepted:
            try:
                payload = json.loads(raw_res)
            except (json.JSONDecodeError, TypeError):
                return None
            text = _clean_vosk_text(payload.get("text", ""))
            if text:
                on_transcript(text)
                return text
        elif on_partial is not None:
            try:
                payload = json.loads(raw_partial)
            except (json.JSONDecodeError, TypeError):
                return None
            partial = _clean_vosk_text(payload.get("partial", ""))
            if partial:
                on_partial(partial)
        return None

    def flush_final(self, on_transcript: Callable[[str], None]) -> Optional[str]:
        with self._rec_lock:
            rec = self._recognizer
            if rec is None or not hasattr(rec, "FinalResult"):
                return None
            raw = rec.FinalResult() or "{}"
        try:
            text = _clean_vosk_text(json.loads(raw).get("text", ""))
        except (json.JSONDecodeError, TypeError):
            return None
        if text:
            on_transcript(text)
            return text
        return None

    def run_loop(
        self,
        stop_event: threading.Event,
        on_transcript: Callable[[str], None],
        on_partial: Optional[Callable[[str], None]] = None,
        on_status: Optional[Callable[[str], None]] = None,
    ) -> None:
        self._ensure_recognizer()
        if on_status:
            on_status(f"Offline Vosk ({self.model_path.name})")
        block_size = max(1600, int(self.cfg.sample_rate * 0.25))
        aborted_by_error = False
        try:
            iter_kw: Dict[str, Any] = {
                "sample_rate": self.cfg.sample_rate,
                "block_size": block_size,
                "stop_event": stop_event,
                "on_block": lambda chunk: None if stop_event.is_set() else self.process_pcm_bytes(chunk, on_transcript, on_partial),
            }
            if int(self.cfg.microphone_index) >= 0:
                iter_kw["microphone_index"] = int(self.cfg.microphone_index)
            _iterate_audio_blocks(**iter_kw)
        except Exception:
            aborted_by_error = True
            raise
        finally:
            if not aborted_by_error:
                try:
                    self.flush_final(on_transcript)
                except Exception:
                    pass


class FasterWhisperOfflineBackend(BaseSpeechBackend):
    """Nhận diện giọng nói tiếng Việt 100% offline (FIR 16kHz + Producer-Consumer an toàn + Lọc Hallucination)."""

    name = "faster_whisper"

    def __init__(self, cfg: VoiceConfig, model: Any = None) -> None:
        self.cfg = cfg
        self._model = model
        self.vad = EnergyVADSegmenter(
            sample_rate=cfg.sample_rate,
            energy_threshold=cfg.vad_energy_threshold,
            silence_sec=cfg.vad_silence_sec,
            max_phrase_sec=cfg.vad_max_phrase_sec,
        )

    def _ensure_model(self) -> Any:
        if self._model is not None:
            return self._model
        from faster_whisper import WhisperModel  # type: ignore

        self._model = WhisperModel(
            self.cfg.whisper_model,
            device=self.cfg.whisper_device,
            compute_type=self.cfg.whisper_compute_type,
        )
        return self._model

    def transcribe_pcm_int16(self, pcm_int16: np.ndarray) -> str:
        model = self._ensure_model()
        audio_f32 = resample_pcm_to_16k(pcm_int16, self.cfg.sample_rate)
        lang = _language_short_code(self.cfg.language)
        prompt = "Xin chào, đây là văn bản tiếng Việt có dấu." if lang == "vi" else None
        try:
            segments, _info = model.transcribe(
                audio_f32,
                language=lang,
                beam_size=1,
                vad_filter=False,
                condition_on_previous_text=False,
                no_speech_threshold=0.6,
                compression_ratio_threshold=2.4,
                log_prob_threshold=-1.0,
                initial_prompt=prompt,
            )
        except TypeError:
            segments, _info = model.transcribe(
                audio_f32,
                language=lang,
                beam_size=1,
                vad_filter=False,
            )
        parts = [str(getattr(seg, "text", "")).strip() for seg in segments]
        joined = " ".join(p for p in parts if p).strip()
        if getattr(self.cfg, "whisper_hallucination_filter", True):
            return filter_whisper_hallucination(joined)
        return joined

    def process_pcm_chunk(
        self,
        pcm_bytes: bytes,
        on_transcript: Callable[[str], None],
    ) -> List[str]:
        outputs: List[str] = []
        for seg in self.vad.process_chunk(pcm_bytes):
            text = self.transcribe_pcm_int16(seg)
            if text:
                outputs.append(text)
                on_transcript(text)
        return outputs

    def run_loop(
        self,
        stop_event: threading.Event,
        on_transcript: Callable[[str], None],
        on_partial: Optional[Callable[[str], None]] = None,
        on_status: Optional[Callable[[str], None]] = None,
    ) -> None:
        self._ensure_model()
        if on_status:
            on_status(f"Offline Faster-Whisper ({self.cfg.whisper_model}, {_language_short_code(self.cfg.language)})")

        seg_queue: "queue.Queue[Optional[np.ndarray]]" = queue.Queue(maxsize=8)
        worker_stop = threading.Event()

        def _worker() -> None:
            while True:
                try:
                    seg = seg_queue.get(timeout=0.12)
                except queue.Empty:
                    if worker_stop.is_set() or stop_event.is_set():
                        break
                    continue
                if seg is None:
                    break
                if worker_stop.is_set():
                    break
                try:
                    text = self.transcribe_pcm_int16(seg)
                    if text and not worker_stop.is_set():
                        on_transcript(text)
                except Exception as exc:
                    if on_status and not worker_stop.is_set():
                        on_status(f"Lỗi giải mã Whisper: {exc}")

        worker = threading.Thread(target=_worker, daemon=True, name="sense-whisper-worker")
        worker.start()

        def _enqueue_seg(seg: Optional[np.ndarray]) -> None:
            try:
                seg_queue.put_nowait(seg)
            except queue.Full:
                try:
                    seg_queue.get_nowait()
                except queue.Empty:
                    pass
                try:
                    seg_queue.put_nowait(seg)
                except queue.Full:
                    pass

        def _on_audio(chunk: bytes) -> None:
            if stop_event.is_set():
                return
            for seg in self.vad.process_chunk(chunk):
                if stop_event.is_set():
                    break
                _enqueue_seg(seg)

        block_size = max(480, int(self.cfg.sample_rate * 0.06))
        aborted_by_error = False
        try:
            iter_kw: Dict[str, Any] = {
                "sample_rate": self.cfg.sample_rate,
                "block_size": block_size,
                "stop_event": stop_event,
                "on_block": _on_audio,
            }
            if int(self.cfg.microphone_index) >= 0:
                iter_kw["microphone_index"] = int(self.cfg.microphone_index)
            _iterate_audio_blocks(**iter_kw)
        except Exception:
            aborted_by_error = True
            raise
        finally:
            if not aborted_by_error:
                tail = self.vad.flush()
                if tail is not None:
                    _enqueue_seg(tail)
            else:
                # Lỗi mic đột ngột -> dừng worker ngay lập tức & bảo đảm sentinel luôn vào được queue
                worker_stop.set()
            _enqueue_seg(None)
            worker.join(timeout=1.5)
            worker_stop.set()


class GoogleSpeechBackend(BaseSpeechBackend):
    """Backend trực tuyến tùy chọn qua SpeechRecognition (có operation_timeout tránh treo thread khi stop)."""

    name = "google"

    def __init__(self, cfg: VoiceConfig) -> None:
        self.cfg = cfg

    def run_loop(
        self,
        stop_event: threading.Event,
        on_transcript: Callable[[str], None],
        on_partial: Optional[Callable[[str], None]] = None,
        on_status: Optional[Callable[[str], None]] = None,
    ) -> None:
        import speech_recognition as sr  # type: ignore
        from .device_manager import resolve_input_device_index

        recognizer = sr.Recognizer()
        recognizer.operation_timeout = 3.0
        if on_status:
            on_status(f"Online Google STT ({self.cfg.language})")
        consecutive_errors = 0
        sr_dev_idx: Optional[int] = None
        if int(self.cfg.microphone_index) >= 0:
            try:
                sr_dev_idx = resolve_input_device_index(
                    int(self.cfg.microphone_index),
                    backend="speech_recognition",
                    devices=list(sr.Microphone.list_microphone_names()),
                )
            except Exception:
                sr_dev_idx = None
        if stop_event.is_set():
            return
        try:
            mic_ctx = sr.Microphone(device_index=sr_dev_idx) if sr_dev_idx is not None else sr.Microphone()
            source = mic_ctx.__enter__()
        except Exception:
            if sr_dev_idx is None:
                raise
            mic_ctx = sr.Microphone()
            source = mic_ctx.__enter__()
        try:
            if not stop_event.is_set():
                try:
                    recognizer.adjust_for_ambient_noise(source, duration=0.3)
                except Exception:
                    pass
            while not stop_event.is_set():
                try:
                    audio = recognizer.listen(source, timeout=0.6, phrase_time_limit=3.5)
                    if stop_event.is_set():
                        break
                    text = recognizer.recognize_google(audio, language=self.cfg.language)
                    consecutive_errors = 0
                    if text and text.strip() and not stop_event.is_set():
                        on_transcript(text.strip())
                except sr.WaitTimeoutError:
                    continue
                except sr.UnknownValueError:
                    continue
                except Exception as exc:
                    consecutive_errors += 1
                    if on_status and not stop_event.is_set():
                        on_status(f"Google STT gián đoạn: {exc}")
                    if consecutive_errors >= 5 or stop_event.is_set():
                        break
                    stop_event.wait(0.25)
        finally:
            try:
                mic_ctx.__exit__(None, None, None)
            except Exception:
                pass


class VoiceListener:
    """Quản lý luồng nghe đa-engine an toàn vòng đời, đồng bộ khóa _state_lock & Shadow Buffer rollback."""

    def __init__(
        self,
        cfg: VoiceConfig,
        on_action: Callable[[str, str], None],
        on_mode_change: Optional[Callable[[bool], None]] = None,
        on_partial: Optional[Callable[[str], None]] = None,
        on_status: Optional[Callable[[str], None]] = None,
    ) -> None:
        self.cfg = cfg
        self.router = VoiceCommandRouter(cfg)
        self.post_processor = DictationPostProcessor(
            auto_space=cfg.auto_space,
            spoken_punctuation=cfg.spoken_punctuation,
            auto_capitalize=cfg.auto_capitalize,
            auto_proper_nouns=cfg.auto_proper_nouns,
            enable_itn=cfg.enable_itn,
            code_symbols_enabled=bool(getattr(cfg, "code_symbols_enabled", False)),
            custom_aliases=dict(getattr(cfg, "custom_aliases", {}) or {}),
        )
        self.on_action = on_action
        self.on_mode_change = on_mode_change
        self.on_partial = on_partial
        self.on_status = on_status

        self._lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._active_backend: Optional[BaseSpeechBackend] = None
        self.available = False
        self.active_engine = "manual"
        self.dictation_mode = False
        self.status_message = "Chưa bật"

    def rollback_last_dictation_chunk(self) -> None:
        """Được HUD gọi khi SafeOSController từ chối gõ (paused/UIPI) để Shadow Buffer không lệch màn hình."""
        with self._state_lock:
            self.post_processor.rollback_last_chunk()

    def set_dictation_mode(self, enabled: bool) -> None:
        changed = False
        with self._state_lock:
            new_state = bool(enabled and self.cfg.dictation_enabled)
            if self.dictation_mode != new_state:
                self.dictation_mode = new_state
                self.post_processor.reset()
                changed = True
            backend = self._active_backend
        if changed:
            if backend is not None:
                backend.set_dictation_mode(new_state)
            if self.on_mode_change is not None:
                self.on_mode_change(new_state)

    def select_backend(self) -> Tuple[Optional[BaseSpeechBackend], str]:
        req = (self.cfg.engine or "auto").strip().lower()
        has_audio = _has_module("sounddevice") or _has_module("pyaudio")

        if req == "manual":
            return None, "Chế độ nhập lệnh/gõ thử trên HUD (manual)"

        if req in ("auto", "vosk"):
            model_path = resolve_vosk_model_path(self.cfg.vosk_model_path)
            if _has_module("vosk") and has_audio and model_path is not None:
                return (
                    VoskOfflineBackend(
                        self.cfg, model_path, grammar_phrases=self.router.all_command_phrases()
                    ),
                    f"Offline Vosk ({model_path.name})",
                )
            if req == "vosk":
                return (
                    None,
                    "Thiếu vosk, sounddevice/pyaudio hoặc model Vosk hợp lệ (dùng ô nhập HUD)",
                )

        if req in ("auto", "faster_whisper"):
            if _has_module("faster_whisper") and has_audio:
                return (
                    FasterWhisperOfflineBackend(self.cfg),
                    f"Offline Faster-Whisper ({self.cfg.whisper_model})",
                )
            if req == "faster_whisper":
                return (
                    None,
                    "Thiếu faster-whisper hoặc sounddevice/pyaudio (dùng ô nhập HUD)",
                )

        allow_online = bool(getattr(self.cfg, "allow_online_fallback", False))
        if req == "google" or (req == "auto" and allow_online):
            if _has_module("speech_recognition") and _has_module("pyaudio"):
                return GoogleSpeechBackend(self.cfg), f"Online Google STT ({self.cfg.language})"
            if req == "google":
                return None, "Thiếu SpeechRecognition hoặc PyAudio (dùng ô nhập HUD)"

        if req == "auto" and not allow_online:
            return (
                None,
                "Chế độ nhập tay HUD (bảo vệ riêng tư: không tự gửi giọng nói lên Google; tải model Vosk/Whisper offline hoặc bật allow_online_fallback)",
            )

        return (
            None,
            "Chế độ nhập tay HUD (cài vosk hoặc faster-whisper + sounddevice để nghe offline)",
        )

    def start(self) -> bool:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return True
            if not self.cfg.enabled:
                self.available = False
                self.active_engine = "disabled"
                self._set_status("Đã tắt trong profile")
                return False

            backend, message = self.select_backend()
            self._set_status(message)
            if backend is None:
                self.available = False
                self.active_engine = "manual"
                with self._state_lock:
                    self._active_backend = None
                return False

            session_stop = threading.Event()
            self._stop_event = session_stop
            with self._state_lock:
                self._active_backend = backend
                cur_dict = self.dictation_mode
            backend.set_dictation_mode(cur_dict)
            self.available = True
            self.active_engine = backend.name
            self._thread = threading.Thread(
                target=self._run_backend,
                args=(backend, session_stop),
                daemon=True,
                name=f"sense-voice-{backend.name}",
            )
            self._thread.start()
            return True

    def stop(self, timeout: float = 1.5) -> None:
        with self._lock:
            self._stop_event.set()
            th = self._thread
            self._thread = None
            with self._state_lock:
                self._active_backend = None
        if th is not None and th.is_alive() and th is not threading.current_thread():
            th.join(timeout=max(0.0, float(timeout)))

    def _run_backend(self, backend: BaseSpeechBackend, stop_event: threading.Event) -> None:
        try:
            backend.run_loop(
                stop_event=stop_event,
                on_transcript=lambda txt: None if stop_event.is_set() else self._handle_transcript(txt),
                on_partial=(
                    (lambda p: None if stop_event.is_set() else self.on_partial(p))
                    if self.on_partial is not None
                    else None
                ),
                on_status=lambda msg: None if stop_event.is_set() else self._set_status(msg),
            )
        except Exception as exc:
            if not stop_event.is_set():
                self.available = False
                self._set_status(f"Lỗi micro ({backend.name}): {exc}")

    def _set_status(self, msg: str) -> None:
        self.status_message = msg
        if self.on_status is not None:
            self.on_status(msg)

    def _handle_transcript(self, text: str) -> VoiceIntent:
        with self._state_lock:
            cur_dictation = self.dictation_mode

        intent = self.router.route(text, dictation_mode=cur_dictation)
        if intent.kind == "mode_change":
            if intent.action == "dictation_on":
                if self.cfg.dictation_enabled:
                    self.set_dictation_mode(True)
                    self.on_action("dictation_on", intent.raw_text)
            elif intent.action == "dictation_off":
                self.set_dictation_mode(False)
                self.on_action("dictation_off", intent.raw_text)
            return intent

        if intent.kind == "dictation" and intent.action == "type_text":
            with self._state_lock:
                if self.dictation_mode:
                    formatted = self.post_processor.format_chunk(
                        intent.text, apply_auto_space=True, is_macro=intent.is_macro
                    )
                else:
                    # Inline dictation ("gõ ...") & Macro ở Command Mode vẫn được đẩy vào Shadow Buffer để 'xóa câu vừa nói' hoạt động!
                    if intent.is_macro:
                        formatted = self.post_processor.format_chunk(
                            intent.text, apply_auto_space=False, is_macro=True
                        )
                    else:
                        # Giữ nguyên chữ hoa/thường câu gõ inline khi auto_capitalize tắt hoặc giữ định dạng ITN/proper nouns
                        prev_cap = self.post_processor.auto_capitalize
                        self.post_processor.auto_capitalize = False
                        try:
                            formatted = self.post_processor.format_chunk(
                                intent.text, apply_auto_space=False, is_macro=False
                            )
                        finally:
                            self.post_processor.auto_capitalize = prev_cap
            intent = VoiceIntent(
                kind="dictation",
                action="type_text",
                text=formatted,
                raw_text=intent.raw_text,
                is_macro=intent.is_macro,
            )
            self.on_action("type_text", formatted)
            return intent

        if intent.kind == "command" and intent.action is not None:
            if intent.action == "delete_last_chunk":
                with self._state_lock:
                    n_chars = self.post_processor.pop_last_chunk_length(1)
                if n_chars > 0:
                    self.on_action("delete_chars", str(n_chars))
                else:
                    self.on_action("delete_word", intent.raw_text)
                return intent

            if intent.action == "delete_last_n_chunks":
                try:
                    n_chunks = max(1, int(intent.text))
                except ValueError:
                    n_chunks = 1
                with self._state_lock:
                    n_chars = self.post_processor.pop_last_chunk_length(n_chunks)
                if n_chars > 0:
                    self.on_action("delete_chars", str(n_chars))
                return intent

            if intent.action == "voice_correct" and "|||" in intent.text:
                wrong_s, right_s = intent.text.split("|||", 1)
                with self._state_lock:
                    res = self.post_processor.compute_voice_correction(wrong_s, right_s)
                if res is not None:
                    n_bs, repl_tail = res
                    self.on_action("replace_last_chars", f"{n_bs}:{repl_tail}")
                return intent

            if intent.action == "capitalize_last_word":
                with self._state_lock:
                    res = self.post_processor.compute_capitalize_last_word()
                if res is not None:
                    n_bs, repl_tail = res
                    self.on_action("replace_last_chars", f"{n_bs}:{repl_tail}")
                return intent

            if intent.action == "target_focus_dictate":
                payload_text = intent.text
                if payload_text:
                    with self._state_lock:
                        prev_cap = self.post_processor.auto_capitalize
                        self.post_processor.auto_capitalize = False
                        try:
                            payload_text = self.post_processor.format_chunk(
                                payload_text, apply_auto_space=False, is_macro=False
                            )
                        finally:
                            self.post_processor.auto_capitalize = prev_cap
                self.on_action("target_focus_dictate", payload_text)
                return intent

            with self._state_lock:
                self.post_processor.on_external_edit(intent.action)
            self.on_action(intent.action, intent.raw_text)
            return intent

        return intent

    def inject_intent(self, text: str) -> VoiceIntent:
        return self._handle_transcript(text)

    def inject_text(self, text: str) -> Optional[str]:
        return self.inject_intent(text).action
