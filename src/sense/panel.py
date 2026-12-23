"""Cửa sổ chính của SENSE: chiếc gương, câu nói về tình trạng hiện tại và các nút to.

`PanelMixin` chỉ dựng và cập nhật giao diện; mọi hành động nằm ở `SenseHUD` trong `hud.py`.
"""

from __future__ import annotations

import time
import tkinter as tk
from tkinter import ttk
from typing import Any, Callable, Dict, List, Optional, Tuple

from .config import list_profile_presets, list_user_profiles
from .device_manager import list_cameras, list_microphones
from .look import CARD, CORAL, GREEN, INK, LINE, MUTED, PAPER, SUN, SUN_PALE, CongTac, Nut, font, load_fonts, seconds, ui_scale
from .mirror import STYLES, Look, Mirror, eye_openness
from .system_tray import is_autostart_enabled

WIDTH = 468.0
PAD = 14.0
INNER = WIDTH - PAD * 2

TABS: Tuple[Tuple[str, str], ...] = (
    ("dieu_khien", "Điều khiển"),
    ("giong_noi", "Giọng nói"),
    ("chuot", "Chuột"),
    ("may", "Máy"),
    ("so_lieu", "Số liệu"),
)

VOICE_EXAMPLES: Tuple[Tuple[str, str], ...] = (
    ("Nhấp trái", "nhấp chuột vào chỗ đang trỏ"),
    ("Nhấp đúp", "mở tệp hoặc thư mục"),
    ("Cuộn xuống", "xem tiếp trang"),
    ("Bật gõ chữ", "nói gì gõ nấy"),
    ("Tạm dừng", "SENSE nghỉ cho tới khi nghe Tiếp tục"),
)


ACTION_WORDS: Dict[str, str] = {
    "left_click": "Đã nhấp chuột",
    "double_click": "Đã nhấp đúp",
    "right_click": "Đã nhấp chuột phải",
    "middle_click": "Đã nhấp chuột giữa",
    "drag_start": "Đang giữ chuột",
    "drag_end": "Đã thả ra",
    "scroll_up": "Đã cuộn lên",
    "scroll_down": "Đã cuộn xuống",
    "scroll_left": "Đã cuộn sang trái",
    "scroll_right": "Đã cuộn sang phải",
    "copy": "Đã sao chép",
    "paste": "Đã dán",
    "cut": "Đã cắt",
    "save": "Đã lưu",
    "undo": "Đã hoàn tác",
    "redo": "Đã làm lại",
    "select_all": "Đã chọn hết",
    "enter": "Đã xuống dòng",
    "backspace": "Đã xóa một chữ",
    "delete_word": "Đã xóa một từ",
    "delete_line": "Đã xóa cả dòng",
    "delete_chars": "Đã xóa đoạn vừa gõ",
    "replace_last_chars": "Đã sửa đoạn vừa gõ",
    "back": "Đã quay lại trang trước",
    "browser_forward": "Đã đi tới trang sau",
    "new_tab": "Đã mở thẻ mới",
    "close_tab": "Đã đóng thẻ",
    "switch_window": "Đã đổi cửa sổ",
    "win_snap_left": "Đã xếp cửa sổ sang trái",
    "win_snap_right": "Đã xếp cửa sổ sang phải",
    "volume_up": "Đã tăng tiếng",
    "volume_down": "Đã giảm tiếng",
    "volume_mute": "Đã tắt hoặc mở tiếng",
    "media_play_pause": "Đã phát hoặc dừng nhạc",
    "media_next": "Đã sang bài sau",
    "media_prev": "Đã về bài trước",
    "tab": "Đã sang ô sau",
    "shift_tab": "Đã về ô trước",
    "osk": "Đã mở bàn phím của Windows",
}


def describe_action(
    action: str, payload: str = "", *, ok: bool = True, paused: bool = False, blocked: bool = False, dry_run: bool = False, dragging: bool = False
) -> str:
    """Câu báo cho người dùng sau một thao tác."""
    if not ok:
        if paused:
            return "Đang nghỉ nên chưa làm gì. Bấm Tiếp tục trước nhé."
        if blocked:
            return "Windows không cho SENSE bấm vào cửa sổ này."
        return "Chờ một chút rồi thử lại nhé."
    if action == "type_text":
        words = f"Đã gõ: {payload.strip()[:48]}" if payload.strip() else "Đã gõ dấu cách"
    elif action == "toggle_drag":
        words = ACTION_WORDS["drag_start" if dragging else "drag_end"]
    else:
        words = ACTION_WORDS.get(action, "Đã làm xong")
    return words + (" (đang tập, máy không đổi gì)." if dry_run else ".")


