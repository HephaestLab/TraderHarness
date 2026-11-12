"""Versioned, checksummed local state. No executable objects or pickle payloads."""

from __future__ import annotations

import errno
import hashlib
import hmac
import json
import math
import os
import tempfile
import time
from contextlib import contextmanager
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any


def _pack(value: Any) -> Any:
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("checkpoint contains a non-finite number")
        return value
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError("checkpoint contains a non-finite decimal")
        return {"$decimal": str(value)}
    if isinstance(value, datetime):
        return {"$datetime": value.isoformat()}
    if isinstance(value, date):
        return {"$date": value.isoformat()}
    if isinstance(value, dict):
        if any(not isinstance(key, str) for key in value):
            raise TypeError("checkpoint map keys must be strings")
        # Wrap maps too: a user's literal {$decimal: ...} cannot become a type tag.
        return {"$map": {key: _pack(item) for key, item in value.items()}}
    if isinstance(value, tuple):
        return {"$tuple": [_pack(item) for item in value]}
    if isinstance(value, (set, frozenset)):
        return {"$set": sorted((_pack(item) for item in value), key=_canonical)}
    if isinstance(value, list):
        return [_pack(item) for item in value]
    raise TypeError(f"unsupported checkpoint type: {type(value).__name__}")


def _unpack(value: Any) -> Any:
    if isinstance(value, list):
        return [_unpack(item) for item in value]
    if not isinstance(value, dict):
        return value
    if len(value) != 1:
        raise ValueError("invalid checkpoint type tag")
    kind, content = next(iter(value.items()))
    if kind == "$map":
        return {key: _unpack(item) for key, item in content.items()}
    if kind == "$decimal":
        result = Decimal(content)
        if not result.is_finite():
            raise ValueError("invalid checkpoint decimal")
        return result
    if kind == "$datetime":
        return datetime.fromisoformat(content)
    if kind == "$date":
        return date.fromisoformat(content)
    if kind == "$tuple":
        return tuple(_unpack(item) for item in content)
    if kind == "$set":
        return set(_unpack(item) for item in content)
    raise ValueError(f"unknown checkpoint type tag: {kind}")


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def state_digest(value: Any) -> str:
    return hashlib.sha256(_canonical(_pack(value)).encode("utf-8")).hexdigest()


def _retry_sharing_conflict(operation):
    """Bound Windows open/rename contention; never hide persistent I/O errors."""
    for attempt in range(8):
        try:
            return operation()
        except PermissionError as exc:
            # The CRT used by open() may expose EACCES without winerror.
            sharing = getattr(exc, "winerror", None) in {5, 32, 33} or (
                os.name == "nt" and exc.errno == errno.EACCES
            )
            if not sharing or attempt == 7:
                raise
            time.sleep(min(0.05 * 2**attempt, 0.5))


@contextmanager
def _state_access(path: Path):
    """Serialize short Windows read/replace sections across threads/processes.

    Delete-sharing alone still permits delete-pending name races on Windows.
    A kernel mutex needs no sidecar files and is released by the OS on exit.
    POSIX readers can keep using the replaced inode without coordination.
    """
    if os.name != "nt":
        yield
        return
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    kernel.CreateMutexW.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.ReleaseMutex.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    # Resolve junction aliases so the UI and executor use the same mutex name.
    key = os.path.normcase(str(path.parent.resolve() / path.name))
    handle = kernel.CreateMutexW(None, False, "Local\\TraderHarnessState-" + hashlib.sha256(key.encode()).hexdigest())
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    acquired = False
    try:
        result = kernel.WaitForSingleObject(handle, 10000)
        if result not in {0, 0x80}:  # WAIT_OBJECT_0 or an abandoned mutex
            if result == 0x102:
                raise TimeoutError(f"Timed out waiting for state file access: {path.name}")
            raise ctypes.WinError(ctypes.get_last_error())
        acquired = True
        yield
    finally:
        if acquired:
            kernel.ReleaseMutex(handle)
        kernel.CloseHandle(handle)


