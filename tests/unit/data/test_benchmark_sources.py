import json
from datetime import date

import httpx
import pandas as pd
import pytest

from traderharness.data.benchmark_sources import Csi300Provider, parse_tencent_csi300
from traderharness.data.network import AdaptiveRequestGate

START, END = date(2026, 10, 12), date(2026, 10, 14)


def payload(days=("2026-10-12", "2026-10-13", "2026-10-14")):
    rows = [[day, "4000", "4050", "4100", "3990", "123", {}, "1", "1234"] for day in days]
    return {"code": 0, "data": {"sh000300": {"day": rows}}}


def test_csi300_filters_rolling_endpoint_and_never_guesses_index_turnover_units():
    frame = parse_tencent_csi300(payload(("2026-09-28", "2026-10-12", "2026-10-13", "2026-10-14")), START, END)
    assert frame.date.dt.date.tolist() == [date(2026, 10, 12), date(2026, 10, 13), date(2026, 10, 14)]
    assert list(frame) == ["date", "open", "high", "low", "close"]
    assert frame.iloc[-1].close == 4050


@pytest.mark.parametrize("mutation", ["adjusted", "wrong_index", "missing_session", "duplicate", "bad_price"])
def test_bad_or_incomplete_index_never_becomes_ready(mutation):
    raw = payload()
    value = raw["data"]["sh000300"]
    if mutation == "adjusted":
        value["qfqday"] = value.pop("day")
    elif mutation == "wrong_index":
        raw["data"]["sz000300"] = raw["data"].pop("sh000300")
    elif mutation == "missing_session":
        value["day"].pop(1)
    elif mutation == "duplicate":
        value["day"].append(value["day"][0])
    else:
        value["day"][0][3] = "1"
    with pytest.raises(ValueError):
        parse_tencent_csi300(raw, START, END)


def test_production_benchmark_retains_raw_evidence_and_does_not_wait_for_broken_bao(tmp_path):
    class BrokenFallback:
        def fetch(self, start, end):
            raise AssertionError("healthy Tencent avoids failing Bao connection")

    def handler(request):
        assert request.url.params["param"] == "sh000300,day,2026-10-12,2026-10-14,640,"
        return httpx.Response(200, json=payload())

    source = Csi300Provider(tmp_path, fallback=BrokenFallback())
    source.gate = AdaptiveRequestGate(min_interval=0)
    source.client = httpx.Client(transport=httpx.MockTransport(handler))
    frame = source.fetch(START, END)
    assert len(frame) == 3
    paths = (tmp_path / ".benchmark_shards/tencent").glob("*.json")
    records = [json.loads(p.read_text(encoding="utf-8")) for p in paths]
    assert len(records) == 1 and records[0]["payload"] == payload()
    assert records[0]["symbol"] == "sh000300"
    assert frame.attrs["source"] == "tencent_csi300"


def test_incomplete_index_uses_real_independent_fallback(tmp_path):
    called = []

    class Fallback:
        def fetch(self, start, end):
            called.append((start, end))
            return pd.DataFrame({"date": pd.date_range(start, end), "open": 4000.,
                                 "high": 4100., "low": 3990., "close": 4050.})

    source = Csi300Provider(tmp_path, fallback=Fallback())
    source.gate = AdaptiveRequestGate(min_interval=0)
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=payload(("2026-10-14",))))
    source.client = httpx.Client(transport=transport)
    assert len(source.fetch(START, END)) == 3
    assert called == [(START, END)]
    assert not list((tmp_path / ".benchmark_shards/tencent").glob("*.json"))