def describe_state(
    *,
    paused: bool = False,
    away: bool = False,
    seen: bool = True,
    ever_seen: bool = True,
    override: bool = False,
    blocked: bool = False,
    scrolling: bool = False,
    dragging: bool = False,
    slow: bool = False,
    dry_run: bool = False,
    camera_problem: str = "",
    distance: str = "",
    hold_sec: float = 0.95,
) -> Tuple[str, str]:
    """Đổi trạng thái máy thành một câu tiêu đề và một câu chỉ dẫn cho người dùng."""
    if camera_problem:
        return "Chưa mở được camera", camera_problem
    if paused:
        return "Đang nghỉ", "Nhắm cả hai mắt một lúc, nhấn F8 hoặc bấm Tiếp tục."
    if away:
        return "Không thấy bạn", "SENSE tạm nghỉ. Ngồi lại trước camera là chạy tiếp."
    if not seen:
        if ever_seen:
            return "Mất dấu khuôn mặt", "Nhìn về phía camera một chút nhé."
        return "Đang tìm khuôn mặt", "Ngồi thẳng trước camera, mặt đủ sáng."
    if override:
        return "Đang nhường chuột", "Có người vừa cầm chuột thật. Lát nữa SENSE tiếp tục."
    if blocked:
        return "Windows chặn cửa sổ này", "Nó chạy bằng quyền quản trị. Mở SENSE bằng quyền quản trị để điều khiển."
    if scrolling:
        return "Đang cuộn trang", "Cúi để cuộn xuống, ngẩng để cuộn lên. Quay hẳn sang bên để thôi."
    if dragging:
        return "Đang giữ chuột", "Đưa tới chỗ cần thả rồi giữ yên."
    if distance == "too-close":
        return "Bạn ngồi hơi gần", "Lùi ra một chút, cách màn hình chừng một cánh tay."
    if distance == "too-far":
        return "Bạn ngồi hơi xa", "Lại gần camera hơn để SENSE nhìn rõ."
    if distance == "noisy-pose":
        return "Hình hơi khó nhìn", "Thử bật thêm đèn phía trước, tránh lóa kính."
    if slow:
        return "Đang ngắm chậm", "Con trỏ đi chậm lại để trúng nút nhỏ. Nhấp xong sẽ tự tắt."
    hold = seconds(hold_sec)
    if dry_run:
        return "Đang tập", f"Chuột thật đứng yên. Giữ {hold} giây ở một chỗ để tập nhấp."
    return "Đang theo bạn", f"Giữ yên {hold} giây để nhấp chuột."


