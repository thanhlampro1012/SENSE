"""Các hộp thoại trợ năng đồng bộ phong cách WCAG AA Dark của SENSE v5.1:

- ``ModelManagerDialog``: Kiểm tra trạng thái, tải nền có tiến độ + nút Hủy, xóa model AI ngoại tuyến.
- ``AppProfilesDialog``: Xem và tùy chỉnh Hồ sơ Trợ năng Theo Ứng dụng (Per-App Accessibility Profiles).
- ``WellnessDashboardDialog``: Bảng điều khiển Sức khỏe Công thái học & xuất báo cáo CSV 1 chạm.
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path
import queue
import threading
import tkinter as tk
from tkinter import filedialog, ttk
from typing import Any, Callable, Dict, Optional

from .app_profiles import BUILTIN_APP_PROFILES, EffectiveAppProfile, list_builtin_app_profiles
from .config import SenseProfile, resolve_app_icon_path
from .model_manager import MODEL_CATALOG, download_model, get_model_statuses, models_dir, remove_model
from .wellness import WellnessSnapshot
from .wellness_log import WellnessLogStore, WellnessSessionTracker, compute_comfort_score

_BG_DARK = "#0b1120"
_BG_CARD = "#0f172a"
_BG_INPUT = "#1e293b"
_FG_PRIMARY = "#f8fafc"
_FG_SECONDARY = "#cbd5e1"
_ACCENT_CYAN = "#38bdf8"


def _apply_dialog_chrome(win: tk.Toplevel, title: str, width: int, height: int) -> None:
    win.title(title)
    icon_p = resolve_app_icon_path()
    if icon_p is not None:
        try:
            win.iconbitmap(str(icon_p))
        except Exception:
            pass
    win.configure(bg=_BG_DARK)
    win.attributes("-topmost", True)
    win.resizable(True, True)
    sw = max(640, int(win.winfo_screenwidth()))
    sh = max(480, int(win.winfo_screenheight()))
    w = min(width, int(sw * 0.85))
    h = min(height, int(sh * 0.85))
    win.geometry(f"{w}x{h}")
    win.minsize(min(460, w), min(360, h))


class ModelManagerDialog:
    """Bảng quản lý model AI ngoại tuyến (FaceLandmarker & Vosk VN) với tải nền, thanh tiến độ và nút Hủy."""

    def __init__(
        self,
        parent: tk.Misc,
        *,
        base_dir: Optional[Path] = None,
        on_models_changed: Optional[Callable[[], None]] = None,
        on_close: Optional[Callable[[], None]] = None,
    ) -> None:
        self._parent = parent
        self._base_dir = base_dir
        self._on_models_changed = on_models_changed
        self._on_close_cb = on_close
        self._closed = False
        self._cancel_events: Dict[str, threading.Event] = {}
        self._rows: Dict[str, Dict[str, Any]] = {}
        self._ui_queue: "queue.SimpleQueue[Callable[[], None]]" = queue.SimpleQueue()

        self.win = tk.Toplevel(parent)
        _apply_dialog_chrome(self.win, "SENSE v5.1 — Quản lý Model AI Ngoại tuyến", 580, 420)
        self.win.protocol("WM_DELETE_WINDOW", self.close)

        header = tk.Frame(self.win, bg=_BG_CARD, padx=16, pady=12)
        header.pack(fill="x")
        tk.Label(
            header,
            text="Quản lý Model AI Ngoại tuyến (100% cục bộ)",
            fg=_FG_PRIMARY,
            bg=_BG_CARD,
            font=("Segoe UI", 12, "bold"),
        ).pack(anchor="w")
        tk.Label(
            header,
            text=f"Thư mục lưu: {models_dir(self._base_dir)}",
            fg=_ACCENT_CYAN,
            bg=_BG_CARD,
            font=("Consolas", 8),
        ).pack(anchor="w", pady=(2, 0))

        self._body = tk.Frame(self.win, bg=_BG_DARK, padx=16, pady=10)
        self._body.pack(fill="both", expand=True)

        for model_id, spec in MODEL_CATALOG.items():
            card = tk.Frame(self._body, bg=_BG_CARD, padx=12, pady=10, highlightthickness=1, highlightbackground="#1e293b")
            card.pack(fill="x", pady=6)

            top = tk.Frame(card, bg=_BG_CARD)
            top.pack(fill="x")
            title_txt = f"{spec.display_name} (v{spec.version})" if spec.version else spec.display_name
            tk.Label(top, text=title_txt, fg=_FG_PRIMARY, bg=_BG_CARD, font=("Segoe UI", 10, "bold")).pack(side="left")
            lbl_badge = tk.Label(top, text="...", fg=_FG_PRIMARY, bg="#334155", font=("Segoe UI", 8, "bold"), padx=7, pady=1)
            lbl_badge.pack(side="right")

            tk.Label(
                card,
                text=spec.description,
                fg=_FG_SECONDARY,
                bg=_BG_CARD,
                font=("Segoe UI", 8),
                justify="left",
                anchor="w",
            ).pack(fill="x", pady=(3, 4))

            lbl_info = tk.Label(card, text="", fg="#94a3b8", bg=_BG_CARD, font=("Consolas", 8), anchor="w")
            lbl_info.pack(fill="x")

            pbar = ttk.Progressbar(card, maximum=100, value=0)
            pbar.pack(fill="x", pady=(6, 6))

            btn_row = tk.Frame(card, bg=_BG_CARD)
            btn_row.pack(fill="x")
            btn_dl = tk.Button(
                btn_row,
                text="Tải xuống",
                command=lambda mid=model_id: self._start_download(mid),
                bg="#0284c7",
                fg="#ffffff",
                activebackground="#0369a1",
                relief="flat",
                padx=12,
                pady=4,
                font=("Segoe UI", 8, "bold"),
            )
            btn_dl.pack(side="left", padx=(0, 6))

            btn_cancel = tk.Button(
                btn_row,
                text="Hủy tải",
                command=lambda mid=model_id: self._cancel_download(mid),
                bg="#b45309",
                fg="#ffffff",
                activebackground="#92400e",
                relief="flat",
                padx=10,
                pady=4,
                font=("Segoe UI", 8, "bold"),
                state="disabled",
            )
            btn_cancel.pack(side="left", padx=(0, 6))

            btn_del = tk.Button(
                btn_row,
                text="Xóa model",
                command=lambda mid=model_id: self._delete_model(mid),
                bg="#991b1b",
                fg="#ffffff",
                activebackground="#7f1d1d",
                relief="flat",
                padx=10,
                pady=4,
                font=("Segoe UI", 8, "bold"),
            )
            btn_del.pack(side="right")

            self._rows[model_id] = {
                "badge": lbl_badge,
                "info": lbl_info,
                "pbar": pbar,
                "btn_dl": btn_dl,
                "btn_cancel": btn_cancel,
                "btn_del": btn_del,
            }

        footer = tk.Frame(self.win, bg=_BG_CARD, padx=16, pady=10)
        footer.pack(fill="x")
        tk.Button(
            footer,
            text="Làm mới",
            command=self.refresh_statuses,
            bg="#334155",
            fg=_FG_PRIMARY,
            relief="flat",
            padx=12,
            pady=5,
            font=("Segoe UI", 9),
        ).pack(side="left")
        tk.Button(
            footer,
            text="Đóng",
            command=self.close,
            bg="#0369a1",
            fg="#ffffff",
            relief="flat",
            padx=16,
            pady=5,
            font=("Segoe UI", 9, "bold"),
        ).pack(side="right")

        self.refresh_statuses()
        self._drain_ui_queue()

    def _drain_ui_queue(self) -> None:
        if self._closed:
            return
        while True:
            try:
                fn = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            try:
                if not self._closed:
                    fn()
            except Exception:
                pass
        if not self._closed:
            try:
                self.win.after(50, self._drain_ui_queue)
            except Exception:
                pass

    def _safe_ui(self, fn: Callable[[], None]) -> None:
        if self._closed:
            return
        self._ui_queue.put(fn)

    def refresh_statuses(self) -> None:
        if self._closed:
            return
        statuses = {st.spec.model_id: st for st in get_model_statuses(self._base_dir)}
        for mid, row in self._rows.items():
            st = statuses.get(mid)
            if st is None:
                continue
            downloading = mid in self._cancel_events
            if st.installed:
                mb = st.size_bytes / (1024 * 1024)
                row["badge"].configure(text="ĐÃ TẢI", bg="#15803d", fg="#ffffff")
                row["info"].configure(text=f"{mb:.1f} MB · {st.path}")
                if not downloading:
                    row["pbar"]["value"] = 100
                    row["btn_dl"].configure(state="normal", text="Tải lại")
                    row["btn_del"].configure(state="normal")
            else:
                row["badge"].configure(text="CHƯA TẢI", bg="#334155", fg="#e2e8f0")
                row["info"].configure(text=f"Kích thước dự kiến: ~{st.spec.approx_mb:.1f} MB (HTTPS bảo mật)")
                if not downloading:
                    row["pbar"]["value"] = 0
                    row["btn_dl"].configure(state="normal", text="Tải xuống")
                    row["btn_del"].configure(state="disabled")

    def _start_download(self, model_id: str) -> None:
        if model_id in self._cancel_events:
            return
        cancel_ev = threading.Event()
        self._cancel_events[model_id] = cancel_ev
        row = self._rows[model_id]
        row["btn_dl"].configure(state="disabled")
        row["btn_del"].configure(state="disabled")
        row["btn_cancel"].configure(state="normal")
        row["badge"].configure(text="ĐANG TẢI...", bg="#0369a1", fg="#ffffff")
        row["pbar"]["value"] = 0

        def _prog(done: int, total: int) -> None:
            pct = int(done * 100 / total) if total > 0 else 0
            mb_done = done / (1024 * 1024)
            mb_tot = total / (1024 * 1024) if total > 0 else 0.0
            msg = f"Đang tải: {pct}% ({mb_done:.1f} / {mb_tot:.1f} MB)" if total > 0 else f"Đang tải: {mb_done:.1f} MB..."
            self._safe_ui(lambda: (row["pbar"].configure(value=min(100, pct)), row["info"].configure(text=msg)))

        def _worker() -> None:
            err_msg: Optional[str] = None
            try:
                download_model(
                    model_id,
                    dest_dir=self._base_dir,
                    progress_cb=_prog,
                    cancel_event=cancel_ev,
                )
            except Exception as exc:
                err_msg = str(exc)

            def _done() -> None:
                self._cancel_events.pop(model_id, None)
                if self._closed:
                    return
                row["btn_cancel"].configure(state="disabled")
                self.refresh_statuses()
                if err_msg:
                    row["info"].configure(text=f"Lỗi/Hủy: {err_msg}", fg="#fbbf24")
                else:
                    row["info"].configure(fg="#86efac")
                    if self._on_models_changed is not None:
                        try:
                            self._on_models_changed()
                        except Exception:
                            pass

            self._safe_ui(_done)

        threading.Thread(target=_worker, daemon=True, name=f"sense-dl-{model_id}").start()

    def _cancel_download(self, model_id: str) -> None:
        ev = self._cancel_events.get(model_id)
        if ev is not None:
            ev.set()
            row = self._rows.get(model_id)
            if row is not None:
                row["info"].configure(text="Đang hủy tải...")

    def _delete_model(self, model_id: str) -> None:
        if model_id in self._cancel_events:
            return
        try:
            remove_model(model_id, base_dir=self._base_dir)
        except Exception as exc:
            self._rows[model_id]["info"].configure(text=f"Không xóa được: {exc}", fg="#f87171")
            return
        self.refresh_statuses()
        if self._on_models_changed is not None:
            try:
                self._on_models_changed()
            except Exception:
                pass

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        for ev in list(self._cancel_events.values()):
            ev.set()
        self._cancel_events.clear()
        try:
            self.win.destroy()
        except Exception:
            pass
        if self._on_close_cb is not None:
            try:
                self._on_close_cb()
            except Exception:
                pass


class AppProfilesDialog:
    """Trình chỉnh sửa Hồ sơ Trợ năng Theo Ứng dụng (Per-App Accessibility Profiles)."""

    def __init__(
        self,
        parent: tk.Misc,
        profile: SenseProfile,
        *,
        active_app: Optional[EffectiveAppProfile] = None,
        on_saved: Optional[Callable[[], None]] = None,
        on_close: Optional[Callable[[], None]] = None,
    ) -> None:
        self._profile = profile
        self._on_saved = on_saved
        self._on_close_cb = on_close
        self._closed = False

        self.win = tk.Toplevel(parent)
        _apply_dialog_chrome(self.win, "SENSE v5.1 — Hồ sơ Trợ năng Theo Ứng dụng", 540, 440)
        self.win.protocol("WM_DELETE_WINDOW", self.close)

        header = tk.Frame(self.win, bg=_BG_CARD, padx=16, pady=12)
        header.pack(fill="x")
        tk.Label(
            header,
            text="Hồ sơ Trợ năng Theo Ứng dụng (Per-App Profiles)",
            fg=_FG_PRIMARY,
            bg=_BG_CARD,
            font=("Segoe UI", 12, "bold"),
        ).pack(anchor="w")
        cur_txt = (
            f"Đang dùng: {active_app.badge_label} (tiến trình: {active_app.process_name or '—'}, "
            f"nhạy {active_app.sensitivity_scale:.2f}x, Dwell {active_app.dwell_hold_sec:.2f}s, Blink {active_app.blink_mode})"
            if active_app is not None
            else "Tự chuyển độ nhạy đầu, Dwell/Blink & Radial Menu theo ứng dụng đang mở."
        )
        tk.Label(header, text=cur_txt, fg=_ACCENT_CYAN, bg=_BG_CARD, font=("Segoe UI", 8), wraplength=500, justify="left").pack(anchor="w", pady=(3, 0))

        body = tk.Frame(self.win, bg=_BG_DARK, padx=16, pady=12)
        body.pack(fill="both", expand=True)

        self.var_enabled = tk.BooleanVar(value=bool(profile.accessibility.per_app_rules_enabled))
        tk.Checkbutton(
            body,
            text="Tự động chuyển hồ sơ trợ năng theo cửa sổ ứng dụng đang mở",
            variable=self.var_enabled,
            bg=_BG_DARK,
            fg=_FG_PRIMARY,
            selectcolor=_BG_INPUT,
            activebackground=_BG_DARK,
            activeforeground=_ACCENT_CYAN,
            font=("Segoe UI", 9, "bold"),
        ).pack(anchor="w", pady=(0, 10))

        row_key = tk.Frame(body, bg=_BG_DARK)
        row_key.pack(fill="x", pady=4)
        tk.Label(row_key, text="Nhóm / tên .exe:", fg=_FG_SECONDARY, bg=_BG_DARK, font=("Segoe UI", 9), width=16, anchor="w").pack(side="left")
        presets = [p.category for p in list_builtin_app_profiles()]
        existing_custom = sorted(k for k in (profile.accessibility.per_app_rules or {}).keys() if k not in presets)
        self.var_target = tk.StringVar(value=active_app.category if active_app else "browser")
        self.cmb_target = ttk.Combobox(row_key, textvariable=self.var_target, values=presets + existing_custom)
        self.cmb_target.pack(side="left", fill="x", expand=True)
        self.cmb_target.bind("<<ComboboxSelected>>", lambda _e: self._load_rule_fields())

        self.var_sens = tk.DoubleVar(value=1.0)
        self.var_dwell = tk.DoubleVar(value=float(profile.dwell.hold_sec))
        self.var_dwell_en = tk.BooleanVar(value=True)
        self.var_blink_mode = tk.StringVar(value="normal")
        self.var_sniper = tk.DoubleVar(value=float(profile.filter.sniper_speed_scale))
        self.var_radial = tk.StringVar(value="general")

        def _num_row(label: str, var: tk.Variable, lo: float, hi: float, step: float) -> None:
            r = tk.Frame(body, bg=_BG_DARK)
            r.pack(fill="x", pady=4)
            tk.Label(r, text=label, fg=_FG_SECONDARY, bg=_BG_DARK, font=("Segoe UI", 9), width=16, anchor="w").pack(side="left")
            tk.Spinbox(
                r,
                from_=lo,
                to=hi,
                increment=step,
                textvariable=var,
                bg=_BG_INPUT,
                fg=_FG_PRIMARY,
                buttonbackground="#334155",
                relief="flat",
                width=12,
                font=("Consolas", 9),
            ).pack(side="left")

        _num_row("Độ nhạy đầu (x):", self.var_sens, 0.5, 1.8, 0.05)
        _num_row("Thời gian Dwell (s):", self.var_dwell, 0.2, 3.0, 0.05)
        _num_row("Tốc độ Ngắm tinh:", self.var_sniper, 0.1, 0.8, 0.02)

        row_blink = tk.Frame(body, bg=_BG_DARK)
        row_blink.pack(fill="x", pady=4)
        tk.Label(row_blink, text="Chế độ nháy mắt:", fg=_FG_SECONDARY, bg=_BG_DARK, font=("Segoe UI", 9), width=16, anchor="w").pack(side="left")
        ttk.Combobox(row_blink, textvariable=self.var_blink_mode, values=["normal", "relaxed", "precise", "off"], state="readonly", width=14).pack(side="left")
        tk.Checkbutton(
            row_blink,
            text="Bật Dwell",
            variable=self.var_dwell_en,
            bg=_BG_DARK,
            fg=_FG_SECONDARY,
            selectcolor=_BG_INPUT,
            activebackground=_BG_DARK,
            font=("Segoe UI", 9),
        ).pack(side="left", padx=(14, 0))

        row_rad = tk.Frame(body, bg=_BG_DARK)
        row_rad.pack(fill="x", pady=4)
        tk.Label(row_rad, text="Trang Radial Menu:", fg=_FG_SECONDARY, bg=_BG_DARK, font=("Segoe UI", 9), width=16, anchor="w").pack(side="left")
        ttk.Combobox(row_rad, textvariable=self.var_radial, values=["general", "browser", "editor", "media", "spreadsheet", "window"], state="readonly", width=14).pack(side="left")

        self.lbl_msg = tk.Label(body, text="", fg="#86efac", bg=_BG_DARK, font=("Segoe UI", 8), anchor="w")
        self.lbl_msg.pack(fill="x", pady=(10, 0))

        footer = tk.Frame(self.win, bg=_BG_CARD, padx=16, pady=10)
        footer.pack(fill="x")
        tk.Button(
            footer,
            text="Xóa tùy biến mục này",
            command=self._delete_current_rule,
            bg="#991b1b",
            fg="#ffffff",
            relief="flat",
            padx=10,
            pady=5,
            font=("Segoe UI", 8, "bold"),
        ).pack(side="left")
        tk.Button(
            footer,
            text="Đóng",
            command=self.close,
            bg="#334155",
            fg=_FG_PRIMARY,
            relief="flat",
            padx=12,
            pady=5,
            font=("Segoe UI", 9),
        ).pack(side="right", padx=(6, 0))
        tk.Button(
            footer,
            text="Lưu quy tắc",
            command=self._save_current_rule,
            bg="#15803d",
            fg="#ffffff",
            relief="flat",
            padx=14,
            pady=5,
            font=("Segoe UI", 9, "bold"),
        ).pack(side="right")

        self._load_rule_fields()

    def _load_rule_fields(self) -> None:
        key = self.var_target.get().strip().lower()
        custom = (self._profile.accessibility.per_app_rules or {}).get(key, {})
        builtin = BUILTIN_APP_PROFILES.get(key, BUILTIN_APP_PROFILES["general"])
        self.var_sens.set(float(custom.get("sensitivity_scale", builtin.sensitivity_scale)))
        self.var_dwell.set(float(custom.get("dwell_hold_sec", builtin.dwell_hold_sec or self._profile.dwell.hold_sec)))
        self.var_dwell_en.set(bool(custom.get("dwell_enabled", True if builtin.dwell_enabled is None else builtin.dwell_enabled)))
        self.var_blink_mode.set(str(custom.get("blink_mode", builtin.blink_mode)))
        self.var_sniper.set(float(custom.get("sniper_speed_scale", builtin.sniper_speed_scale or self._profile.filter.sniper_speed_scale)))
        self.var_radial.set(str(custom.get("radial_page", builtin.radial_page)))

    def _save_current_rule(self) -> None:
        key = self.var_target.get().strip().lower()
        try:
            sens = round(float(self.var_sens.get()), 2)
            dwell = round(float(self.var_dwell.get()), 2)
            sniper = round(float(self.var_sniper.get()), 2)
        except (tk.TclError, ValueError):
            self.lbl_msg.configure(text="Giá trị số không hợp lệ — hãy nhập số thực hợp lệ.", fg="#fca5a5")
            return
        self._profile.accessibility.per_app_rules_enabled = bool(self.var_enabled.get())
        if key:
            self._profile.accessibility.per_app_rules[key] = {
                "sensitivity_scale": sens,
                "dwell_hold_sec": dwell,
                "dwell_enabled": bool(self.var_dwell_en.get()),
                "blink_mode": str(self.var_blink_mode.get()).strip().lower(),
                "sniper_speed_scale": sniper,
                "radial_page": str(self.var_radial.get()).strip().lower(),
            }
        self._profile.validate()
        self.lbl_msg.configure(text=f"Đã lưu quy tắc cho '{key or 'hệ thống'}'!", fg="#86efac")
        if self._on_saved is not None:
            try:
                self._on_saved()
            except Exception:
                pass

    def _delete_current_rule(self) -> None:
        key = self.var_target.get().strip().lower()
        self._profile.accessibility.per_app_rules_enabled = bool(self.var_enabled.get())
        removed = self._profile.accessibility.per_app_rules.pop(key, None)
        self._profile.validate()
        self._load_rule_fields()
        self.lbl_msg.configure(
            text=f"Đã xóa tùy biến riêng cho '{key}' (về mặc định)." if removed is not None else f"Mục '{key}' đang dùng mặc định.",
            fg="#fde68a",
        )
        if self._on_saved is not None:
            try:
                self._on_saved()
            except Exception:
                pass

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self.win.destroy()
        except Exception:
            pass
        if self._on_close_cb is not None:
            try:
                self._on_close_cb()
            except Exception:
                pass


class WellnessDashboardDialog:
    """Bảng điều khiển Sức khỏe Công thái học & Phiên Lâm sàng + Xuất CSV 1 chạm."""

    def __init__(
        self,
        parent: tk.Misc,
        store: WellnessLogStore,
        *,
        live_snapshot: Optional[WellnessSnapshot] = None,
        live_tracker: Optional[WellnessSessionTracker] = None,
        on_close: Optional[Callable[[], None]] = None,
    ) -> None:
        self._store = store
        self._live_snapshot = live_snapshot
        self._live_tracker = live_tracker
        self._on_close_cb = on_close
        self._closed = False

        self.win = tk.Toplevel(parent)
        _apply_dialog_chrome(self.win, "SENSE v5.1 — Sức khỏe Công thái học & Phiên Lâm sàng", 720, 480)
        self.win.protocol("WM_DELETE_WINDOW", self.close)

        header = tk.Frame(self.win, bg=_BG_CARD, padx=16, pady=12)
        header.pack(fill="x")
        tk.Label(
            header,
            text="Bảng Sức khỏe Mắt, Tư thế Cổ & Phiên Lâm sàng",
            fg=_FG_PRIMARY,
            bg=_BG_CARD,
            font=("Segoe UI", 12, "bold"),
        ).pack(anchor="w")
        tk.Label(
            header,
            text=f"Nhật ký cục bộ: {store.log_path}",
            fg=_ACCENT_CYAN,
            bg=_BG_CARD,
            font=("Consolas", 8),
        ).pack(anchor="w", pady=(2, 0))

        self._kpi_frame = tk.Frame(self.win, bg=_BG_DARK, padx=16, pady=8)
        self._kpi_frame.pack(fill="x")
        self._lbl_live = tk.Label(self._kpi_frame, text="", fg="#86efac", bg=_BG_CARD, font=("Consolas", 9), padx=10, pady=8, anchor="w", justify="left")
        self._lbl_live.pack(fill="x")

        table_box = tk.Frame(self.win, bg=_BG_DARK, padx=16, pady=4)
        table_box.pack(fill="both", expand=True)

        cols = ("date", "sessions", "mins", "bpm", "pitch", "dwell", "voice", "qual", "comfort")
        self.tree = ttk.Treeview(table_box, columns=cols, show="headings", height=10)
        headers = {
            "date": ("Ngày", 90),
            "sessions": ("Phiên", 50),
            "mins": ("Phút", 58),
            "bpm": ("Chớp/ph", 68),
            "pitch": ("Cổ TB°", 64),
            "dwell": ("Dwell", 54),
            "voice": ("Voice", 54),
            "qual": ("Tín hiệu", 64),
            "comfort": ("Thoải mái", 72),
        }
        for cid, (title, w) in headers.items():
            self.tree.heading(cid, text=title)
            self.tree.column(cid, width=w, anchor="center")

        yscroll = ttk.Scrollbar(table_box, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=yscroll.set)
        yscroll.pack(side="right", fill="y")
        self.tree.pack(side="left", fill="both", expand=True)

        self._lbl_status = tk.Label(self.win, text="", fg=_ACCENT_CYAN, bg=_BG_DARK, font=("Segoe UI", 8), padx=16, anchor="w")
        self._lbl_status.pack(fill="x", pady=(4, 2))

        footer = tk.Frame(self.win, bg=_BG_CARD, padx=16, pady=10)
        footer.pack(fill="x")
        tk.Button(
            footer,
            text="Lưu phiên hiện tại",
            command=self._save_live_snapshot,
            bg="#0369a1",
            fg="#ffffff",
            relief="flat",
            padx=12,
            pady=5,
            font=("Segoe UI", 8, "bold"),
        ).pack(side="left", padx=(0, 6))
        tk.Button(
            footer,
            text="Xuất CSV (1-Click)",
            command=self._export_csv_one_click,
            bg="#15803d",
            fg="#ffffff",
            relief="flat",
            padx=12,
            pady=5,
            font=("Segoe UI", 8, "bold"),
        ).pack(side="left", padx=(0, 6))
        tk.Button(
            footer,
            text="Đóng",
            command=self.close,
            bg="#334155",
            fg=_FG_PRIMARY,
            relief="flat",
            padx=14,
            pady=5,
            font=("Segoe UI", 9),
        ).pack(side="right")

        self.refresh()

    def refresh(self) -> None:
        if self._closed:
            return
        recs = self._store.load_records()
        daily = self._store.aggregate_daily(recs)
        overall = self._store.overall_summary(recs)

        live_line = "Phiên hiện tại: chưa có dữ liệu"
        if self._live_snapshot is not None and self._live_tracker is not None:
            s = self._live_snapshot
            tr = self._live_tracker
            comfort = compute_comfort_score(
                blinks_per_min=s.blinks_per_min,
                neck_strain_ratio=s.neck_strain_sec / max(1.0, s.session_duration_sec),
                avg_quality_score=tr.avg_quality_score,
            )
            live_line = (
                f"Phiên hiện tại: {s.session_duration_sec/60.0:.1f} ph · Chớp {s.blinks_per_min:.1f}/ph · "
                f"Cổ TB {tr.avg_neck_pitch_deg:+.1f}° · Dwell {tr.dwell_clicks} / Voice {tr.voice_commands + tr.voice_dictations} · "
                f"Tín hiệu {tr.avg_quality_score:.0f}/100 · Thoải mái {comfort:.0f}/100"
            )
        hist_line = (
            f"Lịch sử ({overall['total_sessions']} phiên / {overall['total_days']} ngày): "
            f"Chớp TB {overall['mean_blinks_per_min']:.1f}/ph · Cổ TB {overall['mean_neck_pitch_deg']:+.1f}° · "
            f"Điểm thoải mái TB {overall['comfort_score']:.1f}/100"
        )
        self._lbl_live.configure(text=f"{live_line}\n{hist_line}")

        for iid in self.tree.get_children():
            self.tree.delete(iid)
        for row in daily[:30]:
            self.tree.insert(
                "",
                "end",
                values=(
                    row.date,
                    row.session_count,
                    f"{row.total_duration_min:.1f}",
                    f"{row.mean_blinks_per_min:.1f}",
                    f"{row.mean_neck_pitch_deg:+.1f}",
                    row.total_dwell_clicks,
                    row.total_voice_actions,
                    f"{row.mean_quality_score:.0f}",
                    f"{row.comfort_score:.1f}",
                ),
            )

    def _save_live_snapshot(self) -> None:
        if self._live_snapshot is None or self._live_tracker is None:
            self._lbl_status.configure(text="Không có phiên hoạt động để lưu.", fg="#fbbf24")
            return
        rec = self._live_tracker.build_record(self._live_snapshot)
        try:
            self._store.append_record(rec)
            self._lbl_status.configure(text=f"Đã lưu phiên hiện tại ({rec.duration_sec:.0f}s) vào nhật ký!", fg="#86efac")
            self.refresh()
        except OSError as exc:
            self._lbl_status.configure(text=f"Lỗi lưu nhật ký: {exc}", fg="#f87171")

    def _export_csv_one_click(self) -> None:
        stamp = dt.date.today().strftime("%Y%m%d")
        default_name = f"sense_wellness_daily_{stamp}.csv"
        chosen = filedialog.asksaveasfilename(
            parent=self.win,
            title="Xuất báo cáo sức khỏe công thái học (CSV)",
            initialfile=default_name,
            defaultextension=".csv",
            filetypes=[("CSV UTF-8", "*.csv"), ("All files", "*.*")],
        )
        if not chosen:
            return
        try:
            out = self._store.export_daily_csv(Path(chosen))
            self._lbl_status.configure(text=f"Đã xuất CSV thành công: {out}", fg="#86efac")
        except OSError as exc:
            self._lbl_status.configure(text=f"Lỗi xuất CSV: {exc}", fg="#f87171")

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self.win.destroy()
        except Exception:
            pass
        if self._on_close_cb is not None:
            try:
                self._on_close_cb()
            except Exception:
                pass
