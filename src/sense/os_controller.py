"""Điều khiển chuột & bàn phím Windows 64-bit chuẩn Win32 SendInput + Đa màn hình + Failsafe đa tầng.

Cải tiến Wave 2:
- Phát hiện UIPI/Admin thực thụ trên Windows 10/11 qua `GetForegroundWindow` -> `OpenProcessToken` / `TokenElevation`
  (kết hợp kiểm tra `SendInput` trả < len).
- Sửa chuẩn ABI Win32 `BOOL` = `wintypes.BOOL` (4-byte `c_int`) thay cho `ctypes.c_bool` 1-byte.
- `enable_per_monitor_dpi_awareness()` idempotent (cache kết quả, không rơi sai xuống `"system-dpi"`).
- Flush bit `0x0001` của F8 lúc khởi tạo (tránh tự Pause ngay tick đầu) và sửa phát hiện nhấn nhanh `<33ms`.
- Manual Mouse Override thông minh: tự gia hạn khi người hỗ trợ vẫn đang cầm chuột thật, hỗ trợ di chuột nhẹ
  (tích lũy tốc độ/khoảng cách), không bật override giả khi `GetCursorPos` thất bại ở UAC/Lock Screen, và KHÔNG nuốt lệnh gõ chữ Dictation.
- Kéo-thả dùng `SendInput(MOUSEEVENTF_MOVE | ABSOLUTE | VIRTUALDESK)` trên Windows + mixed-DPI double `SetCursorPos`.
- Tự nhả `dragging` trước `double_click`/`right_click`; mở rộng `VK_MAP` đầy đủ + chia chunk Unicode tránh tràn queue.
"""

from __future__ import annotations

import ctypes
from dataclasses import dataclass
import math
import subprocess
import sys
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

IS_WINDOWS = sys.platform.startswith("win")
ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32
WIN32_BOOL = ctypes.c_int

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1
INPUT_HARDWARE = 2

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_HWHEEL = 0x01000
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE = 0x8000

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004

SM_CXSCREEN = 0
SM_CYSCREEN = 1
SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

VK_F8 = 0x77
VK_F9 = 0x78
EXTENDED_VKS = frozenset({0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E, 0x5B, 0x5C})

VK_MAP: Dict[str, int] = {
    "backspace": 0x08,
    "tab": 0x09,
    "enter": 0x0D,
    "shift": 0x10,
    "ctrl": 0x11,
    "alt": 0x12,
    "esc": 0x1B,
    "space": 0x20,
    "pageup": 0x21,
    "pagedown": 0x22,
    "end": 0x23,
    "home": 0x24,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
    "insert": 0x2D,
    "delete": 0x2E,
    "win": 0x5B,
    "lwin": 0x5B,
    "rwin": 0x5C,
    "browser_back": 0xA6,
    "browser_forward": 0xA7,
    "volume_mute": 0xAD,
    "volume_down": 0xAE,
    "volume_up": 0xAF,
    "media_next": 0xB0,
    "media_prev": 0xB1,
    "media_stop": 0xB2,
    "media_play_pause": 0xB3,
    "print_screen": 0x2C,
    "plus": 0xBB,
    "minus": 0xBD,
}
# Bổ sung đầy đủ phím chữ a..z, số 0..9 và F1..F12
for _ch in "abcdefghijklmnopqrstuvwxyz":
    VK_MAP[_ch] = ord(_ch.upper())
for _d in "0123456789":
    VK_MAP[_d] = ord(_d)
for _fi in range(1, 13):
    VK_MAP[f"f{_fi}"] = 0x6F + _fi


class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", ctypes.c_long),
        ("dy", ctypes.c_long),
        ("mouseData", ctypes.c_uint32),
        ("dwFlags", ctypes.c_uint32),
        ("time", ctypes.c_uint32),
        ("dwExtraInfo", ULONG_PTR),
    ]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", ctypes.c_uint16),
        ("wScan", ctypes.c_uint16),
        ("dwFlags", ctypes.c_uint32),
        ("time", ctypes.c_uint32),
        ("dwExtraInfo", ULONG_PTR),
    ]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", ctypes.c_uint32),
        ("wParamL", ctypes.c_uint16),
        ("wParamH", ctypes.c_uint16),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", _MOUSEINPUT),
        ("ki", _KEYBDINPUT),
        ("hi", _HARDWAREINPUT),
    ]


class _INPUT(ctypes.Structure):
    _anonymous_ = ("_input",)
    _fields_ = [
        ("type", ctypes.c_uint32),
        ("_input", _INPUT_UNION),
    ]


class _TOKEN_ELEVATION(ctypes.Structure):
    _fields_ = [("TokenIsElevated", ctypes.c_uint32)]


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


class _MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_uint32),
        ("rcMonitor", _RECT),
        ("rcWork", _RECT),
        ("dwFlags", ctypes.c_uint32),
    ]


@dataclass(frozen=True)
class MonitorInfo:
    """Thông tin hình học & DPI thực tế của từng màn hình Windows (xử lý chuẩn đa màn hình chữ L & mixed-DPI)."""

    index: int
    left: int
    top: int
    right: int
    bottom: int
    work_left: int
    work_top: int
    work_right: int
    work_bottom: int
    dpi_scale: float = 1.0
    is_primary: bool = False

    @property
    def width(self) -> int:
        return max(1, self.right - self.left)

    @property
    def height(self) -> int:
        return max(1, self.bottom - self.top)

    @property
    def bounds(self) -> Tuple[int, int, int, int]:
        return self.left, self.top, self.width, self.height

    def contains(self, x: float, y: float) -> bool:
        return self.left <= x < self.right and self.top <= y < self.bottom


_DPI_AWARENESS_CACHE: Optional[str] = None
_WIN32_APIS: Optional[Dict[str, Any]] = None
_TOKEN_QUERY = 0x0008
_TOKEN_ELEVATION_CLASS = 20
_TOKEN_UIACCESS_CLASS = 26
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_ERROR_ACCESS_DENIED = 5
_GA_ROOT = 2
_MONITOR_DEFAULTTONEAREST = 2
_MDT_EFFECTIVE_DPI = 0
_CREATE_NO_WINDOW = 0x08000000


def _get_win32_apis() -> Dict[str, Any]:
    """Khởi tạo và cache DLL + ctypes prototypes đúng 1 lần ở cấp module (loại bỏ 25.000 LoadLibrary/giờ)."""
    global _WIN32_APIS
    if _WIN32_APIS is not None:
        return _WIN32_APIS
    apis: Dict[str, Any] = {}
    if not IS_WINDOWS:
        _WIN32_APIS = apis
        return apis
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.GetForegroundWindow.argtypes = []
        user32.GetForegroundWindow.restype = ctypes.c_void_p
        user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
        user32.GetWindowThreadProcessId.restype = ctypes.c_uint32
        user32.WindowFromPoint.argtypes = [_POINT]
        user32.WindowFromPoint.restype = ctypes.c_void_p
        user32.GetAncestor.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        user32.GetAncestor.restype = ctypes.c_void_p
        user32.GetMonitorInfoW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_MONITORINFO)]
        user32.GetMonitorInfoW.restype = WIN32_BOOL
        user32.MonitorFromPoint.argtypes = [_POINT, ctypes.c_uint32]
        user32.MonitorFromPoint.restype = ctypes.c_void_p
        user32.GetSystemMetrics.argtypes = [ctypes.c_int]
        user32.GetSystemMetrics.restype = ctypes.c_int
        apis["user32"] = user32
    except Exception:
        pass
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetCurrentProcess.argtypes = []
        kernel32.GetCurrentProcess.restype = ctypes.c_void_p
        kernel32.OpenProcess.argtypes = [ctypes.c_uint32, WIN32_BOOL, ctypes.c_uint32]
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = WIN32_BOOL
        kernel32.QueryFullProcessImageNameW.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_wchar_p,
            ctypes.POINTER(ctypes.c_uint32),
        ]
        kernel32.QueryFullProcessImageNameW.restype = WIN32_BOOL
        apis["kernel32"] = kernel32
    except Exception:
        pass
    try:
        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        advapi32.OpenProcessToken.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p)]
        advapi32.OpenProcessToken.restype = WIN32_BOOL
        advapi32.GetTokenInformation.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_uint32),
        ]
        advapi32.GetTokenInformation.restype = WIN32_BOOL
        apis["advapi32"] = advapi32
    except Exception:
        pass
    try:
        shcore = ctypes.WinDLL("shcore", use_last_error=True)
        if hasattr(shcore, "GetDpiForMonitor"):
            shcore.GetDpiForMonitor.argtypes = [
                ctypes.c_void_p,
                ctypes.c_int,
                ctypes.POINTER(ctypes.c_uint32),
                ctypes.POINTER(ctypes.c_uint32),
            ]
            shcore.GetDpiForMonitor.restype = ctypes.c_long
        apis["shcore"] = shcore
    except Exception:
        pass
    _WIN32_APIS = apis
    return apis


