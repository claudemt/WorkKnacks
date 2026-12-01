from __future__ import annotations

import os
import sys
import threading
import time

WINDOW_HINT = "编辑 · "

INTERVAL = 0.25

SETTLE = 0.6

LAYOUT_GRACE = 4.0

MAX_WINDOWS = 24
STALE = 300.0

_ENV_KEY = "MD_EDITOR_IME"

_IS_WINDOWS = sys.platform == "win32"

WM_INPUTLANGCHANGEREQUEST = 0x0050
WM_IME_CONTROL = 0x0283
IMC_GETCONVERSIONMODE = 0x0001
IMC_SETCONVERSIONMODE = 0x0002

IME_CMODE_NATIVE = 0x0001

_LANG_ZH = 0x04

_SMTO = 0x0002 | 0x0004
_TIMEOUT = 40


def _primary(hkl: int) -> int:
    return hkl & 0x03FF


def chinese_mode(mode: int) -> bool:
    return bool(mode & IME_CMODE_NATIVE)


if _IS_WINDOWS:
    import ctypes
    from ctypes import wintypes as _wt

    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _imm32 = ctypes.WinDLL("imm32", use_last_error=True)

    _user32.GetForegroundWindow.restype = _wt.HWND
    _user32.GetWindowTextLengthW.argtypes = [_wt.HWND]
    _user32.GetWindowTextLengthW.restype = ctypes.c_int
    _user32.GetWindowTextW.argtypes = [_wt.HWND, _wt.LPWSTR, ctypes.c_int]
    _user32.GetWindowTextW.restype = ctypes.c_int
    _user32.GetWindowThreadProcessId.argtypes = [_wt.HWND, ctypes.POINTER(_wt.DWORD)]
    _user32.GetWindowThreadProcessId.restype = _wt.DWORD
    _user32.GetKeyboardLayout.argtypes = [_wt.DWORD]
    _user32.GetKeyboardLayout.restype = _wt.HKL
    _user32.GetKeyboardLayoutList.argtypes = [ctypes.c_int, ctypes.POINTER(_wt.HKL)]
    _user32.GetKeyboardLayoutList.restype = ctypes.c_int
    _user32.PostMessageW.argtypes = [_wt.HWND, _wt.UINT, _wt.WPARAM, _wt.LPARAM]
    _user32.PostMessageW.restype = _wt.BOOL
    _user32.SendMessageTimeoutW.argtypes = [
        _wt.HWND, _wt.UINT, _wt.WPARAM, _wt.LPARAM,
        _wt.UINT, _wt.UINT, ctypes.POINTER(ctypes.c_size_t),
    ]
    _user32.SendMessageTimeoutW.restype = ctypes.c_size_t

    _imm32.ImmGetDefaultIMEWnd.argtypes = [_wt.HWND]
    _imm32.ImmGetDefaultIMEWnd.restype = _wt.HWND

    def window_text(hwnd: int) -> str:
        n = _user32.GetWindowTextLengthW(hwnd)
        if n <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(n + 2)
        _user32.GetWindowTextW(hwnd, buf, n + 2)
        return buf.value

    def foreground_window() -> int:
        return int(_user32.GetForegroundWindow() or 0)

    def thread_of(hwnd: int) -> int:
        return int(_user32.GetWindowThreadProcessId(hwnd, None) or 0)

    def layout_of_window(hwnd: int) -> int:
        tid = thread_of(hwnd)
        if not tid:
            return 0
        return int(_user32.GetKeyboardLayout(tid) or 0)

    def installed_layouts() -> "list[int]":
        n = _user32.GetKeyboardLayoutList(0, None)
        if n <= 0:
            return []
        arr = (_wt.HKL * n)()
        got = _user32.GetKeyboardLayoutList(n, arr)
        return [int(arr[i]) for i in range(max(0, got))]

    def request_layout(hwnd: int, hkl: int) -> bool:
        return bool(_user32.PostMessageW(hwnd, WM_INPUTLANGCHANGEREQUEST, 0, hkl))

    def _ime_window(hwnd: int) -> int:
        return int(_imm32.ImmGetDefaultIMEWnd(hwnd) or 0)

    def _ime_call(hwnd: int, sub: int, wparam: int) -> "int | None":
        ime = _ime_window(hwnd)
        if not ime:
            return None
        out = ctypes.c_size_t(0)
        ok = _user32.SendMessageTimeoutW(
            ime, WM_IME_CONTROL, sub, wparam, _SMTO, _TIMEOUT, ctypes.byref(out)
        )
        if not ok:
            return None
        return int(out.value)

    def conversion_mode(hwnd: int) -> "int | None":
        got = _ime_call(hwnd, IMC_GETCONVERSIONMODE, 0)
        return None if got is None else got & 0xFFFF

    def set_conversion_mode(hwnd: int, mode: int) -> bool:
        cur = conversion_mode(hwnd)
        sentence = ((cur or 0) >> 16) & 0xFFFF
        wparam = (mode & 0xFFFF) | (sentence << 16)
        return _ime_call(hwnd, IMC_SETCONVERSIONMODE, wparam) is not None

