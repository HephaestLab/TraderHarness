"""Parsing and signing contracts for production incremental providers."""

from datetime import date, datetime

import httpx
import pandas as pd
import pytest

import traderharness.data.update_providers as update_providers
from traderharness.data.update_providers import (
    BaostockProvider,
    CascadingLiveMinuteProvider,
    CascadingMinuteProvider,
    ClsNewsProvider,
    CninfoAnnouncementsProvider,
    Eastmoney1MinProvider,
    Eastmoney5MinProvider,
    Sina1MinProvider,
    baostock_code,
    cls_sign,
    parse_baostock_dividends,
    parse_baostock_fundamentals,
    parse_baostock_rows,
    parse_baostock_valuation_rows,
    parse_cninfo_announcement,
    parse_eastmoney_1min_trends,
    parse_eastmoney_5min_klines,
    retry_failed_batches,
)


@pytest.fixture(autouse=True)
def isolated_provider_budget_home(tmp_path, monkeypatch):
    """Mock HTTP attempts must not debit the user's persistent supplier budget."""
    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path / "provider-test-home"))


def test_baostock_exchange_code_mapping():
    assert baostock_code("600519") == "sh.600519"
    assert baostock_code("300750") == "sz.300750"


def test_parse_baostock_daily_and_minute_rows():
    daily = parse_baostock_rows(
        "600519",
        [["2024-03-01", "sh.600519", "1", "2", "0.5", "1.5", "100", "150"]],
        frequency="d",
    )
    minute = parse_baostock_rows(
        "600519",
        [["20240301093500000", "sh.600519", "1", "2", "0.5", "1.5", "100", "150"]],
        frequency="5",
    )

    assert daily.iloc[0]["close"] == 1.5
    assert str(daily.iloc[0]["date"].date()) == "2024-03-01"
    assert str(minute.iloc[0]["datetime"]) == "2024-03-01 09:35:00"


def test_parse_baostock_valuation_rows():
    frame = parse_baostock_valuation_rows(
        "600519",
        [["2024-03-01", "sh.600519", "1.2", "20.5", "8.1", "15.2", "0"]],
    )

    assert frame.to_dict("records") == [
        {
            "stock_code": "600519",
            "date": pd.Timestamp("2024-03-01"),
            "turn": 1.2,
            "pe_ttm": 20.5,
            "pb_mrq": 8.1,
            "ps_ttm": 15.2,
            "is_st": False,
        }
    ]


def test_parse_baostock_fundamentals_preserves_pit_dates_and_cny_units():
    frame = parse_baostock_fundamentals(
        "600519",
        [
            {
                "pubDate": "2026-04-20",
                "statDate": "2026-03-31",
                "roeAvg": "0.12",
                "npMargin": "0.33",
                "gpMargin": "0.90",
                "netProfit": "123.4",
                "epsTTM": "5.6",
                "MBRevenue": "789.0",
            }
        ],
        [
            {
                "pubDate": "2026-04-20",
                "statDate": "2026-03-31",
                "YOYEquity": "0.1",
                "YOYAsset": "0.2",
                "YOYNI": "0.3",
                "YOYEPSBasic": "0.4",
                "YOYPNI": "0.5",
            }
        ],
    )

    row = frame.iloc[0]
    assert row["pub_date"] == "2026-04-20"
    assert row["stat_date"] == "2026-03-31"
    assert row["net_profit"] == 123.4
    assert row["revenue"] == 789.0
    assert row["yoy_net_profit"] == 0.3


def test_parse_baostock_dividends_converts_per_share_to_per_ten_shares():
    frame = parse_baostock_dividends(
        "000001",
        [
            {
                "dividPlanAnnounceDate": "2026-03-01",
                "dividPlanDate": "2026-05-12",
                "dividOperateDate": "2026-05-20",
                "dividRegistDate": "2026-05-19",
                "dividCashPsBeforeTax": "0.228",
                "dividStocksPs": "0.2",
                "dividReserveToStockPs": "0.3",
                "dividProgress": "实施",
            }
        ],
    )

    row = frame.iloc[0]
    assert row["cash_dividend"] == pytest.approx(2.28)
    assert row["bonus_shares"] == pytest.approx(2.0)
    assert row["transfer_shares"] == pytest.approx(3.0)
    assert str(row["ann_date"])[:10] == "2026-05-13"


