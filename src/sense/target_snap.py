"""Hút mục tiêu thông minh qua Windows MSAA (Magnetic Target Snapping) thuần Win32 ctypes.

Hỗ trợ người dùng điều khiển bằng đầu giảm mỏi cổ và tránh bấm trượt nút nhỏ, tab, ô nhập liệu:
- Đọc trực tiếp bounding box của control tương tác dưới con trỏ bằng ``oleacc.AccessibleObjectFromPoint``.
- Không cần cài thêm gói ngoài (0 dependency mới).
- Tự bỏ qua cửa sổ thuộc chính tiến trình SENSE (``os.getpid()``) và khi con trỏ đang lướt nhanh.
"""

from __future__ import annotations

from dataclasses import dataclass
import ctypes
from ctypes import wintypes
import math
import os
import sys
import threading
from typing import Optional, Tuple

IS_WINDOWS = sys.platform == "win32"
_IS_64BIT = ctypes.sizeof(ctypes.c_void_p) == 8

# Các vai trò MSAA tương tác phổ biến (WinUser / OleAcc ROLE_SYSTEM_*)
INTERACTIVE_MSAA_ROLES = frozenset(
    {
        12,  # MENUITEM
        30,  # LINK
        34,  # LISTITEM
        36,  # OUTLINEITEM (tree item)
        37,  # PAGETAB
        42,  # TEXT (input / edit)
        43,  # PUSHBUTTON
        44,  # CHECKBUTTON
        45,  # RADIOBUTTON
        46,  # COMBOBOX
        52,  # BUTTONDROPDOWN
        57,  # BUTTONMENU
        58,  # BUTTONDROPDOWNGRID
        62,  # SPLITBUTTON
    }
)

_VT_I4 = 3
_COINIT_APARTMENTTHREADED = 2
_VTABLE_RELEASE = 2
_VTABLE_GET_ACC_ROLE = 13
_VTABLE_ACC_LOCATION = 22
_MIN_TARGET_W = 8
_MAX_TARGET_W = 360
_MIN_TARGET_H = 8
_MAX_TARGET_H = 140


@dataclass(frozen=True)
class SnapTarget:
    """Thông tin hộp bao và vai trò của phần tử giao diện tương tác dưới con trỏ."""

    left: int
    top: int
    width: int
    height: int
    role: int
    name: str = ""

    @property
    def right(self) -> int:
        return self.left + self.width

    @property
    def bottom(self) -> int:
        return self.top + self.height

    @property
    def center_x(self) -> float:
        return self.left + self.width * 0.5

    @property
    def center_y(self) -> float:
        return self.top + self.height * 0.5

    def contains(self, x: float, y: float) -> bool:
        return self.left <= x <= self.right and self.top <= y <= self.bottom


class TargetProvider:
    """Giao diện cung cấp mục tiêu tương tác dưới tọa độ màn hình (no-op mặc định)."""

    def target_at(self, x: float, y: float) -> Optional[SnapTarget]:
        del x, y
        return None

    def close(self) -> None:
        return None


if IS_WINDOWS:
    if _IS_64BIT:

        class _VARIANT(ctypes.Structure):
            _fields_ = [
                ("vt", ctypes.c_ushort),
                ("wReserved1", ctypes.c_ushort),
                ("wReserved2", ctypes.c_ushort),
                ("wReserved3", ctypes.c_ushort),
                ("val1", ctypes.c_longlong),
                ("val2", ctypes.c_longlong),
            ]

    else:

        class _VARIANT(ctypes.Structure):
            _fields_ = [
                ("vt", ctypes.c_ushort),
                ("wReserved1", ctypes.c_ushort),
                ("wReserved2", ctypes.c_ushort),
                ("wReserved3", ctypes.c_ushort),
                ("val1", ctypes.c_long),
                ("val2", ctypes.c_long),
            ]


