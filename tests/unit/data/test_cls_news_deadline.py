"""CLS news shares supplier pacing and respects the paper window deadline."""

import time
from datetime import date, datetime, timezone

import httpx
import pandas as pd
import pytest

from traderharness.data import update_providers
from traderharness.data.governance import ProviderBudget
from traderharness.data.live_minutes import MARKET_TIMEZONE
from traderharness.data.network import ProviderCircuitOpenError


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path))


def mock_client(monkeypatch, handler):
    real_client = httpx.Client
    monkeypatch.setattr(
        update_providers.httpx,
        "Client",
        lambda **kwargs: real_client(transport=httpx.MockTransport(handler), **kwargs),
    )


def test_latest_deadline_caps_http_timeout_and_does_not_retry(monkeypatch):
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(503)

    mock_client(monkeypatch, respond)
    provider = update_providers.ClsNewsProvider(delay=0)
    with pytest.raises(httpx.HTTPStatusError):
        provider.fetch_latest(
            datetime(2026, 9, 28, 9, 30),
            datetime(2026, 9, 28, 10),
            deadline=time.monotonic() + 0.2,
        )
    assert len(requests) == 1
    # Windows monotonic timestamps may share a coarse clock tick; subtracting
    # the absolute deadline can then round a few ulps above 0.2 seconds.
    assert all(0 < value <= 0.200001 for value in requests[0].extensions["timeout"].values())
    assert ProviderBudget("cls").snapshot()["used"] == 1


def test_history_429_blocks_live_request_in_a_new_provider(monkeypatch):
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(429, headers={"Retry-After": "3600"})

    mock_client(monkeypatch, respond)
    with pytest.raises(ProviderCircuitOpenError):
        update_providers.ClsNewsProvider(delay=0).fetch(date(2026, 9, 28), date(2026, 9, 28))
    with pytest.raises(ProviderCircuitOpenError):
        update_providers.ClsNewsProvider(delay=0).fetch_latest(
            datetime(2026, 9, 28, 9, 30),
            datetime(2026, 9, 28, 10),
        )
    assert len(requests) == 1
    assert ProviderBudget("cls").snapshot()["used"] == 1


class UtcMachineDateTime(datetime):
    """Exercise a UTC host without changing the process-wide Windows timezone."""

    def timestamp(self):
        return datetime.timestamp(self if self.tzinfo else self.replace(tzinfo=timezone.utc))

    @classmethod
    def fromtimestamp(cls, stamp, tz=None):
        result = datetime.fromtimestamp(stamp, tz or timezone.utc)
        return result if tz is not None else result.replace(tzinfo=None)


@pytest.mark.parametrize("aware", [False, True])
def test_latest_epoch_and_window_are_shanghai_on_a_utc_host(monkeypatch, aware):
    expected = datetime(2026, 9, 28, 9, 45, tzinfo=MARKET_TIMEZONE)
    epoch = int(expected.timestamp())
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(200, json={"data": {"roll_data": [{"id": "inside", "ctime": epoch}]}})

    monkeypatch.setattr(update_providers, "datetime", UtcMachineDateTime)
    mock_client(monkeypatch, respond)
    since = UtcMachineDateTime(2026, 9, 28, 9, 30)
    upper = UtcMachineDateTime(2026, 9, 28, 10)
    if aware:
        since = since.replace(tzinfo=MARKET_TIMEZONE).astimezone(timezone.utc)
        upper = upper.replace(tzinfo=MARKET_TIMEZONE).astimezone(timezone.utc)
    frame = update_providers.ClsNewsProvider(delay=0).fetch_latest(since, upper)
    assert frame["id"].tolist() == ["inside"]
    assert frame.iloc[0]["display_time"] == pd.Timestamp(expected).tz_localize(None)
    assert (
        int(requests[0].url.params["last_time"])
        == int(datetime(2026, 9, 28, 10, tzinfo=MARKET_TIMEZONE).timestamp()) + 1
    )


def test_history_range_and_epoch_are_shanghai_on_a_utc_host(monkeypatch):
    inside = int(datetime(2026, 9, 28, 0, 15, tzinfo=MARKET_TIMEZONE).timestamp())
    before = int(datetime(2026, 9, 27, 23, 59, tzinfo=MARKET_TIMEZONE).timestamp())
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "data": {
                    "roll_data": [
                        {"id": "inside", "ctime": inside},
                        {"id": "before", "ctime": before},
                    ]
                }
            },
        )

    monkeypatch.setattr(update_providers, "datetime", UtcMachineDateTime)
    mock_client(monkeypatch, respond)
    frame = update_providers.ClsNewsProvider(delay=0).fetch(date(2026, 9, 28), date(2026, 9, 28))
    assert frame["id"].tolist() == ["inside"]
    assert frame.iloc[0]["display_time"] == pd.Timestamp("2026-09-28 00:15")
    assert int(requests[0].url.params["last_time"]) == int(datetime(2026, 9, 29, tzinfo=MARKET_TIMEZONE).timestamp())