else:
    def window_text(hwnd: int) -> str:
        return ""

    def foreground_window() -> int:
        return 0

    def thread_of(hwnd: int) -> int:
        return 0

    def layout_of_window(hwnd: int) -> int:
        return 0

    def installed_layouts() -> "list[int]":
        return []

    def request_layout(hwnd: int, hkl: int) -> bool:
        return False

    def conversion_mode(hwnd: int) -> "int | None":
        return None

    def set_conversion_mode(hwnd: int, mode: int) -> bool:
        return False


def enabled() -> bool:
    return _IS_WINDOWS and os.environ.get(_ENV_KEY, "1").strip().lower() not in {
        "0", "off", "false", "no", "",
    }


def chinese_layout() -> "int | None":
    layouts = [h for h in installed_layouts() if _primary(h) == _LANG_ZH]
    if not layouts:
        return None
    for h in layouts:
        if (h & 0xFFFF) == 0x0804:
            return h
    return layouts[0]


class ImeGuard:

    def __init__(self, hint: str = WINDOW_HINT, interval: float = INTERVAL):
        self._hint = hint
        self._interval = interval
        self._stop = threading.Event()
        self._thread: "threading.Thread | None" = None
        self._states: "dict[int, dict]" = {}
        self._active = 0
        self._layout = None

    def start(self) -> "ImeGuard":
        if self._thread is not None or not enabled():
            return self
        self._layout = chinese_layout()
        if not self._layout:
            return self
        t = threading.Thread(target=self._run, daemon=True, name="workknacks-ime")
        self._thread = t
        t.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        t = self._thread
        if t is not None:
            t.join(timeout=1.0)
        self._thread = None

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _run(self) -> None:
        while not self._stop.wait(self._interval):
            try:
                self._tick()
            except Exception:
                pass

    def _tick(self) -> None:
        fg = foreground_window()
        if not fg or self._hint not in window_text(fg):
            self._active = 0
            return

        layout = layout_of_window(fg)
        if not layout:
            return

        now = time.monotonic()
        st = self._states.get(fg)
        if st is None:
            st = {"applied": None, "user_mode": None, "settle": 0.0,
                  "entry": now, "retry": 0.0, "seen": now}
            self._states[fg] = st
            self._prune(now)
        st["seen"] = now

        entering = self._active != fg
        if entering:
            self._active = fg
            st["entry"] = now
            st["retry"] = 0.0
            st["settle"] = 0.0

        if layout != self._layout:
            st["applied"] = None
            if now - st["entry"] <= LAYOUT_GRACE and now >= st["retry"]:
                st["retry"] = now + 1.0
                request_layout(fg, self._layout)
            return

        mode = conversion_mode(fg)
        if mode is None:
            return

        target = st["user_mode"] if st["user_mode"] is not None else 0

        if entering or st["applied"] is None:
            if chinese_mode(mode) != chinese_mode(target):
                if not set_conversion_mode(fg, target):
                    return
                mode = conversion_mode(fg)
                if mode is None:
                    return
            st["applied"] = mode
            st["settle"] = now + SETTLE
            return

        if now < st["settle"]:
            return
        if chinese_mode(mode) != chinese_mode(st["applied"]):
            st["user_mode"] = mode
            st["applied"] = mode

    def _prune(self, now: float) -> None:
        if len(self._states) <= MAX_WINDOWS:
            return
        for k in [k for k, v in self._states.items() if now - v.get("seen", now) > STALE]:
            self._states.pop(k, None)
