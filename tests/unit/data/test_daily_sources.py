from datetime import date

import httpx
import pandas as pd
import pytest

from traderharness.data import daily_sources as sources
from traderharness.data.governance import ProviderCooldownError, QuotaExceededError

DAY = date(2026, 9, 7)
FIELDS = ["date", "code", "open", "high", "low", "close", "volume", "amount", "tradestatus", "adjustflag"]


def payload(code="sz.000001", status="1", volume="1000", amount="10000"):
    return {"fields": FIELDS, "rows": [[str(DAY), code, "10", "11", "9", "10", volume, amount, status, "3"]]}


def universe_payload():
    return {
        "fields": ["code", "tradeStatus", "code_name"],
        "rows": [
            ["sz.000001", "1", "平安银行"],
            ["sz.300201", "0", "停牌证券"],
            ["sh.688981", "1", "中芯国际"],
            ["sz.399001", "1", "深证成指"],
            ["sh.000001", "1", "上证指数"],
            ["sz.200001", "1", "深市B股"],
        ],
    }


def test_universe_is_historical_hs_a_with_suspension_not_indices_or_bshares(tmp_path, monkeypatch):
    monkeypatch.setattr(
        sources.BaostockDailySource,
        "_request",
        lambda *args: {
            "responses": [universe_payload()],
            "failed": [],
            "response_day": str(DAY),
        },
    )
    frame = sources.BaostockDailySource(tmp_path).fetch_universe(DAY)
    assert list(frame.stock_code) == ["000001", "300201", "688981"]
    assert frame.set_index("stock_code").loc["300201", "tradestatus"] == "0"
    assert frame.date.dt.date.eq(DAY).all()
    assert not {"open", "close", "volume", "amount"} & set(frame)
    assert frame.attrs["universe_receipt"]["complete"] is True


def test_universe_cache_revalidates_hash_and_endpoint_across_instances(tmp_path, monkeypatch):
    import json

    calls = []

    def request(self, mode, codes, start, end):
        calls.append((mode, start))
        return {"responses": [universe_payload()], "failed": [], "response_day": str(DAY)}

    monkeypatch.setattr(sources.BaostockDailySource, "_request", request)
    first = sources.BaostockDailySource(tmp_path).fetch_universe(DAY)
    second = sources.BaostockDailySource(tmp_path).fetch_universe(DAY)
    pd.testing.assert_frame_equal(first, second)
    assert calls == [("universe", DAY)]
    path = tmp_path / ".daily_shards/baostock_universes" / f"{DAY}.json"
    value = json.loads(path.read_text(encoding="utf-8"))
    value["payload"]["rows"][0][1] = "0"
    path.write_text(json.dumps(value), encoding="utf-8")
    assert sources.BaostockDailySource(tmp_path).fetch_universe(DAY).iloc[0].tradestatus == "1"
    assert len(calls) == 2
    value = json.loads(path.read_text(encoding="utf-8"))
    value["endpoint"] = "query_stock_basic"
    path.write_text(json.dumps(value), encoding="utf-8")
    sources.BaostockDailySource(tmp_path).fetch_universe(DAY)
    assert len(calls) == 3


@pytest.mark.parametrize("mutation", ["empty", "date", "duplicate", "status", "fields"])
def test_universe_invalid_or_incomplete_response_cannot_be_cached(tmp_path, monkeypatch, mutation):
    raw = universe_payload()
    response_day = str(DAY)
    if mutation == "empty":
        raw["rows"] = []
    elif mutation == "date":
        response_day = "2026-09-08"
    elif mutation == "duplicate":
        raw["rows"].append(raw["rows"][0])
    elif mutation == "status":
        raw["rows"][0][1] = "unknown"
    else:
        raw["fields"][1] = "status"
    monkeypatch.setattr(
        sources.BaostockDailySource,
        "_request",
        lambda *args: {
            "responses": [raw],
            "failed": [],
            "response_day": response_day,
        },
    )
    with pytest.raises(ValueError):
        sources.BaostockDailySource(tmp_path).fetch_universe(DAY)
    assert not list((tmp_path / ".daily_shards/baostock_universes").glob("*.json"))


