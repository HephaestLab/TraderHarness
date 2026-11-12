"""Launch the executor outside the desktop process tree and manage user startup."""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import time
from pathlib import Path

from traderharness import __version__
from traderharness.codex.executor_store import ExecutorStore, locked, now_iso, read_json, write_json
from traderharness.paths import get_home


def process_alive(pid):
    if not isinstance(pid, int) or pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel.GetExitCodeProcess.restype = wintypes.BOOL
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel.CloseHandle.restype = wintypes.BOOL
        handle = kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        try:
            exit_code = wintypes.DWORD()
            return bool(kernel.GetExitCodeProcess(handle, ctypes.byref(exit_code))) and exit_code.value == 259
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def daemon_status(root: Path | None = None):
    store = ExecutorStore(root)
    state = read_json(store.root / "daemon.json", {})
    running = (
        state.get("status") == "running"
        and time.time() - state.get("heartbeat", 0) < 20
        and process_alive(state.get("pid"))
    )
    return {
        "running": running,
        "pid": state.get("pid") if running else None,
        "version": state.get("version"),
        "detached": bool(state.get("detached")) if running else False,
        "last_seen": state.get("updated_at"),
        "error": state.get("error"),
    }


def ensure_daemon(root: Path | None = None):
    store = ExecutorStore(root)
    with locked(store.root / "daemon-start.lock"):
        write_json(store.root / "daemon-control.json", {"desired": "running"})
        current = daemon_status(store.root)
        if current["running"]:
            if current["version"] != __version__:
                raise RuntimeError("旧版本后台仍在运行。请先暂停任务并停止旧后台，再升级。")
            return current
        env = {
            **os.environ,
            "TRADERHARNESS_HOME": str(get_home().resolve()),
            "PYTHONHASHSEED": "0",
            "PYTHONIOENCODING": "utf-8",
            "TRADERHARNESS_EXECUTOR_DETACHED": "1",
        }
        flags = 0
        kwargs = {}
        if os.name == "nt":
            flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_BREAKAWAY_FROM_JOB
        else:
            kwargs["start_new_session"] = True
        with (store.root / "daemon.log").open("ab") as log:
            try:
                process = subprocess.Popen(
                    [sys.executable, "-m", "traderharness.codex.executor", "--home", str(get_home().resolve())],
                    cwd=Path.home(),
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=log,
                    creationflags=flags,
                    **kwargs,
                )
            except OSError as exc:
                raise RuntimeError("无法创建独立后台进程；当前宿主可能禁止进程脱离。请从系统终端启动后台。") from exc
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            current = daemon_status(store.root)
            if current["running"]:
                return current
            if process.poll() is not None:
                break
            time.sleep(0.1)
        raise RuntimeError("后台没有启动成功，任务记录已保留。请检查后台状态后重试。")


def request_stop(root: Path | None = None):
    store = ExecutorStore(root)
    write_json(store.root / "daemon-control.json", {"desired": "stopped", "updated_at": now_iso()})


def startup_command():
    python = Path(sys.executable)
    if os.name == "nt" and (python.parent / "pythonw.exe").is_file():
        python = python.parent / "pythonw.exe"
    return [str(python), "-m", "traderharness.codex.executor", "--home", str(get_home().resolve()), "--startup"]


def startup_status():
    if os.name != "nt":
        return {
            "supported": False,
            "enabled": False,
            "detail": "本机自动登录启动目前支持 Windows；其他系统可托管后台命令。",
        }
    import winreg

    name = "TraderHarness-" + hashlib.sha256(str(get_home().resolve()).encode()).hexdigest()[:10]
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run") as key:
            value, _ = winreg.QueryValueEx(key, name)
    except FileNotFoundError:
        value = None
    expected = subprocess.list2cmdline(startup_command())
    return {
        "supported": True,
        "enabled": value == expected,
        "needs_update": value is not None and value != expected,
        "detail": "登录 Windows 后自动启动；电脑需要保持开机。",
    }


def configure_startup(enabled: bool):
    if type(enabled) is not bool:
        raise ValueError("enabled must be boolean")
    if os.name != "nt":
        raise ValueError("当前系统不支持自动配置登录启动")
    import winreg

    name = "TraderHarness-" + hashlib.sha256(str(get_home().resolve()).encode()).hexdigest()[:10]
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run") as key:
        if enabled:
            winreg.SetValueEx(key, name, 0, winreg.REG_SZ, subprocess.list2cmdline(startup_command()))
        else:
            try:
                winreg.DeleteValue(key, name)
            except FileNotFoundError:
                pass
    return startup_status()
