"""Hút mục tiêu thông minh qua Windows MSAA (Magnetic Target Snapping) thuần Win32 ctypes.

Hỗ trợ người dùng điều khiển bằng đầu giảm mỏi cổ và tránh bấm trượt nút nhỏ, tab, ô nhập liệu:
- Đọc trực tiếp bounding box của control tương tác dưới con trỏ bằng ``oleacc.AccessibleObjectFromPoint``.
- Toàn bộ lời gọi COM chạy trên luồng COM STA chuyên biệt với bảo vệ timeout/stale (~150ms) để ứng dụng
  treo không bao giờ làm đơ HUD Tkinter hoặc phím dừng khẩn cấp F8, và gọi ``CoUninitialize()`` khi đóng.
- Đọc đúng ``VT_I4`` 32-bit có dấu trên Windows x64 (tránh rác 32 bit cao trong ``VARIANT.val1``).
- Không cần cài thêm gói ngoài (0 dependency mới).
"""

from __future__ import annotations

from dataclasses import dataclass
import ctypes
from ctypes import wintypes
import math
import os
import sys
import threading
import time
from typing import Any, Optional, Tuple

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

MSAA_ROLE_LABELS = {
    12: "Mục menu",
    30: "Liên kết",
    34: "Mục danh sách",
    36: "Mục cây",
    37: "Thẻ (Tab)",
    42: "Ô nhập chữ",
    43: "Nút bấm",
    44: "Hộp kiểm",
    45: "Nút chọn",
    46: "Hộp thả xuống",
    52: "Nút thả xuống",
    57: "Nút menu",
    58: "Lưới nút",
    62: "Nút tách",
}

_VT_I4 = 3
_COINIT_APARTMENTTHREADED = 2
_VTABLE_RELEASE = 2
_VTABLE_GET_ACC_ROLE = 13
_VTABLE_ACC_LOCATION = 22
_MIN_TARGET_W = 8
_MAX_TARGET_W = 360
_MIN_TARGET_H = 8
_MAX_TARGET_H = 140
_DEFAULT_MSAA_TIMEOUT_SEC = 0.15


def extract_variant_i4(var_obj: Any) -> int:
    """Đọc chính xác giá trị ``VT_I4`` 32-bit có dấu từ ``VARIANT.val1`` (an toàn trên Windows x64).

    Trên x64, ``VARIANT.val1`` rộng 64-bit nhưng COM ``get_accRole`` khi trả ``VT_I4`` chỉ ghi 32 bit thấp
    (``lVal``), để lại rác ở 32 bit cao. Ép qua ``ctypes.c_int32`` đảm bảo loại bỏ hoàn toàn rác bit cao.
    """
    raw_val = int(getattr(var_obj, "val1", 0))
    return int(ctypes.c_int32(raw_val & 0xFFFFFFFF).value)


def describe_snap_target(target: Optional["SnapTarget"]) -> str:
    """Trả nhãn tiếng Việt ngắn gọn cho mục tiêu MSAA đang hút."""
    if target is None:
        return ""
    role_lbl = MSAA_ROLE_LABELS.get(int(target.role), f"Control #{target.role}")
    clean_name = str(target.name or "").strip()
    if clean_name:
        short = clean_name if len(clean_name) <= 28 else f"{clean_name[:27]}…"
        return f"{role_lbl} '{short}'"
    return role_lbl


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

    @property
    def is_text_input(self) -> bool:
        return int(self.role) in (42, 46)

    def contains(self, x: float, y: float) -> bool:
        return self.left <= x <= self.right and self.top <= y <= self.bottom


class TargetProvider:
    """Giao diện cung cấp mục tiêu tương tác dưới tọa độ màn hình (no-op mặc định)."""

    def target_at(self, x: float, y: float) -> Optional[SnapTarget]:
        del x, y
        return None

    def close(self) -> None:
        return None