def _read_state_text_once(path: Path) -> str:
    if os.name != "nt":
        return path.read_text(encoding="utf-8")
    # Python's ordinary Windows open() denies delete sharing. A page polling
    # state can therefore starve atomic replacement even with writer retries.
    # Share deletion on the read handle: it keeps the old snapshot readable
    # while the writer publishes the new name, just as on POSIX.
    import ctypes
    import msvcrt
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.CreateFileW(str(path.absolute()), 0x80000000, 0x7, None, 3, 0x80, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        descriptor = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except BaseException:
        kernel.CloseHandle(handle)
        raise
    with os.fdopen(descriptor, "r", encoding="utf-8") as stream:
        return stream.read()


def read_state_text(path: str | Path) -> str:
    """Read one committed snapshot without preventing atomic replacement."""
    path = Path(path)
    with _state_access(path):
        return _retry_sharing_conflict(lambda: _read_state_text_once(path))


def probe_state_file(path: str | Path) -> dict:
    """Exercise the actual atomic replacement path without changing any bytes.

    Callers must own the account's runner lease. A persistent permissions error
    remains an error: never delete a destination or change its ACL to recover it.
    """
    path = Path(path)
    with _state_access(path):
        before = _retry_sharing_conflict(path.read_bytes)
        atomic_write(path, before)
        after = _retry_sharing_conflict(path.read_bytes)
    if before != after:
        raise ValueError("State-file recovery probe changed acknowledged bytes")
    return {"preserved_bytes": True, "sha256": hashlib.sha256(after).hexdigest(), "bytes": len(after)}


def atomic_write(path: str | Path, content: bytes) -> None:
    """Flush a same-directory temporary file before replacing the previous state."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        # Windows readers and antivirus can briefly hold the destination without
        # delete sharing. Keep the old committed file intact until replacement
        # succeeds; never emulate replacement by deleting the destination.
        with _state_access(path):
            _retry_sharing_conflict(lambda: os.replace(temporary, path))
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def write_checkpoint(path: str | Path, state: dict[str, Any]) -> None:
    payload = _pack(state)
    envelope = {
        "schema": "traderharness-state-v1",
        "payload": payload,
        "sha256": hashlib.sha256(_canonical(payload).encode("utf-8")).hexdigest(),
    }
    atomic_write(path, (_canonical(envelope) + "\n").encode("utf-8"))


def read_checkpoint(path: str | Path) -> dict[str, Any]:
    envelope = json.loads(read_state_text(path))
    if envelope.get("schema") != "traderharness-state-v1":
        raise ValueError("unsupported checkpoint schema")
    actual = hashlib.sha256(_canonical(envelope["payload"]).encode("utf-8")).hexdigest()
    if not hmac.compare_digest(actual, str(envelope.get("sha256", ""))):
        raise ValueError("checkpoint checksum mismatch")
    result = _unpack(envelope["payload"])
    if not isinstance(result, dict):
        raise ValueError("checkpoint must contain a state map")
    return result


def frame_digest(frames) -> str:
    """Fingerprint preloaded data once, before decisions (never a tool-time read)."""
    import pandas as pd

    digest = hashlib.sha256()
    for name, frame in frames:
        digest.update(_canonical([name, list(frame.columns), list(map(str, frame.dtypes))]).encode("utf-8"))
        try:
            hashes = pd.util.hash_pandas_object(frame, index=False)
        except TypeError:
            normalized = frame.copy()
            for column in normalized.select_dtypes(include="object"):
                normalized[column] = normalized[column].map(lambda item: json.dumps(item, sort_keys=True, default=str))
            hashes = pd.util.hash_pandas_object(normalized, index=False)
        digest.update(hashes.values.tobytes())
    return digest.hexdigest()