def enable_per_monitor_dpi_awareness() -> str:
    """Kích hoạt Per-Monitor V2 DPI Awareness idempotent (đọc chính xác trạng thái nếu đã đặt qua manifest)."""
    global _DPI_AWARENESS_CACHE
    if not IS_WINDOWS:
        return "non-windows"
    if _DPI_AWARENESS_CACHE is not None:
        return _DPI_AWARENESS_CACHE

    apis = _get_win32_apis()
    user32 = apis.get("user32")
    if user32 is not None:
        try:
            if hasattr(user32, "SetProcessDpiAwarenessContext"):
                user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
                user32.SetProcessDpiAwarenessContext.restype = WIN32_BOOL
                if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
                    _DPI_AWARENESS_CACHE = "per-monitor-v2"
                    return _DPI_AWARENESS_CACHE
            # Nếu tiến trình đã được manifest đặt sẵn DPI Awareness, đọc lại chính xác bằng GetThreadDpiAwarenessContext
            if hasattr(user32, "GetThreadDpiAwarenessContext") and hasattr(user32, "AreDpiAwarenessContextsEqual"):
                user32.GetThreadDpiAwarenessContext.argtypes = []
                user32.GetThreadDpiAwarenessContext.restype = ctypes.c_void_p
                user32.AreDpiAwarenessContextsEqual.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
                user32.AreDpiAwarenessContextsEqual.restype = WIN32_BOOL
                ctx = user32.GetThreadDpiAwarenessContext()
                if ctx:
                    if user32.AreDpiAwarenessContextsEqual(ctx, ctypes.c_void_p(-4)):
                        _DPI_AWARENESS_CACHE = "per-monitor-v2"
                        return _DPI_AWARENESS_CACHE
                    if user32.AreDpiAwarenessContextsEqual(ctx, ctypes.c_void_p(-3)):
                        _DPI_AWARENESS_CACHE = "per-monitor-v1"
                        return _DPI_AWARENESS_CACHE
                    if user32.AreDpiAwarenessContextsEqual(ctx, ctypes.c_void_p(-2)):
                        _DPI_AWARENESS_CACHE = "system-dpi"
                        return _DPI_AWARENESS_CACHE
        except Exception:
            pass

    shcore = apis.get("shcore")
    if shcore is not None:
        try:
            shcore.SetProcessDpiAwareness.argtypes = [ctypes.c_int]
            shcore.SetProcessDpiAwareness.restype = ctypes.c_long
            res = shcore.SetProcessDpiAwareness(2)
            if res == 0:
                _DPI_AWARENESS_CACHE = "per-monitor-v1"
                return _DPI_AWARENESS_CACHE
        except Exception:
            pass
    if user32 is not None:
        try:
            user32.SetProcessDPIAware.argtypes = []
            user32.SetProcessDPIAware.restype = WIN32_BOOL
            if user32.SetProcessDPIAware():
                _DPI_AWARENESS_CACHE = "system-dpi"
                return _DPI_AWARENESS_CACHE
        except Exception:
            pass
    _DPI_AWARENESS_CACHE = "unaware"
    return _DPI_AWARENESS_CACHE


def is_current_process_elevated() -> bool:
    """Kiểm tra tiến trình SENSE hiện tại có đang chạy với quyền Administrator hay không."""
    if not IS_WINDOWS:
        return False
    apis = _get_win32_apis()
    kernel32 = apis.get("kernel32")
    advapi32 = apis.get("advapi32")
    if kernel32 is None or advapi32 is None:
        return False
    try:
        token = ctypes.c_void_p()
        if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), _TOKEN_QUERY, ctypes.byref(token)):
            return False
        try:
            elev = _TOKEN_ELEVATION()
            ret_len = ctypes.c_uint32(0)
            if advapi32.GetTokenInformation(
                token, _TOKEN_ELEVATION_CLASS, ctypes.byref(elev), ctypes.sizeof(elev), ctypes.byref(ret_len)
            ):
                return bool(elev.TokenIsElevated)
        finally:
            kernel32.CloseHandle(token)
    except Exception:
        return False
    return False


def _is_hwnd_uipi_protected(hwnd: int) -> bool:
    """Kiểm tra 1 HWND cụ thể có chạy quyền Admin hoặc uiAccess (như osk.exe / Task Manager) hay không."""
    if not IS_WINDOWS or not hwnd:
        return False
    apis = _get_win32_apis()
    user32 = apis.get("user32")
    kernel32 = apis.get("kernel32")
    advapi32 = apis.get("advapi32")
    if user32 is None or kernel32 is None or advapi32 is None:
        return False
    try:
        pid = ctypes.c_uint32(0)
        user32.GetWindowThreadProcessId(ctypes.c_void_p(int(hwnd)), ctypes.byref(pid))
        if pid.value == 0:
            return False
        hproc = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, 0, pid.value)
        if not hproc:
            return ctypes.get_last_error() == _ERROR_ACCESS_DENIED
        try:
            token = ctypes.c_void_p()
            if not advapi32.OpenProcessToken(hproc, _TOKEN_QUERY, ctypes.byref(token)):
                return ctypes.get_last_error() == _ERROR_ACCESS_DENIED
            try:
                elev = _TOKEN_ELEVATION()
                ret_len = ctypes.c_uint32(0)
                if advapi32.GetTokenInformation(
                    token, _TOKEN_ELEVATION_CLASS, ctypes.byref(elev), ctypes.sizeof(elev), ctypes.byref(ret_len)
                ) and bool(elev.TokenIsElevated):
                    return True
                # Kiểm tra thêm TokenUIAccess (bắt được osk.exe / Magnifier / Windows Accessibility UIAccess)
                ui_access = ctypes.c_uint32(0)
                if advapi32.GetTokenInformation(
                    token, _TOKEN_UIACCESS_CLASS, ctypes.byref(ui_access), ctypes.sizeof(ui_access), ctypes.byref(ret_len)
                ) and bool(ui_access.value):
                    return True
            finally:
                kernel32.CloseHandle(token)
        finally:
            kernel32.CloseHandle(hproc)
    except Exception:
        return False
    return False


def is_foreground_window_elevated(cursor_pos: Optional[Tuple[int, int]] = None) -> bool:
    """Phát hiện cửa sổ đang focus HOẶC cửa sổ ngay dưới con trỏ chạy quyền Admin / uiAccess (như osk.exe)."""
    if not IS_WINDOWS:
        return False
    apis = _get_win32_apis()
    user32 = apis.get("user32")
    if user32 is None:
        return False
    try:
        fg_hwnd = user32.GetForegroundWindow()
        if fg_hwnd and _is_hwnd_uipi_protected(int(fg_hwnd)):
            return True
        if cursor_pos is not None:
            pt = _POINT(int(cursor_pos[0]), int(cursor_pos[1]))
            pt_hwnd = user32.WindowFromPoint(pt)
            if pt_hwnd:
                root_hwnd = user32.GetAncestor(pt_hwnd, _GA_ROOT) or pt_hwnd
                if int(root_hwnd) != int(fg_hwnd or 0) and _is_hwnd_uipi_protected(int(root_hwnd)):
                    return True
    except Exception:
        return False
    return False


_APP_CATEGORY_MAP: Dict[str, str] = {
    "chrome.exe": "browser",
    "msedge.exe": "browser",
    "firefox.exe": "browser",
    "brave.exe": "browser",
    "opera.exe": "browser",
    "coccoc.exe": "browser",
    "winword.exe": "editor",
    "notepad.exe": "editor",
    "notepad++.exe": "editor",
    "code.exe": "editor",
    "cursor.exe": "editor",
    "pycharm64.exe": "editor",
    "devenv.exe": "editor",
    "windowsterminal.exe": "editor",
    "obsidian.exe": "editor",
    "wordpad.exe": "editor",
    "excel.exe": "spreadsheet",
    "powerpnt.exe": "editor",
    "vlc.exe": "media",
    "spotify.exe": "media",
    "wmplayer.exe": "media",
    "music.ui.exe": "media",
}


