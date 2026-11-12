"""Independent no-network regressions for denial handling and owned cleanup."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from types import ModuleType, SimpleNamespace

import httpx
import pytest

from traderharness.data.browser_transport import HistoryHttpClient, IsolatedChromeBackend, _browser_worker
from traderharness.data.network import (
    ProviderBlockedError,
    ProviderCircuitOpenError,
    RequestPolicy,
    SharedRequestGate,
    resilient_request,
)

URL = "https://quotes.sina.cn/cn/api/json_v2.php/CN_MarketData.getKLineData"


@pytest.mark.skipif(os.name != "nt", reason="The Windows process-tree reaper uses taskkill")
def test_cleanup_reaps_resources_if_windows_tree_kill_times_out(monkeypatch):
    import traderharness.data.browser_transport as module

    events = []

    class FakeProcess:
        pid = 987654
        alive = True

        def is_alive(self):
            return self.alive

        def kill(self):
            self.alive = False
            events.append("kill")

        def terminate(self):
            self.kill()

        def join(self, timeout=None):
            events.append("join")

        def close(self):
            events.append("process_close")

    backend = IsolatedChromeBackend(worker_target=lambda *args: None)
    backend._process = FakeProcess()
    backend._connection = SimpleNamespace(close=lambda: events.append("pipe_close"))
    backend._folder = SimpleNamespace(cleanup=lambda: events.append("folder_cleanup"))

    def blocked_kill(*args, **kwargs):
        raise subprocess.TimeoutExpired("taskkill", 3)

    monkeypatch.setattr(module.subprocess, "run", blocked_kill)
    backend._reap(force=True)
    assert backend.worker_pid is None
    assert {"kill", "process_close", "pipe_close", "folder_cleanup"} <= set(events)


@pytest.mark.parametrize("status", [403, 429])
def test_denial_headers_survive_an_oversized_body(monkeypatch, tmp_path, status):
    import traderharness.data.browser_transport as module

    # Invoke the worker against complete fakes, never a real browser or session.
    monkeypatch.setattr(module.os, "setsid", lambda: None, raising=False)
    replies = []
    commands = iter([
        {"op": "request", "url": URL, "headers": {}, "deadline": 10**12}, {"op": "close"},
    ])
    connection = SimpleNamespace(
        recv=lambda: next(commands), send=lambda value: replies.append(value), close=lambda: None,
    )
    response = SimpleNamespace(
        status=status, headers={"content-length": "9999999", "retry-after": "600"}, url=URL,
        body=lambda: pytest.fail("An access denial body must not be downloaded"),
    )
    page = SimpleNamespace(goto=lambda *args, **kwargs: response, close=lambda: None, on=lambda *args: None)
    cdp = SimpleNamespace(send=lambda *args: None, on=lambda *args: None)
    context = SimpleNamespace(
        new_page=lambda: page, route=lambda *args: None, new_cdp_session=lambda page: cdp, close=lambda: None,
    )
    browser = SimpleNamespace(new_context=lambda **kwargs: context, close=lambda: None, version="fixture")
    pw = SimpleNamespace(chromium=SimpleNamespace(launch=lambda **kwargs: browser), stop=lambda: None)
    fake_package = ModuleType("playwright")
    fake_module = ModuleType("playwright.sync_api")
    fake_module.sync_playwright = lambda: SimpleNamespace(start=lambda: pw)
    fake_package.sync_api = fake_module
    monkeypatch.setitem(sys.modules, "playwright", fake_package)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", fake_module)
    _browser_worker(connection, str(tmp_path), 1024)
    assert replies[0].get("status") == status
    assert replies[0]["headers"]["retry-after"] == "600"
    assert replies[0].get("kind") != "transport"


@pytest.mark.parametrize("status", [403, 429])
def test_browser_denial_persists_shared_budget_across_fresh_callers(monkeypatch, tmp_path, status):
    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path))
    calls = []

    def native_reset(request):
        calls.append("native")
        raise httpx.ConnectError("fixture reset", request=request)

    class FakeBrowser:
        def request(self, method, target, **kwargs):
            calls.append("browser")
            return httpx.Response(status, headers={"Retry-After": "600"}, request=httpx.Request(method, target))

        def close(self):
            pass

    client = HistoryHttpClient(
        native=httpx.Client(transport=httpx.MockTransport(native_reset)), browser_factory=FakeBrowser,
    )
    gate = SharedRequestGate("sina", 0, scope="history")
    with pytest.raises((ProviderBlockedError, ProviderCircuitOpenError)):
        resilient_request(
            client, "GET", URL, gate=gate,
            policy=RequestPolicy(max_attempts=2, base_backoff=0, max_backoff=0),
        )
    assert calls == ["native", "browser"]
    assert gate.stats["requests"] == 2
    saved = gate.budget.snapshot()
    assert saved["used"] == 2
    if status == 403:
        assert saved["scopes"]["history"] > time.time() + 290
        assert not saved.get("blocked_until")
    else:
        assert saved["blocked_until"] > time.time() + 590
    fresh_gate = SharedRequestGate("sina", 0, scope="history" if status == 403 else "quote")
    with pytest.raises(ProviderCircuitOpenError):
        resilient_request(client, "GET", URL, gate=fresh_gate, policy=RequestPolicy(max_attempts=1))
    assert calls == ["native", "browser"]
    client.close()


def _descendant_worker(connection, folder, max_bytes):
    """Spawn a harmless sleeping descendant only after parent job attachment."""
    connection.recv()
    child = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    Path(os.environ["TRADERHARNESS_BROWSER_REVIEW_CHILD_PID_FILE"]).write_text(
        json.dumps({"pid": child.pid}), encoding="utf-8",
    )
    time.sleep(30)


@pytest.mark.skipif(os.name != "nt", reason="Verify actual Windows Job Object descendant ownership")
def test_windows_job_reaps_real_owned_descendant_when_taskkill_fails(monkeypatch, tmp_path):
    import traderharness.data.browser_transport as module
    from traderharness.codex.background import process_alive

    pid_file = tmp_path / "owned-descendant.json"
    monkeypatch.setenv("TRADERHARNESS_BROWSER_REVIEW_CHILD_PID_FILE", str(pid_file))

    def blocked_kill(*args, **kwargs):
        raise subprocess.TimeoutExpired("taskkill", 3)

    monkeypatch.setattr(module.subprocess, "run", blocked_kill)
    backend = IsolatedChromeBackend(worker_target=_descendant_worker)
    try:
        with pytest.raises(httpx.TimeoutException):
            backend.request("GET", URL, timeout=1.2)
        assert pid_file.is_file(), "The owned worker must actually create a descendant before timeout"
        child_pid = json.loads(pid_file.read_text(encoding="utf-8"))["pid"]
        deadline = time.monotonic() + 2
        while process_alive(child_pid) and time.monotonic() < deadline:
            time.sleep(0.02)
        assert not process_alive(child_pid), "Kill-on-close must reclaim the descendant when taskkill is unavailable"
        assert backend.worker_pid is None
    finally:
        backend.close()
