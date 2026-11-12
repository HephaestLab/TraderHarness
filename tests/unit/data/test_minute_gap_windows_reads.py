import ctypes
import multiprocessing
import os
import time
from datetime import date
from pathlib import Path

import pytest

from traderharness.core.checkpoint import _state_access
from traderharness.data.minute_gaps import known_minute_gaps, update_minute_gaps


def _hold_owned_state_file(path, ready):
    from ctypes import wintypes

    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                  ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    with _state_access(Path(path)):
        handle = kernel.CreateFileW(path, 0x80000000, 0, None, 3, 0x80, None)
        if handle == wintypes.HANDLE(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            ready.set()
            time.sleep(0.4)
        finally:
            kernel.CloseHandle(handle)


@pytest.mark.skipif(os.name != 'nt', reason='Windows file sharing and state mutex contract')
@pytest.mark.parametrize('operation', ['read', 'update'])
def test_minute_gap_access_waits_for_owned_atomic_state_section(tmp_path, operation):
    day = date(2026, 10, 15)
    update_minute_gaps(tmp_path, [dict(code='000001', date=str(day), status='provider_unavailable')])
    ctx = multiprocessing.get_context('spawn')
    ready = ctx.Event()
    child = ctx.Process(target=_hold_owned_state_file,
                        args=(str(tmp_path / '.minute_shards/gaps.json'), ready))
    child.start()
    try:
        assert ready.wait(5)
        if operation == 'update':
            update_minute_gaps(tmp_path, [dict(code='000002', date=str(day), status='provider_unavailable')])
        report = known_minute_gaps(tmp_path, day, day)
        assert report['missing_stock_days'] == (2 if operation == 'update' else 1)
    finally:
        child.join(5)
        if child.is_alive():
            child.terminate()
            child.join(3)
    assert child.exitcode == 0
