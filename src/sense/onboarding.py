"""Bốn bước làm quen cho người mở SENSE lần đầu."""

from __future__ import annotations

from dataclasses import dataclass
import threading
import tkinter as tk
from tkinter import ttk
from typing import Callable, Dict, List, Optional, Tuple

from .config import SenseProfile, apply_profile_preset, list_profile_presets, resolve_app_icon_path
from .device_manager import DeviceInfo, list_cameras, list_microphones
from .look import CARD, CORAL, INK, LINE, MUTED, PAPER, SUN, CongTac, Nut, font, load_fonts, ui_scale
from .model_manager import download_model, get_model_statuses

WIZARD_PRESET_CARDS: List[Tuple[str, str, str]] = list_profile_presets()

WIDTH = 560.0
HEIGHT = 650.0
PAD = 24.0
TITLES = ("Bạn muốn điều khiển thế nào?", "Chọn camera và micro", "Làm quen với bạn", "Xong rồi")

# Hai tệp nhận dạng cần tải một lần: (mã, để làm gì, dung lượng cho người đọc)
DOWNLOADS: Tuple[Tuple[str, str, str], ...] = (
    ("face_landmarker", "Nhận khuôn mặt", "4 MB"),
    ("vosk_vn_small", "Nghe tiếng Việt không cần mạng", "32 MB"),
)

GUIDE_IDLE = "Mỗi lần đo chừng mười giây, làm theo chữ hiện ở đây."

LAST_WORDS: Tuple[Tuple[str, str], ...] = (
    ("Muốn dừng ngay", "Nhắm cả hai mắt một lúc hoặc nhấn F8."),
    ("Muốn lấy lại chuột", "Cứ cầm chuột thật lên, SENSE nhường liền."),
    ("Muốn mở menu tròn", "Đưa con trỏ vào góc trên bên trái rồi giữ yên, hoặc nhấn F9."),
)


@dataclass
class WizardState:
    """Những gì người dùng đã chọn trong bốn bước."""

    preset_id: str = "balanced"
    camera_index: int = 0
    microphone_index: int = -1
    magnetic_snap_enabled: bool = True
    simple_mode: bool = True
    minimize_to_tray: bool = True
    autostart_windows: bool = False