def test_universe_worker_uses_day_parameter_and_shared_budget_for_all_pages(tmp_path, monkeypatch):
    from types import SimpleNamespace

    import baostock as bs
    import baostock.util.socketutil as transport

    from traderharness.data.governance import ProviderBudget

    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path))
    sent = []
    monkeypatch.setattr(transport, "send_msg", lambda message: sent.append(message))

    def login():
        transport.send_msg("login")
        return SimpleNamespace(error_code="0")

    def query(*, day):
        assert day == str(DAY)
        transport.send_msg("query")
        return SimpleNamespace(day=day)

    def read(result):
        transport.send_msg("page")
        return universe_payload()

    monkeypatch.setattr(bs, "login", login)
    monkeypatch.setattr(bs, "logout", lambda: transport.send_msg("logout"))
    monkeypatch.setattr(bs, "query_all_stock", query)
    monkeypatch.setattr(sources, "_read_baostock_result", read)
    result = sources._query_baostock_daily("universe", [], DAY, DAY)
    assert result["response_day"] == str(DAY)
    assert result["responses"] == [universe_payload()]
    assert sent == ["login", "query", "page", "logout"]
    assert ProviderBudget("baostock").snapshot()["used"] == 4


def test_bao_suspension_accepts_blank_turnover_but_never_invents_prices():
    frame = sources.normalize_baostock_daily(payload(status="0", volume="", amount=""))
    assert frame.iloc[0].volume == frame.iloc[0].amount == 0
    assert frame.iloc[0].close == 10 and frame.iloc[0].tradestatus == "0"
    from traderharness.data.daily_pipeline import validate_daily

    assert len(validate_daily(frame, "000001", DAY, DAY)) == 1
    broken = payload(status="0", volume="", amount="")
    broken["rows"][0][5] = ""
    with pytest.raises(ValueError):
        validate_daily(sources.normalize_baostock_daily(broken), "000001", DAY, DAY)


@pytest.mark.parametrize("status,volume,amount", [("1", "", ""), ("0", "oops", ""), ("0", "100", "1000")])
def test_bao_bad_active_or_suspended_values_are_not_coerced_into_success(status, volume, amount):
    from traderharness.data.daily_pipeline import validate_daily

    with pytest.raises(ValueError):
        frame = sources.normalize_baostock_daily(payload(status=status, volume=volume, amount=amount))
        validate_daily(frame, "000001", DAY, DAY)


def test_bao_wrong_adjustment_is_rejected():
    raw = payload()
    raw["rows"][0][-1] = "2"
    with pytest.raises(ValueError, match="复权"):
        sources.normalize_baostock_daily(raw)


def test_day_raw_cache_reused_across_provider_instances(tmp_path, monkeypatch):
    monkeypatch.setattr(sources, "_batch_capability", lambda: (True, None))
    calls = []

    def request(self, mode, codes, start, end):
        calls.append((mode, start))
        return {"responses": [payload()], "failed": []}

    monkeypatch.setattr(sources.BaostockDailySource, "_request", request)
    first = sources.BaostockDailySource(tmp_path).fetch_day(DAY)
    second = sources.BaostockDailySource(tmp_path).fetch_day(DAY)
    pd.testing.assert_frame_equal(first, second)
    assert calls == [("day", DAY)]
    assert list((tmp_path / ".daily_shards/baostock_days").glob("*.json"))


def test_day_empty_response_is_not_cached_as_complete(tmp_path, monkeypatch):
    monkeypatch.setattr(sources, "_batch_capability", lambda: (True, None))
    monkeypatch.setattr(
        sources.BaostockDailySource,
        "_request",
        lambda *a: {"responses": [{"fields": FIELDS, "rows": []}], "failed": []},
    )
    with pytest.raises(ValueError, match="空"):
        sources.BaostockDailySource(tmp_path).fetch_day(DAY)
    assert not list((tmp_path / ".daily_shards/baostock_days").glob("*.json"))


def test_old_bao_sdk_declares_missing_batch_capability(tmp_path, monkeypatch):
    monkeypatch.setattr(sources, "_batch_capability", lambda: (False, "需要 BaoStock >=0.9.4"))
    provider = sources.BaostockDailySource(tmp_path)
    assert provider.supports_day_batch is False
    with pytest.raises(RuntimeError, match="0.9.4"):
        provider.fetch_day(DAY)


def test_failed_pagination_with_unchanged_error_code_is_not_truncated_success():
    class Result:
        fields = FIELDS
        error_code, error_msg = "0", ""
        data = payload()["rows"]
        per_page_count, cur_page_num, cur_row_num = 1, "1", 0

        def next(self):
            return self.cur_row_num < len(self.data)

        def get_row_data(self):
            self.cur_row_num += 1
            return self.data[0]

    with pytest.raises(ConnectionError, match="翻页"):
        sources._read_baostock_result(Result())


