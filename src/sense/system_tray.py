"""Khay hệ thống Windows (System Tray) thuần Win32 ``Shell_NotifyIconW`` & Tự khởi động Registry.

Giúp người dùng cuối thu gọn SENSE chạy nền không hiện cửa sổ console, bật/tắt nhanh
chỉ bằng chuột phải trên icon khay hệ thống (0 pip dependency mới).
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from pathlib import Path
import sys
import threading
from typing import Any, Callable, Dict, Optional, Sequence, Tuple

IS_WINDOWS = sys.platform == "win32"
RUN_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
SINGLE_INSTANCE_MUTEX_NAME = r"Local\SENSE_SingleInstance"
SINGLE_INSTANCE_SHOW_MSG = "SENSE_SingleInstance_ShowWindow"
_ERROR_ALREADY_EXISTS = 183
_HWND_BROADCAST = 0xFFFF

# Win32 constants
_WM_NULL = 0x0000
_WM_DESTROY = 0x0002
_WM_CLOSE = 0x0010
_WM_APP = 0x8000
_WM_TRAYICON = _WM_APP + 1
_WM_LBUTTONDBLCLK = 0x0203
_WM_RBUTTONUP = 0x0205

_NIM_ADD = 0x00000000
_NIM_MODIFY = 0x00000001
_NIM_DELETE = 0x00000002

_NIF_MESSAGE = 0x00000001
_NIF_ICON = 0x00000002
_NIF_TIP = 0x00000004
_NIF_INFO = 0x00000010
_NIIF_INFO = 0x00000001

_MF_STRING = 0x00000000
_MF_CHECKED = 0x00000008
_MF_SEPARATOR = 0x00000800
_TPM_RETURNCMD = 0x0100
_TPM_RIGHTBUTTON = 0x0002
_IDI_APPLICATION = 32512
_IMAGE_ICON = 1
_LR_LOADFROMFILE = 0x0010
_LR_DEFAULTSIZE = 0x0040

_ID_TOGGLE_WINDOW = 1001
_ID_TOGGLE_PAUSE = 1002
_ID_TOGGLE_MINI_DOCK = 1003
_ID_QUICK_CALIBRATE = 1004
_ID_OPEN_WIZARD = 1005
_ID_TOGGLE_SIMPLE_MODE = 1006
_ID_TOGGLE_AUTOSTART = 1007
_ID_EXIT = 1099


def _configure_win32_apis(user32: Any, kernel32: Any, shell32: Any) -> None:
    """Khai báo đầy đủ chữ ký 64-bit (HWND/HMENU/HICON/HANDLE) chống cắt 32-bit trên Windows x64."""
    user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.DefWindowProcW.restype = ctypes.c_ssize_t
    user32.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
    user32.RegisterWindowMessageW.restype = wintypes.UINT
    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.PostMessageW.restype = wintypes.BOOL
    user32.RegisterClassExW.argtypes = [ctypes.c_void_p]
    user32.RegisterClassExW.restype = wintypes.ATOM
    user32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
    user32.UnregisterClassW.restype = wintypes.BOOL
    user32.CreateWindowExW.argtypes = [
        wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
    ]
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.LoadIconW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR]
    user32.LoadIconW.restype = wintypes.HICON
    user32.DestroyIcon.argtypes = [wintypes.HICON]
    user32.DestroyIcon.restype = wintypes.BOOL
    user32.CreatePopupMenu.argtypes = []
    user32.CreatePopupMenu.restype = wintypes.HMENU
    user32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR]
    user32.AppendMenuW.restype = wintypes.BOOL
    user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    user32.GetCursorPos.restype = wintypes.BOOL
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL
    user32.TrackPopupMenu.argtypes = [
        wintypes.HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int,
        ctypes.c_int, wintypes.HWND, ctypes.c_void_p,
    ]
    user32.TrackPopupMenu.restype = wintypes.BOOL
    user32.DestroyMenu.argtypes = [wintypes.HMENU]
    user32.DestroyMenu.restype = wintypes.BOOL
    user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
    user32.GetMessageW.restype = ctypes.c_int
    user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
    user32.TranslateMessage.restype = wintypes.BOOL
    user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
    user32.DispatchMessageW.restype = ctypes.c_ssize_t
    user32.PostQuitMessage.argtypes = [ctypes.c_int]
    user32.PostQuitMessage.restype = None
    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    kernel32.GetModuleHandleW.restype = wintypes.HMODULE
    shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.c_void_p]
    shell32.Shell_NotifyIconW.restype = wintypes.BOOL


def format_tray_tooltip(text: str, max_len: int = 127) -> str:
    """Cắt gọn chuỗi tooltip cho Win32 ``NOTIFYICONDATAW.szTip`` (tối đa 127 ký tự)."""
    cleaned = " ".join(str(text or "SENSE v5.1").replace("\r", " ").replace("\n", " ").split())
    if len(cleaned) <= max_len:
        return cleaned
    return cleaned[: max(1, max_len - 1)] + "…"


class SingleInstanceGuard:
    """Khóa đơn tiến trình Windows (``Local\\SENSE_SingleInstance``) chống xung đột webcam & phím tắt F8/F9.

    Hỗ trợ đánh thức/hiện cửa sổ phiên SENSE đang chạy ẩn trên khay hệ thống khi người dùng mở lại ứng dụng.
    """

    def __init__(
        self,
        mutex_name: str = SINGLE_INSTANCE_MUTEX_NAME,
        *,
        show_msg_name: str = SINGLE_INSTANCE_SHOW_MSG,
    ) -> None:
        self.mutex_name = str(mutex_name or SINGLE_INSTANCE_MUTEX_NAME)
        self.show_msg_name = str(show_msg_name or SINGLE_INSTANCE_SHOW_MSG)
        self._handle: Optional[int] = None
        self._already_running: bool = False
        self._kernel32 = None

    @property
    def already_running(self) -> bool:
        return self._already_running

    @property
    def acquired(self) -> bool:
        return (self._handle is not None) and (not self._already_running)

    def acquire(self) -> bool:
        """Trả ``True`` nếu đây là phiên duy nhất; trả ``False`` nếu đã có phiên SENSE khác đang chạy."""
        if not IS_WINDOWS:
            self._already_running = False
            return True
        if self._handle is not None:
            return not self._already_running
        try:
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
            k32.CreateMutexW.restype = wintypes.HANDLE
            k32.CloseHandle.argtypes = [wintypes.HANDLE]
            k32.CloseHandle.restype = wintypes.BOOL

            handle = k32.CreateMutexW(None, False, self.mutex_name)
            last_err = ctypes.get_last_error()
            self._kernel32 = k32
            if not handle:
                self._already_running = False
                return True
            if last_err == _ERROR_ALREADY_EXISTS:
                k32.CloseHandle(handle)
                self._handle = None
                self._already_running = True
                return False
            self._handle = int(handle)
            self._already_running = False
            return True
        except Exception:
            self._already_running = False
            return True

    def notify_existing_instance(self) -> bool:
        """Gửi thông điệp Win32 đánh thức phiên SENSE đang chạy (kể cả khi đang ẩn trong System Tray)."""
        if not IS_WINDOWS:
            return False
        try:
            user32 = ctypes.windll.user32
            user32.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
            user32.RegisterWindowMessageW.restype = wintypes.UINT
            user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
            user32.PostMessageW.restype = wintypes.BOOL
            msg_id = int(user32.RegisterWindowMessageW(self.show_msg_name))
            if msg_id:
                user32.PostMessageW(wintypes.HWND(_HWND_BROADCAST), msg_id, 0, 0)
                return True
        except Exception:
            pass
        return False

    def release(self) -> None:
        handle = self._handle
        self._handle = None
        if handle and IS_WINDOWS:
            try:
                k32 = self._kernel32 or ctypes.WinDLL("kernel32", use_last_error=True)
                k32.CloseHandle(wintypes.HANDLE(handle))
            except Exception:
                pass

    def __enter__(self) -> "SingleInstanceGuard":
        self.acquire()
        return self

    def __exit__(self, *_args: object) -> None:
        self.release()


def build_autostart_command(
    python_exe: Optional[str] = None,
    extra_args: Sequence[str] = ("--tray",),
) -> str:
    """Tạo dòng lệnh an toàn cho khóa Registry ``HKCU\\...\\Run`` (ưu tiên ``pythonw.exe``)."""
    args_str = " ".join(str(a).strip() for a in extra_args if str(a).strip())
    suffix = f" {args_str}" if args_str else ""
    if getattr(sys, "frozen", False) and python_exe is None:
        return f'"{sys.executable}"{suffix}'

    exe_path = Path(python_exe or sys.executable)
    if exe_path.name.lower() == "python.exe":
        pythonw = exe_path.with_name("pythonw.exe")
        if pythonw.exists():
            exe_path = pythonw
    return f'"{exe_path}" -m sense{suffix}'


def is_autostart_enabled(
    app_name: str = "SENSE",
    *,
    _store: Optional[Dict[str, str]] = None,
) -> bool:
    """Kiểm tra trạng thái tự khởi động cùng Windows (hỗ trợ ``_store`` giả lập khi unit test)."""
    if _store is not None:
        return bool(_store.get(app_name))
    if not IS_WINDOWS:
        return False
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_REG_PATH, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, app_name)
            return bool(val)
    except OSError:
        return False


def set_autostart_enabled(
    enabled: bool,
    app_name: str = "SENSE",
    command: Optional[str] = None,
    *,
    _store: Optional[Dict[str, str]] = None,
) -> Tuple[bool, str]:
    """Bật hoặc tắt tự khởi động cùng Windows trong ``HKCU\\...\\Run``."""
    cmd = command or build_autostart_command()
    if _store is not None:
        if enabled:
            _store[app_name] = cmd
            return True, f"Đã bật tự khởi động: {cmd}"
        _store.pop(app_name, None)
        return True, "Đã tắt tự khởi động cùng Windows."

    if not IS_WINDOWS:
        return False, "Tự khởi động Registry chỉ hỗ trợ trên Windows."
    try:
        import winreg

        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_REG_PATH, 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                winreg.SetValueEx(key, app_name, 0, winreg.REG_SZ, cmd)
                return True, "Đã bật tự khởi động SENSE cùng Windows."
            try:
                winreg.DeleteValue(key, app_name)
            except FileNotFoundError:
                pass
            return True, "Đã tắt tự khởi động SENSE cùng Windows."
    except OSError as exc:
        return False, f"Không thể cập nhật Registry tự khởi động: {exc}"


if IS_WINDOWS:

    class _GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", wintypes.DWORD),
            ("Data2", wintypes.WORD),
            ("Data3", wintypes.WORD),
            ("Data4", ctypes.c_ubyte * 8),
        ]

    class _NOTIFYICONDATAW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("hWnd", wintypes.HWND),
            ("uID", wintypes.UINT),
            ("uFlags", wintypes.UINT),
            ("uCallbackMessage", wintypes.UINT),
            ("hIcon", wintypes.HICON),
            ("szTip", ctypes.c_wchar * 128),
            ("dwState", wintypes.DWORD),
            ("dwStateMask", wintypes.DWORD),
            ("szInfo", ctypes.c_wchar * 256),
            ("uTimeoutOrVersion", wintypes.UINT),
            ("szInfoTitle", ctypes.c_wchar * 64),
            ("dwInfoFlags", wintypes.DWORD),
            ("guidItem", _GUID),
            ("hBalloonIcon", wintypes.HICON),
        ]

    _WNDPROC = ctypes.WINFUNCTYPE(
        ctypes.c_ssize_t,
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    )

    class _WNDCLASSEXW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.UINT),
            ("style", wintypes.UINT),
            ("lpfnWndProc", _WNDPROC),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", wintypes.HINSTANCE),
            ("hIcon", wintypes.HICON),
            ("hCursor", wintypes.HANDLE),
            ("hbrBackground", wintypes.HBRUSH),
            ("lpszMenuName", wintypes.LPCWSTR),
            ("lpszClassName", wintypes.LPCWSTR),
            ("hIconSm", wintypes.HICON),
        ]


class WindowsSystemTray:
    """Biểu tượng khay hệ thống Windows thuần Win32 chạy trên thread riêng."""

    def __init__(
        self,
        *,
        tooltip: str = "SENSE v5.1",
        icon_path: Optional[Path] = None,
        on_toggle_window: Optional[Callable[[], None]] = None,
        on_show_window: Optional[Callable[[], None]] = None,
        on_toggle_pause: Optional[Callable[[], None]] = None,
        on_toggle_mini_dock: Optional[Callable[[], None]] = None,
        on_open_wizard: Optional[Callable[[], None]] = None,
        on_quick_calibrate: Optional[Callable[[], None]] = None,
        on_toggle_simple_mode: Optional[Callable[[], None]] = None,
        on_toggle_autostart: Optional[Callable[[], None]] = None,
        on_exit: Optional[Callable[[], None]] = None,
        state_provider: Optional[Callable[[], Dict[str, bool]]] = None,
    ) -> None:
        self._tooltip = format_tray_tooltip(tooltip)
        if icon_path is None:
            from .config import resolve_app_icon_path

            self._icon_path: Optional[Path] = resolve_app_icon_path()
        else:
            self._icon_path = Path(icon_path)
        self._owns_hicon = False
        self._on_toggle_window = on_toggle_window
        self._on_show_window = on_show_window
        self._on_toggle_pause = on_toggle_pause
        self._on_toggle_mini_dock = on_toggle_mini_dock
        self._on_open_wizard = on_open_wizard
        self._on_quick_calibrate = on_quick_calibrate
        self._on_toggle_simple_mode = on_toggle_simple_mode
        self._on_toggle_autostart = on_toggle_autostart
        self._on_exit = on_exit
        self._state_provider = state_provider

        self._thread: Optional[threading.Thread] = None
        self._ready = threading.Event()
        self._running = False
        self._hwnd: Optional[int] = None
        self._hicon: Optional[int] = None
        self._wndproc_ref = None
        self._class_name = f"SENSE_TRAY_{id(self)}"
        self._nid_lock = threading.Lock()
        self._started_ok = False
        self._taskbar_created_msg: int = 0
        self._show_window_msg: int = 0

    @property
    def is_running(self) -> bool:
        return self._running and self._thread is not None and self._thread.is_alive()

    def start(self) -> bool:
        if not IS_WINDOWS:
            return False
        if self.is_running:
            return True
        self._ready.clear()
        self._started_ok = False
        self._thread = threading.Thread(target=self._run_loop, name="SENSE-Tray", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=1.5)
        return self._started_ok

    def _safe_call(self, cb: Optional[Callable[[], None]]) -> None:
        if cb is None:
            return
        try:
            cb()
        except Exception:
            pass

    def _get_state(self) -> Dict[str, bool]:
        if self._state_provider is None:
            return {}
        try:
            res = self._state_provider()
            return dict(res) if isinstance(res, dict) else {}
        except Exception:
            return {}

    def _make_nid(self, hwnd: int, flags: int) -> "_NOTIFYICONDATAW":
        nid = _NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(_NOTIFYICONDATAW)
        nid.hWnd = hwnd
        nid.uID = 1
        nid.uFlags = flags
        nid.uCallbackMessage = _WM_TRAYICON
        if self._hicon:
            nid.hIcon = self._hicon
        nid.szTip = self._tooltip
        return nid

    def _show_context_menu(self, hwnd: int) -> None:
        user32 = ctypes.windll.user32
        state = self._get_state()
        menu = user32.CreatePopupMenu()
        if not menu:
            return
        try:
            win_label = "Ẩn cửa sổ điều khiển" if state.get("window_visible", True) else "Hiện cửa sổ điều khiển"
            user32.AppendMenuW(menu, _MF_STRING, _ID_TOGGLE_WINDOW, win_label)
            user32.AppendMenuW(
                menu,
                _MF_STRING | (_MF_CHECKED if state.get("paused") else 0),
                _ID_TOGGLE_PAUSE,
                "Tạm dừng điều khiển (F8)",
            )
            user32.AppendMenuW(
                menu,
                _MF_STRING | (_MF_CHECKED if state.get("mini_dock") else 0),
                _ID_TOGGLE_MINI_DOCK,
                "Thanh nổi Mini-Dock",
            )
            user32.AppendMenuW(menu, _MF_SEPARATOR, 0, None)
            user32.AppendMenuW(menu, _MF_STRING, _ID_QUICK_CALIBRATE, "Hiệu chuẩn đầu nhanh (4s)")
            user32.AppendMenuW(menu, _MF_STRING, _ID_OPEN_WIZARD, "Hướng dẫn thiết lập lần đầu")
            user32.AppendMenuW(
                menu,
                _MF_STRING | (_MF_CHECKED if state.get("simple_mode") else 0),
                _ID_TOGGLE_SIMPLE_MODE,
                "Chế độ đơn giản",
            )
            user32.AppendMenuW(
                menu,
                _MF_STRING | (_MF_CHECKED if state.get("autostart") else 0),
                _ID_TOGGLE_AUTOSTART,
                "Tự khởi động cùng Windows",
            )
            user32.AppendMenuW(menu, _MF_SEPARATOR, 0, None)
            user32.AppendMenuW(menu, _MF_STRING, _ID_EXIT, "Thoát SENSE")

            pt = wintypes.POINT()
            user32.GetCursorPos(ctypes.byref(pt))
            user32.SetForegroundWindow(hwnd)
            cmd = user32.TrackPopupMenu(
                menu,
                _TPM_RETURNCMD | _TPM_RIGHTBUTTON,
                pt.x,
                pt.y,
                0,
                hwnd,
                None,
            )
            user32.PostMessageW(hwnd, _WM_NULL, 0, 0)
        finally:
            user32.DestroyMenu(menu)

        if cmd == _ID_TOGGLE_WINDOW:
            self._safe_call(self._on_toggle_window)
        elif cmd == _ID_TOGGLE_PAUSE:
            self._safe_call(self._on_toggle_pause)
        elif cmd == _ID_TOGGLE_MINI_DOCK:
            self._safe_call(self._on_toggle_mini_dock)
        elif cmd == _ID_QUICK_CALIBRATE:
            self._safe_call(self._on_quick_calibrate)
        elif cmd == _ID_OPEN_WIZARD:
            self._safe_call(self._on_open_wizard)
        elif cmd == _ID_TOGGLE_SIMPLE_MODE:
            self._safe_call(self._on_toggle_simple_mode)
        elif cmd == _ID_TOGGLE_AUTOSTART:
            self._safe_call(self._on_toggle_autostart)
        elif cmd == _ID_EXIT:
            self._safe_call(self._on_exit)

    def _readd_tray_icon(self) -> bool:
        """Đăng ký lại biểu tượng khay hệ thống khi ``explorer.exe`` khởi động lại (``TaskbarCreated``)."""
        if not IS_WINDOWS:
            return False
        with self._nid_lock:
            if not self._hwnd:
                return False
            try:
                nid = self._make_nid(self._hwnd, _NIF_MESSAGE | _NIF_ICON | _NIF_TIP)
                return bool(ctypes.windll.shell32.Shell_NotifyIconW(_NIM_ADD, ctypes.byref(nid)))
            except Exception:
                return False

    def _handle_window_message(self, hwnd: int, msg: int, wparam: int, lparam: int) -> Optional[int]:
        """Xử lý sự kiện cửa sổ ẩn của tray (tách riêng để dễ unit-test ``TaskbarCreated`` & đánh thức cửa sổ)."""
        del wparam
        if msg == _WM_TRAYICON:
            ev = int(lparam) & 0xFFFF
            if ev == _WM_LBUTTONDBLCLK:
                self._safe_call(self._on_toggle_window)
                return 0
            if ev == _WM_RBUTTONUP:
                self._show_context_menu(hwnd)
                return 0
            return 0
        if self._taskbar_created_msg and msg == self._taskbar_created_msg:
            self._readd_tray_icon()
            return 0
        if self._show_window_msg and msg == self._show_window_msg:
            self._safe_call(self._on_show_window or self._on_toggle_window)
            return 0
        if msg == _WM_DESTROY:
            if IS_WINDOWS:
                ctypes.windll.user32.PostQuitMessage(0)
            return 0
        return None

    def _run_loop(self) -> None:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        shell32 = ctypes.windll.shell32

        _configure_win32_apis(user32, kernel32, shell32)

        try:
            self._taskbar_created_msg = int(user32.RegisterWindowMessageW("TaskbarCreated"))
        except Exception:
            self._taskbar_created_msg = 0
        try:
            self._show_window_msg = int(user32.RegisterWindowMessageW(SINGLE_INSTANCE_SHOW_MSG))
        except Exception:
            self._show_window_msg = 0

        def wndproc(hwnd, msg, wparam, lparam):
            handled = self._handle_window_message(hwnd, int(msg), int(wparam), int(lparam))
            if handled is not None:
                return handled
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        self._wndproc_ref = _WNDPROC(wndproc)
        hinst = kernel32.GetModuleHandleW(None)
        wc = _WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
        wc.lpfnWndProc = self._wndproc_ref
        wc.hInstance = hinst
        wc.lpszClassName = self._class_name
        atom = user32.RegisterClassExW(ctypes.byref(wc))
        if not atom:
            self._ready.set()
            return

        hwnd = user32.CreateWindowExW(
            0,
            self._class_name,
            "SENSE Tray Hidden Window",
            0,
            0,
            0,
            0,
            0,
            None,
            None,
            hinst,
            None,
        )
        if not hwnd:
            user32.UnregisterClassW(self._class_name, hinst)
            self._ready.set()
            return

        self._hwnd = int(hwnd)
        self._hicon = None
        self._owns_hicon = False
        if self._icon_path is not None and self._icon_path.is_file():
            try:
                user32.LoadImageW.argtypes = [
                    wintypes.HINSTANCE,
                    wintypes.LPCWSTR,
                    wintypes.UINT,
                    ctypes.c_int,
                    ctypes.c_int,
                    wintypes.UINT,
                ]
                user32.LoadImageW.restype = wintypes.HANDLE
                loaded_icon = user32.LoadImageW(
                    None,
                    str(self._icon_path),
                    _IMAGE_ICON,
                    0,
                    0,
                    _LR_LOADFROMFILE | _LR_DEFAULTSIZE,
                )
                if loaded_icon:
                    self._hicon = int(loaded_icon)
                    self._owns_hicon = True
            except Exception:
                self._hicon = None
                self._owns_hicon = False
        if not self._hicon:
            self._hicon = user32.LoadIconW(None, ctypes.cast(ctypes.c_void_p(_IDI_APPLICATION), wintypes.LPCWSTR))
        nid = self._make_nid(self._hwnd, _NIF_MESSAGE | _NIF_ICON | _NIF_TIP)
        ok = bool(shell32.Shell_NotifyIconW(_NIM_ADD, ctypes.byref(nid)))
        self._running = ok
        self._started_ok = ok
        self._ready.set()

        if ok:
            msg = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))

        with self._nid_lock:
            if self._hwnd:
                try:
                    del_nid = self._make_nid(self._hwnd, 0)
                    shell32.Shell_NotifyIconW(_NIM_DELETE, ctypes.byref(del_nid))
                except Exception:
                    pass
                self._hwnd = None
        if self._owns_hicon and self._hicon:
            try:
                user32.DestroyIcon(self._hicon)
            except Exception:
                pass
            self._hicon = None
            self._owns_hicon = False
        try:
            user32.UnregisterClassW(self._class_name, hinst)
        except Exception:
            pass
        self._running = False

    def update_tooltip(self, text: str) -> None:
        self._tooltip = format_tray_tooltip(text)
        if not IS_WINDOWS or not self._running:
            return
        with self._nid_lock:
            if not self._hwnd:
                return
            try:
                nid = self._make_nid(self._hwnd, _NIF_TIP)
                ctypes.windll.shell32.Shell_NotifyIconW(_NIM_MODIFY, ctypes.byref(nid))
            except Exception:
                pass

    def show_balloon(self, title: str, message: str) -> None:
        if not IS_WINDOWS or not self._running:
            return
        with self._nid_lock:
            if not self._hwnd:
                return
            try:
                nid = self._make_nid(self._hwnd, _NIF_INFO)
                nid.szInfoTitle = str(title or "SENSE")[:63]
                nid.szInfo = str(message or "")[:255]
                nid.dwInfoFlags = _NIIF_INFO
                ctypes.windll.shell32.Shell_NotifyIconW(_NIM_MODIFY, ctypes.byref(nid))
            except Exception:
                pass

    def stop(self) -> None:
        if not IS_WINDOWS:
            self._running = False
            return
        hwnd = self._hwnd
        if hwnd:
            try:
                ctypes.windll.user32.PostMessageW(hwnd, _WM_CLOSE, 0, 0)
            except Exception:
                pass
        if self._thread is not None and self._thread.is_alive() and threading.current_thread() is not self._thread:
            self._thread.join(timeout=1.5)
        self._running = False
        self._thread = None