def apply_wizard_state_to_profile(profile: SenseProfile, state: WizardState) -> SenseProfile:
    """Đưa các lựa chọn vào hồ sơ, giữ nguyên những gì đã căn chỉnh."""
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
    """Cửa sổ bốn bước; người gọi truyền vào các hàm căn chỉnh và nhận kết quả ở bước cuối."""

    def __init__(
        self,
        parent: tk.Misc,
        profile: SenseProfile,
        *,
        on_complete: Optional[Callable[[WizardState], None]] = None,
        on_start_head_calib: Optional[Callable[[], None]] = None,
        on_start_ear_calib: Optional[Callable[[], None]] = None,
        on_close: Optional[Callable[[], None]] = None,
        on_downloaded: Optional[Callable[[str], None]] = None,
    ) -> None:
        self._parent = parent
        self._profile = profile
        self._on_complete = on_complete
        self._on_start_head_calib = on_start_head_calib
        self._on_start_ear_calib = on_start_ear_calib
        self._on_close_cb = on_close
        self._on_downloaded = on_downloaded
        self._closed = False
        self._step = 0
        self._cameras: List[DeviceInfo] = list_cameras(probe_cv2=False)
        self._mics: List[DeviceInfo] = list_microphones()
        self._downloads: Dict[str, str] = {}
        self._cancel = threading.Event()
        self._guide: Optional[tk.Label] = None

        load_fonts()
        self.win = tk.Toplevel(parent)
        self._k = ui_scale(self.win)
        self.win.title("Làm quen với SENSE")
        icon_p = resolve_app_icon_path()
        if icon_p is not None:
            try:
                self.win.iconbitmap(str(icon_p))
            except tk.TclError:
                pass
        self.win.configure(bg=PAPER)
        # Đủ cao cho bước dài nhất, nhưng không vượt màn hình thấp.
        tall = min(self._u(HEIGHT), self.win.winfo_screenheight() - self._u(90))
        self.win.geometry(f"{self._u(WIDTH)}x{tall}+{self._u(520)}+{self._u(20)}")
        self.win.resizable(False, False)
        self.win.attributes("-topmost", True)
        self.win.protocol("WM_DELETE_WINDOW", self.close)

        self.var_preset = tk.StringVar(value=profile.accessibility.preset)
        self.var_cam = tk.StringVar(value=self._name_of(self._cameras, profile.camera_index))
        self.var_mic = tk.StringVar(value=self._name_of(self._mics, profile.voice.microphone_index))
        self.var_snap = tk.BooleanVar(value=bool(profile.accessibility.magnetic_snap_enabled))
        self.var_simple = tk.BooleanVar(value=True)
        self.var_tray = tk.BooleanVar(value=bool(profile.accessibility.minimize_to_tray))
        self.var_autostart = tk.BooleanVar(value=bool(profile.accessibility.autostart_windows))

        head = tk.Frame(self.win, bg=PAPER)
        head.pack(fill="x", padx=self._u(PAD), pady=(self._u(18), 0))
        self._dots = tk.Canvas(head, height=self._u(10), bg=PAPER, highlightthickness=0, bd=0)
        self._dots.pack(fill="x")
        self._lbl_title = tk.Label(head, bg=PAPER, fg=INK, font=font(self.win, 27, True), anchor="w")
        self._lbl_title.pack(fill="x", pady=(self._u(12), 0))

        foot = tk.Frame(self.win, bg=PAPER)
        foot.pack(side="bottom", fill="x", padx=self._u(PAD), pady=self._u(18))
        self._btn_next = Nut(foot, "Tiếp tục", self._go_next, 190, 56, "main", size=19)
        self._btn_next.pack(side="right")
        self._btn_back = Nut(foot, "Quay lại", self._go_back, 130, 56, "quiet", size=17)
        self._btn_back.pack(side="left")

        self._content = tk.Frame(self.win, bg=PAPER)
        self._content.pack(fill="both", expand=True, padx=self._u(PAD), pady=(self._u(14), 0))
        self._render_step()

    # ---- tiện ích ----------------------------------------------------------------
    def _u(self, units: float) -> int:
        return int(round(units * self._k))

    @staticmethod
    def _name_of(devices: List[DeviceInfo], index: int) -> str:
        chosen = next((d for d in devices if d.index == index), devices[0] if devices else None)
        return chosen.name if chosen is not None else ""

    @staticmethod
    def _index_of(devices: List[DeviceInfo], name: str, fallback: int) -> int:
        return next((d.index for d in devices if d.name == name), fallback)

    def _words(self, text: str, size: float = 16, bold: bool = False, fg: str = INK, top: float = 0) -> tk.Label:
        label = tk.Label(
            self._content,
            text=text,
            bg=PAPER,
            fg=fg,
            font=font(self.win, size, bold),
            anchor="w",
            justify="left",
            wraplength=self._u(WIDTH - PAD * 2),
        )
        label.pack(fill="x", pady=(self._u(top), 0))
        return label

    # ---- từng bước ------------------------------------------------------------------
    def _render_step(self) -> None:
        for child in self._content.winfo_children():
            child.destroy()
        self._guide = None
        self._dots.delete("all")
        part = (WIDTH - PAD * 2 - 24) / 4
        for i in range(4):
            x = self._u(i * (part + 8))
            self._dots.create_rectangle(
                x, self._u(2), x + self._u(part), self._u(8), width=0, fill=INK if i <= self._step else LINE
            )
        self._lbl_title.configure(text=TITLES[self._step])
        self._btn_back.configure(text="Bỏ qua" if self._step == 0 else "Quay lại")
        self._btn_next.configure(text="Bắt đầu" if self._step == 3 else "Tiếp tục")
        (self._step_way, self._step_devices, self._step_tune, self._step_done)[self._step]()

    def _step_way(self) -> None:
        self._cards: Dict[str, Tuple[tk.Frame, List[tk.Label]]] = {}
        for pid, title, words in WIZARD_PRESET_CARDS:
            card = tk.Frame(self._content, bg=CARD, cursor="hand2", takefocus=1, highlightthickness=self._u(2))
            card.pack(fill="x", pady=self._u(4))
            labels = [
                tk.Label(card, text=title, font=font(self.win, 19, True), fg=INK, anchor="w"),
                tk.Label(card, text=words, font=font(self.win, 16), fg=INK, anchor="w", justify="left"),
            ]
            labels[0].pack(fill="x", padx=self._u(16), pady=(self._u(10), 0))
            labels[1].configure(wraplength=self._u(WIDTH - PAD * 2 - 40))
            labels[1].pack(fill="x", padx=self._u(16), pady=(0, self._u(10)))
            for widget in (card, *labels):
                widget.bind("<Button-1>", lambda _e, p=pid: self._pick_way(p))
            card.bind("<Return>", lambda _e, p=pid: self._pick_way(p))
            card.bind("<space>", lambda _e, p=pid: self._pick_way(p))
            self._cards[pid] = (card, labels)
        self._pick_way(self.var_preset.get())

    def _pick_way(self, pid: str) -> None:
        self.var_preset.set(pid)
        for key, (card, labels) in self._cards.items():
            ground = SUN if key == pid else CARD
            card.configure(bg=ground, highlightbackground=INK if key == pid else CARD, highlightcolor=INK)
            for label in labels:
                label.configure(bg=ground)

    def _step_devices(self) -> None:
        for title, var, devices in (("Camera", self.var_cam, self._cameras), ("Micro", self.var_mic, self._mics)):
            self._words(title, 18, True, top=2 if title == "Camera" else 14)
            box = ttk.Combobox(
                self._content,
                textvariable=var,
                values=[d.name for d in devices],
                state="readonly",
                style="Sense.TCombobox",
                font=font(self.win, 16),
            )
            box.pack(fill="x", pady=(self._u(6), 0))
        self._words("Đặt camera ngang tầm mắt, ánh sáng ở phía trước mặt.", 15, fg=MUTED, top=8)

        self._words("Cần tải một lần", 18, True, top=18)
        self._download_nuts: Dict[str, Nut] = {}
        try:
            ready = {st.spec.model_id for st in get_model_statuses() if st.installed}
        except OSError:
            ready = set()
        for model_id, purpose, size in DOWNLOADS:
            row = tk.Frame(self._content, bg=PAPER)
            row.pack(fill="x", pady=self._u(4))
            tk.Label(row, text=purpose, bg=PAPER, fg=INK, font=font(self.win, 16), anchor="w").pack(side="left")
            nut = Nut(row, "", lambda m=model_id: self._download(m), 150, 46, "plain", size=16)
            nut.pack(side="right")
            self._download_nuts[model_id] = nut
            if model_id in ready:
                self._downloads[model_id] = "Đã có"
            self._downloads.setdefault(model_id, f"Tải {size}")
        self._show_downloads()

    def _show_downloads(self) -> None:
        for model_id, nut in getattr(self, "_download_nuts", {}).items():
            words = self._downloads[model_id]
            try:
                nut.dress("quiet" if words == "Đã có" else "plain", words)
            except tk.TclError:
                pass

    def _download(self, model_id: str) -> None:
        words = self._downloads[model_id]
        if words == "Đã có" or words.endswith("%"):
            return
        self._downloads[model_id] = "Đang tải 0%"
        self._show_downloads()
        state = {"percent": 0, "done": False, "error": ""}

        def progress(got: int, total: int) -> None:
            state["percent"] = int(got * 100 / total) if total else 0

        def work() -> None:
            try:
                download_model(model_id, progress_cb=progress, cancel_event=self._cancel)
            except Exception as exc:
                state["error"] = str(exc) or "?"
            state["done"] = True

        def watch() -> None:
            if self._closed:
                return
            if not state["done"]:
                self._downloads[model_id] = f"Đang tải {state['percent']}%"
                self.win.after(200, watch)
            elif state["error"]:
                self._downloads[model_id] = "Tải lại"
                self._words("Tải chưa được. Kiểm tra mạng rồi thử lại nhé.", 15, fg=CORAL, top=4)
            else:
                self._downloads[model_id] = "Đã có"
                if self._on_downloaded is not None:
                    self._on_downloaded(model_id)
            self._show_downloads()

        threading.Thread(target=work, daemon=True, name=f"sense-download-{model_id}").start()
        self.win.after(200, watch)

    def _step_tune(self) -> None:
        self._words("SENSE cần biết đầu bạn xoay được tới đâu và mắt bạn nháy thế nào. Làm sau cũng được.", 16)
        row = tk.Frame(self._content, bg=PAPER)
        row.pack(fill="x", pady=(self._u(12), 0))
        half = (WIDTH - PAD * 2 - 10) / 2
        for i, (text, command) in enumerate(
            (("Đo độ xoay đầu", self._on_start_head_calib), ("Đo nháy mắt", self._on_start_ear_calib))
        ):
            Nut(row, text, command or (lambda: None), half, 60, "plain", size=18).pack(
                side="left", padx=(0 if i == 0 else self._u(10), 0)
            )
        self._guide = self._words(GUIDE_IDLE, 20, True, top=12)
        self._guide.configure(height=2, anchor="nw")
        for var, text in (
            (self.var_snap, "Con trỏ tự bám vào nút khi ở gần"),
            (self.var_simple, "Chỉ hiện những thứ cần dùng"),
            (self.var_tray, "Bấm đóng thì thu xuống khay, không tắt hẳn"),
            (self.var_autostart, "Mở SENSE cùng Windows"),
        ):
            CongTac(self._content, text, var, wrap=WIDTH - PAD * 2 - 70).pack(fill="x", pady=self._u(2))

    def _step_done(self) -> None:
        self._words("Ba điều nên nhớ:", 17)
        for title, words in LAST_WORDS:
            self._words(title, 19, True, top=16)
            self._words(words, 17, fg=MUTED, top=2)
        self._words(
            "Lúc đầu SENSE ở chế độ tập, chuột thật chưa nhúc nhích. Quen tay rồi hãy bấm Dùng chuột thật.",
            17,
            top=22,
        )

    def guide(self, words: str) -> None:
        """Câu hướng dẫn trong lúc đang đo ở bước ba."""
        words = words or GUIDE_IDLE
        if self._guide is not None and not self._closed and self._guide.cget("text") != words:
            self._guide.configure(text=words)

    # ---- đi tới, đi lui -----------------------------------------------------------------
    def _go_back(self) -> None:
        if self._step == 0:
            self.close()
            return
        self._step -= 1
        self._render_step()

    def _go_next(self) -> None:
        if self._step < 3:
            self._step += 1
            self._render_step()
            return
        state = WizardState(
            preset_id=self.var_preset.get(),
            camera_index=self._index_of(self._cameras, self.var_cam.get(), 0),
            microphone_index=self._index_of(self._mics, self.var_mic.get(), -1),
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
        cancel = getattr(self, "_cancel", None)
        if cancel is not None:
            cancel.set()
        try:
            self.win.destroy()
        except Exception:
            pass
        if self._on_close_cb is not None:
            try:
                self._on_close_cb()
            except Exception:
                pass