@pytest.mark.parametrize("implementation", [None, "invalid", "2026-05-21"])
def test_baostock_final_dividend_without_timely_implementation_notice_is_not_backfilled(implementation):
    with pytest.raises(ValueError, match="实施公告"):
        parse_baostock_dividends("000001", [{
            "dividPlanAnnounceDate": "2026-03-01", "dividPlanDate": implementation,
            "dividOperateDate": "2026-05-20", "dividRegistDate": "2026-05-19",
            "dividCashPsBeforeTax": "0.228", "dividStocksPs": "0", "dividReserveToStockPs": "0",
        }])


def test_parse_eastmoney_5min_converts_lots_to_canonical_shares():
    frame = parse_eastmoney_5min_klines(
        "600519",
        ["2026-07-07 10:00,1193.65,1194.00,1194.99,1192.24,488,58256908.00,0.23,0.01,0.10,0.00"],
    )

    assert frame.to_dict("records") == [
        {
            "stock_code": "600519",
            "date": pd.Timestamp("2026-07-07"),
            "datetime": pd.Timestamp("2026-07-07 10:00"),
            "open": 1193.65,
            "high": 1194.99,
            "low": 1192.24,
            "close": 1194.0,
            "volume": 48800,
            "amount": 58256908.0,
        }
    ]


def test_cls_signature_is_order_independent():
    assert cls_sign({"b": "2", "a": "1"}) == cls_sign({"a": "1", "b": "2"})


def test_cls_latest_flash_fetch_uses_one_page_and_filters_window(monkeypatch):
    provider = ClsNewsProvider(delay=0)
    calls = []

    def page(client, last_time, **kwargs):
        calls.append(last_time)
        return [
            {
                "id": "inside",
                "ctime": int(datetime(2026, 8, 21, 9, 45, tzinfo=update_providers.MARKET_TIMEZONE).timestamp()),
                "content": "盘中重要快讯",
                "level": "A",
                "tags": [{"name": "宏观"}],
                "stock_list": [],
            },
            {
                "id": "outside",
                "ctime": int(datetime(2026, 8, 21, 9, 20, tzinfo=update_providers.MARKET_TIMEZONE).timestamp()),
                "content": "窗口外快讯",
            },
        ]

    monkeypatch.setattr(provider, "_page", page)
    frame = provider.fetch_latest(
        datetime(2026, 8, 21, 9, 30),
        datetime(2026, 8, 21, 9, 50),
    )

    assert len(calls) == 1
    assert frame["id"].tolist() == ["inside"]
    assert frame.iloc[0]["tags"] == "宏观"


def test_parse_cninfo_record():
    parsed = parse_cninfo_announcement(
        {
            "secCode": "600519",
            "secName": "贵州茅台",
            "announcementTitle": "年度报告",
            "announcementTime": 1709251200000,
            "adjunctUrl": "x.pdf",
            "announcementTypeName": "年度报告",
        }
    )

    assert parsed["stock_code"] == "600519"
    assert parsed["stock_name"] == "贵州茅台"
    assert parsed["title"] == "年度报告"


def test_parse_cninfo_preserves_non_a_share_code_width_for_filtering():
    parsed = parse_cninfo_announcement(
        {
            "secCode": "02513",
            "secName": "智谱",
            "announcementTime": 1709251200000,
        }
    )

    assert parsed["stock_code"] == "02513"
    assert (
        CninfoAnnouncementsProvider._parse_items(
            [
                {
                    "secCode": "02513",
                    "secName": "智谱",
                    "announcementTime": 1709251200000,
                }
            ]
        )
        == []
    )


def test_retry_failed_batches_only_resubmits_failed_codes():
    calls = []

    def fetch_once(codes):
        calls.append(list(codes))
        if len(calls) == 1:
            return ["first-frame"], ["600000"]
        return ["retry-frame"], []

    frames, failed = retry_failed_batches(
        ["600519", "600000"],
        fetch_once,
        max_attempts=3,
        retry_delay=0,
    )

    assert calls == [["600519", "600000"], ["600000"]]
    assert frames == ["first-frame", "retry-frame"]
    assert failed == []


def test_baostock_provider_isolates_residual_failures_into_single_code_batches(
    monkeypatch,
):
    provider = BaostockProvider(
        frequency="d",
        batch_size=10,
        max_attempts=1,
        retry_delay=0,
    )
    calls = []

    def fake_fetch_once(codes, start, end):
        calls.append((list(codes), provider.batch_size))
        if provider.batch_size > 1:
            return [], list(codes)
        return [pd.DataFrame({"stock_code": codes})], []

    monkeypatch.setattr(provider, "_fetch_once", fake_fetch_once)

    result = provider.fetch(
        ["300997", "603880"],
        date(2026, 7, 1),
        date(2026, 7, 2),
    )

    assert calls == [
        (["300997", "603880"], 10),
        (["300997", "603880"], 1),
    ]
    assert result["stock_code"].tolist() == ["300997", "603880"]
    assert provider.batch_size == 10


