"""Best-effort Windows desktop alerts; durable notices remain in the application."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path


def notify(title: str, message: str):
    if os.name != "nt":
        return {"supported": False, "requested": False, "detail": "通知已保存在工作台通知中心。"}
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", prefix="traderharness-notice-", suffix=".json", delete=False
    ) as stream:
        json.dump({"title": title[:63], "message": message[:255]}, stream, ensure_ascii=False)
        path = stream.name
    try:
        process = subprocess.Popen(
            [sys.executable, "-m", "traderharness.codex.system_notifications", path],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except OSError:
        Path(path).unlink(missing_ok=True)
        raise
    receipt = Path(path + ".receipt")
    try:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if receipt.exists():
                break
            if process.poll() is not None:
                raise RuntimeError("Windows 通知未能提交，通知仍保存在工作台。")
            time.sleep(0.05)
        else:
            raise RuntimeError("Windows 通知响应超时，通知仍保存在工作台。")
    finally:
        receipt.unlink(missing_ok=True)
    return {
        "supported": True,
        "requested": True,
        "detail": "已请求 Windows 显示通知；请检查系统通知设置或勿扰模式。通知也保存在工作台。",
    }


def windows_balloon(title, message, *, accepted=None):
    import ctypes
    from ctypes import wintypes as w

    class GUID(ctypes.Structure):
        _fields_ = [("a", w.DWORD), ("b", w.WORD), ("c", w.WORD), ("d", ctypes.c_ubyte * 8)]

    class Notice(ctypes.Structure):
        _fields_ = [
            ("cbSize", w.DWORD),
            ("hWnd", w.HWND),
            ("uID", w.UINT),
            ("uFlags", w.UINT),
            ("uCallbackMessage", w.UINT),
            ("hIcon", w.HICON),
            ("szTip", w.WCHAR * 128),
            ("dwState", w.DWORD),
            ("dwStateMask", w.DWORD),
            ("szInfo", w.WCHAR * 256),
            ("uTimeout", w.UINT),
            ("szInfoTitle", w.WCHAR * 64),
            ("dwInfoFlags", w.DWORD),
            ("guidItem", GUID),
            ("hBalloonIcon", w.HICON),
        ]

    user = ctypes.WinDLL("user32", use_last_error=True)
    shell = ctypes.WinDLL("shell32", use_last_error=True)
    user.CreateWindowExW.argtypes = [
        w.DWORD,
        w.LPCWSTR,
        w.LPCWSTR,
        w.DWORD,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        w.HWND,
        w.HMENU,
        w.HINSTANCE,
        w.LPVOID,
    ]
    user.CreateWindowExW.restype = w.HWND
    user.LoadIconW.argtypes = [w.HINSTANCE, w.LPCWSTR]
    user.LoadIconW.restype = w.HICON
    user.DestroyWindow.argtypes = [w.HWND]
    user.PeekMessageW.argtypes = [ctypes.POINTER(w.MSG), w.HWND, w.UINT, w.UINT, w.UINT]
    user.TranslateMessage.argtypes = [ctypes.POINTER(w.MSG)]
    user.DispatchMessageW.argtypes = [ctypes.POINTER(w.MSG)]
    shell.Shell_NotifyIconW.argtypes = [w.DWORD, ctypes.POINTER(Notice)]
    shell.Shell_NotifyIconW.restype = w.BOOL
    window = user.CreateWindowExW(0, "STATIC", "TraderHarness", 0, 0, 0, 0, 0, None, None, None, None)
    if not window:
        raise ctypes.WinError(ctypes.get_last_error())
    data = Notice()
    data.cbSize, data.hWnd, data.uID = ctypes.sizeof(Notice), window, 1
    data.uFlags = 2 | 4 | 16
    data.hIcon = user.LoadIconW(None, ctypes.cast(ctypes.c_void_p(32512), w.LPCWSTR))
    data.szTip, data.szInfoTitle, data.szInfo = "TraderHarness", title[:63], message[:255]
    data.uTimeout, data.dwInfoFlags = 10000, 1
    try:
        if not shell.Shell_NotifyIconW(0, ctypes.byref(data)):
            raise ctypes.WinError(ctypes.get_last_error())
        if accepted:
            accepted()
        end = time.monotonic() + 15
        msg = w.MSG()
        while time.monotonic() < end:
            while user.PeekMessageW(ctypes.byref(msg), window, 0, 0, 1):
                user.TranslateMessage(ctypes.byref(msg))
                user.DispatchMessageW(ctypes.byref(msg))
            time.sleep(0.1)
    finally:
        shell.Shell_NotifyIconW(2, ctypes.byref(data))
        user.DestroyWindow(window)


if __name__ == "__main__":
    notice_path = Path(sys.argv[1])
    payload = json.loads(notice_path.read_text(encoding="utf-8"))
    notice_path.unlink(missing_ok=True)
    windows_balloon(
        payload["title"],
        payload["message"],
        accepted=lambda: Path(str(notice_path) + ".receipt").write_text("accepted", encoding="utf-8"),
    )
