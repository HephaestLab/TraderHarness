from datetime import date, datetime
from types import SimpleNamespace

import httpx
import pandas as pd
import pytest

from traderharness.data.network import RequestPolicy
from traderharness.data.update_providers import (
    CascadingLiveMinuteProvider,
    Eastmoney1MinProvider,
    Sina1MinProvider,
    parse_sina_1min_rows,
)


def _minutes(code, start="2026-09-28 09:31", periods=5, price=10):
    return pd.DataFrame(
        dict(
            stock_code=code,
            datetime=pd.date_range(start, periods=periods, freq="min"),
            open=price,
            high=price,
            low=price,
            close=price,
            volume=100,
            amount=price * 100,
        )
    )


class Provider:
    def __init__(self, frame):
        self.frame = frame
        self.calls = []
        self.request_gate = SimpleNamespace(stats={})

    def fetch_latest(self, codes, target_date):
        self.calls.append(codes)
        return self.frame.copy()


def test_live_cascade_retries_stale_or_partial_codes_using_a_whole_fallback_window():
    primary = Provider(
        pd.concat([_minutes("000001", start="2026-09-28 09:26"), _minutes("600519", periods=2)], ignore_index=True)
    )
    fallback = Provider(pd.concat([_minutes("000001", price=20), _minutes("600519", price=30)], ignore_index=True))
    cascade = CascadingLiveMinuteProvider(primary, fallback)
    result = cascade.fetch_latest(["000001", "600519"], date(2026, 9, 28), cutoff=datetime(2026, 9, 28, 9, 35))
    assert fallback.calls == [["000001", "600519"]]
    assert len(result) == 10
    assert set(result["source"]) == {"sina_1m"}
    assert set(result["close"]) == {20, 30}
    assert cascade.last_failed == []


def test_live_cascade_never_accepts_wrong_stock_date_future_or_stale_fallback():
    primary = Provider(_minutes("000001", start="2026-09-28 09:26"))
    fallback = Provider(
        pd.concat(
            [
                _minutes("600519"),
                _minutes("000001", start="2026-09-24 09:31"),
                _minutes("000001", start="2026-09-28 09:36"),
            ],
            ignore_index=True,
        )
    )
    cascade = CascadingLiveMinuteProvider(primary, fallback)
    result = cascade.fetch_latest(["000001"], date(2026, 9, 28), cutoff=datetime(2026, 9, 28, 9, 35))
    assert result.empty
    assert cascade.last_failed == ["000001"]


def test_eastmoney_live_rejects_response_for_another_stock(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path))
    provider = Eastmoney1MinProvider(workers=1, max_attempts=1, request_delay=0)

    class WrongIdentity:
        def request(self, method, url, **kwargs):
            return httpx.Response(
                200,
                request=httpx.Request(method, url),
                json={
                    "rc": 0,
                    "data": {"code": "600519", "trends": ["2026-09-28 09:31,10,10,10,10,100,100000,10"]},
                },
            )

    with pytest.raises(ValueError, match="identity"):
        provider._fetch_one(WrongIdentity(), "000001", date(2026, 9, 28), date(2026, 9, 28))


def test_sina_parser_does_not_hide_malformed_auction_padding_as_a_legitimate_missing_trade():
    from traderharness.data.live_minutes import aggregate_one_minute_to_five

    rows = [dict(day=f"2026-09-28 {clock}:00", open=10, high=10, low=10, close=10,
                 volume=100, amount=1000) for clock in ["14:56", "14:57", "14:58", "15:00"]]
    rows[2]["close"] = "-"
    frame = parse_sina_1min_rows("000001", rows, target_date=date(2026, 9, 28))
    assert aggregate_one_minute_to_five(frame, datetime(2026, 9, 28, 15)).empty


@pytest.mark.parametrize("kind", ["eastmoney", "sina"])
def test_live_retries_share_the_supplier_budget_and_keep_a_request_deadline(kind, tmp_path, monkeypatch):
    import time

    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path))
    cls = Eastmoney1MinProvider if kind == "eastmoney" else Sina1MinProvider
    first = cls(workers=1, max_attempts=2, request_delay=0)
    second = cls(workers=1, max_attempts=1, request_delay=0)
    first._request_policy = RequestPolicy(max_attempts=2, base_backoff=0, jitter=0)

    class RetryingClient:
        calls = 0

        def request(self, method, url, **kwargs):
            self.calls += 1
            assert 0 < kwargs["timeout"] <= 5
            payload = {"rc": 0, "data": {"code": "000001", "trends": []}} if kind == "eastmoney" else []
            return httpx.Response(503 if self.calls == 1 else 200, request=httpx.Request(method, url), json=payload)

    client = RetryingClient()
    args = [client, "000001", date(2026, 9, 28)]
    if kind == "eastmoney":
        args.append(date(2026, 9, 28))
    first._fetch_one(*args, deadline=time.monotonic() + 5)
    assert second.request_gate.budget.snapshot()["used"] == client.calls == 2
    assert second.request_gate.scope == "live"