def test_baostock_provider_retries_batches_when_process_pool_stalls(monkeypatch):
    submitted = []
    shutdown_calls = []

    class FakeFuture:
        def __init__(self, job):
            self.job = job

    class FakeExecutor:
        _processes = {}

        def __init__(self, *, max_workers):
            assert max_workers == 1  # official policy: no concurrent connections

        def submit(self, function, job):
            future = FakeFuture(job)
            submitted.append(future)
            return future

        def shutdown(self, *, wait=True, cancel_futures=False):
            shutdown_calls.append((wait, cancel_futures))

    monkeypatch.setattr(update_providers, "ProcessPoolExecutor", FakeExecutor)
    monkeypatch.setattr(
        update_providers,
        "wait",
        lambda pending, **kwargs: (set(), set(pending)),
    )
    provider = BaostockProvider(
        frequency="5",
        workers=2,
        batch_size=1,
        stall_timeout=0.01,
        max_attempts=1,
    )

    frames, failed = provider._fetch_once(
        ["600519", "300750"],
        date(2026, 7, 1),
        date(2026, 7, 2),
    )

    assert frames == []
    assert failed == ["600519", "300750"]
    assert len(submitted) == 2
    assert shutdown_calls == [(False, True)]


def test_eastmoney_5min_provider_resumes_from_per_code_cache(tmp_path, monkeypatch):
    provider = Eastmoney5MinProvider(
        cache_dir=tmp_path,
        workers=1,
        max_attempts=1,
        retry_delay=0,
        max_passes=1,
        pass_delay=0,
    )
    calls = []
    fail_once = {"000001"}

    def fake_fetch_one(client, code, start, end):
        calls.append(code)
        if code in fail_once:
            fail_once.remove(code)
            raise RuntimeError("temporary failure")
        return parse_eastmoney_5min_klines(
            code,
            ["2026-07-08 09:35,10,10.1,10.2,9.9,100,100000,0,0,0,0"],
        )

    monkeypatch.setattr(provider, "_fetch_one", fake_fetch_one)

    with pytest.raises(RuntimeError, match="Completed code caches are preserved"):
        provider.fetch(
            ["600519", "000001"],
            date(2026, 7, 8),
            date(2026, 7, 8),
        )

    result = provider.fetch(
        ["600519", "000001"],
        date(2026, 7, 8),
        date(2026, 7, 8),
    )

    assert calls == ["600519", "000001", "000001"]
    assert sorted(result["stock_code"].tolist()) == ["000001", "600519"]


def test_eastmoney_5min_provider_retries_failed_codes_in_a_fresh_pass(tmp_path, monkeypatch):
    provider = Eastmoney5MinProvider(
        cache_dir=tmp_path,
        workers=1,
        max_attempts=1,
        retry_delay=0,
        max_passes=2,
        pass_delay=0,
    )
    calls = []

    def fake_fetch_one(client, code, start, end):
        calls.append(code)
        if len(calls) == 1:
            raise RuntimeError("temporary failure")
        return parse_eastmoney_5min_klines(
            code,
            ["2026-07-08 09:35,10,10.1,10.2,9.9,100,100000,0,0,0,0"],
        )

    monkeypatch.setattr(provider, "_fetch_one", fake_fetch_one)

    result = provider.fetch(
        ["600519"],
        date(2026, 7, 8),
        date(2026, 7, 8),
    )

    assert calls == ["600519", "600519"]
    assert result["stock_code"].tolist() == ["600519"]
    assert provider.last_failed == []


def test_eastmoney_one_minute_provider_uses_recent_trends_endpoint(tmp_path):
    provider = Eastmoney1MinProvider(
        cache_dir=tmp_path,
        workers=1,
        max_attempts=1,
        request_delay=0,
        max_passes=1,
    )

    class Client:
        def __init__(self):
            self.params = None

        def request(self, method, url, **kwargs):
            self.params = kwargs["params"]
            assert url.endswith("/stock/trends2/get")
            request = httpx.Request(method, url)
            return httpx.Response(
                200,
                json={
                    "rc": 0,
                    "data": {"trends": ["2026-08-21 09:31,1500,1499,1501,1498,100,150000,0"]},
                },
                request=request,
            )

    client = Client()
    frame = provider._fetch_one(client, "600519", date(2026, 8, 21), date(2026, 8, 21))

    assert client.params["ndays"] == "5"
    assert frame.iloc[0]["open"] == 1500
    assert frame.iloc[0]["close"] == 1499
    assert frame.iloc[0]["volume"] == 10_000