def classify_process_category(process_name: str) -> str:
    """Phân loại ứng dụng Windows đang focus thành nhóm ngữ cảnh (browser/editor/ide/spreadsheet/media/general)."""
    clean = (process_name or "").strip().lower()
    if "\\" in clean or "/" in clean:
        clean = clean.replace("\\", "/").rsplit("/", 1)[-1]
    return _APP_CATEGORY_MAP.get(clean, "general")


def get_foreground_window_title() -> str:
    """Lấy tiêu đề cửa sổ Windows đang focus (an toàn, trả rỗng nếu lỗi hoặc ngoài Windows)."""
    if not IS_WINDOWS:
        return ""
    apis = _get_win32_apis()
    user32 = apis.get("user32")
    if user32 is None:
        return ""
    try:
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return ""
        buf = ctypes.create_unicode_buffer(256)
        n = int(user32.GetWindowTextW(hwnd, buf, 256))
        return buf.value[:n].strip() if n > 0 else ""
    except Exception:
        return ""


def get_foreground_app_info() -> Tuple[str, str]:
    """Lấy `(process_name, category)` của ứng dụng Windows đang focus (phục vụ Radial 2.0 Context-Aware)."""
    if not IS_WINDOWS:
        return "", "general"
    apis = _get_win32_apis()
    user32 = apis.get("user32")
    kernel32 = apis.get("kernel32")
    if user32 is None or kernel32 is None:
        return "", "general"
    try:
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return "", "general"
        pid = ctypes.c_uint32(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value == 0:
            return "", "general"
        hproc = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, 0, pid.value)
        if not hproc:
            return "", "general"
        try:
            buf_len = ctypes.c_uint32(512)
            buf = ctypes.create_unicode_buffer(512)
            if kernel32.QueryFullProcessImageNameW(hproc, 0, buf, ctypes.byref(buf_len)):
                full_path = buf.value
                proc_name = full_path.replace("\\", "/").rsplit("/", 1)[-1]
                return proc_name, classify_process_category(proc_name)
        finally:
            kernel32.CloseHandle(hproc)
    except Exception:
        return "", "general"
    return "", "general"


def enumerate_monitors() -> List[MonitorInfo]:
    """Liệt kê chính xác tất cả các màn hình vật lý thực + vùng Work Area (không dính Taskbar) + DPI từng màn."""
    if not IS_WINDOWS:
        return [MonitorInfo(0, 0, 0, 1920, 1080, 0, 0, 1920, 1040, 1.0, True)]
    apis = _get_win32_apis()
    user32 = apis.get("user32")
    shcore = apis.get("shcore")
    if user32 is None:
        return [MonitorInfo(0, 0, 0, 1920, 1080, 0, 0, 1920, 1040, 1.0, True)]

    monitors: List[MonitorInfo] = []
    MONITORENUMPROC = ctypes.WINFUNCTYPE(
        WIN32_BOOL, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(_RECT), ctypes.c_ssize_t
    )

    def _callback(hmon: int, _hdc: int, _lprect: Any, _lparam: int) -> int:
        mi = _MONITORINFO()
        mi.cbSize = ctypes.sizeof(_MONITORINFO)
        if user32.GetMonitorInfoW(ctypes.c_void_p(hmon), ctypes.byref(mi)):
            dpi_scale = 1.0
            if shcore is not None and hasattr(shcore, "GetDpiForMonitor"):
                try:
                    dx = ctypes.c_uint32(96)
                    dy = ctypes.c_uint32(96)
                    if shcore.GetDpiForMonitor(ctypes.c_void_p(hmon), _MDT_EFFECTIVE_DPI, ctypes.byref(dx), ctypes.byref(dy)) == 0:
                        if dx.value >= 72:
                            dpi_scale = max(1.0, min(3.0, dx.value / 96.0))
                except Exception:
                    pass
            monitors.append(
                MonitorInfo(
                    index=len(monitors),
                    left=int(mi.rcMonitor.left),
                    top=int(mi.rcMonitor.top),
                    right=int(mi.rcMonitor.right),
                    bottom=int(mi.rcMonitor.bottom),
                    work_left=int(mi.rcWork.left),
                    work_top=int(mi.rcWork.top),
                    work_right=int(mi.rcWork.right),
                    work_bottom=int(mi.rcWork.bottom),
                    dpi_scale=round(dpi_scale, 3),
                    is_primary=bool(mi.dwFlags & 1),
                )
            )
        return 1

    try:
        cb = MONITORENUMPROC(_callback)
        user32.EnumDisplayMonitors.argtypes = [ctypes.c_void_p, ctypes.c_void_p, MONITORENUMPROC, ctypes.c_ssize_t]
        user32.EnumDisplayMonitors.restype = WIN32_BOOL
        user32.EnumDisplayMonitors(None, None, cb, 0)
    except Exception:
        monitors.clear()

    if not monitors:
        w = max(1, int(user32.GetSystemMetrics(SM_CXSCREEN)))
        h = max(1, int(user32.GetSystemMetrics(SM_CYSCREEN)))
        monitors.append(MonitorInfo(0, 0, 0, w, h, 0, 0, w, max(1, h - 40), 1.0, True))
    # Sắp xếp màn hình chính trước, sau đó từ trái sang phải / trên xuống dưới
    monitors.sort(key=lambda m: (0 if m.is_primary else 1, m.left, m.top))
    return [
        MonitorInfo(
            index=i,
            left=m.left,
            top=m.top,
            right=m.right,
            bottom=m.bottom,
            work_left=m.work_left,
            work_top=m.work_top,
            work_right=m.work_right,
            work_bottom=m.work_bottom,
            dpi_scale=m.dpi_scale,
            is_primary=m.is_primary,
        )
        for i, m in enumerate(monitors)
    ]


def find_monitor_for_point(x: float, y: float, monitors: List[MonitorInfo]) -> Optional[MonitorInfo]:
    """Tìm màn hình thực chứa tọa độ `(x, y)` (hoặc màn gần nhất nếu rơi vào góc khuyết chữ L)."""
    if not monitors:
        return None
    for m in monitors:
        if m.contains(x, y):
            return m
    best_m = monitors[0]
    best_d2 = float("inf")
    for m in monitors:
        cx = max(m.left, min(m.right - 1, x))
        cy = max(m.top, min(m.bottom - 1, y))
        d2 = (x - cx) ** 2 + (y - cy) ** 2
        if d2 < best_d2:
            best_d2 = d2
            best_m = m
    return best_m


def clamp_point_to_monitors(x: float, y: float, monitors: List[MonitorInfo]) -> Tuple[int, int]:
    """Kẹp tọa độ vào hình chữ nhật màn hình vật lý gần nhất (tránh rơi vào vùng void đa màn hình chữ L)."""
    if not monitors:
        return int(round(x)), int(round(y))
    m = find_monitor_for_point(x, y, monitors)
    if m is None:
        return int(round(x)), int(round(y))
    cx = int(max(m.left, min(m.right - 1, round(x))))
    cy = int(max(m.top, min(m.bottom - 1, round(y))))
    return cx, cy


