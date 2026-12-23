"""Thanh nổi: chín nút hay dùng nhất nằm ở mép phải màn hình, không cướp focus của ứng dụng đang mở."""

from __future__ import annotations

from dataclasses import dataclass
import tkinter as tk
from typing import Callable, Dict, List, Optional, Tuple

from .floating import FloatingPanel
from .look import Nut, ui_scale


@dataclass(frozen=True)
class MiniDockButtonSpec:
    action_id: str
    label: str
    kind: str = "plain"


DEFAULT_DOCK_BUTTONS: Tuple[MiniDockButtonSpec, ...] = (
    MiniDockButtonSpec("toggle_pause", "Tạm dừng", "stop"),
    MiniDockButtonSpec("radial_menu", "Menu tròn"),
    MiniDockButtonSpec("scroll_mode_toggle", "Cuộn"),
    MiniDockButtonSpec("precision_toggle", "Ngắm chậm"),
    MiniDockButtonSpec("toggle_drag", "Kéo thả"),
    MiniDockButtonSpec("virtual_keyboard", "Bàn phím"),
    MiniDockButtonSpec("speak_board", "Nói hộ"),
    MiniDockButtonSpec("recenter_pose", "Lấy giữa"),
    MiniDockButtonSpec("expand_hud", "Mở SENSE", "tone"),
)


class FloatingMiniDock(FloatingPanel):
    def __init__(
        self,
        master: tk.Misc,
        on_action: Callable[[str], None],
        buttons: Tuple[MiniDockButtonSpec, ...] = DEFAULT_DOCK_BUTTONS,
        dwell_hold_sec: float = 0.65,
    ) -> None:
        super().__init__(master, dwell_hold_sec)
        self._on_action = on_action
        self.buttons: List[MiniDockButtonSpec] = list(buttons)
        self._specs = {spec.action_id: spec for spec in self.buttons}
        self._on: Dict[str, bool] = {}

    def _fill(self, body: tk.Frame) -> None:
        k = ui_scale(body)
        inner = tk.Frame(body, bg=body.cget("bg"))
        inner.pack(padx=int(5 * k), pady=int(3 * k))
        height = min(56.0, max(40.0, (self._bounds[3] / k - 120.0) / max(1, len(self.buttons)) - 4.0))
        for spec in self.buttons:
            nut = Nut(
                inner,
                spec.label,
                lambda aid=spec.action_id: self._press(aid),
                124,
                height,
                self._kind(spec.action_id),
                size=16,
                radius=13,
                takefocus=0,
            )
            nut.pack(pady=int(2 * k))
            self._nuts[spec.action_id] = nut
        self._words()

    def _place(self, width: int, height: int) -> Tuple[int, int]:
        ox, oy, sw, sh = self._bounds
        return ox + max(8, sw - width - 10), oy + max(16, (sh - height) // 2)

    def _press(self, key: str) -> None:
        self._on_action(key)

    def _kind(self, key: str) -> str:
        if self._on.get(key):
            return "main" if key == "toggle_pause" else "on"
        spec = self._specs.get(key)
        return spec.kind if spec is not None else "plain"

    def _words(self) -> None:
        nut = self._nuts.get("toggle_pause")
        if nut is not None:
            nut.configure(text="Tiếp tục" if self._on.get("toggle_pause") else "Tạm dừng")

    def _guess(self, x: float, y: float) -> Optional[str]:
        if not self.buttons:
            return None
        _, y0, _, y1 = self._rect
        index = int((float(y) - y0) / max(1.0, float(y1 - y0)) * len(self.buttons))
        return self.buttons[max(0, min(len(self.buttons) - 1, index))].action_id

    def hit_test_action(self, x: float, y: float) -> Optional[str]:
        return self._hit(x, y)

    def set_state_flags(
        self,
        *,
        paused: bool = False,
        precision: bool = False,
        scroll: bool = False,
        dragging: bool = False,
        vk_open: bool = False,
        speak_open: bool = False,
    ) -> None:
        states = {
            "toggle_pause": paused,
            "precision_toggle": precision,
            "scroll_mode_toggle": scroll,
            "toggle_drag": dragging,
            "virtual_keyboard": vk_open,
            "speak_board": speak_open,
        }
        if states != self._on:
            self._on = states
            self._words()
            self.refresh()

    def set_scan_index(self, index: Optional[int]) -> None:
        ok = index is not None and 0 <= index < len(self.buttons)
        self._mark([self.buttons[index].action_id] if ok else [])

    def activate_scan_index(self, index: int) -> Optional[str]:
        if 0 <= index < len(self.buttons):
            key = self.buttons[index].action_id
            self._on_action(key)
            return key
        return None