def test_eastmoney_one_minute_live_constructor_does_not_require_staging_path():
    provider = Eastmoney1MinProvider(workers=1, max_attempts=1)

    assert provider.interval_minutes == 1
    assert provider.cache_dir.name == "traderharness-eastmoney-1m"


def test_eastmoney_live_fields_are_native_ohlc_not_previous_close_or_zero_fills():
    frame = parse_eastmoney_1min_trends(
        "000001",
        [
            "2026-09-28 09:30,11.28,11.28,11.28,11.28,4961,5596008,11.28",
            "2026-09-28 09:31,11.29,11.31,11.32,11.28,100,113100,11.30",
            "2026-09-28 09:32,11.30,11.31,11.32,11.29,-,-,11.30",
        ],
        start=date(2026, 9, 28),
        end=date(2026, 9, 28),
    )
    assert frame.iloc[1][["open", "close", "high", "low"]].tolist() == [11.29, 11.31, 11.32, 11.28]
    assert frame.iloc[0]["volume"] == 496100
    assert frame["source"].tolist() == ["eastmoney_1m"] * 3
    assert pd.isna(frame.iloc[2]["volume"]) and pd.isna(frame.iloc[2]["amount"])


def test_sina_one_minute_provider_normalizes_recent_rows(tmp_path):
    provider = Sina1MinProvider(
        workers=1,
        max_attempts=1,
        request_delay=0,
    )

    class Client:
        def request(self, method, url, **kwargs):
            assert kwargs["params"]["symbol"] == "sh600519"
            assert kwargs["params"]["datalen"] == "300"
            return httpx.Response(
                200,
                json=[
                    {
                        "day": "2026-08-21 09:31:00",
                        "open": "10",
                        "high": "10.2",
                        "low": "9.9",
                        "close": "10.1",
                        "volume": "1200",
                        "amount": "12120",
                    },
                    {
                        "day": "2026-08-20 15:00:00",
                        "open": "9",
                        "high": "9",
                        "low": "9",
                        "close": "9",
                        "volume": "1",
                        "amount": "9",
                    },
                ],
                request=httpx.Request(method, url),
            )

    frame = provider._fetch_one(Client(), "600519", date(2026, 8, 21))

    assert frame["stock_code"].tolist() == ["600519"]
    assert frame.iloc[0]["volume"] == 1200


def test_live_minute_cascade_cools_failed_primary_and_backfills_only_missing():
    class Provider:
        def __init__(self, *, frame=None, error=None):
            self.frame = frame
            self.error = error
            self.calls = []
            self.request_gate = type("Gate", (), {"stats": {"rate_limited": 0}})()

        def fetch_latest(self, codes, target_date):
            self.calls.append(list(codes))
            if self.error:
                raise self.error
            return self.frame.copy()

    fallback_frame = parse_eastmoney_1min_trends(
        "600519",
        ["2026-08-21 09:31,10,10,10.1,9.9,100,1000,0"],
        start=date(2026, 8, 21),
        end=date(2026, 8, 21),
    )
    primary = Provider(error=RuntimeError("disconnected"))
    fallback = Provider(frame=fallback_frame)
    cascade = CascadingLiveMinuteProvider(primary, fallback, primary_cooldown=300)

    first = cascade.fetch_latest(["600519"], date(2026, 8, 21), cutoff=pd.Timestamp("2026-08-21 09:31"))
    second = cascade.fetch_latest(["600519"], date(2026, 8, 21), cutoff=pd.Timestamp("2026-08-21 09:31"))

    assert not first.empty and not second.empty
    assert primary.calls == [["600519"]]
    assert fallback.calls == [["600519"], ["600519"]]
    assert cascade.last_provider == "sina_1m"