class AsyncTargetProvider(TargetProvider):
    """Bọc bất kỳ ``TargetProvider`` nào để chạy trên luồng nền chuyên biệt, chống treo UI & lọc kết quả cũ.

    - ``poll_target(x, y)`` hoàn toàn không chặn (0ms) trên luồng Tkinter UI: nếu luồng nền đang bận
      vì ứng dụng đích bị treo, hàm lập tức trả kết quả tươi (nếu còn gần con trỏ) hoặc ``None``.
    - ``target_at(x, y)`` đợi tối đa ``timeout_sec`` (mặc định 150ms); nếu quá hạn sẽ đánh dấu yêu cầu
      là stale và trả ``None`` ngay để không treo luồng gọi.
    - Hỗ trợ ``on_thread_start`` / ``on_thread_exit`` (dùng để gọi ``CoInitializeEx`` / ``CoUninitialize``).
    """

    def __init__(
        self,
        inner: TargetProvider,
        *,
        timeout_sec: float = _DEFAULT_MSAA_TIMEOUT_SEC,
        stale_distance_px: float = 52.0,
        max_result_age_sec: float = 0.35,
        thread_name: str = "SENSE-MSAA-Worker",
        on_thread_start: Optional[Any] = None,
        on_thread_exit: Optional[Any] = None,
    ) -> None:
        self._inner = inner
        self.timeout_sec = max(0.02, float(timeout_sec))
        self.stale_distance_px = max(12.0, float(stale_distance_px))
        self.max_result_age_sec = max(0.05, float(max_result_age_sec))
        self._thread_name = thread_name
        self._on_thread_start = on_thread_start
        self._on_thread_exit = on_thread_exit

        self._cond = threading.Condition()
        self._stop = False
        self._closed = False
        self._thread: Optional[threading.Thread] = None

        self._req_seq: int = 0
        self._pending_req: Optional[Tuple[int, float, float, float]] = None
        self._busy: bool = False
        self._done_seq: int = 0
        self._latest_result: Optional[Tuple[int, float, float, Optional[SnapTarget], float]] = None
        self._timeout_count: int = 0

    @property
    def timeout_count(self) -> int:
        with self._cond:
            return self._timeout_count

    @property
    def is_busy(self) -> bool:
        with self._cond:
            return self._busy

    def _ensure_worker_locked(self) -> bool:
        if self._closed or self._stop:
            return False
        if self._thread is not None and self._thread.is_alive():
            return True
        self._thread = threading.Thread(
            target=self._worker_loop,
            name=self._thread_name,
            daemon=True,
        )
        self._thread.start()
        return True

    def _worker_loop(self) -> None:
        if self._on_thread_start is not None:
            try:
                self._on_thread_start()
            except Exception:
                pass
        try:
            while True:
                with self._cond:
                    while self._pending_req is None and not self._stop:
                        self._cond.wait(timeout=0.25)
                    if self._stop:
                        break
                    req = self._pending_req
                    self._pending_req = None
                    self._busy = True
                assert req is not None
                seq, qx, qy, submitted_at = req
                target: Optional[SnapTarget] = None
                try:
                    target = self._inner.target_at(qx, qy)
                except Exception:
                    target = None
                finished_at = time.monotonic()
                elapsed = finished_at - submitted_at
                with self._cond:
                    self._busy = False
                    self._done_seq = max(self._done_seq, seq)
                    # Loại bỏ kết quả quá hạn (stale do app đích phản hồi chậm hơn timeout_sec)
                    if elapsed <= self.timeout_sec and not self._stop:
                        self._latest_result = (seq, qx, qy, target, finished_at)
                    else:
                        self._timeout_count += 1
                    self._cond.notify_all()
        finally:
            if self._on_thread_exit is not None:
                try:
                    self._on_thread_exit()
                except Exception:
                    pass

    def _fresh_result_locked(self, x: float, y: float, now_mono: float) -> Optional[SnapTarget]:
        if self._latest_result is None:
            return None
        _seq, rx, ry, target, finished_at = self._latest_result
        if (now_mono - finished_at) > self.max_result_age_sec:
            return None
        if math.hypot(x - rx, y - ry) > self.stale_distance_px:
            return None
        return target

    def poll_target(self, x: float, y: float) -> Tuple[Optional[SnapTarget], bool]:
        """Không chặn (0ms): gửi yêu cầu mới nếu worker rảnh và trả ``(target_hiện_tại, vừa_cập_nhật)``."""
        if not (math.isfinite(x) and math.isfinite(y)):
            return None, False
        now_mono = time.monotonic()
        with self._cond:
            if self._closed or self._stop:
                return None, False
            self._ensure_worker_locked()
            # Chỉ ghi đè yêu cầu mới nếu worker rảnh (tránh tạo backlog khi app đích bị treo)
            if not self._busy and self._pending_req is None:
                self._req_seq += 1
                self._pending_req = (self._req_seq, float(x), float(y), now_mono)
                self._cond.notify()
            fresh = self._fresh_result_locked(x, y, now_mono)
            return fresh, (fresh is not None)

    def target_at(self, x: float, y: float) -> Optional[SnapTarget]:
        """Truy vấn bất đồng bộ có giới hạn thời gian ``timeout_sec`` (~150ms), không bao giờ treo vô hạn."""
        if not (math.isfinite(x) and math.isfinite(y)):
            return None
        now_mono = time.monotonic()
        with self._cond:
            if self._closed or self._stop:
                return None
            if not self._ensure_worker_locked():
                return None
            deadline = now_mono + self.timeout_sec
            while self._busy and not self._stop:
                remaining = deadline - time.monotonic()
                if remaining <= 0.0:
                    self._timeout_count += 1
                    return None
                self._cond.wait(timeout=remaining)
            if self._stop:
                return None
            fresh = self._fresh_result_locked(x, y, time.monotonic())
            if fresh is not None:
                return fresh
            self._req_seq += 1
            my_seq = self._req_seq
            self._pending_req = (my_seq, float(x), float(y), time.monotonic())
            self._cond.notify()

            while self._done_seq < my_seq and not self._stop:
                remaining = deadline - time.monotonic()
                if remaining <= 0.0:
                    self._timeout_count += 1
                    return None
                self._cond.wait(timeout=remaining)

            if self._stop or self._latest_result is None:
                return None
            res_seq, _rx, _ry, target, _ts = self._latest_result
            if res_seq != my_seq:
                return None
            return target

    def close(self) -> None:
        with self._cond:
            self._closed = True
            self._stop = True
            self._pending_req = None
            self._latest_result = None
            th = self._thread
            self._thread = None
            self._cond.notify_all()
        if th is not None and th.is_alive() and threading.current_thread() is not th:
            th.join(timeout=max(0.25, self.timeout_sec * 2.0))
        try:
            self._inner.close()
        except Exception:
            pass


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


