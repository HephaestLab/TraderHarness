"""Browser compatibility must preserve supplier budgets and bounded lifetimes."""

import concurrent.futures
import threading
import time
from collections import defaultdict

import httpx
import pytest

from traderharness.data.browser_transport import (
    BrowserTransportUnavailable,
    HistoryHttpClient,
    IsolatedChromeBackend,
)
from traderharness.data.network import RequestPolicy, resilient_request

URL = "https://quotes.sina.cn/cn/api/json_v2.php/CN_MarketData.getKLineData"


class Gate:
    def __init__(self):
        self.calls = 0
        self.stats = defaultdict(int)

    def acquire(self, **kwargs):
        self.calls += 1

    def defer(self, *args, **kwargs):
        pass


class Browser:
    def __init__(self):
        self.calls = 0
        self.closed = False

    def request(self, method, url, **kwargs):
        self.calls += 1
        return httpx.Response(200, content=b'[{"amount":123}]', request=httpx.Request(method, url))

    def close(self):
        self.closed = True


def test_transport_switch_is_a_separate_gated_attempt_and_reuses_working_client():
    native_calls = []

    def reset(request):
        native_calls.append(request)
        raise httpx.ConnectError("reset", request=request)

    browser, gate = Browser(), Gate()
    client = HistoryHttpClient(
        native=httpx.Client(transport=httpx.MockTransport(reset)), browser_factory=lambda: browser,
    )
    response = resilient_request(
        client, "GET", URL, gate=gate, policy=RequestPolicy(max_attempts=2, base_backoff=0, max_backoff=0)
    )
    assert response.content == b'[{"amount":123}]'
    assert (gate.calls, len(native_calls), browser.calls) == (2, 1, 1)
    resilient_request(client, "GET", URL, gate=gate, policy=RequestPolicy(max_attempts=1))
    assert (gate.calls, len(native_calls), browser.calls) == (3, 1, 2)
    assert client.transport_status["active_transport"] == "isolated_chrome"
    assert client.transport_status["browser_successes"] == 2
    client.close()
    assert browser.closed


@pytest.mark.parametrize("status", [403, 429])
def test_access_denial_never_selects_browser(status):
    created = []
    client = HistoryHttpClient(
        native=httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(status, request=r))),
        browser_factory=lambda: created.append(True),
    )
    assert client.request("GET", URL).status_code == status
    assert client.request("GET", URL).status_code == status
    assert created == []
    client.close()


def test_short_transport_ttl_probes_native_again_without_touching_gate_state():
    clock = [1.0]
    calls = []

    def wire(request):
        calls.append(request)
        if len(calls) == 1:
            raise httpx.ConnectError("reset", request=request)
        return httpx.Response(200, content=b"[]", request=request)

    browser = Browser()
    client = HistoryHttpClient(
        native=httpx.Client(transport=httpx.MockTransport(wire)), browser_factory=lambda: browser,
        monotonic=lambda: clock[0], transport_ttl=5,
    )
    with pytest.raises(httpx.ConnectError):
        client.request("GET", URL)
    client.request("GET", URL)
    clock[0] += 6
    client.request("GET", URL)
    assert len(calls) == 2
    assert browser.calls == 1
    assert client.transport_status["active_transport"] == "httpx"
    client.close()


def test_missing_optional_capability_keeps_the_gated_native_retry():
    native_calls = []
    creations = []

    def wire(request):
        native_calls.append(request)
        if len(native_calls) == 1:
            raise httpx.ConnectError("reset", request=request)
        return httpx.Response(200, content=b"[]", request=request)

    def missing():
        creations.append(True)
        raise BrowserTransportUnavailable("Playwright or installed Chrome missing")

    client = HistoryHttpClient(native=httpx.Client(transport=httpx.MockTransport(wire)), browser_factory=missing)
    gate = Gate()
    response = resilient_request(
        client, "GET", URL, gate=gate, policy=RequestPolicy(max_attempts=2, base_backoff=0, max_backoff=0),
    )
    assert response.status_code == 200
    assert len(native_calls) == gate.calls == 2
    assert creations == [True]
    assert client.transport_status["browser_capability"] == "unavailable"
    client.close()


def test_slow_capability_probe_preserves_only_the_remaining_attempt_budget():
    calls = []

    def wire(request):
        calls.append(request)
        if len(calls) == 1:
            raise httpx.ConnectError("reset", request=request)
        return httpx.Response(200, request=request)

    def missing():
        time.sleep(0.06)
        raise BrowserTransportUnavailable("Chrome is not installed; no navigation started")

    client = HistoryHttpClient(native=httpx.Client(transport=httpx.MockTransport(wire)), browser_factory=missing)
    with pytest.raises(httpx.ConnectError):
        client.request("GET", URL)
    assert client.request("GET", URL, timeout=0.2).status_code == 200
    assert 0 < calls[-1].extensions["timeout"]["read"] < 0.17
    client.close()