class SmartMonitorWarper:
    """Giữ toàn bộ độ chính xác góc quay cổ trên 1 màn hình và tự nhảy sang màn kế khi đẩy nhẹ cạnh chung."""

    def __init__(self, monitors: Optional[List[MonitorInfo]] = None, hold_sec: float = 0.55, edge_px: int = 10) -> None:
        self.monitors: List[MonitorInfo] = list(monitors or [])
        self.active_index: int = 0
        self.hold_sec = max(0.2, float(hold_sec))
        self.edge_px = max(4, int(edge_px))
        self._edge_target_idx: Optional[int] = None
        self._edge_enter_ts: Optional[float] = None
        self._last_warp_ts: float = -10.0

    def update_monitors(self, monitors: List[MonitorInfo]) -> None:
        self.monitors = list(monitors)
        if not self.monitors:
            self.active_index = 0
        elif self.active_index >= len(self.monitors):
            self.active_index = 0
        self._edge_target_idx = None
        self._edge_enter_ts = None

    @property
    def active_monitor(self) -> Optional[MonitorInfo]:
        if not self.monitors:
            return None
        return self.monitors[self.active_index]

    def warp_next(self) -> Optional[MonitorInfo]:
        """Chuyển ngay sang màn hình kế tiếp (dùng qua giọng nói 'đổi màn hình', Radial Menu hoặc Mini-Dock)."""
        if len(self.monitors) <= 1:
            return self.active_monitor
        self.active_index = (self.active_index + 1) % len(self.monitors)
        self._edge_target_idx = None
        self._edge_enter_ts = None
        return self.active_monitor

    def _find_adjacent_monitor(self, x: float, y: float) -> Optional[int]:
        if len(self.monitors) <= 1:
            return None
        cur = self.monitors[self.active_index]
        # Kiểm tra cạnh trái / phải / trên / dưới xem có màn hình lân cận khớp tọa độ không
        candidates: List[Tuple[int, float]] = []
        near_left = (x - cur.left) <= self.edge_px
        near_right = (cur.right - 1 - x) <= self.edge_px
        near_top = (y - cur.top) <= self.edge_px
        near_bottom = (cur.bottom - 1 - y) <= self.edge_px
        if not (near_left or near_right or near_top or near_bottom):
            return None

        for idx, m in enumerate(self.monitors):
            if idx == self.active_index:
                continue
            if near_left and m.right <= cur.left + 8 and m.top - 40 <= y <= m.bottom + 40:
                candidates.append((idx, abs(cur.left - m.right)))
            elif near_right and m.left >= cur.right - 8 and m.top - 40 <= y <= m.bottom + 40:
                candidates.append((idx, abs(m.left - cur.right)))
            elif near_top and m.bottom <= cur.top + 8 and m.left - 40 <= x <= m.right + 40:
                candidates.append((idx, abs(cur.top - m.bottom)))
            elif near_bottom and m.top >= cur.bottom - 8 and m.left - 40 <= x <= m.right + 40:
                candidates.append((idx, abs(m.top - cur.bottom)))

        if not candidates:
            return None
        candidates.sort(key=lambda item: item[1])
        return candidates[0][0]

    def update(self, x: float, y: float, timestamp: float, *, enabled: bool = True) -> Optional[MonitorInfo]:
        """Trả về `MonitorInfo` mới nếu vừa kích hoạt nhảy màn hình qua cạnh chung."""
        if not enabled or len(self.monitors) <= 1 or not (math.isfinite(x) and math.isfinite(y)):
            self._edge_target_idx = None
            self._edge_enter_ts = None
            return None
        if timestamp - self._last_warp_ts < 1.2:
            return None
        target = self._find_adjacent_monitor(x, y)
        if target is None:
            self._edge_target_idx = None
            self._edge_enter_ts = None
            return None
        if self._edge_target_idx != target or self._edge_enter_ts is None:
            self._edge_target_idx = target
            self._edge_enter_ts = timestamp
            return None
        if (timestamp - self._edge_enter_ts) >= self.hold_sec:
            self.active_index = target
            self._last_warp_ts = timestamp
            self._edge_target_idx = None
            self._edge_enter_ts = None
            return self.active_monitor
        return None


def _make_mouse_input(flags: int, mouse_data: int = 0, dx: int = 0, dy: int = 0) -> _INPUT:
    inp = _INPUT()
    inp.type = INPUT_MOUSE
    u32_data = ctypes.c_uint32(int(mouse_data)).value
    inp.mi = _MOUSEINPUT(dx=int(dx), dy=int(dy), mouseData=u32_data, dwFlags=flags, time=0, dwExtraInfo=0)
    return inp


def _make_vk_input(vk: int, key_up: bool = False, scan: int = 0) -> _INPUT:
    flags = KEYEVENTF_KEYUP if key_up else 0
    if vk in EXTENDED_VKS:
        flags |= KEYEVENTF_EXTENDEDKEY
    inp = _INPUT()
    inp.type = INPUT_KEYBOARD
    inp.ki = _KEYBDINPUT(wVk=vk, wScan=scan & 0xFFFF, dwFlags=flags, time=0, dwExtraInfo=0)
    return inp


def build_hotkey_inputs(
    keys: List[str],
    scan_lookup: Optional[Callable[[int], int]] = None,
) -> List[_INPUT]:
    """Tạo chuỗi INPUT atomic nhấn-giữ rồi nhả ngược thứ tự; bỏ qua hoàn toàn nếu có phím không hợp lệ."""
    if not keys:
        return []
    vks: List[int] = []
    for k in keys:
        vk = VK_MAP.get(k.lower())
        if vk is None:
            return []
        vks.append(vk)

    events: List[_INPUT] = []
    for vk in vks:
        scan = scan_lookup(vk) if scan_lookup is not None else 0
        events.append(_make_vk_input(vk, key_up=False, scan=scan))
    for vk in reversed(vks):
        scan = scan_lookup(vk) if scan_lookup is not None else 0
        events.append(_make_vk_input(vk, key_up=True, scan=scan))
    return events


def build_unicode_inputs(
    text: str,
    scan_lookup: Optional[Callable[[int], int]] = None,
) -> List[_INPUT]:
    """Tạo mảng cấu trúc Win32 INPUT để gõ văn bản Unicode (tiếng Việt có dấu & UTF-16 surrogate pairs)."""
    events: List[_INPUT] = []
    for ch in text:
        if ch == "\r":
            continue
        if ch == "\n":
            sc = scan_lookup(0x0D) if scan_lookup is not None else 0
            events.append(_make_vk_input(0x0D, key_up=False, scan=sc))
            events.append(_make_vk_input(0x0D, key_up=True, scan=sc))
            continue
        if ch == "\t":
            sc = scan_lookup(0x09) if scan_lookup is not None else 0
            events.append(_make_vk_input(0x09, key_up=False, scan=sc))
            events.append(_make_vk_input(0x09, key_up=True, scan=sc))
            continue

        raw = ch.encode("utf-16-le")
        for idx in range(0, len(raw), 2):
            code_unit = int.from_bytes(raw[idx : idx + 2], byteorder="little")
            down = _INPUT()
            down.type = INPUT_KEYBOARD
            down.ki = _KEYBDINPUT(wVk=0, wScan=code_unit, dwFlags=KEYEVENTF_UNICODE, time=0, dwExtraInfo=0)
            up = _INPUT()
            up.type = INPUT_KEYBOARD
            up.ki = _KEYBDINPUT(
                wVk=0,
                wScan=code_unit,
                dwFlags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP,
                time=0,
                dwExtraInfo=0,
            )
            events.append(down)
            events.append(up)
    return events


@dataclass
class ActionRecord:
    timestamp: float
    action: str
    detail: str


class OSControllerBackend:
    last_uipi_blocked: bool = False

    def get_screen_size(self) -> Tuple[int, int]:
        raise NotImplementedError

    def get_screen_bounds(self, virtual: bool = False) -> Tuple[int, int, int, int]:
        w, h = self.get_screen_size()
        return 0, 0, w, h

    def get_cursor_pos(self) -> Tuple[int, int]:
        raise NotImplementedError

    def get_cursor_pos_checked(self) -> Optional[Tuple[int, int]]:
        return self.get_cursor_pos()

    def move_cursor(self, x: int, y: int, dragging: bool = False) -> bool:
        raise NotImplementedError

    def left_click(self) -> bool:
        raise NotImplementedError

    def double_click(self) -> bool:
        raise NotImplementedError

    def right_click(self) -> bool:
        raise NotImplementedError

    def middle_click(self) -> bool:
        raise NotImplementedError

    def mouse_down(self, button: str = "left") -> bool:
        raise NotImplementedError

    def mouse_up(self, button: str = "left") -> bool:
        raise NotImplementedError

    def scroll(self, delta: int) -> bool:
        raise NotImplementedError

    def hscroll(self, delta: int) -> bool:
        raise NotImplementedError

    def hotkey(self, keys: List[str]) -> bool:
        raise NotImplementedError

    def type_text(self, text: str) -> bool:
        raise NotImplementedError

    def check_foreground_uipi(self) -> bool:
        return bool(self.last_uipi_blocked)

    def launch_osk(self) -> bool:
        return False