class Win32MsaaTargetProvider(TargetProvider):
    """Truy vấn hộp bao control tương tác Windows bằng MSAA (``oleacc.AccessibleObjectFromPoint``)."""

    def __init__(self) -> None:
        self._own_pid = os.getpid()
        self._tls = threading.local()
        self._ole32 = None
        self._oleacc = None
        self._oleaut32 = None
        self._user32 = None
        self._available = False
        if IS_WINDOWS:
            try:
                self._ole32 = ctypes.windll.ole32
                self._oleacc = ctypes.windll.oleacc
                self._oleaut32 = ctypes.windll.oleaut32
                self._user32 = ctypes.windll.user32

                self._ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
                self._ole32.CoInitializeEx.restype = ctypes.c_long

                self._oleacc.AccessibleObjectFromPoint.argtypes = [
                    wintypes.POINT,
                    ctypes.POINTER(ctypes.c_void_p),
                    ctypes.POINTER(_VARIANT),
                ]
                self._oleacc.AccessibleObjectFromPoint.restype = ctypes.c_long

                self._oleacc.WindowFromAccessibleObject.argtypes = [
                    ctypes.c_void_p,
                    ctypes.POINTER(wintypes.HWND),
                ]
                self._oleacc.WindowFromAccessibleObject.restype = ctypes.c_long

                self._oleaut32.VariantClear.argtypes = [ctypes.POINTER(_VARIANT)]
                self._oleaut32.VariantClear.restype = ctypes.c_long

                self._user32.GetWindowThreadProcessId.argtypes = [
                    wintypes.HWND,
                    ctypes.POINTER(wintypes.DWORD),
                ]
                self._user32.GetWindowThreadProcessId.restype = wintypes.DWORD

                self._available = True
            except Exception:
                self._available = False

    def _ensure_com_init(self) -> None:
        if not self._available or self._ole32 is None:
            return
        if getattr(self._tls, "com_inited", False):
            return
        try:
            # S_OK (0) hoặc S_FALSE (1) hoặc RPC_E_CHANGED_MODE (0x80010106) đều có thể tiếp tục an toàn
            self._ole32.CoInitializeEx(None, _COINIT_APARTMENTTHREADED)
            self._tls.com_inited = True
        except Exception:
            self._tls.com_inited = False

    def target_at(self, x: float, y: float) -> Optional[SnapTarget]:
        if not self._available or self._oleacc is None or self._oleaut32 is None or self._user32 is None:
            return None
        if not (math.isfinite(x) and math.isfinite(y)):
            return None

        self._ensure_com_init()

        pacc = ctypes.c_void_p()
        var_child = _VARIANT()
        var_role = _VARIANT()
        try:
            pt = wintypes.POINT(int(round(x)), int(round(y)))
            hr = self._oleacc.AccessibleObjectFromPoint(pt, ctypes.byref(pacc), ctypes.byref(var_child))
            if hr != 0 or not pacc.value:
                return None

            # Bỏ qua control thuộc chính cửa sổ SENSE
            hwnd = wintypes.HWND()
            if self._oleacc.WindowFromAccessibleObject(pacc, ctypes.byref(hwnd)) == 0 and hwnd.value:
                pid = wintypes.DWORD(0)
                self._user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if pid.value == self._own_pid:
                    return None

            vtable_ptr = ctypes.cast(pacc, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents

            # Trên Windows x64, VARIANT (24 bytes > 8 bytes) được truyền theo con trỏ ẩn; x86 truyền theo giá trị
            if _IS_64BIT:
                role_fn_type = ctypes.WINFUNCTYPE(
                    ctypes.c_long,
                    ctypes.c_void_p,
                    ctypes.POINTER(_VARIANT),
                    ctypes.POINTER(_VARIANT),
                )
                loc_fn_type = ctypes.WINFUNCTYPE(
                    ctypes.c_long,
                    ctypes.c_void_p,
                    ctypes.POINTER(ctypes.c_long),
                    ctypes.POINTER(ctypes.c_long),
                    ctypes.POINTER(ctypes.c_long),
                    ctypes.POINTER(ctypes.c_long),
                    ctypes.POINTER(_VARIANT),
                )
                get_acc_role = role_fn_type(vtable_ptr[_VTABLE_GET_ACC_ROLE])
                hr_role = get_acc_role(pacc, ctypes.byref(var_child), ctypes.byref(var_role))
            else:
                role_fn_type = ctypes.WINFUNCTYPE(
                    ctypes.c_long,
                    ctypes.c_void_p,
                    _VARIANT,
                    ctypes.POINTER(_VARIANT),
                )
                loc_fn_type = ctypes.WINFUNCTYPE(
                    ctypes.c_long,
                    ctypes.c_void_p,
                    ctypes.POINTER(ctypes.c_long),
                    ctypes.POINTER(ctypes.c_long),
                    ctypes.POINTER(ctypes.c_long),
                    ctypes.POINTER(ctypes.c_long),
                    _VARIANT,
                )
                get_acc_role = role_fn_type(vtable_ptr[_VTABLE_GET_ACC_ROLE])
                hr_role = get_acc_role(pacc, var_child, ctypes.byref(var_role))

            if hr_role != 0 or var_role.vt != _VT_I4:
                return None
            role = int(var_role.val1)
            if role not in INTERACTIVE_MSAA_ROLES:
                return None

            left = ctypes.c_long(0)
            top = ctypes.c_long(0)
            width = ctypes.c_long(0)
            height = ctypes.c_long(0)
            acc_location = loc_fn_type(vtable_ptr[_VTABLE_ACC_LOCATION])
            if _IS_64BIT:
                hr_loc = acc_location(
                    pacc,
                    ctypes.byref(left),
                    ctypes.byref(top),
                    ctypes.byref(width),
                    ctypes.byref(height),
                    ctypes.byref(var_child),
                )
            else:
                hr_loc = acc_location(
                    pacc,
                    ctypes.byref(left),
                    ctypes.byref(top),
                    ctypes.byref(width),
                    ctypes.byref(height),
                    var_child,
                )

            if hr_loc != 0:
                return None
            w = int(width.value)
            h = int(height.value)
            if not (_MIN_TARGET_W <= w <= _MAX_TARGET_W and _MIN_TARGET_H <= h <= _MAX_TARGET_H):
                return None

            return SnapTarget(
                left=int(left.value),
                top=int(top.value),
                width=w,
                height=h,
                role=role,
            )
        except Exception:
            return None
        finally:
            try:
                self._oleaut32.VariantClear(ctypes.byref(var_role))
            except Exception:
                pass
            try:
                self._oleaut32.VariantClear(ctypes.byref(var_child))
            except Exception:
                pass
            if pacc.value:
                try:
                    vtable_ptr = ctypes.cast(pacc, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
                    release_fn = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vtable_ptr[_VTABLE_RELEASE])
                    release_fn(pacc)
                except Exception:
                    pass


class MagneticSnapController:
    """Bộ điều phối lực hút con trỏ từ tính nhẹ về tâm phần tử tương tác khi di chuyển chậm."""

    def __init__(
        self,
        *,
        enabled: bool = True,
        strength: float = 0.45,
        max_radius_px: float = 34.0,
        max_speed_px_s: float = 420.0,
        query_interval_sec: float = 0.06,
        provider: Optional[TargetProvider] = None,
    ) -> None:
        self.enabled = bool(enabled)
        self.strength = max(0.0, min(0.85, float(strength)))
        self.max_radius_px = max(10.0, min(80.0, float(max_radius_px)))
        self.max_speed_px_s = max(50.0, float(max_speed_px_s))
        self.query_interval_sec = max(0.01, float(query_interval_sec))
        self.provider: TargetProvider = provider if provider is not None else (
            Win32MsaaTargetProvider() if IS_WINDOWS else TargetProvider()
        )
        self._last_pos: Optional[Tuple[float, float]] = None
        self._last_ts: Optional[float] = None
        self._last_query_ts: float = -1e9
        self._cached_target: Optional[SnapTarget] = None

    def reset(self) -> None:
        self._last_pos = None
        self._last_ts = None
        self._last_query_ts = -1e9
        self._cached_target = None

    def close(self) -> None:
        self.reset()
        try:
            self.provider.close()
        except Exception:
            pass

    def apply(self, x: float, y: float, now: float) -> Tuple[float, float, Optional[SnapTarget]]:
        """Trả về tọa độ ``(snapped_x, snapped_y, target)`` sau khi áp dụng lực hút nhẹ."""
        if not (math.isfinite(x) and math.isfinite(y) and math.isfinite(now)):
            return x, y, None

        speed = 0.0
        if self._last_pos is not None and self._last_ts is not None:
            dt = now - self._last_ts
            if dt > 1e-4:
                speed = math.hypot(x - self._last_pos[0], y - self._last_pos[1]) / dt

        self._last_pos = (x, y)
        self._last_ts = now

        if not self.enabled or self.strength <= 0.0:
            self._cached_target = None
            return x, y, None

        # Khi người dùng lướt nhanh ngang qua màn hình, không kéo níu con trỏ
        if speed > self.max_speed_px_s:
            self._cached_target = None
            return x, y, None

        need_query = (now - self._last_query_ts) >= self.query_interval_sec
        if not need_query and self._cached_target is not None:
            dist_cached = math.hypot(x - self._cached_target.center_x, y - self._cached_target.center_y)
            if dist_cached > self.max_radius_px:
                need_query = True

        if need_query:
            self._last_query_ts = now
            queried = self.provider.target_at(x, y)
            if queried is not None:
                self._cached_target = queried
            elif self._cached_target is not None:
                # Hysteresis mềm chống nhấp nháy khi người dùng hơi trượt nhẹ ở mép nút
                dist_old = math.hypot(x - self._cached_target.center_x, y - self._cached_target.center_y)
                if dist_old > self.max_radius_px or speed > self.max_speed_px_s * 0.5:
                    self._cached_target = None

        target = self._cached_target
        if target is None:
            return x, y, None

        dx = target.center_x - x
        dy = target.center_y - y
        dist = math.hypot(dx, dy)
        if dist >= self.max_radius_px:
            return x, y, None
        # Ghim êm ngay tại tâm khi đã rất gần & di chuyển chậm để khử rung micro-jitter
        if dist < 1.5 and speed < 35.0:
            return target.center_x, target.center_y, target
        if dist <= 0.0:
            return x, y, target

        # Lực hút mạnh hơn khi gần tâm, giảm mượt về 0 ở rìa vùng hút
        falloff = max(0.0, 1.0 - dist / self.max_radius_px)
        pull = min(0.85, self.strength * (0.45 + 0.55 * falloff))
        return x + dx * pull, y + dy * pull, target
