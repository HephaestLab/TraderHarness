import json
from datetime import date

import httpx
import pytest

from traderharness.data.governance import ProviderCooldownError
from traderharness.data.zzshare_source import ZzshareDailySource

DAY = date(2022, 1, 5)


def record(code="000001.SZ"):
    return dict(
        ts_code=code,
        trade_date="20220105",
        open=10,
        high=11,
        low=9,
        close=10,
        volume=10000,
        turnover=100000,
        is_paused=0,
    )


def source(tmp_path, monkeypatch, pages, **kwargs):
    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path / "limits"))
    requests = []

    def handler(request):
        requests.append(request)
        assert request.headers["sdk-key"] == "anonymous"
        assert request.url.params["candle_mode"] == "0"
        value = pages[len(requests) - 1]
        if isinstance(value, httpx.Response):
            return value
        return httpx.Response(200, json=value)

    item = ZzshareDailySource(tmp_path, client=httpx.Client(transport=httpx.MockTransport(handler)), **kwargs)
    item.budget.interval = 0
    return item, requests


def response(rows, **extra):
    return dict(code=200, data=dict(trade_date="20220105", count=len(rows), list=rows, **extra))


def test_full_page_requires_next_page_then_caches_complete_response(tmp_path, monkeypatch):
    item, requests = source(
        tmp_path, monkeypatch, [response([record(), record("600519.SH")]), response([record("920000.BJ")])], page_size=2
    )
    frame = item.fetch_day(DAY)
    assert len(frame) == 2 and set(frame.stock_code) == {"000001", "600519"}
    assert frame.volume.sum() == 20000 and frame.amount.sum() == 200000
    assert frame.attrs["raw_response"]["page_count"] == 2
    assert requests[1].url.params["offset"] == "2"
    assert len(item.fetch_day(DAY)) == 2 and len(requests) == 2
    assert item.universe_markets == ("SH", "SZ")
    assert item.available_markets == ("SH", "SZ", "BJ") and not item.supports_code("920000")
    cached = json.loads((item.cache / f"{DAY}.json").read_text(encoding="utf-8"))
    assert cached["payload"][1]["data"]["list"][0]["ts_code"] == "920000.BJ"


@pytest.mark.parametrize(
    "problem", ["business_error", "wrong_date", "count", "duplicate", "missing_field", "adjusted", "total"]
)
def test_invalid_response_never_leaves_complete_cache(tmp_path, monkeypatch, problem):
    value = response([record()])
    if problem == "business_error":
        value["code"] = 400
    elif problem == "wrong_date":
        value["data"]["list"][0]["trade_date"] = "20220104"
    elif problem == "count":
        value["data"]["count"] = 8
    elif problem == "duplicate":
        value = response([record(), record()])
    elif problem == "missing_field":
        del value["data"]["list"][0]["turnover"]
    elif problem == "adjusted":
        value["data"]["candle_mode"] = 1
    else:
        value["data"]["total"] = 80
    item, _ = source(tmp_path, monkeypatch, [value])
    with pytest.raises((ValueError, ConnectionError)):
        item.fetch_day(DAY)
    assert not (item.cache / f"{DAY}.json").exists()


def test_rate_limit_persists_across_new_instances_and_does_not_retry(tmp_path, monkeypatch):
    item, requests = source(tmp_path, monkeypatch, [httpx.Response(429, headers={"Retry-After": "120"})])
    with pytest.raises(ProviderCooldownError):
        item.fetch_day(DAY)
    other, _ = source(tmp_path, monkeypatch, [])
    with pytest.raises(ProviderCooldownError):
        other.fetch_day(DAY)
    assert len(requests) == 1


def test_page_cap_and_empty_initial_response_are_not_success(tmp_path, monkeypatch):
    item, _ = source(tmp_path, monkeypatch, [response([record()])], page_size=1, max_pages=1)
    with pytest.raises(ValueError, match="分页"):
        item.fetch_day(DAY)
    item2, _ = source(tmp_path, monkeypatch, [response([])])
    with pytest.raises(ValueError, match="为空"):
        item2.fetch_day(DAY)


def test_failed_pagination_does_not_cache_first_page(tmp_path, monkeypatch):
    item, _ = source(tmp_path, monkeypatch, [response([record()]), httpx.Response(503)], page_size=1)
    with pytest.raises(httpx.HTTPStatusError):
        item.fetch_day(DAY)
    assert not (item.cache / f"{DAY}.json").exists()


def test_tampered_raw_cache_is_refetched(tmp_path, monkeypatch):
    item, requests = source(tmp_path, monkeypatch, [response([record()]), response([record()])])
    item.fetch_day(DAY)
    path = item.cache / f"{DAY}.json"
    value = json.loads(path.read_text(encoding="utf-8"))
    value["payload"][0]["data"]["list"][0]["close"] = 99
    path.write_text(json.dumps(value), encoding="utf-8")
    assert item.fetch_day(DAY).close.iloc[0] == 10 and len(requests) == 2


def test_selected_codes_share_full_day_cache_and_scope_is_explicit(tmp_path, monkeypatch):
    item, requests = source(tmp_path, monkeypatch, [response([record(), record("600519.SH"), record("920000.BJ")])])
    assert list(item.fetch(["000001"], DAY, DAY).stock_code) == ["000001"]
    assert list(item.fetch(["600519"], DAY, DAY).stock_code) == ["600519"]
    assert len(requests) == 1
    saved = json.loads((item.cache / f"{DAY}.json").read_text(encoding="utf-8"))
    assert saved["canonical_universe_markets"] == ["SH", "SZ"]
    assert "BJ" in saved["unverified_markets"]


def test_selected_range_is_bounded_and_skips_exchange_holidays(tmp_path, monkeypatch):
    item, requests = source(tmp_path, monkeypatch, [])
    with pytest.raises(ValueError, match="31"):
        item.fetch(["000001"], DAY, date(2022, 3, 5))
    with pytest.raises(ValueError, match="沪深"):
        item.fetch(["920000"], DAY, DAY)
    assert item.fetch(["000001"], date(2022, 1, 1), date(2022, 1, 3)).empty
    assert not requests