@pytest.mark.parametrize("code,expected_volume", [("000001", 1000), ("300750", 1000), ("600519", 1000), ("688981", 10)])
def test_tencent_daily_units_and_unadjusted_parameter(code, expected_volume):
    source = sources.TencentDailySource()
    symbol = ("sh" if code.startswith("6") else "sz") + code

    def handler(request):
        assert request.url.params["param"] == f"{symbol},day,2026-09-07,2026-09-07,640,"
        return httpx.Response(
            200, json={"code": 0, "data": {symbol: {"day": [[str(DAY), "10", "10", "11", "9", "10", {}, "0.1", "1"]]}}}
        )

    source.client = httpx.Client(transport=httpx.MockTransport(handler))
    from traderharness.data.network import AdaptiveRequestGate

    source.gate = AdaptiveRequestGate(min_interval=0)
    frame = source.fetch([code], DAY, DAY)
    assert frame.iloc[0].volume == expected_volume
    assert frame.iloc[0].amount == 10000
    source.close()


def test_tencent_does_not_accept_adjusted_only_response():
    with pytest.raises(ValueError, match="不复权"):
        sources.parse_tencent_daily(
            "000001", {"code": 0, "data": {"sz000001": {"qfqday": [[str(DAY), "10", "10", "11", "9", "10"]]}}}
        )


def test_failed_daily_pagination_counts_login_query_page_and_logout(tmp_path, monkeypatch):
    from types import SimpleNamespace

    import baostock as bs
    import baostock.util.socketutil as transport

    from traderharness.data.governance import ProviderBudget

    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path))
    monkeypatch.setenv("TRADERHARNESS_BAOSTOCK_RPS", "4")
    sent = []
    monkeypatch.setattr(transport, "send_msg", lambda message: sent.append(message))

    class Result:
        fields = FIELDS
        error_code, error_msg = "0", ""
        data = payload()["rows"]
        per_page_count, cur_page_num, cur_row_num = 1, "1", 0

        def next(self):
            if self.cur_row_num == 0:
                return True
            transport.send_msg("page")
            self.error_code, self.error_msg = "100020", "broken page"
            return False

        def get_row_data(self):
            self.cur_row_num += 1
            return self.data[0]

    def login():
        transport.send_msg("login")
        return SimpleNamespace(error_code="0")

    def query(**kwargs):
        transport.send_msg("query")
        return Result()

    monkeypatch.setattr(bs, "login", login)
    monkeypatch.setattr(bs, "logout", lambda: transport.send_msg("logout"))
    monkeypatch.setattr(bs, "query_daily_history_k_AStock", query, raising=False)
    with pytest.raises(ConnectionError):
        sources._query_baostock_daily("day", [], DAY, DAY)
    assert sent == ["login", "query", "page", "logout"]
    assert ProviderBudget("baostock").snapshot()["used"] == 4


def test_day_cache_tampering_is_refetched(tmp_path, monkeypatch):
    import json

    monkeypatch.setattr(sources, "_batch_capability", lambda: (True, None))
    calls = []

    def request(*args):
        calls.append(True)
        return {"responses": [payload()], "failed": []}

    monkeypatch.setattr(sources.BaostockDailySource, "_request", request)
    sources.BaostockDailySource(tmp_path).fetch_day(DAY)
    path = tmp_path / ".daily_shards/baostock_days" / f"{DAY}.json"
    value = json.loads(path.read_text(encoding="utf-8"))
    value["payload"]["rows"][0][5] = "99"
    path.write_text(json.dumps(value), encoding="utf-8")
    frame = sources.BaostockDailySource(tmp_path).fetch_day(DAY)
    assert frame.iloc[0].close == 10
    assert len(calls) == 2


def test_day_transient_receive_error_restarts_worker_and_caches_success(tmp_path, monkeypatch):
    monkeypatch.setattr(sources, "_batch_capability", lambda: (True, None))
    events = []

    def request(*args):
        events.append("request")
        if events.count("request") == 1:
            raise ConnectionError("BaoStock 10002007: 网络接收错误")
        return {"responses": [payload()], "failed": []}

    monkeypatch.setattr(sources.BaostockDailySource, "_request", request)
    monkeypatch.setattr(sources.BaostockDailySource, "close", lambda self, terminate=False: events.append(terminate))
    monkeypatch.setattr(sources.time, "sleep", lambda seconds: events.append(("sleep", seconds)))
    first = sources.BaostockDailySource(tmp_path).fetch_day(DAY)
    second = sources.BaostockDailySource(tmp_path).fetch_day(DAY)
    pd.testing.assert_frame_equal(first, second)
    assert events == ["request", True, ("sleep", 0.5), "request"]


