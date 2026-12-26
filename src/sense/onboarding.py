"""Trình hướng dẫn thiết lập lần đầu (Onboarding & Setup Wizard 4 bước) cho người dùng cuối."""

from __future__ import annotations

from dataclasses import dataclass
import queue
import threading
import tkinter as tk
from tkinter import ttk
from typing import Callable, List, Optional, Tuple

from .config import SenseProfile, apply_profile_preset, resolve_app_icon_path
from .device_manager import DeviceInfo, list_cameras, list_microphones
from .model_manager import get_model_statuses
from .model_manager_ui import ModelManagerDialog

WIZARD_PRESET_CARDS: List[Tuple[str, str, str]] = [
    (
        "balanced",
        "Cân bằng (Khuyên dùng)",
        "Tốc độ quay đầu tự nhiên, chống rung vừa phải, bấm giữ (Dwell) chính xác.",
    ),
    (
        "tremor_assist",
        "Chống run đầu / cổ",
        "Lọc rung sâu hơn, vùng bấm rộng hơn và giữ tiến độ ổn định khi đầu rung nhẹ.",
    ),
    (
        "limited_neck",
        "Biên độ xoay cổ hẹp",
        "Nhạy hơn với chuyển động đầu nhỏ, không cần quay cổ nhiều vẫn tới đủ màn hình.",
    ),
    (
        "dwell_only",
        "Chỉ dùng mắt / đầu (Tắt micro)",
        "Không cần giọng nói: tối ưu bấm giữ Dwell, menu góc nóng và bàn phím ảo.",
    ),
]


@dataclass
class WizardState:
    """Lựa chọn của người dùng trong quá trình hướng dẫn 4 bước."""

    preset_id: str = "balanced"
    camera_index: int = 0
    microphone_index: int = -1
    magnetic_snap_enabled: bool = True
    simple_mode: bool = True
    minimize_to_tray: bool = True
    autostart_windows: bool = False


def apply_wizard_state_to_profile(profile: SenseProfile, state: WizardState) -> SenseProfile:
    """Áp dụng kết quả từ Onboarding Wizard lên ``SenseProfile`` (bảo toàn thông số hiệu chuẩn)."""
    apply_profile_preset(profile, state.preset_id, preserve_name=True)
    profile.camera_index = int(state.camera_index)
    profile.voice.microphone_index = int(state.microphone_index)
    profile.accessibility.magnetic_snap_enabled = bool(state.magnetic_snap_enabled)
    profile.accessibility.simple_mode = bool(state.simple_mode)
    profile.accessibility.minimize_to_tray = bool(state.minimize_to_tray)
    profile.accessibility.autostart_windows = bool(state.autostart_windows)
    profile.accessibility.onboarding_completed = True
    return profile.validate()