def test_exhausted_capability_probe_budget_does_not_make_an_extra_native_request():
    calls = []

    def wire(request):
        calls.append(request)
        raise httpx.ConnectError("reset", request=request)

    def missing():
        time.sleep(0.03)
        raise BrowserTransportUnavailable("No source navigation started")

    client = HistoryHttpClient(native=httpx.Client(transport=httpx.MockTransport(wire)), browser_factory=missing)
    with pytest.raises(httpx.ConnectError):
        client.request("GET", URL)
    with pytest.raises(httpx.TimeoutException):
        client.request("GET", URL, timeout=0.01)
    assert len(calls) == 1
    client.close()


def test_browser_network_failure_never_issues_a_hidden_native_retry():
    native_calls = []

    def reset(request):
        native_calls.append(request)
        raise httpx.ConnectError("native reset", request=request)

    class FailingBrowser(Browser):
        def request(self, method, url, **kwargs):
            self.calls += 1
            raise httpx.ConnectError("Browser navigation reset", request=httpx.Request(method, url))

    browser = FailingBrowser()
    client = HistoryHttpClient(
        native=httpx.Client(transport=httpx.MockTransport(reset)), browser_factory=lambda: browser,
    )
    gate = Gate()
    with pytest.raises(httpx.ConnectError, match="Browser navigation"):
        resilient_request(
            client, "GET", URL, gate=gate, policy=RequestPolicy(max_attempts=2, base_backoff=0, max_backoff=0),
        )
    assert (gate.calls, len(native_calls), browser.calls) == (2, 1, 1)
    client.close()


def _fake_worker(connection, folder, max_bytes):
    """Real child process deliberately never answers, to exercise actual deadline."""
    connection.recv()
    time.sleep(30)


def test_real_hung_worker_is_terminated_with_total_deadline_and_no_caller_thread_leak():
    backend = IsolatedChromeBackend(worker_target=_fake_worker)
    before = {thread.ident for thread in threading.enumerate()}
    started = time.monotonic()
    with pytest.raises(httpx.TimeoutException, match="deadline"):
        backend.request("GET", URL, timeout=0.4)
    assert time.monotonic() - started < 4
    assert backend.worker_pid is None
    backend.close()
    assert {thread.ident for thread in threading.enumerate()} <= before


def _reply_worker(connection, folder, max_bytes):
    import os
    from pathlib import Path

    while True:
        command = connection.recv()
        if command["op"] == "close":
            connection.send({"closed": True})
            return
        path = Path(folder) / "response.body"
        path.write_bytes(b"[]")
        connection.send({"status": 200, "headers": {}, "url": command["url"], "bytes": 2, "pid": os.getpid()})


def test_one_owned_process_serializes_different_caller_threads_and_closes():
    backend = IsolatedChromeBackend(worker_target=_reply_worker)
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda _: backend.request("GET", URL, timeout=5), range(2)))
    assert [response.content for response in responses] == [b"[]", b"[]"]
    assert backend.worker_pid is not None
    backend.close()
    assert backend.worker_pid is None


@pytest.mark.parametrize(
    "method,url", [("POST", URL), ("GET", "https://example.org/"), ("GET", URL.replace("https", "http"))],
)
def test_browser_does_not_launch_for_unapproved_targets(method, url):
    backend = IsolatedChromeBackend(worker_target=_fake_worker)
    with pytest.raises(ValueError):
        backend.request(method, url, timeout=1)
    assert backend.worker_pid is None


def test_live_sina_uses_the_same_optional_transport_and_reports_it(monkeypatch):
    from datetime import date

    import pandas as pd

    import traderharness.data.browser_transport as module
    from traderharness.data.update_providers import Sina1MinProvider

    clients = []

    class Client:
        transport_status = {"active_transport": "isolated_chrome", "browser_successes": 1}

        def __init__(self, **kwargs):
            clients.append(self)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    monkeypatch.setattr(module, "HistoryHttpClient", Client)
    provider = Sina1MinProvider(workers=1)
    monkeypatch.setattr(provider, "_fetch_one", lambda *args: pd.DataFrame({"stock_code": ["000001"]}))
    provider.fetch_latest(["000001"], date(2026, 10, 15))
    assert len(clients) == 1
    assert provider.transport_status["browser_successes"] == 1