def test_live_minute_cascade_retains_partial_primary_when_fallback_fails():
    class Provider:
        def __init__(self, *, frame=None, error=None):
            self.frame = frame
            self.error = error
            self.request_gate = type("Gate", (), {"stats": {"rate_limited": 0}})()

        def fetch_latest(self, codes, target_date):
            if self.error:
                raise self.error
            return self.frame.copy()

    primary_frame = parse_eastmoney_1min_trends(
        "600519",
        ["2026-08-21 09:31,10,10,10.1,9.9,100,1000,0"],
        start=date(2026, 8, 21),
        end=date(2026, 8, 21),
    )
    cascade = CascadingLiveMinuteProvider(
        Provider(frame=primary_frame),
        Provider(error=RuntimeError("fallback unavailable")),
    )

    result = cascade.fetch_latest(["000001", "600519"], date(2026, 8, 21), cutoff=pd.Timestamp("2026-08-21 09:31"))

    assert result["stock_code"].tolist() == ["600519"]
    assert cascade.last_failed == ["000001"]
    assert cascade.last_provider == "eastmoney_1m"
    assert "fallback unavailable" in str(cascade.last_error)


def test_cascading_minute_provider_backfills_only_uncached_codes():
    cached = parse_eastmoney_5min_klines(
        "600519",
        ["2026-08-21 09:35,10,10.1,10.2,9.9,100,100000,0,0,0,0"],
    )

    class Primary:
        request_gate = type("Gate", (), {"stats": {"requests": 1}})()

        def fetch(self, codes, start, end):
            raise RuntimeError("disconnected")

        def cached(self, codes, start, end):
            return cached

    class Fallback:
        def __init__(self):
            self.codes = None

        def fetch(self, codes, start, end):
            self.codes = codes
            frame = cached.copy()
            frame["stock_code"] = "000001"
            return frame

    fallback = Fallback()
    provider = CascadingMinuteProvider(Primary(), fallback)

    result = provider.fetch(
        ["600519", "000001"],
        date(2026, 8, 21),
        date(2026, 8, 21),
    )

    assert fallback.codes == ["000001"]
    assert sorted(result["stock_code"].unique()) == ["000001", "600519"]
    assert provider.metrics["selected"] == "fallback"


def test_resilient_request_honors_retry_after_without_reapplying_pressure():
    from traderharness.data.network import AdaptiveRequestGate, RequestPolicy, resilient_request

    sleeps = []
    responses = [
        httpx.Response(429, headers={"Retry-After": "3"}, request=httpx.Request("GET", "https://x")),
        httpx.Response(200, json={"ok": True}, request=httpx.Request("GET", "https://x")),
    ]

    class Client:
        def request(self, method, url, **kwargs):
            return responses.pop(0)

    gate = AdaptiveRequestGate(
        min_interval=0,
        sleeper=sleeps.append,
        monotonic=lambda: 0.0,
    )
    response = resilient_request(
        Client(),
        "GET",
        "https://x",
        gate=gate,
        policy=RequestPolicy(max_attempts=2, base_backoff=1, jitter=0),
    )

    assert response.status_code == 200
    assert sleeps == [3.0]
    assert gate.stats["rate_limited"] == 1


def test_resilient_request_opens_circuit_on_forbidden_response():
    from traderharness.data.network import (
        AdaptiveRequestGate,
        ProviderBlockedError,
        RequestPolicy,
        resilient_request,
    )

    class Client:
        def request(self, method, url, **kwargs):
            return httpx.Response(403, request=httpx.Request("GET", url))

    gate = AdaptiveRequestGate(min_interval=0, sleeper=lambda _: None, monotonic=lambda: 10.0)

    with pytest.raises(ProviderBlockedError, match="circuit opened"):
        resilient_request(
            Client(),
            "GET",
            "https://x",
            gate=gate,
            policy=RequestPolicy(max_attempts=4, forbidden_cooldown=300, jitter=0),
        )

    assert gate.stats["blocked"] == 1
    assert gate.blocked_until == 310.0


def test_long_retry_after_is_never_shortened_to_local_retry_limit():
    from traderharness.data.network import AdaptiveRequestGate, ProviderCircuitOpenError, resilient_request

    class Client:
        calls = 0

        def request(self, method, url, **kwargs):
            self.calls += 1
            return httpx.Response(429, headers={"Retry-After": "3600"}, request=httpx.Request(method, url))

    client = Client()
    gate = AdaptiveRequestGate(min_interval=0, sleeper=lambda _: None, monotonic=lambda: 10.0)
    with pytest.raises(ProviderCircuitOpenError):
        resilient_request(client, "GET", "https://x", gate=gate)
    assert client.calls == 1
    assert gate.blocked_until == 3610.0
