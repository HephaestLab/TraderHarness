import time

import httpx
import pytest

from traderharness.data import network
from traderharness.data.governance import ProviderBudget


def test_retry_after_survives_new_client_and_shares_supplier_budget(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path))
    calls = []

    class Client:
        def request(self, method, url, **kwargs):
            calls.append(url)
            return httpx.Response(429, headers={"Retry-After": "3600"}, request=httpx.Request(method, url))

    gate = network.SharedRequestGate("sina", 0, scope="history")
    with pytest.raises(network.ProviderCircuitOpenError):
        network.resilient_request(Client(), "GET", "https://example.test/history", gate=gate)
    second = network.SharedRequestGate("sina", 0, scope="live")
    with pytest.raises(network.ProviderCircuitOpenError):
        network.resilient_request(Client(), "GET", "https://example.test/live", gate=second)
    assert len(calls) == 1
    assert ProviderBudget("sina").snapshot()["used"] == 1


def test_forbidden_history_does_not_disable_distinct_live_endpoint(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path))

    class Client:
        def request(self, method, url, **kwargs):
            return httpx.Response(403 if url.endswith("history") else 200, request=httpx.Request(method, url))

    with pytest.raises(network.ProviderBlockedError):
        network.resilient_request(
            Client(), "GET", "https://example.test/history", gate=network.SharedRequestGate("eastmoney", 0)
        )
    with pytest.raises(network.ProviderCircuitOpenError):
        network.resilient_request(
            Client(), "GET", "https://example.test/history", gate=network.SharedRequestGate("eastmoney", 0)
        )
    response = network.resilient_request(
        Client(), "GET", "https://example.test/live", gate=network.SharedRequestGate("eastmoney", 0, scope="live")
    )
    assert response.status_code == 200
    assert ProviderBudget("eastmoney").snapshot()["used"] == 2


def test_deadline_stops_backoff_without_starting_a_second_request():
    calls = []

    class Client:
        def request(self, method, url, **kwargs):
            calls.append(kwargs)
            return httpx.Response(503, request=httpx.Request(method, url))

    with pytest.raises(TimeoutError):
        network.resilient_request(
            Client(), "GET", "https://example.test/live",
            gate=network.AdaptiveRequestGate(min_interval=0),
            policy=network.RequestPolicy(base_backoff=30, jitter=0),
            deadline=time.monotonic() + 0.1,
        )
    assert len(calls) == 1
    assert calls[0]["timeout"] <= 0.10001


def test_deadline_does_not_reserve_or_send_when_shared_pacing_is_too_late(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path))
    budget = ProviderBudget("sina", interval=60)
    budget.reserve()
    gate = network.SharedRequestGate("sina", 0, scope="live")
    with pytest.raises(TimeoutError):
        gate.acquire(deadline=time.monotonic() + 0.05)
    assert budget.snapshot()["used"] == 1
