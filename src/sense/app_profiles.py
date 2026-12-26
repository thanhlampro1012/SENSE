"""Hồ sơ Trợ năng Theo Ứng dụng (Per-App Accessibility Profiles) — thuần Python không phụ thuộc Tkinter.

Tự động điều chỉnh độ nhạy quay đầu, chế độ Dwell/Blink, hệ số Ngắm tinh và trang Radial Menu
dựa trên ứng dụng đang mở (Browser, Word/Docs, YouTube/Media, IDE/Code, Spreadsheet, Default).
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any, Dict, List, Optional, Tuple


@dataclass(frozen=True)
class AppProfilePreset:
    """Bộ tham số trợ năng mặc định cho một nhóm ứng dụng."""

    category: str
    display_name: str
    sensitivity_scale: float
    dwell_hold_sec: Optional[float]
    dwell_enabled: Optional[bool]
    blink_mode: str  # "normal" | "relaxed" | "precise" | "off"
    sniper_speed_scale: Optional[float]
    radial_page: str
    description: str = ""


@dataclass(frozen=True)
class EffectiveAppProfile:
    """Cấu hình trợ năng thực tế đang áp dụng cho cửa sổ foreground hiện tại."""

    process_name: str
    window_title: str
    category: str
    display_name: str
    matched_rule_key: str
    is_custom: bool
    sensitivity_scale: float
    dwell_hold_sec: float
    dwell_enabled: bool
    blink_mode: str
    sniper_speed_scale: float
    radial_page: str

    @property
    def badge_label(self) -> str:
        suffix = " *" if self.is_custom else ""
        return f"App: {self.display_name}{suffix}"


BUILTIN_APP_PROFILES: Dict[str, AppProfilePreset] = {
    "general": AppProfilePreset(
        category="general",
        display_name="Mặc định",
        sensitivity_scale=1.0,
        dwell_hold_sec=None,
        dwell_enabled=None,
        blink_mode="normal",
        sniper_speed_scale=None,
        radial_page="general",
        description="Cấu hình chuẩn theo profile người dùng hiện tại.",
    ),
    "browser": AppProfilePreset(
        category="browser",
        display_name="Trình duyệt",
        sensitivity_scale=1.02,
        dwell_hold_sec=0.85,
        dwell_enabled=True,
        blink_mode="normal",
        sniper_speed_scale=0.30,
        radial_page="browser",
        description="Dwell nhanh nhẹ cho liên kết/tab, Radial Menu trình duyệt (Quay lại, Tab mới).",
    ),
    "editor": AppProfilePreset(
        category="editor",
        display_name="Word / Soạn thảo",
        sensitivity_scale=0.92,
        dwell_hold_sec=1.05,
        dwell_enabled=True,
        blink_mode="normal",
        sniper_speed_scale=0.28,
        radial_page="editor",
        description="Giảm nhẹ tốc độ đầu để đặt trỏ văn bản chính xác, Radial Sao chép/Dán/Hoàn tác.",
    ),
    "media": AppProfilePreset(
        category="media",
        display_name="YouTube / Media",
        sensitivity_scale=0.85,
        dwell_hold_sec=1.20,
        dwell_enabled=True,
        blink_mode="relaxed",
        sniper_speed_scale=0.35,
        radial_page="media",
        description="Dwell & Blink dịu chống bấm nhầm khi xem video/nghe nhạc, Radial điều khiển Media.",
    ),
    "ide": AppProfilePreset(
        category="ide",
        display_name="IDE / Lập trình",
        sensitivity_scale=0.88,
        dwell_hold_sec=0.95,
        dwell_enabled=True,
        blink_mode="precise",
        sniper_speed_scale=0.22,
        radial_page="editor",
        description="Độ chính xác cao cho nút nhỏ/cây thư mục code, Ngắm tinh siêu mịn 0.22x.",
    ),
    "spreadsheet": AppProfilePreset(
        category="spreadsheet",
        display_name="Bảng tính",
        sensitivity_scale=0.94,
        dwell_hold_sec=0.95,
        dwell_enabled=True,
        blink_mode="precise",
        sniper_speed_scale=0.25,
        radial_page="spreadsheet",
        description="Tối ưu di chuyển giữa các ô Excel/Sheets với Radial bảng tính.",
    ),
}

_IDE_PROCESSES = frozenset(
    {
        "code.exe",
        "cursor.exe",
        "windsurf.exe",
        "pycharm64.exe",
        "pycharm.exe",
        "idea64.exe",
        "devenv.exe",
        "windowsterminal.exe",
        "wt.exe",
        "sublime_text.exe",
        "antigravity.exe",
    }
)
_BROWSER_PROCESSES = frozenset(
    {
        "chrome.exe",
        "msedge.exe",
        "firefox.exe",
        "brave.exe",
        "opera.exe",
        "coccoc.exe",
        "arc.exe",
        "vivaldi.exe",
    }
)
_MEDIA_PROCESSES = frozenset(
    {
        "vlc.exe",
        "spotify.exe",
        "wmplayer.exe",
        "music.ui.exe",
        "mpv.exe",
        "potplayermini64.exe",
    }
)
_EDITOR_PROCESSES = frozenset(
    {
        "winword.exe",
        "notepad.exe",
        "notepad++.exe",
        "obsidian.exe",
        "wordpad.exe",
        "powerpnt.exe",
        "soffice.bin",
    }
)
_SPREADSHEET_PROCESSES = frozenset({"excel.exe", "scalc.exe"})

_MEDIA_TITLE_KEYWORDS = ("youtube", "netflix", "twitch", "spotify", "vimeo", "tiktok")
_EDITOR_TITLE_KEYWORDS = ("google docs", "google tài liệu", "notion", "overleaf", "microsoft word", "word -")
_SPREADSHEET_TITLE_KEYWORDS = ("google sheets", "google trang tính", "microsoft excel")
_IDE_TITLE_KEYWORDS = ("github.dev", "codespaces", "visual studio code", "codepen", "replit")


def list_builtin_app_profiles() -> List[AppProfilePreset]:
    """Trả danh sách các hồ sơ ứng dụng tích hợp theo thứ tự hiển thị."""
    order = ("general", "browser", "editor", "media", "ide", "spreadsheet")
    return [BUILTIN_APP_PROFILES[k] for k in order]


def _normalize_proc_name(process_name: str) -> str:
    clean = str(process_name or "").strip().lower()
    if "\\" in clean or "/" in clean:
        clean = clean.replace("\\", "/").rsplit("/", 1)[-1]
    return clean


def classify_app_context(process_name: str, window_title: str = "") -> str:
    """Phân loại ứng dụng foreground có xét cả tên tiến trình lẫn tiêu đề cửa sổ (VD: YouTube trong Chrome)."""
    proc = _normalize_proc_name(process_name)
    title_low = str(window_title or "").strip().lower()

    if proc in _IDE_PROCESSES:
        return "ide"
    if proc in _MEDIA_PROCESSES:
        return "media"
    if proc in _SPREADSHEET_PROCESSES:
        return "spreadsheet"
    if proc in _EDITOR_PROCESSES:
        return "editor"
    if proc in _BROWSER_PROCESSES:
        if title_low:
            if any(k in title_low for k in _MEDIA_TITLE_KEYWORDS):
                return "media"
            if any(k in title_low for k in _EDITOR_TITLE_KEYWORDS):
                return "editor"
            if any(k in title_low for k in _SPREADSHEET_TITLE_KEYWORDS):
                return "spreadsheet"
            if any(k in title_low for k in _IDE_TITLE_KEYWORDS):
                return "ide"
        return "browser"

    # Fallback theo tiêu đề nếu tiến trình lạ (VD: app Electron/PWA)
    if title_low:
        if any(k in title_low for k in _MEDIA_TITLE_KEYWORDS):
            return "media"
        if any(k in title_low for k in _IDE_TITLE_KEYWORDS):
            return "ide"
    return "general"


def _clamp_f(val: Any, lo: float, hi: float, default: float) -> float:
    if isinstance(val, bool) or val is None:
        return default
    try:
        num = float(val)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(num):
        return default
    return max(lo, min(hi, num))


class AppProfileMatcher:
    """Bộ khớp & áp dụng Per-App Accessibility Profiles không phá hủy thông số hiệu chuẩn gốc."""

    def __init__(self, *, use_builtin_defaults: bool = True) -> None:
        self.use_builtin_defaults = bool(use_builtin_defaults)
        self._last_effective: Optional[EffectiveAppProfile] = None

    @property
    def current(self) -> Optional[EffectiveAppProfile]:
        return self._last_effective

    def resolve(
        self,
        process_name: str,
        window_title: str = "",
        *,
        custom_rules: Optional[Dict[str, Dict[str, Any]]] = None,
        base_dwell_hold_sec: float = 0.95,
        base_dwell_enabled: bool = True,
        base_sniper_scale: float = 0.30,
        enabled: bool = True,
    ) -> EffectiveAppProfile:
        """Khớp hồ sơ tốt nhất cho ``(process_name, window_title)`` theo ưu tiên: .exe -> category -> built-in -> default."""
        proc = _normalize_proc_name(process_name)
        proc_stem = proc[:-4] if proc.endswith(".exe") else proc
        title = str(window_title or "").strip()

        if not enabled:
            eff = EffectiveAppProfile(
                process_name=proc,
                window_title=title,
                category="general",
                display_name="Mặc định",
                matched_rule_key="disabled",
                is_custom=False,
                sensitivity_scale=1.0,
                dwell_hold_sec=float(base_dwell_hold_sec),
                dwell_enabled=bool(base_dwell_enabled),
                blink_mode="normal",
                sniper_speed_scale=float(base_sniper_scale),
                radial_page="general",
            )
            self._last_effective = eff
            return eff

        category = classify_app_context(proc, title)
        builtin = BUILTIN_APP_PROFILES.get(category, BUILTIN_APP_PROFILES["general"])
        norm_rules: Dict[str, Dict[str, Any]] = {}
        if isinstance(custom_rules, dict):
            for k, v in custom_rules.items():
                if k and isinstance(v, dict):
                    norm_rules[str(k).strip().lower()] = v

        custom_rule: Optional[Dict[str, Any]] = None
        matched_key = category
        if proc and proc in norm_rules:
            custom_rule = norm_rules[proc]
            matched_key = proc
        elif proc_stem and proc_stem in norm_rules:
            custom_rule = norm_rules[proc_stem]
            matched_key = proc_stem
        elif category in norm_rules:
            custom_rule = norm_rules[category]
            matched_key = category
        elif category == "general" and "default" in norm_rules:
            custom_rule = norm_rules["default"]
            matched_key = "default"

        if self.use_builtin_defaults:
            sens = builtin.sensitivity_scale
            dwell_hold = builtin.dwell_hold_sec if builtin.dwell_hold_sec is not None else float(base_dwell_hold_sec)
            dwell_en = builtin.dwell_enabled if builtin.dwell_enabled is not None else bool(base_dwell_enabled)
            blink_mode = builtin.blink_mode
            sniper = builtin.sniper_speed_scale if builtin.sniper_speed_scale is not None else float(base_sniper_scale)
            radial_page = builtin.radial_page
        else:
            sens = 1.0
            dwell_hold = float(base_dwell_hold_sec)
            dwell_en = bool(base_dwell_enabled)
            blink_mode = "normal"
            sniper = float(base_sniper_scale)
            radial_page = "general"

        is_custom = custom_rule is not None
        if custom_rule is not None:
            if "sensitivity_scale" in custom_rule:
                sens = _clamp_f(custom_rule["sensitivity_scale"], 0.5, 1.8, sens)
            if "dwell_hold_sec" in custom_rule:
                dwell_hold = _clamp_f(custom_rule["dwell_hold_sec"], 0.2, 5.0, dwell_hold)
            if "dwell_enabled" in custom_rule:
                dwell_en = bool(custom_rule["dwell_enabled"])
            if "blink_mode" in custom_rule:
                bm = str(custom_rule["blink_mode"] or "").strip().lower()
                if bm in ("normal", "relaxed", "precise", "off"):
                    blink_mode = bm
            if "sniper_speed_scale" in custom_rule:
                sniper = _clamp_f(custom_rule["sniper_speed_scale"], 0.1, 0.8, sniper)
            if "radial_page" in custom_rule and custom_rule["radial_page"]:
                radial_page = str(custom_rule["radial_page"]).strip().lower()

        display_name = builtin.display_name
        if is_custom and matched_key not in BUILTIN_APP_PROFILES and matched_key != "default":
            display_name = matched_key

        eff = EffectiveAppProfile(
            process_name=proc,
            window_title=title,
            category=category,
            display_name=display_name,
            matched_rule_key=matched_key,
            is_custom=is_custom,
            sensitivity_scale=round(sens, 3),
            dwell_hold_sec=round(dwell_hold, 3),
            dwell_enabled=bool(dwell_en),
            blink_mode=blink_mode,
            sniper_speed_scale=round(sniper, 3),
            radial_page=radial_page,
        )
        self._last_effective = eff
        return eff


def blink_cooldown_for_mode(base_cooldown_sec: float, blink_mode: str) -> float:
    """Tính thời gian nghỉ giữa 2 lần nháy mắt theo chế độ ứng dụng (relaxed/precise/normal)."""
    base = max(0.1, float(base_cooldown_sec))
    mode = str(blink_mode or "normal").strip().lower()
    if mode == "relaxed":
        return min(5.0, round(base * 1.45, 3))
    if mode == "precise":
        return max(0.2, round(base * 0.85, 3))
    return round(base, 3)