class OnboardingWizardDialog:
    """Cửa sổ hướng dẫn 4 bước: Nhu cầu -> Thiết bị -> Hiệu chuẩn & An toàn -> Hoàn tất."""

    def __init__(
        self,
        parent: tk.Misc,
        profile: SenseProfile,
        *,
        on_complete: Optional[Callable[[WizardState], None]] = None,
        on_start_head_calib: Optional[Callable[[], None]] = None,
        on_start_ear_calib: Optional[Callable[[], None]] = None,
        on_close: Optional[Callable[[], None]] = None,
    ) -> None:
        self._parent = parent
        self._profile = profile
        self._on_complete = on_complete
        self._on_start_head_calib = on_start_head_calib
        self._on_start_ear_calib = on_start_ear_calib
        self._on_close_cb = on_close
        self._closed = False
        self._ui_queue: "queue.SimpleQueue[Callable[[], None]]" = queue.SimpleQueue()

        self._step = 0
        self._cameras: List[DeviceInfo] = list_cameras(probe_cv2=False)
        self._mics: List[DeviceInfo] = list_microphones()
        self._probing_cameras = False
        self._model_dialog: Optional[ModelManagerDialog] = None
        self._cmb_cam: Optional[ttk.Combobox] = None
        self._lbl_cam_probe: Optional[tk.Label] = None
        self._btn_probe_cam: Optional[tk.Button] = None
        self._lbl_model_note: Optional[tk.Label] = None

        self.win = tk.Toplevel(parent)
        self.win.title("Hướng dẫn thiết lập SENSE v5.1")
        icon_p = resolve_app_icon_path()
        if icon_p is not None:
            try:
                self.win.iconbitmap(str(icon_p))
            except Exception:
                pass
        self.win.configure(bg="#0b1120")
        sw = max(640, int(self.win.winfo_screenwidth()))
        sh = max(480, int(self.win.winfo_screenheight()))
        init_w = min(580, int(sw * 0.85))
        init_h = min(490, int(sh * 0.85))
        self.win.geometry(f"{init_w}x{init_h}")
        self.win.minsize(min(500, init_w), min(430, init_h))
        self.win.resizable(True, True)
        self.win.attributes("-topmost", True)
        self.win.protocol("WM_DELETE_WINDOW", self.close)

        self.var_preset = tk.StringVar(value="balanced")
        self.var_cam = tk.StringVar(value=self._camera_label_for(profile.camera_index))
        self.var_mic = tk.StringVar(value=self._mic_label_for(profile.voice.microphone_index))
        self.var_snap = tk.BooleanVar(value=bool(profile.accessibility.magnetic_snap_enabled))
        self.var_simple = tk.BooleanVar(value=True)
        self.var_tray = tk.BooleanVar(value=bool(profile.accessibility.minimize_to_tray))
        self.var_autostart = tk.BooleanVar(value=bool(profile.accessibility.autostart_windows))

        self._header = tk.Frame(self.win, bg="#0f172a", padx=18, pady=12)
        self._header.pack(fill="x")
        self._lbl_step = tk.Label(
            self._header,
            text="",
            fg="#38bdf8",
            bg="#0f172a",
            font=("Segoe UI", 9, "bold"),
        )
        self._lbl_step.pack(anchor="w")
        self._lbl_title = tk.Label(
            self._header,
            text="",
            fg="#f8fafc",
            bg="#0f172a",
            font=("Segoe UI", 13, "bold"),
        )
        self._lbl_title.pack(anchor="w", pady=(2, 0))

        self._content = tk.Frame(self.win, bg="#0b1120", padx=20, pady=16)
        self._content.pack(fill="both", expand=True)

        footer = tk.Frame(self.win, bg="#0f172a", padx=18, pady=10)
        footer.pack(fill="x")
        self._btn_skip = tk.Button(
            footer,
            text="Bỏ qua",
            command=self.close,
            bg="#1e293b",
            fg="#cbd5e1",
            activebackground="#334155",
            activeforeground="#f8fafc",
            relief="flat",
            padx=12,
            pady=6,
            font=("Segoe UI", 9),
        )
        self._btn_skip.pack(side="left")

        self._btn_next = tk.Button(
            footer,
            text="Tiếp tục",
            command=self._go_next,
            bg="#0284c7",
            fg="#ffffff",
            activebackground="#0369a1",
            activeforeground="#ffffff",
            relief="flat",
            padx=16,
            pady=6,
            font=("Segoe UI", 9, "bold"),
        )
        self._btn_next.pack(side="right")

        self._btn_back = tk.Button(
            footer,
            text="Quay lại",
            command=self._go_back,
            bg="#334155",
            fg="#f8fafc",
            activebackground="#475569",
            activeforeground="#ffffff",
            relief="flat",
            padx=12,
            pady=6,
            font=("Segoe UI", 9),
        )
        self._btn_back.pack(side="right", padx=(0, 8))

        self._render_step()

    def _camera_label_for(self, index: int) -> str:
        for d in self._cameras:
            if d.index == index:
                return d.name
        return self._cameras[0].name if self._cameras else "Camera 0 (Mặc định)"

    def _mic_label_for(self, index: int) -> str:
        for d in self._mics:
            if d.index == index:
                return d.name
        return self._mics[0].name if self._mics else "Mặc định hệ thống"

    def _selected_camera_index(self) -> int:
        chosen = self.var_cam.get()
        for d in self._cameras:
            if d.name == chosen:
                return d.index
        return 0

    def _selected_mic_index(self) -> int:
        chosen = self.var_mic.get()
        for d in self._mics:
            if d.name == chosen:
                return d.index
        return -1

    def _clear_content(self) -> None:
        for child in self._content.winfo_children():
            child.destroy()

    def _render_step(self) -> None:
        self._clear_content()
        self._lbl_step.configure(text=f"Bước {self._step + 1} / 4")
        self._btn_back.configure(state="normal" if self._step > 0 else "disabled")
        self._btn_next.configure(text="Hoàn tất" if self._step == 3 else "Tiếp tục")

        if self._step == 0:
            self._lbl_title.configure(text="Chọn cách điều khiển phù hợp với bạn")
            for pid, title, desc in WIZARD_PRESET_CARDS:
                card = tk.Frame(self._content, bg="#1e293b", padx=12, pady=8)
                card.pack(fill="x", pady=4)
                rb = tk.Radiobutton(
                    card,
                    text=title,
                    variable=self.var_preset,
                    value=pid,
                    bg="#1e293b",
                    fg="#f8fafc",
                    selectcolor="#0f172a",
                    activebackground="#1e293b",
                    activeforeground="#38bdf8",
                    font=("Segoe UI", 10, "bold"),
                    anchor="w",
                )
                rb.pack(fill="x")
                tk.Label(
                    card,
                    text=desc,
                    bg="#1e293b",
                    fg="#cbd5e1",
                    font=("Segoe UI", 8),
                    wraplength=460,
                    justify="left",
                ).pack(anchor="w", padx=(24, 0))
        elif self._step == 1:
            self._lbl_title.configure(text="Chọn Camera và Microphone")
            tk.Label(
                self._content,
                text="Webcam theo dõi khuôn mặt:",
                bg="#0b1120",
                fg="#e2e8f0",
                font=("Segoe UI", 9, "bold"),
            ).pack(anchor="w", pady=(6, 4))
            cam_row = tk.Frame(self._content, bg="#0b1120")
            cam_row.pack(fill="x", pady=(0, 4))
            cmb_cam = ttk.Combobox(
                cam_row,
                textvariable=self.var_cam,
                values=[d.name for d in self._cameras],
                state="readonly",
            )
            cmb_cam.pack(side="left", fill="x", expand=True, padx=(0, 6))
            self._cmb_cam = cmb_cam
            btn_probe = tk.Button(
                cam_row,
                text="Dò camera thật",
                command=self._probe_real_cameras_async,
                bg="#0369a1",
                fg="#ffffff",
                activebackground="#075985",
                relief="flat",
                padx=10,
                pady=3,
                font=("Segoe UI", 8, "bold"),
            )
            btn_probe.pack(side="right")
            self._btn_probe_cam = btn_probe
            self._lbl_cam_probe = tk.Label(
                self._content,
                text="Bấm 'Dò camera thật' nếu bạn cắm nhiều webcam USB.",
                bg="#0b1120",
                fg="#94a3b8",
                font=("Segoe UI", 8),
                anchor="w",
            )
            self._lbl_cam_probe.pack(fill="x", pady=(0, 10))

            tk.Label(
                self._content,
                text="Microphone cho lệnh giọng nói & đọc chính tả:",
                bg="#0b1120",
                fg="#e2e8f0",
                font=("Segoe UI", 9, "bold"),
            ).pack(anchor="w", pady=(2, 4))
            cmb_mic = ttk.Combobox(
                self._content,
                textvariable=self.var_mic,
                values=[d.name for d in self._mics],
                state="readonly",
            )
            cmb_mic.pack(fill="x", pady=(0, 12))

            model_box = tk.Frame(self._content, bg="#0f172a", padx=8, pady=6)
            model_box.pack(fill="x", pady=(2, 8))
            self._lbl_model_note = tk.Label(
                model_box,
                text=self._format_model_status_note(),
                bg="#0f172a",
                fg="#7dd3fc",
                font=("Segoe UI", 8),
                wraplength=420,
                justify="left",
                anchor="w",
            )
            self._lbl_model_note.pack(side="left", fill="x", expand=True)
            tk.Button(
                model_box,
                text="Quản lý Model AI...",
                command=self._open_model_manager,
                bg="#0284c7",
                fg="#ffffff",
                activebackground="#0369a1",
                relief="flat",
                padx=10,
                pady=4,
                font=("Segoe UI", 8, "bold"),
            ).pack(side="right", padx=(8, 0))

            tk.Label(
                self._content,
                text="Mẹo: Đặt webcam ngang tầm mắt và đủ ánh sáng phía trước để con trỏ mượt nhất.",
                bg="#0b1120",
                fg="#94a3b8",
                font=("Segoe UI", 8, "italic"),
                wraplength=480,
                justify="left",
            ).pack(anchor="w", pady=(6, 0))
        elif self._step == 2:
            self._lbl_title.configure(text="Hiệu chuẩn & Tiện ích an toàn")
            calib_row = tk.Frame(self._content, bg="#0b1120")
            calib_row.pack(fill="x", pady=(4, 14))
            tk.Button(
                calib_row,
                text="Hiệu chuẩn đầu (4s)",
                command=lambda: self._on_start_head_calib() if self._on_start_head_calib else None,
                bg="#0369a1",
                fg="#ffffff",
                activebackground="#075985",
                relief="flat",
                padx=12,
                pady=8,
                font=("Segoe UI", 9, "bold"),
            ).pack(side="left", expand=True, fill="x", padx=(0, 6))
            tk.Button(
                calib_row,
                text="Hiệu chuẩn mắt EAR",
                command=lambda: self._on_start_ear_calib() if self._on_start_ear_calib else None,
                bg="#6d28d9",
                fg="#ffffff",
                activebackground="#5b21b6",
                relief="flat",
                padx=12,
                pady=8,
                font=("Segoe UI", 9, "bold"),
            ).pack(side="left", expand=True, fill="x")

            opts = [
                (self.var_snap, "Hút mục tiêu thông minh (MSAA) — giảm bấm trượt nút nhỏ"),
                (self.var_simple, "Mở ở Chế độ Đơn giản (gọn gàng, dễ nhìn)"),
                (self.var_tray, "Thu gọn xuống khay hệ thống khi bấm nút đóng cửa sổ"),
                (self.var_autostart, "Tự khởi động SENSE chạy nền cùng Windows"),
            ]
            for var, label in opts:
                tk.Checkbutton(
                    self._content,
                    text=label,
                    variable=var,
                    bg="#0b1120",
                    fg="#e2e8f0",
                    selectcolor="#1e293b",
                    activebackground="#0b1120",
                    activeforeground="#38bdf8",
                    font=("Segoe UI", 9),
                    anchor="w",
                ).pack(fill="x", pady=5)
        else:
            self._lbl_title.configure(text="Sẵn sàng sử dụng SENSE v5.1")
            summary = (
                f"• Chế độ điều khiển: {self.var_preset.get()}\n"
                f"• Camera: {self.var_cam.get()}\n"
                f"• Microphone: {self.var_mic.get()}\n"
                f"• Hút mục tiêu thông minh: {'Bật' if self.var_snap.get() else 'Tắt'}\n"
                f"• Giao diện: {'Đơn giản' if self.var_simple.get() else 'Nâng cao'}\n"
                f"• Khay hệ thống: {'Thu xuống khay khi đóng' if self.var_tray.get() else 'Thoát hẳn'}\n"
                f"• Khởi động cùng Windows: {'Bật' if self.var_autostart.get() else 'Tắt'}\n\n"
                "Phím tắt khẩn cấp:\n"
                "• F8 hoặc nhắm giữ 2 mắt: Tạm dừng / Tiếp tục ngay\n"
                "• F9 hoặc giữ góc trên-trái: Mở Menu nhanh\n"
                "• Di chuột thật bất kỳ lúc nào để giành lại quyền điều khiển."
            )
            tk.Label(
                self._content,
                text=summary,
                bg="#0f172a",
                fg="#e2e8f0",
                font=("Segoe UI", 9),
                justify="left",
                anchor="nw",
                padx=14,
                pady=12,
            ).pack(fill="both", expand=True)

    def _format_model_status_note(self) -> str:
        try:
            statuses = get_model_statuses()
            parts = [
                f"{st.spec.display_name}: {'Đã tải' if st.installed else 'Chưa tải'}"
                for st in statuses
            ]
            return "Model AI offline: " + " | ".join(parts)
        except Exception:
            return "Model AI offline: bấm 'Quản lý Model AI...' để kiểm tra hoặc tải xuống."

    def _open_model_manager(self) -> None:
        if self._model_dialog is not None:
            try:
                self._model_dialog.win.lift()
                return
            except Exception:
                self._model_dialog = None

        def _on_changed() -> None:
            if not self._closed and self._lbl_model_note is not None:
                try:
                    self._lbl_model_note.configure(text=self._format_model_status_note())
                except Exception:
                    pass

        self._model_dialog = ModelManagerDialog(
            self.win,
            on_models_changed=_on_changed,
            on_close=lambda: setattr(self, "_model_dialog", None),
        )

    def _probe_real_cameras_async(self) -> None:
        """Dò webcam thật qua ``list_cameras(probe_cv2=True)`` ở luồng nền để không làm đơ UI."""
        if self._probing_cameras:
            return
        self._probing_cameras = True
        if self._btn_probe_cam is not None:
            try:
                self._btn_probe_cam.configure(state="disabled", text="Đang dò...")
            except Exception:
                pass
        if self._lbl_cam_probe is not None:
            try:
                self._lbl_cam_probe.configure(text="Đang dò các cổng webcam thật...", fg="#38bdf8")
            except Exception:
                pass

        def _worker() -> None:
            probed = list_cameras(probe_cv2=True)

            def _apply() -> None:
                self._probing_cameras = False
                if self._closed:
                    return
                self._cameras = probed
                cur_idx = self._profile.camera_index
                if self._cmb_cam is not None:
                    try:
                        self._cmb_cam.configure(values=[d.name for d in self._cameras])
                        self.var_cam.set(self._camera_label_for(cur_idx))
                    except Exception:
                        pass
                if self._btn_probe_cam is not None:
                    try:
                        self._btn_probe_cam.configure(state="normal", text="Dò camera thật")
                    except Exception:
                        pass
                if self._lbl_cam_probe is not None:
                    avail = sum(1 for c in probed if c.available)
                    try:
                        self._lbl_cam_probe.configure(
                            text=f"Đã tìm thấy {avail} camera khả dụng.",
                            fg="#86efac" if avail > 0 else "#fbbf24",
                        )
                    except Exception:
                        pass

            self._ui_queue.put(_apply)

        threading.Thread(target=_worker, daemon=True, name="sense-probe-cam").start()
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
        if not self._closed and self._probing_cameras:
            try:
                self.win.after(50, self._drain_ui_queue)
            except Exception:
                pass

    def _go_back(self) -> None:
        if self._step > 0:
            self._step -= 1
            self._render_step()

    def _go_next(self) -> None:
        if self._step < 3:
            self._step += 1
            self._render_step()
            return
        state = WizardState(
            preset_id=self.var_preset.get(),
            camera_index=self._selected_camera_index(),
            microphone_index=self._selected_mic_index(),
            magnetic_snap_enabled=bool(self.var_snap.get()),
            simple_mode=bool(self.var_simple.get()),
            minimize_to_tray=bool(self.var_tray.get()),
            autostart_windows=bool(self.var_autostart.get()),
        )
        self.close()
        if self._on_complete is not None:
            self._on_complete(state)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if getattr(self, "_model_dialog", None) is not None:
            try:
                self._model_dialog.close()
            except Exception:
                pass
            self._model_dialog = None
        try:
            self.win.destroy()
        except Exception:
            pass
        if self._on_close_cb is not None:
            try:
                self._on_close_cb()
            except Exception:
                pass