class _Win32MsaaSyncBackend(TargetProvider):
    """Lõi gọi Win32 MSAA đồng bộ (chỉ chạy trên luồng COM STA chuyên biệt)."""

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
                self._ole32.CoUninitialize.argtypes = []
                self._ole32.CoUninitialize.restype = None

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

    def com_init_thread(self) -> None:
        if not self._available or self._ole32 is None:
            return
        if getattr(self._tls, "com_inited", False):
            return
        try:
            hr = int(self._ole32.CoInitializeEx(None, _COINIT_APARTMENTTHREADED))
            # Chỉ gọi CoUninitialize khi CoInitializeEx trả S_OK (0) hoặc S_FALSE (1)
            self._tls.com_inited = True
            self._tls.com_needs_uninit = hr in (0, 1)
        except Exception:
            self._tls.com_inited = False
            self._tls.com_needs_uninit = False

    def com_uninit_thread(self) -> None:
        if not self._available or self._ole32 is None:
            return
        if getattr(self._tls, "com_needs_uninit", False):
            try:
                self._ole32.CoUninitialize()
            except Exception:
                pass
        self._tls.com_inited = False
        self._tls.com_needs_uninit = False

    def target_at(self, x: float, y: float) -> Optional[SnapTarget]:
        if not self._available or self._oleacc is None or self._oleaut32 is None or self._user32 is None:
            return None
        if not (math.isfinite(x) and math.isfinite(y)):
            return None

        self.com_init_thread()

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
            # Đọc 32-bit có dấu chuẩn VT_I4 để loại rác 32 bit cao trên x64
            role = extract_variant_i4(var_role)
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


class Win32MsaaTargetProvider(TargetProvider):
    """Truy vấn hộp bao control tương tác Windows bằng MSAA trên luồng COM STA riêng (không chặn UI).

    Mọi lời gọi ``AccessibleObjectFromPoint`` chạy ngoài luồng Tkinter với giới hạn timeout ~150ms,
    loại bỏ kết quả cũ và tự động gọi ``CoUninitialize()`` khi đóng.
    """

    def __init__(self, *, timeout_sec: float = _DEFAULT_MSAA_TIMEOUT_SEC) -> None:
        self._sync_backend = _Win32MsaaSyncBackend()
        self._available = self._sync_backend._available
        self._async_worker: Optional[AsyncTargetProvider] = None
        if self._available:
            self._async_worker = AsyncTargetProvider(
                self._sync_backend,
                timeout_sec=timeout_sec,
                thread_name="SENSE-MSAA-COM",
                on_thread_start=self._sync_backend.com_init_thread,
                on_thread_exit=self._sync_backend.com_uninit_thread,
            )

    def poll_target(self, x: float, y: float) -> Tuple[Optional[SnapTarget], bool]:
        if self._async_worker is None:
            return None, False
        return self._async_worker.poll_target(x, y)

    def target_at(self, x: float, y: float) -> Optional[SnapTarget]:
        if self._async_worker is None:
            return None
        return self._async_worker.target_at(x, y)

    def close(self) -> None:
        if self._async_worker is not None:
            self._async_worker.close()
            self._async_worker = None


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

    @property
    def current_target(self) -> Optional[SnapTarget]:
        """Mục tiêu MSAA gần nhất đang được hút dưới con trỏ (dùng cho Multimodal Voice + MSAA)."""
        return self._cached_target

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

    def _query_provider(self, x: float, y: float) -> Optional[SnapTarget]:
        poll_fn = getattr(self.provider, "poll_target", None)
        if callable(poll_fn):
            target, _fresh = poll_fn(x, y)
            return target
        return self.provider.target_at(x, y)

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
            queried = self._query_provider(x, y)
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
