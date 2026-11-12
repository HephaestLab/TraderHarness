from datetime import date

import httpx
import pandas as pd
import pytest

from traderharness.data.zzshare_valuation import ZzshareValuationSource, normalize_zzshare_valuation

DAY = date(2026, 10, 14)


def quotes():
    return pd.DataFrame({"stock_code":["000001","000002"], "date":[pd.Timestamp(DAY)]*2, "is_st":[0,1]})


def payload():
    return {"code":200, "count":2, "data":[
        {"code":"000001.SZ","trade_date":str(DAY),"pe_ratio":-2.,"pb_ratio":1.,"ps_ratio":0.5,"turnover_ratio":1.2},
        {"code":"000002.SZ","trade_date":str(DAY),"pe_ratio":None,"pb_ratio":-1.,"ps_ratio":0.2,"turnover_ratio":None},
    ]}


def test_valuation_retains_negative_and_unknown_ratios_and_uses_same_day_st():
    frame = normalize_zzshare_valuation(payload(), DAY, quotes())
    indexed=frame.set_index("stock_code")
    assert indexed.loc["000001","pe_ttm"] == -2
    assert indexed.loc["000001","turn"] == 1.2
    assert pd.isna(indexed.loc["000002","turn"])
    assert pd.isna(indexed.loc["000002","pe_ttm"])
    assert bool(indexed.loc["000002","is_st"])
    assert frame.source.eq("zzshare_jq_valuation").all()


@pytest.mark.parametrize("mutation",["count","date","duplicate","numeric","missing_member","st_unknown","quote_date"])
def test_incomplete_or_changed_valuation_contract_fails_closed(mutation):
    raw=payload()
    candle=quotes()
    if mutation=="count":
        raw["count"]=3
    elif mutation=="date":
        raw["data"][0]["trade_date"]="2026-10-13"
    elif mutation=="duplicate":
        raw["data"][1]["code"]="000001.SZ"
    elif mutation=="numeric":
        raw["data"][0]["pe_ratio"]="oops"
    elif mutation=="missing_member":
        raw["data"].pop()
        raw["count"]=1
    elif mutation=="st_unknown":
        candle.loc[0,"is_st"]=None
    else:
        candle.loc[0,"date"]=pd.Timestamp("2026-10-13")
    with pytest.raises(ValueError):
        normalize_zzshare_valuation(raw, DAY, candle)


def test_raw_valuation_cache_is_hash_checked_and_shared_across_security_batches(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path / "limits"))
    class Daily:
        def fetch_day(self, day):
            return quotes()

        def close(self):
            pass

    calls=[]

    def handler(request):
        calls.append(request)
        return httpx.Response(200,json=payload())

    source=ZzshareValuationSource(tmp_path,daily=Daily(),client=httpx.Client(transport=httpx.MockTransport(handler)))
    source.budget.interval = 0
    first=source.fetch(["000001"],DAY,DAY)
    second=source.fetch(["000002"],DAY,DAY)
    assert first.iloc[0].stock_code=="000001" and second.iloc[0].stock_code=="000002"
    assert len(calls)==1
    assert len(list((tmp_path/".valuation_shards/zzshare").glob("*.json")))==1


def test_daily_and_valuation_share_one_conservative_anonymous_reservation_clock(tmp_path, monkeypatch):
    from traderharness.data import governance
    from traderharness.data.zzshare_source import ZzshareDailySource

    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path / "limits"))
    clock = [1000.]
    waits = []

    def sleep(delay):
        waits.append(delay)
        clock[0] += delay

    monkeypatch.setattr(governance.time, "sleep", sleep)
    daily = ZzshareDailySource(tmp_path)
    valuation = ZzshareValuationSource(tmp_path, daily=daily)
    daily.budget.clock = valuation.budget.clock = lambda: clock[0]
    daily.budget.reserve(scope="daily")
    valuation.budget.reserve(scope="valuation")
    assert waits == [6.5]
    assert daily.budget.snapshot()["used"] == valuation.budget.snapshot()["used"] == 2