class PanelMixin:
    """Dựng giao diện cho `SenseHUD`. Các thuộc tính như `profile`, `controller` do lớp chính tạo."""

    root: tk.Tk
    profile: Any
    controller: Any

    # ---- khung -----------------------------------------------------------------------
    def _build_ui(self) -> None:
        load_fonts()
        self._k = k = ui_scale(self.root)
        self.root.configure(bg=PAPER)
        self._ttk_style()

        self._tab_row = tk.Frame(self.root, bg=PAPER)
        self._tab_row.pack(fill="x", padx=self._u(PAD), pady=(self._u(12), 0))
        self._tab_nuts: Dict[str, Nut] = {}

        self._foot = tk.Frame(self.root, bg=PAPER)
        self._foot.pack(side="bottom", fill="x", padx=self._u(PAD), pady=(0, self._u(12)))
        self.lbl_note = tk.Label(
            self._foot,
            text="",
            bg=PAPER,
            fg=INK,
            font=font(self.root, 15),
            anchor="w",
            justify="left",
            wraplength=self._u(INNER - 4),
        )
        self.lbl_note.pack(fill="x")
        self._note_until = 0.0

        self._pages: Dict[str, tk.Frame] = {}
        self._page_box = tk.Frame(self.root, bg=PAPER)
        self._page_box.pack(fill="both", expand=True, padx=self._u(PAD), pady=self._u(12))
        self._page_box.grid_rowconfigure(0, weight=1)
        self._page_box.grid_columnconfigure(0, weight=1)
        for name, _title in TABS:
            page = tk.Frame(self._page_box, bg=PAPER)
            page.grid(row=0, column=0, sticky="nsew")
            self._pages[name] = page
        self._page_control(self._pages["dieu_khien"])
        self._page_voice(self._pages["giong_noi"])
        self._page_mouse(self._pages["chuot"])
        self._page_device(self._pages["may"])
        self._page_numbers(self._pages["so_lieu"])

        self.tab = "dieu_khien"
        self._mirror_ts = time.perf_counter()
        self._mirror_gap = 0.05
        self._apply_simple_mode_ui()
        self._refresh_dwell_words()

    def _u(self, units: float) -> int:
        """Đơn vị ở mức 100% đổi ra điểm ảnh."""
        return int(round(units * self._k))

    def _ttk_style(self) -> None:
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        words = font(self.root, 16)
        style.configure(
            "Sense.TCombobox",
            fieldbackground=CARD,
            background=CARD,
            foreground=INK,
            arrowcolor=INK,
            bordercolor=LINE,
            lightcolor=CARD,
            darkcolor=CARD,
            arrowsize=self._u(20),
            padding=(self._u(10), self._u(11)),
            relief="flat",
        )
        style.map(
            "Sense.TCombobox",
            fieldbackground=[("readonly", CARD)],
            foreground=[("readonly", INK)],
            selectbackground=[("readonly", CARD)],
            selectforeground=[("readonly", INK)],
            bordercolor=[("focus", INK)],
            background=[("active", SUN_PALE)],
        )
        for option, value in (
            ("font", words),
            ("background", CARD),
            ("foreground", INK),
            ("selectBackground", SUN),
            ("selectForeground", INK),
        ):
            self.root.option_add(f"*TCombobox*Listbox.{option}", value)

    def _words(self, parent: tk.Misc, text: str, size: float = 16, bold: bool = False, fg: str = INK, wrap: float = INNER) -> tk.Label:
        return tk.Label(
            parent,
            text=text,
            bg=PAPER,
            fg=fg,
            font=font(self.root, size, bold),
            anchor="w",
            justify="left",
            wraplength=self._u(wrap),
        )

    def _title(self, page: tk.Frame, text: str, top: float = 16) -> None:
        self._words(page, text, 18, True).pack(fill="x", pady=(self._u(top), self._u(6)))

    def _row(self, page: tk.Misc, buttons: List[Tuple[str, Callable[[], Any], str]], height: float = 54, size: float = 17) -> List[Nut]:
        row = tk.Frame(page, bg=PAPER)
        row.pack(fill="x", pady=self._u(4))
        gap = 8.0
        width = (INNER - gap * (len(buttons) - 1)) / len(buttons)
        out = []
        for i, (text, command, kind) in enumerate(buttons):
            nut = Nut(row, text, command, width, height, kind, size=size)
            nut.pack(side="left", padx=(0 if i == 0 else self._u(gap), 0))
            out.append(nut)
        return out

    def _switch(self, page: tk.Misc, text: str, variable: tk.BooleanVar, command: Callable[[], Any]) -> CongTac:
        switch = CongTac(page, text, variable, command, wrap=INNER - 70)
        switch.pack(fill="x", pady=self._u(1))
        return switch

    def _combo(self, page: tk.Misc, variable: tk.StringVar, values: List[str], command: Callable[..., Any]) -> ttk.Combobox:
        box = ttk.Combobox(
            page, textvariable=variable, values=values, state="readonly", style="Sense.TCombobox", font=font(self.root, 16)
        )
        box.pack(fill="x", pady=(0, self._u(4)))
        box.bind("<<ComboboxSelected>>", command)
        # Lăn chuột trên ô chọn rất dễ đổi nhầm thiết bị.
        box.bind("<MouseWheel>", lambda _e: "break")
        return box

    # ---- trang Điều khiển -------------------------------------------------------------
    def _page_control(self, page: tk.Frame) -> None:
        top = tk.Frame(page, bg=PAPER)
        top.pack(fill="x")
        room = self.root.winfo_screenheight() / self._k
        size = 200.0 if room > 760 else 164.0 if room > 700 else 132.0
        self.mirror = Mirror(top, size, PAPER)
        self.mirror.pack(side="left")
        self.mirror.configure(cursor="hand2", takefocus=1)
        self.mirror.bind("<Button-1>", lambda _e: self._next_portrait())
        self.mirror.bind("<Return>", lambda _e: self._next_portrait())

        talk = tk.Frame(top, bg=PAPER)
        talk.pack(side="left", fill="both", expand=True, padx=(self._u(14), 0))
        side = INNER - size - 16
        tk.Frame(talk, bg=PAPER, height=self._u(20 if size > 160 else 6)).pack()
        self.lbl_state = self._words(talk, "Đang tìm khuôn mặt", 25, True, wrap=side)
        self.lbl_state.pack(fill="x")
        self.lbl_hint = self._words(talk, "Ngồi thẳng trước camera, mặt đủ sáng.", 16, wrap=side)
        self.lbl_hint.pack(fill="x", pady=(self._u(6), 0))

        tk.Frame(page, bg=PAPER, height=self._u(8)).pack()
        self.btn_pause, self.btn_recenter = self._row(
            page, [("Tạm dừng", self._toggle_pause, "stop"), ("Lấy giữa", self._recenter_head, "plain")], 64, 20
        )
        self.btn_real = self._row(page, [("Dùng chuột thật", self._toggle_dry_run, "main")], 54)[0]
        rows = (
            (
                ("Cuộn", self._toggle_scroll_mode),
                ("Ngắm chậm", self._toggle_precision_mode),
                ("Kéo thả", self._toggle_drag),
            ),
            (
                ("Bàn phím", self._toggle_virtual_keyboard),
                ("Nói hộ", self._toggle_speak_board),
                ("Menu tròn", self._toggle_radial_menu),
            ),
            (
                ("Kính lúp", self._toggle_zoom_lens),
                ("Thanh nổi", self._toggle_mini_dock),
                ("Hái quả", self._toggle_fruit_game),
            ),
        )
        nuts = [self._row(page, [(t, c, "plain") for t, c in row], 64 if room > 760 else 54) for row in rows]
        (self.btn_scroll_mode, self.btn_precision, self.btn_drag) = nuts[0]
        (self.btn_vk, self.btn_speak, self.btn_radial) = nuts[1]
        (self.btn_zoom, self.btn_mini_dock, self.btn_fruit) = nuts[2]

    # ---- trang Giọng nói ----------------------------------------------------------------
    def _page_voice(self, page: tk.Frame) -> None:
        self.var_mic = tk.BooleanVar(value=self.profile.voice.enabled)
        self._switch(page, "Nghe lệnh bằng micro", self.var_mic, self._on_toggle_mic)
        self.lbl_voice = self._words(page, "Đang khởi động", 15, fg=MUTED)
        self.lbl_voice.pack(fill="x", pady=(self._u(2), self._u(8)))

        self.btn_command, self.btn_dictation = self._row(
            page,
            [
                ("Ra lệnh", lambda: self.voice.set_dictation_mode(False), "on"),
                ("Gõ chữ", lambda: self.voice.set_dictation_mode(True), "plain"),
            ],
        )
        self._heard = tk.Label(
            page,
            text="Chưa nghe thấy gì",
            bg=CARD,
            fg=MUTED,
            font=font(self.root, 21),
            wraplength=self._u(INNER - 32),
            justify="left",
            anchor="w",
            padx=self._u(16),
            pady=self._u(14),
        )
        self._heard.pack(fill="x", pady=self._u(8))
        self.lbl_partial = self._heard

        self._title(page, "Nói thử một câu", 8)
        for phrase, meaning in VOICE_EXAMPLES:
            row = tk.Frame(page, bg=PAPER)
            row.pack(fill="x", pady=self._u(2))
            tk.Label(row, text=phrase, bg=PAPER, fg=INK, font=font(self.root, 16, True), width=11, anchor="w").pack(side="left")
            tk.Label(row, text=meaning, bg=PAPER, fg=MUTED, font=font(self.root, 16), anchor="w").pack(side="left")

        self._title(page, "Micro")
        self._mic_devices = list_microphones()
        self._mic_map = {d.name: d.index for d in self._mic_devices}
        self.var_mic_device = tk.StringVar(
            value=next(
                (d.name for d in self._mic_devices if d.index == self.profile.voice.microphone_index),
                self._mic_devices[0].name if self._mic_devices else "Micro mặc định",
            )
        )
        self.cmb_mic = self._combo(page, self.var_mic_device, [d.name for d in self._mic_devices], self._on_mic_device_changed)

        self._voice_test_row = tk.Frame(page, bg=PAPER)
        self.entry_voice = tk.Entry(
            self._voice_test_row,
            bg=CARD,
            fg=INK,
            insertbackground=INK,
            relief="flat",
            highlightthickness=self._u(2),
            highlightbackground=LINE,
            highlightcolor=INK,
            font=font(self.root, 17),
        )
        self.entry_voice.insert(0, "nhấp trái")
        self.entry_voice.bind("<Return>", lambda _e: self._send_text_voice())
        self.entry_voice.pack(side="left", expand=True, fill="both", padx=(0, self._u(8)))
        Nut(self._voice_test_row, "Thử lệnh", self._send_text_voice, 116, 50, "plain", size=16).pack(side="left")

    # ---- trang Chuột -----------------------------------------------------------------------
    def _page_mouse(self, page: tk.Frame) -> None:
        self._title(page, "Cách điều khiển hợp với bạn", 0)
        self._preset_map = {label: pid for pid, label, _ in list_profile_presets()}
        self._preset_words = {pid: words for pid, _, words in list_profile_presets()}
        self._preset_nuts: Dict[str, Nut] = {}
        items = list(self._preset_map.items())
        for pair in (items[:2], items[2:]):
            nuts = self._row(page, [(label, lambda p=pid: self._choose_preset(p), "plain") for label, pid in pair], 52, 16)
            for nut, (_, pid) in zip(nuts, pair):
                self._preset_nuts[pid] = nut
        self.lbl_preset = self._words(page, "", 15, fg=MUTED)
        self.lbl_preset.pack(fill="x", pady=(self._u(2), 0))

        self._title(page, "Giữ yên bao lâu thì nhấp", 12)
        row = tk.Frame(page, bg=PAPER)
        row.pack(fill="x")
        Nut(row, "Nhanh hơn", lambda: self._nudge_dwell(-0.05), 128, 54, "plain", size=16).pack(side="left")
        self.lbl_dwell_sec = tk.Label(row, text="", bg=PAPER, fg=INK, font=font(self.root, 25, True))
        self.lbl_dwell_sec.pack(side="left", expand=True)
        Nut(row, "Chậm hơn", lambda: self._nudge_dwell(0.05), 128, 54, "plain", size=16).pack(side="left")

        self._title(page, "Căn chỉnh", 12)
        self.btn_calib, self.btn_ear_calib = self._row(
            page,
            [("Độ rộng xoay đầu", self._start_head_calibration, "plain"), ("Nháy mắt", self._start_ear_calibration, "plain")],
            54,
            16,
        )
        self.btn_undo = self._row(page, [("Trả lại căn chỉnh trước", self._undo_calibration_backup, "quiet")], 44, 16)[0]

        self.var_magnetic_snap = tk.BooleanVar(value=self.profile.accessibility.magnetic_snap_enabled)
        self._switch(page, "Tự bám vào nút khi ở gần", self.var_magnetic_snap, self._on_toggle_magnetic_snap)
        self.var_overlay = tk.BooleanVar(value=self.profile.overlay.enabled)
        self._switch(page, "Vòng tròn quanh con trỏ", self.var_overlay, self._on_toggle_overlay)
        self.var_audio = tk.BooleanVar(value=self.profile.safety.audio_feedback)
        self._switch(page, "Tiếng báo khi nhấp", self.var_audio, self._on_toggle_audio)

    # ---- trang Máy ---------------------------------------------------------------------------
    def _page_device(self, page: tk.Frame) -> None:
        self._title(page, "Camera", 0)
        self._camera_devices = list_cameras(probe_cv2=False)
        self._camera_map = {d.name: d.index for d in self._camera_devices}
        self.var_camera = tk.StringVar(
            value=next(
                (d.name for d in self._camera_devices if d.index == self.profile.camera_index),
                self._camera_devices[0].name if self._camera_devices else "Camera 1",
            )
        )
        self.cmb_camera = self._combo(page, self.var_camera, [d.name for d in self._camera_devices], self._on_camera_changed)
        self.lbl_source = self._words(page, "Đang mở camera", 15, fg=MUTED)
        self.lbl_source.pack(fill="x")

        self._title(page, "Bộ cài đặt")
        choices = list_user_profiles(extra_paths=[self.profile_path])
        self._profile_choices = {p.stem: p for p in choices}
        self._profile_choices.setdefault(self.profile_path.stem, self.profile_path)
        self._profile_names = {self._profile_label(stem): stem for stem in self._profile_choices}
        self.var_profile_choice = tk.StringVar(value=self._profile_label(self.profile_path.stem))
        self.cmb_profile = self._combo(page, self.var_profile_choice, list(self._profile_names), lambda _e: self._load_selected_profile())
        self._words(page, "Thay đổi được tự lưu vào bộ đang chọn.", 15, fg=MUTED).pack(fill="x")

        self._title(page, "Cửa sổ")
        self.var_autostart = tk.BooleanVar(value=bool(self.profile.accessibility.autostart_windows or is_autostart_enabled()))
        self._switch(page, "Mở SENSE cùng Windows", self.var_autostart, self._on_toggle_autostart)
        self.var_advanced = tk.BooleanVar(value=not self.profile.accessibility.simple_mode)
        self._switch(page, "Hiện thêm tùy chọn và số liệu", self.var_advanced, self._toggle_simple_mode)
        self._row(
            page,
            [("Xem hướng dẫn", self._open_onboarding_wizard, "plain"), ("Thu xuống khay", self._hide_to_tray, "plain")],
        )
        self._mouse_more = tk.Frame(page, bg=PAPER)
        self.var_auto_recenter = tk.BooleanVar(value=self.profile.head_mapping.auto_recenter_enabled)
        self._switch(self._mouse_more, "Tự chỉnh khi bạn đổi tư thế", self.var_auto_recenter, self._on_toggle_auto_recenter)
        self.var_pose_6dof = tk.BooleanVar(value=self.profile.head_mapping.mode == "pose_6dof")
        self._switch(self._mouse_more, "Theo góc xoay đầu, không theo vị trí mũi", self.var_pose_6dof, self._on_toggle_pose_mode)
        self.var_virtual_screen = tk.BooleanVar(value=self.profile.head_mapping.use_virtual_screen)
        self._monitor_switch = self._switch(
            self._mouse_more, "Đi hết mọi màn hình một lượt", self.var_virtual_screen, self._on_toggle_virtual_screen
        )
        if len(self.monitor_warper.monitors) <= 1:
            self._monitor_switch.pack_forget()
        self.lbl_wellness = self._words(page, "", 15, fg=MUTED)
        self.lbl_wellness.pack(fill="x", pady=(self._u(12), 0))

    @staticmethod
    def _profile_label(stem: str) -> str:
        return "Mặc định" if stem == "default_profile" else stem.replace("_", " ")

    # ---- trang Số liệu --------------------------------------------------------------------------
    def _page_numbers(self, page: tk.Frame) -> None:
        self._title(page, "Camera đang đo được gì", 0)
        grid = tk.Frame(page, bg=PAPER)
        grid.pack(fill="x")
        self._numbers: Dict[str, tk.Label] = {}
        for i, name in enumerate(("Hình mỗi giây", "Quay ngang", "Cúi ngẩng", "Nghiêng", "Cách camera", "Mắt trái", "Mắt phải", "Miệng", "Con trỏ", "Cách đo")):
            tk.Label(grid, text=name, bg=PAPER, fg=MUTED, font=font(self.root, 15), anchor="w").grid(row=i, column=0, sticky="w", pady=self._u(1))
            value = tk.Label(grid, text="", bg=PAPER, fg=INK, font=font(self.root, 15, True), anchor="w")
            value.grid(row=i, column=1, sticky="w", padx=(self._u(24), 0))
            self._numbers[name] = value

        self._title(page, "Nhật ký", 12)
        box = tk.Frame(page, bg=CARD)
        box.pack(fill="both", expand=True)
        self.log_text = tk.Text(
            box,
            height=5,
            width=10,
            bg=CARD,
            fg=INK,
            relief="flat",
            bd=0,
            highlightthickness=0,
            wrap="word",
            padx=self._u(12),
            pady=self._u(10),
            spacing3=self._u(4),
            font=font(self.root, 14),
            state="disabled",
        )
        self.log_text.pack(side="left", fill="both", expand=True)

    # ---- chuyển trang ------------------------------------------------------------------------------
    def _open_tab(self, name: str) -> None:
        if name not in self._tab_nuts:
            name = "dieu_khien"
        self.tab = name
        for key, page in self._pages.items():
            if key == name:
                page.grid()
            else:
                page.grid_remove()
        for key, nut in self._tab_nuts.items():
            nut.dress("on" if key == name else "quiet")

    def _apply_simple_mode_ui(self) -> None:
        simple = bool(self.profile.accessibility.simple_mode)
        self.var_advanced.set(not simple)
        for child in self._tab_row.winfo_children():
            child.destroy()
        self._tab_nuts.clear()
        shown = [t for t in TABS if not (simple and t[0] == "so_lieu")]
        gap = 6.0
        # Nhãn dài được ô rộng hơn để không phải xuống dòng.
        weights = [len(title) + 5 for _, title in shown]
        room = INNER - gap * (len(shown) - 1)
        for i, (name, title) in enumerate(shown):
            width = room * weights[i] / sum(weights)
            nut = Nut(self._tab_row, title, lambda n=name: self._open_tab(n), width, 48, "quiet", size=16 if simple else 15, radius=12)
            nut.pack(side="left", padx=(0 if i == 0 else self._u(gap), 0))
            self._tab_nuts[name] = nut
        if simple:
            self._mouse_more.pack_forget()
            self._voice_test_row.pack_forget()
        else:
            self._mouse_more.pack(fill="x", before=self.lbl_wellness)
            self._voice_test_row.pack(fill="x", pady=(self._u(8), 0))
        self._open_tab(self.tab)

    def _fit_window_dpi_safe(self) -> None:
        """Đo kích thước thật của nội dung để không phần nào bị cắt."""
        width = self._u(WIDTH)
        # Cửa sổ cao bằng trang cao nhất để đổi trang không bị giật cỡ.
        self.root.update_idletasks()
        tallest = max(page.winfo_reqheight() for page in self._pages.values())
        self._page_box.grid_rowconfigure(0, weight=1, minsize=tallest)
        self.root.update_idletasks()
        height = min(self.root.winfo_reqheight(), int(self.root.winfo_screenheight() * 0.92))
        self.root.geometry(f"{width}x{height}+20+20")
        self.root.minsize(width, min(height, self._u(480)))
        self.root.resizable(False, True)

    # ---- cập nhật --------------------------------------------------------------------------------------
    def _refresh_dwell_words(self) -> None:
        self.lbl_dwell_sec.configure(text=f"{seconds(self.profile.dwell.hold_sec)} giây")
        chosen = self.profile.accessibility.preset
        for pid, nut in self._preset_nuts.items():
            nut.dress("on" if pid == chosen else "plain")
        self.lbl_preset.configure(text=self._preset_words.get(chosen, ""))

    def _say_state(self, title: str, hint: str, tone: str = INK) -> None:
        if self.lbl_state.cget("text") != title or str(self.lbl_state.cget("fg")) != tone:
            self.lbl_state.configure(text=title, fg=tone)
        if self.lbl_hint.cget("text") != hint:
            self.lbl_hint.configure(text=hint)

    def _tell(self, line: str) -> None:
        """Ghi nhật ký và hiện câu đó ở chân cửa sổ trong vài giây."""
        self._log(line)
        self.lbl_note.configure(text=line)
        self._note_until = time.perf_counter() + 6.0

    def _refresh_controls(self) -> None:
        paused = self.controller.paused
        self.btn_pause.dress("main" if paused else "stop", "Tiếp tục" if paused else "Tạm dừng")
        lost = bool(getattr(self, "_camera_error", ""))
        self.btn_recenter.dress("main" if lost else "plain", "Mở lại camera" if lost else "Lấy giữa")
        dry = self.controller.dry_run
        self.btn_real.dress("main" if dry else "plain", "Dùng chuột thật" if dry else "Chuyển sang tập")
        self.btn_drag.dress("on" if self.controller.dragging else "plain", "Thả ra" if self.controller.dragging else "Kéo thả")
        self.btn_precision.dress("on" if self.smoother.precision_active else "plain")
        self.btn_scroll_mode.dress("on" if self.scroll_ctrl.active else "plain", "Thôi cuộn" if self.scroll_ctrl.active else "Cuộn")
        for nut, name in (
            (self.btn_mini_dock, "mini_dock"),
            (self.btn_vk, "virtual_keyboard"),
            (self.btn_speak, "speak_board"),
            (self.btn_fruit, "fruit_game"),
        ):
            panel = getattr(self, name, None)
            nut.dress("on" if panel is not None and panel.is_visible else "plain")
        zoom = self._zoom_manual_enabled or (self.smoother.precision_active and self.profile.accessibility.zoom_lens_enabled)
        self.btn_zoom.dress("on" if zoom else "plain")

    def _show_heard(self, text: str, final: bool) -> None:
        shown = text if len(text) <= 90 else "…" + text[-88:]
        self._heard.configure(text=shown or "Chưa nghe thấy gì", fg=INK if final else GREEN)

    def _show_dictation(self, enabled: bool) -> None:
        self.btn_dictation.dress("on" if enabled else "plain")
        self.btn_command.dress("plain" if enabled else "on")

    # ---- gương -------------------------------------------------------------------------------------------
    def _next_portrait(self) -> None:
        nxt = (int(self.profile.accessibility.portrait) + 1) % len(STYLES)
        self.profile.accessibility.portrait = nxt
        self._tell(f"Đã đổi hình trong gương: {STYLES[nxt][0].lower()}.")
        self._save_profile_safe("portrait")

    def _aim_mirror(self, tel: Any) -> None:
        """Tính tư thế người trong gương từ số đo của camera."""
        blink = self.profile.blink
        if not tel.face_detected:
            now = self.mirror.look
            self.mirror.aim(Look(seen=0.0, turn=now.turn, nod=now.nod, style=self.profile.accessibility.portrait))
            return
        x, y = self._last_cursor_xy
        across = (x - self.origin_x) / max(1.0, float(self.screen_w)) * 2.0 - 1.0
        down = (y - self.origin_y) / max(1.0, float(self.screen_h)) * 2.0 - 1.0
        if self._calibrating_head or self.controller.paused or self._away_paused:
            raw_x, raw_y = self.mapper.map_telemetry(tel, pause_auto_recenter=True)
            across = (raw_x - self.origin_x) / max(1.0, float(self.screen_w)) * 2.0 - 1.0
            down = (raw_y - self.origin_y) / max(1.0, float(self.screen_h)) * 2.0 - 1.0
        across, down = max(-1.0, min(1.0, across)), max(-1.0, min(1.0, down))
        self.mirror.aim(
            Look(
                turn=across * 27.0,
                nod=down * 16.0,
                tilt=max(-22.0, min(22.0, float(tel.roll_deg or 0.0))),
                left_eye=eye_openness(tel.left_ear, blink.left_ear_threshold or blink.ear_threshold),
                right_eye=eye_openness(tel.right_ear, blink.right_ear_threshold or blink.ear_threshold),
                mouth=max(0.0, min(1.0, (float(tel.mouth_mar or 0.0) - 0.12) / 0.45)),
                dwell=self._ring_progress(),
                resting=bool(self.controller.paused or self._away_paused),
                style=self.profile.accessibility.portrait,
            )
        )

    def _ring_progress(self) -> float:
        """Vành gương: tiến độ giữ yên, hoặc tiến độ căn chỉnh khi đang căn chỉnh."""
        if self._calibrating_head:
            return min(1.0, (time.perf_counter() - self._calib_started) / self.HEAD_CALIB_SEC)
        return float(self._last_dwell_prog)

    def _paint_mirror(self, tel: Any, now: float) -> None:
        """Vẽ gương vừa phải: chỉ khi đang nhìn thấy, và không quá khoảng một phần tám thời gian máy."""
        if self.tab != "dieu_khien" or not self._window_visible or now - self._mirror_ts < self._mirror_gap:
            return
        dt = min(0.2, now - self._mirror_ts)
        self._mirror_ts = now
        self._aim_mirror(tel)
        begin = time.perf_counter()
        if self.mirror.step(dt):
            self._mirror_gap = max(0.05, min(0.25, (time.perf_counter() - begin) * 7.0))

    def _show_numbers(self, tel: Any) -> None:
        if self.tab != "so_lieu":
            return

        def degrees(value: Optional[float]) -> str:
            return "chưa đo được" if value is None else f"{value:+.1f} độ".replace(".", ",")

        blink = self.profile.blink
        left = blink.left_ear_threshold or blink.ear_threshold
        right = blink.right_ear_threshold or blink.ear_threshold
        values = {
            "Hình mỗi giây": f"{tel.fps:.0f}",
            "Quay ngang": degrees(tel.yaw_deg),
            "Cúi ngẩng": degrees(tel.pitch_deg),
            "Nghiêng": degrees(tel.roll_deg),
            "Cách camera": f"{tel.tz_mm / 10:.0f} cm" if tel.tz_mm else "chưa đo được",
            "Mắt trái": f"{tel.left_ear:.2f}, nhắm khi dưới {left:.2f}".replace(".", ","),
            "Mắt phải": f"{tel.right_ear:.2f}, nhắm khi dưới {right:.2f}".replace(".", ","),
            "Miệng": f"{float(tel.mouth_mar or 0.0):.2f}".replace(".", ","),
            "Con trỏ": f"{int(self._last_cursor_xy[0])}, {int(self._last_cursor_xy[1])}",
            "Cách đo": "góc xoay đầu" if tel.pose_valid else "vị trí mũi",
        }
        for name, value in values.items():
            self._numbers[name].configure(text=value)

    def _show_state(self, tel: Any, now: float, frame_age: float, override: bool, problem: str) -> None:
        """Mười lần mỗi giây: câu tình trạng, số liệu và câu nhắc ở chân cửa sổ."""
        if self._calibrating_head:
            self._say_state(*self._calib_words())
        elif self.ear_calibrator.active:
            self._say_state("Căn chỉnh nháy mắt", self._ear_words)
        else:
            stale = frame_age > max(1.0, self.profile.dwell.stale_frame_sec)
            title, hint = describe_state(
                paused=self.controller.paused,
                away=self._away_paused,
                seen=tel.face_detected,
                ever_seen=self._ever_seen,
                override=override,
                blocked=self.controller.uipi_blocked,
                scrolling=self.scroll_ctrl.active,
                dragging=self.controller.dragging,
                slow=self.smoother.precision_active,
                dry_run=self.controller.dry_run,
                camera_problem=problem or ("Hình từ camera đang bị đứng." if stale and self._ever_seen else ""),
                distance=str(tel.tracking_quality or ""),
                hold_sec=self.dwell.cfg.hold_sec,
            )
            self._say_state(title, hint, CORAL if problem else INK)
        self._show_numbers(tel)
        if self._note_until and now > self._note_until:
            self._note_until = 0.0
            self.lbl_note.configure(text="")
