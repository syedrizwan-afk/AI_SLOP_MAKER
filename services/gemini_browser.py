import json
import os
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path


DEBUG_PORT = 9222


def chrome_executable() -> Path:
    candidates = [
        Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google/Chrome/Application/chrome.exe",
        Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")) / "Google/Chrome/Application/chrome.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Google/Chrome/Application/chrome.exe",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise FileNotFoundError("Google Chrome was not found in the standard Windows install locations.")


def debugging_browser_info(port: int = DEBUG_PORT):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=1) as response:
            return json.loads(response.read().decode("utf-8"))
    except (OSError, urllib.error.URLError, json.JSONDecodeError):
        return None


def get_smaller_monitor_rect() -> dict:
    """Return work-area rect of the smaller connected monitor (or primary fallback)."""
    default = {"left": 0, "top": 0, "width": 1280, "height": 800}
    if os.name != "nt":
        return default
    try:
        import ctypes
        from ctypes import wintypes

        class RECT(ctypes.Structure):
            _fields_ = [
                ("left", ctypes.c_long),
                ("top", ctypes.c_long),
                ("right", ctypes.c_long),
                ("bottom", ctypes.c_long),
            ]

        class MONITORINFO(ctypes.Structure):
            _fields_ = [
                ("cbSize", ctypes.c_ulong),
                ("rcMonitor", RECT),
                ("rcWork", RECT),
                ("dwFlags", ctypes.c_ulong),
            ]

        monitors = []

        def cb(_hmon, _hdc, _lprc, _data):
            mi = MONITORINFO()
            mi.cbSize = ctypes.sizeof(MONITORINFO)
            ctypes.windll.user32.GetMonitorInfoW(_hmon, ctypes.byref(mi))
            w = max(320, mi.rcWork.right - mi.rcWork.left)
            h = max(240, mi.rcWork.bottom - mi.rcWork.top)
            monitors.append({
                "left": int(mi.rcWork.left),
                "top": int(mi.rcWork.top),
                "width": int(w),
                "height": int(h),
                "area": int(w * h),
                "primary": bool(mi.dwFlags & 1),
            })
            return True

        PROC = ctypes.WINFUNCTYPE(
            ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(RECT), ctypes.c_ssize_t
        )
        ctypes.windll.user32.EnumDisplayMonitors(0, 0, PROC(cb), 0)
        if not monitors:
            return default
        # Pick smallest screen by area (tie-break: prefer non-primary if equal)
        monitors.sort(key=lambda m: (m["area"], 1 if m["primary"] else 0))
        return monitors[0]
    except Exception:
        return default


def _find_gemini_chrome_hwnd():
    """Find the Chrome window handle for the Gemini automation browser."""
    if os.name != "nt":
        return None
    import ctypes
    user32 = ctypes.windll.user32
    matches = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def enum_cb(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        lower = (buf.value or "").lower()
        if "chrome" in lower and ("gemini" in lower or "google" in lower):
            matches.append((0 if "gemini" in lower else 1, hwnd))
        return True

    user32.EnumWindows(enum_cb, 0)
    if not matches:
        return None
    matches.sort(key=lambda item: item[0])
    return matches[0][1]


def place_gemini_on_smaller_display() -> bool:
    """Position Gemini Chrome on the smaller display WITHOUT stealing focus or moving cursor."""
    if os.name != "nt":
        return False
    try:
        import ctypes
        hwnd = _find_gemini_chrome_hwnd()
        if not hwnd:
            return False
        rect = get_smaller_monitor_rect()
        user32 = ctypes.windll.user32
        SW_RESTORE = 9
        SWP_NOZORDER = 0x0004
        SWP_NOACTIVATE = 0x0010
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, SW_RESTORE)
        user32.SetWindowPos(
            hwnd,
            0,
            rect["left"],
            rect["top"],
            rect["width"],
            rect["height"],
            SWP_NOZORDER | SWP_NOACTIVATE,
        )
        return True
    except Exception:
        return False


def ensure_gemini_browser(profile_dir: Path, url: str = "https://gemini.google.com/app", timeout: int = 30):
    """Start visible Chrome once on the smaller display with CDP enabled; subsequent tasks reuse it."""
    profile_dir = Path(profile_dir).resolve()
    profile_dir.mkdir(parents=True, exist_ok=True)
    info = debugging_browser_info()
    if info:
        if "Chrome/" not in info.get("Browser", ""):
            raise RuntimeError(f"Port {DEBUG_PORT} is already used by a different debugging browser.")
        place_gemini_on_smaller_display()
        return {"pid": None, "reused": True}

    rect = get_smaller_monitor_rect()
    chrome = chrome_executable()
    args = [
        str(chrome),
        f"--user-data-dir={profile_dir}",
        f"--remote-debugging-port={DEBUG_PORT}",
        "--remote-debugging-address=127.0.0.1",
        "--remote-allow-origins=*",
        f"--window-position={rect['left']},{rect['top']}",
        f"--window-size={rect['width']},{rect['height']}",
        "--disable-blink-features=AutomationControlled",
        url,
    ]
    proc = subprocess.Popen(args)
    deadline = time.time() + timeout
    while time.time() < deadline:
        info = debugging_browser_info()
        if info:
            place_gemini_on_smaller_display()
            return {"pid": proc.pid, "reused": False}
        if proc.poll() is not None:
            break
        time.sleep(0.5)
    raise RuntimeError(
        "Chrome did not expose its automation port. Close any old Gemini window using this profile, "
        "then launch Gemini Login again."
    )


def focus_gemini_window() -> bool:
    """Explicitly bring the Gemini Chrome window to the foreground when requested by the user."""
    if os.name != "nt":
        return False
    try:
        import ctypes
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32

        hwnd = _find_gemini_chrome_hwnd()
        if not hwnd:
            return False

        SW_RESTORE = 9
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, SW_RESTORE)
        fg_hwnd = user32.GetForegroundWindow()
        fg_tid = user32.GetWindowThreadProcessId(fg_hwnd, None) if fg_hwnd else 0
        cur_tid = kernel32.GetCurrentThreadId()
        attached = False
        if fg_tid and fg_tid != cur_tid:
            attached = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
        try:
            user32.BringWindowToTop(hwnd)
            user32.SetForegroundWindow(hwnd)
        finally:
            if attached:
                user32.AttachThreadInput(cur_tid, fg_tid, False)
        return True
    except Exception:
        return False