class DryRunBackend(OSControllerBackend):
    """Backend giả lập an toàn: ghi log hành động và hỗ trợ cả vùng đa màn hình âm."""

    def __init__(
        self,
        width: int = 1920,
        height: int = 1080,
        origin_x: int = 0,
        origin_y: int = 0,
    ) -> None:
        self.origin_x = int(origin_x)
        self.origin_y = int(origin_y)
        self.width = int(width)
        self.height = int(height)
        self.cursor_x = self.origin_x + self.width // 2
        self.cursor_y = self.origin_y + self.height // 2
        self.dragging = False
        self.last_uipi_blocked = False
        self.history: List[ActionRecord] = []

    def get_screen_size(self) -> Tuple[int, int]:
        return self.width, self.height

    def get_screen_bounds(self, virtual: bool = False) -> Tuple[int, int, int, int]:
        return self.origin_x, self.origin_y, self.width, self.height

    def get_cursor_pos(self) -> Tuple[int, int]:
        return self.cursor_x, self.cursor_y

    def move_cursor(self, x: int, y: int, dragging: bool = False) -> bool:
        self.cursor_x = max(self.origin_x, min(self.origin_x + self.width - 1, int(x)))
        self.cursor_y = max(self.origin_y, min(self.origin_y + self.height - 1, int(y)))
        return True

    def _log(self, action: str, detail: str = "") -> None:
        self.history.append(ActionRecord(time.time(), action, detail))
        if len(self.history) > 200:
            self.history.pop(0)

    def left_click(self) -> bool:
        self._log("left_click", f"({self.cursor_x}, {self.cursor_y})")
        return True

    def double_click(self) -> bool:
        self._log("double_click", f"({self.cursor_x}, {self.cursor_y})")
        return True

    def right_click(self) -> bool:
        self._log("right_click", f"({self.cursor_x}, {self.cursor_y})")
        return True

    def middle_click(self) -> bool:
        self._log("middle_click", f"({self.cursor_x}, {self.cursor_y})")
        return True

    def mouse_down(self, button: str = "left") -> bool:
        self.dragging = True
        self._log("mouse_down", f"{button}@({self.cursor_x}, {self.cursor_y})")
        return True

    def mouse_up(self, button: str = "left") -> bool:
        self.dragging = False
        self._log("mouse_up", f"{button}@({self.cursor_x}, {self.cursor_y})")
        return True

    def scroll(self, delta: int) -> bool:
        self._log("scroll", f"delta={delta}")
        return True

    def hscroll(self, delta: int) -> bool:
        self._log("hscroll", f"delta={delta}")
        return True

    def hotkey(self, keys: List[str]) -> bool:
        if not build_hotkey_inputs(keys):
            return False
        self._log("hotkey", "+".join(keys))
        return True

    def type_text(self, text: str) -> bool:
        self._log("type_text", text)
        return True

    def launch_osk(self) -> bool:
        self._log("launch_osk", "virtual-keyboard")
        return True


class Win32Backend(OSControllerBackend):
    """Backend điều khiển chuột & bàn phím thật trên Windows bằng SendInput atomic (64-bit ABI safe)."""

    VK_MAP = VK_MAP

    def __init__(self, user32: Any = None) -> None:
        if user32 is None:
            if not IS_WINDOWS:
                raise RuntimeError("Win32Backend chỉ hỗ trợ hệ điều hành Windows.")
            self.dpi_mode = enable_per_monitor_dpi_awareness()
            self._user32 = ctypes.WinDLL("user32", use_last_error=True)
            self._bind_prototypes(self._user32)
            self._is_real_win32 = True
            self._self_elevated = is_current_process_elevated()
        else:
            self.dpi_mode = "injected-mock"
            self._user32 = user32
            self._is_real_win32 = False
            self._self_elevated = False

        self.last_uipi_blocked = False
        self.last_win32_error = 0
        self._uipi_probe_cache: bool = False
        self._uipi_probe_ts: float = -10.0

    @staticmethod
    def _bind_prototypes(u32: Any) -> None:
        u32.GetSystemMetrics.argtypes = [ctypes.c_int]
        u32.GetSystemMetrics.restype = ctypes.c_int
        u32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
        u32.SetCursorPos.restype = WIN32_BOOL
        u32.GetCursorPos.argtypes = [ctypes.POINTER(_POINT)]
        u32.GetCursorPos.restype = WIN32_BOOL
        u32.SendInput.argtypes = [ctypes.c_uint32, ctypes.POINTER(_INPUT), ctypes.c_int]
        u32.SendInput.restype = ctypes.c_uint32
        u32.MapVirtualKeyW.argtypes = [ctypes.c_uint32, ctypes.c_uint32]
        u32.MapVirtualKeyW.restype = ctypes.c_uint32
        u32.GetAsyncKeyState.argtypes = [ctypes.c_int]
        u32.GetAsyncKeyState.restype = ctypes.c_short

    def check_foreground_uipi(self) -> bool:
        """Kiểm tra cửa sổ đang focus HOẶC dưới con trỏ có chạy quyền Admin/uiAccess không (cache 0.35s)."""
        if self.last_uipi_blocked:
            return True
        if not self._is_real_win32 or self._self_elevated:
            return False
        now = time.perf_counter()
        if now - self._uipi_probe_ts >= 0.35:
            cur_pt = self.get_cursor_pos_checked()
            self._uipi_probe_cache = is_foreground_window_elevated(cur_pt)
            self._uipi_probe_ts = now
        return self._uipi_probe_cache

    def _send_inputs(self, events: List[_INPUT]) -> bool:
        if not events:
            return False
        array_type = _INPUT * len(events)
        buf = array_type(*events)
        sent = int(self._user32.SendInput(len(events), buf, ctypes.sizeof(_INPUT)))
        if sent < len(events):
            self.last_uipi_blocked = True
            self.last_win32_error = ctypes.get_last_error()
            return False
        # KHÔNG ghi đè return False sau khi SendInput đã gửi đủ event (tránh làm lệch self.dragging gây kẹt chuột trái);
        # cảnh báo UIPI cửa sổ Admin được cập nhật riêng qua check_foreground_uipi() có cache 0.35s.
        self.last_uipi_blocked = False
        self.last_win32_error = 0
        return True

    def _scan_code(self, vk: int) -> int:
        try:
            return int(self._user32.MapVirtualKeyW(int(vk), 0))
        except Exception:
            return 0

    def get_async_key_state(self, vk_code: int) -> int:
        return int(self._user32.GetAsyncKeyState(int(vk_code)))

    def is_key_down(self, vk_code: int) -> bool:
        return bool(self.get_async_key_state(vk_code) & 0x8000)

    def get_screen_size(self) -> Tuple[int, int]:
        return (
            max(1, int(self._user32.GetSystemMetrics(SM_CXSCREEN))),
            max(1, int(self._user32.GetSystemMetrics(SM_CYSCREEN))),
        )

    def get_screen_bounds(self, virtual: bool = False) -> Tuple[int, int, int, int]:
        if not virtual:
            w, h = self.get_screen_size()
            return 0, 0, w, h
        vx = int(self._user32.GetSystemMetrics(SM_XVIRTUALSCREEN))
        vy = int(self._user32.GetSystemMetrics(SM_YVIRTUALSCREEN))
        vw = int(self._user32.GetSystemMetrics(SM_CXVIRTUALSCREEN))
        vh = int(self._user32.GetSystemMetrics(SM_CYVIRTUALSCREEN))
        if vw <= 0 or vh <= 0:
            w, h = self.get_screen_size()
            return 0, 0, w, h
        return vx, vy, vw, vh

    def get_cursor_pos_checked(self) -> Optional[Tuple[int, int]]:
        pt = _POINT()
        if self._user32.GetCursorPos(ctypes.byref(pt)):
            return int(pt.x), int(pt.y)
        return None

    def get_cursor_pos(self) -> Tuple[int, int]:
        pos = self.get_cursor_pos_checked()
        return pos if pos is not None else (0, 0)

    def move_cursor(self, x: int, y: int, dragging: bool = False) -> bool:
        ix, iy = int(x), int(y)
        if dragging:
            # Khi kéo thả, dùng SendInput ABSOLUTE|VIRTUALDESK giúp WinUI/Explorer/Chrome nhận drag mượt
            vx, vy, vw, vh = self.get_screen_bounds(virtual=True)
            norm_x = int(round(((ix - vx) * 65535.0) / max(1, vw - 1)))
            norm_y = int(round(((iy - vy) * 65535.0) / max(1, vh - 1)))
            norm_x = max(0, min(65535, norm_x))
            norm_y = max(0, min(65535, norm_y))
            ok_drag = self._send_inputs(
                [_make_mouse_input(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, 0, norm_x, norm_y)]
            )
            if ok_drag:
                return True

        ok = bool(self._user32.SetCursorPos(ix, iy))
        if not ok:
            self.last_uipi_blocked = True
            self.last_win32_error = ctypes.get_last_error()
            return False

        # Bù mixed-DPI cross-monitor trên Windows: nếu lần SetCursorPos đầu bị lệch tỉ lệ DPI, đặt lại lần 2
        if self._is_real_win32:
            actual = self.get_cursor_pos_checked()
            if actual is not None and (abs(actual[0] - ix) > 3 or abs(actual[1] - iy) > 3):
                self._user32.SetCursorPos(ix, iy)

        # KHÔNG xóa last_uipi_blocked ở SetCursorPos (tránh xóa cảnh báo UIPI từ SendInput ngay sau 33ms)
        return True

    def left_click(self) -> bool:
        return self._send_inputs([_make_mouse_input(MOUSEEVENTF_LEFTDOWN), _make_mouse_input(MOUSEEVENTF_LEFTUP)])

    def double_click(self) -> bool:
        ok1 = self.left_click()
        ok2 = self.left_click()
        return ok1 and ok2

    def right_click(self) -> bool:
        return self._send_inputs([_make_mouse_input(MOUSEEVENTF_RIGHTDOWN), _make_mouse_input(MOUSEEVENTF_RIGHTUP)])

    def middle_click(self) -> bool:
        return self._send_inputs([_make_mouse_input(MOUSEEVENTF_MIDDLEDOWN), _make_mouse_input(MOUSEEVENTF_MIDDLEUP)])

    def mouse_down(self, button: str = "left") -> bool:
        flag = MOUSEEVENTF_RIGHTDOWN if button == "right" else MOUSEEVENTF_LEFTDOWN
        return self._send_inputs([_make_mouse_input(flag)])

    def mouse_up(self, button: str = "left") -> bool:
        flag = MOUSEEVENTF_RIGHTUP if button == "right" else MOUSEEVENTF_LEFTUP
        return self._send_inputs([_make_mouse_input(flag)])

    def scroll(self, delta: int) -> bool:
        return self._send_inputs([_make_mouse_input(MOUSEEVENTF_WHEEL, int(delta) * 120)])

    def hscroll(self, delta: int) -> bool:
        return self._send_inputs([_make_mouse_input(MOUSEEVENTF_HWHEEL, int(delta) * 120)])

    def hotkey(self, keys: List[str]) -> bool:
        events = build_hotkey_inputs(keys, scan_lookup=self._scan_code)
        if not events:
            return False
        return self._send_inputs(events)

    def backspace_many(self, count: int) -> bool:
        """Gửi batch phím Backspace tối đa 40 phím/lần SendInput (nhanh & mượt hơn 40x vòng lặp lẻ)."""
        remaining = max(0, min(600, int(count)))
        if remaining == 0:
            return True
        sc = self._scan_code(0x08)
        while remaining > 0:
            batch = min(40, remaining)
            events: List[_INPUT] = []
            for _ in range(batch):
                events.append(_make_vk_input(0x08, key_up=False, scan=sc))
                events.append(_make_vk_input(0x08, key_up=True, scan=sc))
            if not self._send_inputs(events):
                return False
            remaining -= batch
        return True

    def type_text(self, text: str) -> bool:
        """Gõ chuỗi Unicode tiếng Việt qua SendInput theo từng chunk 40 ký tự (chống tràn Input Queue)."""
        if not text:
            return False
        chunk_size = 40
        for start in range(0, len(text), chunk_size):
            piece = text[start : start + chunk_size]
            events = build_unicode_inputs(piece, scan_lookup=self._scan_code)
            if not events:
                continue
            if not self._send_inputs(events):
                return False
        return True

    def launch_osk(self) -> bool:
        """Mở Bàn phím ảo Windows (không làm nháy cửa sổ đen cmd)."""
        try:
            subprocess.Popen(["osk.exe"], shell=False, creationflags=_CREATE_NO_WINDOW if IS_WINDOWS else 0)
            return True
        except Exception:
            try:
                subprocess.Popen(
                    ["cmd", "/c", "start", "", "osk.exe"],
                    shell=False,
                    creationflags=_CREATE_NO_WINDOW if IS_WINDOWS else 0,
                )
                return True
            except Exception:
                return False