def test_day_transient_retries_are_bounded_and_never_cache_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(sources, "_batch_capability", lambda: (True, None))
    calls, restarts = [], []

    def request(*args):
        calls.append(True)
        raise TimeoutError("BaoStock 日线请求超时")

    monkeypatch.setattr(sources.BaostockDailySource, "_request", request)
    monkeypatch.setattr(sources.BaostockDailySource, "close", lambda self, terminate=False: restarts.append(terminate))
    monkeypatch.setattr(sources.time, "sleep", lambda seconds: None)
    with pytest.raises(TimeoutError):
        sources.BaostockDailySource(tmp_path).fetch_day(DAY)
    assert calls == [True, True]
    assert restarts == [True, True]
    assert not list((tmp_path / ".daily_shards/baostock_days").glob("*.json"))


@pytest.mark.parametrize(
    "error",
    [
        ValueError("data invalid"),
        ConnectionError("BaoStock 10004006: 参数错误"),
        ConnectionError("BaoStock 10001011: 黑名单用户"),
        ConnectionError("BaoStock 10001005: 账号登陆数达到上限"),
        QuotaExceededError("今日请求预算已用完"),
        ProviderCooldownError("baostock", 100),
    ],
)
def test_day_data_permission_quota_errors_are_not_retried(tmp_path, monkeypatch, error):
    monkeypatch.setattr(sources, "_batch_capability", lambda: (True, None))
    calls = []

    def request(*args):
        calls.append(True)
        raise error

    monkeypatch.setattr(sources.BaostockDailySource, "_request", request)
    with pytest.raises(type(error)):
        sources.BaostockDailySource(tmp_path).fetch_day(DAY)
    assert calls == [True]
    assert not list((tmp_path / ".daily_shards/baostock_days").glob("*.json"))


def test_day_retry_keeps_failed_and_successful_transport_messages_in_shared_budget(tmp_path, monkeypatch):
    from types import SimpleNamespace

    import baostock as bs
    import baostock.util.socketutil as transport

    from traderharness.data.governance import ProviderBudget

    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path))
    monkeypatch.setattr(sources, "_batch_capability", lambda: (True, None))
    monkeypatch.setattr(sources.time, "sleep", lambda seconds: None)
    sent = []
    monkeypatch.setattr(transport, "send_msg", lambda message: sent.append(message))

    def login():
        transport.send_msg("login")
        return SimpleNamespace(error_code="0")

    class Success:
        error_code, error_msg, fields = "0", "", FIELDS

        def __init__(self):
            self.done = False

        def next(self):
            return not self.done

        def get_row_data(self):
            self.done = True
            return payload()["rows"][0]

    def query(**kwargs):
        transport.send_msg("query")
        if sent.count("query") == 1:
            return SimpleNamespace(error_code="10002007", error_msg="网络接收错误")
        return Success()

    monkeypatch.setattr(bs, "login", login)
    monkeypatch.setattr(bs, "logout", lambda: transport.send_msg("logout"))
    monkeypatch.setattr(bs, "query_daily_history_k_AStock", query, raising=False)
    monkeypatch.setattr(
        sources.BaostockDailySource,
        "_request",
        lambda self, mode, codes, start, end: sources._query_baostock_daily(mode, codes, start, end),
    )
    assert len(sources.BaostockDailySource(tmp_path).fetch_day(DAY)) == 1
    assert sent == ["login", "query", "logout", "login", "query", "logout"]
    assert ProviderBudget("baostock").snapshot()["used"] == 6


@pytest.mark.parametrize("login_code", ["10002007", "10001001"])
def test_day_login_keeps_error_code_and_retries_only_network_errors(tmp_path, monkeypatch, login_code):
    from types import SimpleNamespace

    import baostock as bs

    monkeypatch.setattr(sources, "_batch_capability", lambda: (True, None))
    monkeypatch.setattr(sources.time, "sleep", lambda seconds: None)
    events = []

    def login():
        events.append("login")
        return SimpleNamespace(error_code=login_code if events.count("login") == 1 else "0", error_msg="失败")

    def query(**kwargs):
        events.append("query")
        return payload()

    monkeypatch.setattr(bs, "login", login)
    monkeypatch.setattr(bs, "logout", lambda: events.append("logout"))
    monkeypatch.setattr(bs, "query_daily_history_k_AStock", query, raising=False)
    monkeypatch.setattr(sources, "_read_baostock_result", lambda result: result)
    monkeypatch.setattr(
        sources.BaostockDailySource,
        "_request",
        lambda self, mode, codes, start, end: sources._query_baostock_daily.__wrapped__(mode, codes, start, end),
    )
    source = sources.BaostockDailySource(tmp_path)
    if login_code == "10002007":
        assert len(source.fetch_day(DAY)) == 1
        assert events == ["login", "login", "query", "logout"]
    else:
        with pytest.raises(ConnectionError, match=login_code):
            source.fetch_day(DAY)
        assert events == ["login"]