# Các hành động bàn phím/dictation vẫn cho chạy khi người hỗ trợ vừa chạm chuột (không nuốt câu nói)
_KEYBOARD_EDIT_ACTIONS = frozenset(
    {
        "type_text",
        "enter",
        "backspace",
        "delete_word",
        "delete_line",
        "delete_chars",
        "replace_last_chars",
        "select_last_word",
        "undo",
        "redo",
        "select_all",
        "copy",
        "paste",
        "cut",
        "save",
        "find",
        "tab",
        "shift_tab",
    }
)


def parse_macro_steps(raw_steps: str | List[str] | Tuple[str, ...], max_steps: int = 8) -> List[str]:
    """Tách chuỗi macro (VD 'select_all;copy') thành danh sách bước lệnh sạch, giới hạn an toàn max_steps."""
    if isinstance(raw_steps, str):
        items = [seg.strip() for seg in raw_steps.split(";")]
    else:
        items = [str(seg).strip() for seg in raw_steps]
    cleaned = [s for s in items if s and s != "macro"]
    return cleaned[: max(1, int(max_steps))]


class SafeOSController:
    """Lớp bọc an toàn đa tầng: Dry-Run, Pause, Drag-and-Drop an toàn, UIPI alert và Manual Mouse Override."""

    def __init__(
        self,
        dry_run: bool = True,
        use_virtual_screen: bool = False,
        manual_override_enabled: bool = True,
        manual_override_px: float = 48.0,
        manual_override_sec: float = 3.5,
        manual_override_min_px: float = 18.0,
        manual_override_vel_px_s: float = 420.0,
        live_backend: Optional[OSControllerBackend] = None,
    ) -> None:
        self.dry_run = bool(dry_run)
        self.use_virtual_screen = bool(use_virtual_screen)
        self.paused = False
        self.dragging = False

        self.manual_override_enabled = bool(manual_override_enabled)
        self.manual_override_px = max(12.0, float(manual_override_px))
        self.manual_override_min_px = max(6.0, min(self.manual_override_px, float(manual_override_min_px)))
        self.manual_override_vel_px_s = max(100.0, float(manual_override_vel_px_s))
        self.manual_override_sec = max(0.5, float(manual_override_sec))
        self._manual_override_until: float = 0.0
        self._last_sent_cursor: Optional[Tuple[int, int]] = None
        self._last_move_ts: Optional[float] = None
        self._last_override_cursor: Optional[Tuple[int, int]] = None
        self._grace_until: float = 0.0
        self._f8_was_down: bool = False
        self._f9_was_down: bool = False
        self._drag_override_streak: int = 0
        self.last_action_ok: bool = True
        self._monitors: List[MonitorInfo] = enumerate_monitors() if (live_backend is None and IS_WINDOWS) else []

        self.dry_backend = DryRunBackend()
        if live_backend is not None:
            self.live_backend: Optional[OSControllerBackend] = live_backend
        else:
            self.live_backend = Win32Backend() if IS_WINDOWS else None

        # Xả sạch bit 0x0001 của F8 & F9 từ phiên trước khi khởi động (tránh tự Pause/Radial ngay tick đầu)
        if isinstance(self.live_backend, Win32Backend) and getattr(self.live_backend, "_is_real_win32", False):
            try:
                state0 = self.live_backend.get_async_key_state(VK_F8)
                self._f8_was_down = bool(state0 & 0x8000)
                state9 = self.live_backend.get_async_key_state(VK_F9)
                self._f9_was_down = bool(state9 & 0x8000)
            except Exception:
                pass
        self._sync_dry_bounds()

    def _sync_dry_bounds(self) -> None:
        if self.live_backend is not None:
            ox, oy, w, h = self.live_backend.get_screen_bounds(virtual=self.use_virtual_screen)
            self.dry_backend.origin_x = ox
            self.dry_backend.origin_y = oy
            self.dry_backend.width = w
            self.dry_backend.height = h

    @property
    def active_backend(self) -> OSControllerBackend:
        if self.dry_run or self.live_backend is None:
            return self.dry_backend
        return self.live_backend

    @property
    def uipi_blocked(self) -> bool:
        if self.dry_run or self.live_backend is None:
            return False
        return bool(self.live_backend.check_foreground_uipi())

    def set_dry_run(self, dry_run: bool, grace_sec: float = 0.5, now: Optional[float] = None) -> None:
        new_dry = bool(dry_run)
        if new_dry != self.dry_run and self.dragging:
            self.release_all_inputs()
        if self.dry_run and not new_dry:
            ts = time.perf_counter() if now is None else float(now)
            self._grace_until = ts + max(0.0, float(grace_sec))
            self._last_sent_cursor = None
            self._last_move_ts = None
        self.dry_run = new_dry

    def set_use_virtual_screen(self, use_virtual: bool) -> Tuple[int, int, int, int]:
        self.use_virtual_screen = bool(use_virtual)
        self._sync_dry_bounds()
        return self.get_screen_bounds()

    def is_manual_override_active(self, now: Optional[float] = None) -> bool:
        ts = time.perf_counter() if now is None else float(now)
        return ts < self._manual_override_until

    def is_in_grace_period(self, now: Optional[float] = None) -> bool:
        ts = time.perf_counter() if now is None else float(now)
        return ts < self._grace_until

    def is_global_emergency_key_down(self) -> bool:
        if isinstance(self.live_backend, Win32Backend):
            return self.live_backend.is_key_down(VK_F8)
        return False

    def poll_global_emergency_toggle(self) -> bool:
        """Phát hiện đúng 1 lần nhấn phím F8 toàn cục (bắt cả nhấn-nhả nhanh <33ms, chống lặp giữ)."""
        if not isinstance(self.live_backend, Win32Backend):
            return False
        state = self.live_backend.get_async_key_state(VK_F8)
        is_down = bool(state & 0x8000)
        was_pressed_since_last = bool(state & 0x0001)
        # Chống double-toggle khi người dùng giữ phím F8 >0.5s (Windows typematic repeat đặt lại bit 0x0001)
        triggered = (not self._f8_was_down) and (is_down or was_pressed_since_last)
        self._f8_was_down = is_down
        return triggered

    def poll_global_radial_toggle(self) -> bool:
        """Phát hiện phím F9 toàn cục trên mọi ứng dụng Windows (không cần HUD đang focus)."""
        if not isinstance(self.live_backend, Win32Backend):
            return False
        state = self.live_backend.get_async_key_state(VK_F9)
        is_down = bool(state & 0x8000)
        was_pressed_since_last = bool(state & 0x0001)
        triggered = (not self._f9_was_down) and (is_down or was_pressed_since_last)
        self._f9_was_down = is_down
        return triggered

    def refresh_monitors(self) -> List[MonitorInfo]:
        """Làm mới danh sách màn hình thực & reset neo chuột để hot-plug không kích hoạt Override giả."""
        if IS_WINDOWS and getattr(self.live_backend, "_is_real_win32", False):
            self._monitors = enumerate_monitors()
        self._last_sent_cursor = None
        self._last_move_ts = None
        self._drag_override_streak = 0
        return list(self._monitors)

    def get_monitors(self) -> List[MonitorInfo]:
        return list(self._monitors)

    def poll_manual_override_only(self, now: Optional[float] = None) -> bool:
        """Kiểm tra Manual Mouse Override ngay cả khi đang khóa con trỏ (Scroll Mode / Radial Menu)."""
        if self.dry_run or self.live_backend is None or not self.manual_override_enabled:
            return False
        ts = time.perf_counter() if now is None else float(now)
        cur_opt = self.live_backend.get_cursor_pos_checked()
        if cur_opt is None:
            return False
        if ts < self._manual_override_until:
            if self._last_override_cursor is not None:
                if math.hypot(cur_opt[0] - self._last_override_cursor[0], cur_opt[1] - self._last_override_cursor[1]) >= 8.0:
                    self._manual_override_until = ts + self.manual_override_sec
            self._last_override_cursor = cur_opt
            return True
        if self._last_sent_cursor is not None:
            drift = math.hypot(cur_opt[0] - self._last_sent_cursor[0], cur_opt[1] - self._last_sent_cursor[1])
            if drift > self.manual_override_px:
                self.release_all_inputs()
                self._manual_override_until = ts + self.manual_override_sec
                self._last_override_cursor = cur_opt
                self._last_sent_cursor = None
                self._last_move_ts = None
                return True
        return False

    def get_screen_size(self) -> Tuple[int, int]:
        _, _, w, h = self.get_screen_bounds()
        return w, h

    def get_screen_bounds(self) -> Tuple[int, int, int, int]:
        if self.live_backend is not None:
            bounds = self.live_backend.get_screen_bounds(virtual=self.use_virtual_screen)
            self.dry_backend.origin_x, self.dry_backend.origin_y, self.dry_backend.width, self.dry_backend.height = bounds
            return bounds
        return self.dry_backend.get_screen_bounds(virtual=self.use_virtual_screen)

    def get_cursor_pos(self) -> Tuple[int, int]:
        return self.active_backend.get_cursor_pos()

    def release_all_inputs(self) -> None:
        """Nhả mọi nút chuột đang kéo giữ để không bao giờ kẹt nút chuột trái ở mức OS."""
        if self.dragging:
            try:
                self.active_backend.mouse_up("left")
            except Exception:
                pass
            self.dragging = False

    def move(self, x: float, y: float, now: Optional[float] = None) -> bool:
        """Di chuyển con trỏ có kiểm tra Pause, Grace Period và Manual Mouse Override tự gia hạn."""
        if self.paused:
            return False
        ts = time.perf_counter() if now is None else float(now)
        if ts < self._grace_until:
            return False

        # Nếu đang trong thời gian nhường chuột thật: tiếp tục theo dõi chuột để GIA HẠN nếu vẫn đang dùng chuột thật
        if ts < self._manual_override_until:
            if not self.dry_run and self.live_backend is not None:
                cur_opt = self.live_backend.get_cursor_pos_checked()
                if cur_opt is not None:
                    if self._last_override_cursor is not None:
                        moved_real = math.hypot(
                            cur_opt[0] - self._last_override_cursor[0],
                            cur_opt[1] - self._last_override_cursor[1],
                        )
                        if moved_real >= 8.0:
                            self._manual_override_until = ts + self.manual_override_sec
                    self._last_override_cursor = cur_opt
            return False

        # Manual Mouse Override trong LIVE mode:
        # - Khi bình thường: nhận cả di chuột nhanh lẫn di chuột nhẹ
        # - Khi dragging=True: chống RIT lag & dead-void đa màn chữ L bằng ngưỡng cao hơn + yêu cầu >=2 frame liên tiếp
        if not self.dry_run and self.live_backend is not None and self.manual_override_enabled:
            if self._last_sent_cursor is not None:
                cur_opt = self.live_backend.get_cursor_pos_checked()
                if cur_opt is None:
                    # UAC / Secure Desktop làm GetCursorPos fail -> bỏ qua tick, không báo override giả
                    return False
                drift = math.hypot(cur_opt[0] - self._last_sent_cursor[0], cur_opt[1] - self._last_sent_cursor[1])
                dt_move = max(0.015, ts - self._last_move_ts) if self._last_move_ts is not None else 0.033
                vel = drift / dt_move
                if self.dragging:
                    drag_instant_thr = max(110.0, self.manual_override_px * 2.4)
                    drag_thr = max(68.0, self.manual_override_px * 1.45)
                    if drift >= drag_instant_thr:
                        override_hit = True
                    elif drift > drag_thr:
                        self._drag_override_streak += 1
                        override_hit = self._drag_override_streak >= 2
                    else:
                        self._drag_override_streak = 0
                        override_hit = False
                else:
                    self._drag_override_streak = 0
                    override_hit = drift > self.manual_override_px or (
                        drift >= self.manual_override_min_px and vel >= self.manual_override_vel_px_s
                    )
                if override_hit:
                    self.release_all_inputs()
                    self._manual_override_until = ts + self.manual_override_sec
                    self._last_override_cursor = cur_opt
                    self._last_sent_cursor = None
                    self._last_move_ts = None
                    self._drag_override_streak = 0
                    return False

        ix, iy = int(round(x)), int(round(y))
        if self.use_virtual_screen and self._monitors:
            ix, iy = clamp_point_to_monitors(ix, iy, self._monitors)
        ok = self.active_backend.move_cursor(ix, iy, dragging=self.dragging)
        if ok:
            if not self.dry_run and self.live_backend is not None:
                if self.dragging:
                    # Khi kéo thả qua SendInput (bất đồng bộ RIT), kẹp theo hình chữ nhật màn hình thật
                    if self._monitors:
                        self._last_sent_cursor = clamp_point_to_monitors(ix, iy, self._monitors)
                    else:
                        ox, oy, sw, sh = self.get_screen_bounds()
                        self._last_sent_cursor = (
                            max(ox, min(ox + sw - 1, ix)),
                            max(oy, min(oy + sh - 1, iy)),
                        )
                else:
                    cur_after = self.live_backend.get_cursor_pos_checked()
                    self._last_sent_cursor = cur_after if cur_after is not None else (ix, iy)
            else:
                self._last_sent_cursor = (ix, iy)
            self._last_move_ts = ts
        return ok

    def type_text(self, text: str) -> str:
        if self.paused:
            self.last_action_ok = False
            return "Bỏ qua gõ chữ vì đang tạm dừng"
        if not text:
            self.last_action_ok = False
            return "Chuỗi rỗng"
        ok = self.active_backend.type_text(text)
        self.last_action_ok = bool(ok)
        mode_tag = "DRY-RUN" if (self.dry_run or self.live_backend is None) else "LIVE"
        if not ok and self.uipi_blocked:
            return f"[{mode_tag} - UIPI BỊ CHẶN] Không thể gõ vào cửa sổ quyền Admin"
        preview = text if len(text) <= 40 else f"{text[:37]}..."
        return f"[{mode_tag}] Gõ chữ: '{preview}'"

    def execute_action(self, action: str, payload: str = "", now: Optional[float] = None) -> str:
        self.last_action_ok = True
        if action == "toggle_pause":
            self.paused = not self.paused
            if self.paused:
                self.release_all_inputs()
                self._last_sent_cursor = None
            else:
                self._manual_override_until = 0.0
                self._last_override_cursor = None
                self._last_sent_cursor = None
            return "Đã TẠM DỪNG điều khiển" if self.paused else "Đã TIẾP TỤC điều khiển"
        if action == "pause":
            self.paused = True
            self.release_all_inputs()
            self._last_sent_cursor = None
            return "Đã TẠM DỪNG điều khiển"
        if action == "resume":
            self.paused = False
            self._manual_override_until = 0.0
            self._last_sent_cursor = None
            self._last_override_cursor = None
            return "Đã TIẾP TỤC điều khiển"

        if self.paused:
            self.last_action_ok = False
            return f"Bỏ qua ({action}) vì đang tạm dừng"
        if self.is_in_grace_period(now):
            self.last_action_ok = False
            return f"Đang trong thời gian đệm ({action})"
        # Chỉ chặn thao tác chuột khi Manual Override đang bật; không nuốt câu gõ chữ Dictation/chỉnh sửa!
        if self.is_manual_override_active(now) and action not in _KEYBOARD_EDIT_ACTIONS:
            self.last_action_ok = False
            return f"Đang nhường chuột thật ({action})"

        if action == "type_text":
            return self.type_text(payload)

        b = self.active_backend
        ok = True
        if action == "left_click":
            if self.dragging:
                ok = b.mouse_up("left")
                self.dragging = False
                action = "drag_end"
            else:
                ok = b.left_click()
        elif action == "double_click":
            if self.dragging:
                self.release_all_inputs()
            ok = b.double_click()
        elif action == "right_click":
            if self.dragging:
                self.release_all_inputs()
            ok = b.right_click()
        elif action == "middle_click":
            if self.dragging:
                self.release_all_inputs()
            ok = b.middle_click()
        elif action == "toggle_drag":
            if self.dragging:
                ok = b.mouse_up("left")
                self.dragging = False
                action = "drag_end"
            else:
                ok = b.mouse_down("left")
                self.dragging = bool(ok)
                action = "drag_start"
        elif action == "drag_start":
            if not self.dragging:
                ok = b.mouse_down("left")
                self.dragging = bool(ok)
        elif action == "drag_end":
            if self.dragging:
                ok = b.mouse_up("left")
                self.dragging = False
        elif action == "scroll_down":
            ok = b.scroll(-4)
        elif action == "scroll_up":
            ok = b.scroll(4)
        elif action == "scroll_steps":
            try:
                steps = int(payload)
            except (TypeError, ValueError):
                steps = 0
            ok = b.scroll(steps) if steps != 0 else True
        elif action == "scroll_left":
            ok = b.hscroll(-4)
        elif action == "scroll_right":
            ok = b.hscroll(4)
        elif action == "copy":
            ok = b.hotkey(["ctrl", "c"])
        elif action == "paste":
            ok = b.hotkey(["ctrl", "v"])
        elif action == "cut":
            ok = b.hotkey(["ctrl", "x"])
        elif action == "save":
            ok = b.hotkey(["ctrl", "s"])
        elif action == "back":
            ok = b.hotkey(["alt", "left"])
        elif action == "browser_forward":
            ok = b.hotkey(["alt", "right"])
        elif action == "new_tab":
            ok = b.hotkey(["ctrl", "t"])
        elif action == "close_tab":
            ok = b.hotkey(["ctrl", "w"])
        elif action == "switch_window":
            ok = b.hotkey(["alt", "tab"])
        elif action == "volume_up":
            ok = b.hotkey(["volume_up"])
        elif action == "volume_down":
            ok = b.hotkey(["volume_down"])
        elif action == "volume_mute":
            ok = b.hotkey(["volume_mute"])
        elif action == "media_play_pause":
            ok = b.hotkey(["media_play_pause"])
        elif action == "media_next":
            ok = b.hotkey(["media_next"])
        elif action == "media_prev":
            ok = b.hotkey(["media_prev"])
        elif action == "media_stop":
            ok = b.hotkey(["media_stop"])
        elif action == "zoom_in":
            ok = b.hotkey(["ctrl", "plus"])
        elif action == "zoom_out":
            ok = b.hotkey(["ctrl", "minus"])
        elif action == "find":
            ok = b.hotkey(["ctrl", "f"])
        elif action == "tab":
            ok = b.hotkey(["tab"])
        elif action == "shift_tab":
            ok = b.hotkey(["shift", "tab"])
        elif action == "print_screen":
            ok = b.hotkey(["print_screen"])
        elif action == "macro":
            return self.execute_macro_sequence(parse_macro_steps(payload), now=now)
        elif action == "win_snap_left":
            ok = b.hotkey(["win", "left"])
        elif action == "win_snap_right":
            ok = b.hotkey(["win", "right"])
        elif action == "enter":
            ok = b.hotkey(["enter"])
        elif action == "backspace":
            ok = b.hotkey(["backspace"])
        elif action == "delete_word":
            ok = b.hotkey(["ctrl", "backspace"])
        elif action == "select_last_word":
            ok = b.hotkey(["ctrl", "shift", "left"])
        elif action == "delete_line":
            ok = b.hotkey(["home"]) and b.hotkey(["shift", "end"]) and b.hotkey(["backspace"])
        elif action == "delete_chars":
            try:
                count = max(0, min(600, int(payload)))
            except (TypeError, ValueError):
                count = 0
            if hasattr(b, "backspace_many"):
                ok = bool(b.backspace_many(count))
            else:
                for _ in range(count):
                    if not b.hotkey(["backspace"]):
                        ok = False
                        break
        elif action == "replace_last_chars":
            # Định dạng payload "<n>:<văn_bản_thay_thế>" phục vụ Tự sửa bằng giọng nói ("sửa X thành Y")
            if ":" in payload:
                n_str, repl = payload.split(":", 1)
                try:
                    count = max(0, min(600, int(n_str)))
                except (TypeError, ValueError):
                    count = 0
                if hasattr(b, "backspace_many"):
                    ok = bool(b.backspace_many(count))
                else:
                    for _ in range(count):
                        if not b.hotkey(["backspace"]):
                            ok = False
                            break
                if ok and repl:
                    ok = b.type_text(repl)
            else:
                ok = False
        elif action == "select_all":
            ok = b.hotkey(["ctrl", "a"])
        elif action == "undo":
            ok = b.hotkey(["ctrl", "z"])
        elif action == "redo":
            ok = b.hotkey(["ctrl", "y"])
        elif action == "osk":
            ok = b.launch_osk()
        else:
            self.last_action_ok = False
            return f"Lệnh chưa hỗ trợ: {action}"

        self.last_action_ok = bool(ok)
        mode_tag = "DRY-RUN" if (self.dry_run or self.live_backend is None) else "LIVE"
        if not ok and self.uipi_blocked:
            return f"[{mode_tag} - UIPI BỊ CHẶN] Cửa sổ Admin chặn lệnh: {action}"
        return f"[{mode_tag}] Thực thi: {action}"

    def execute_macro_sequence(self, steps: List[str], now: Optional[float] = None) -> str:
        """Thực thi chuỗi lệnh Macro an toàn (tối đa 8 bước, dừng ngay nếu 1 bước lỗi/UIPI/Paused)."""
        safe_steps = parse_macro_steps(steps, max_steps=8)
        if not safe_steps:
            self.last_action_ok = False
            return "Macro rỗng"
        executed: List[str] = []
        for step in safe_steps:
            if ":" in step:
                act, pay = step.split(":", 1)
                act, pay = act.strip(), pay
            else:
                act, pay = step.strip(), ""
            if act in ("pause", "toggle_pause", "macro"):
                continue
            msg = self.execute_action(act, pay, now=now)
            if not self.last_action_ok:
                return f"Macro dừng tại '{act}': {msg}"
            executed.append(act)
        self.last_action_ok = bool(executed)
        mode_tag = "DRY-RUN" if (self.dry_run or self.live_backend is None) else "LIVE"
        return f"[{mode_tag}] Macro ({' -> '.join(executed)})"
