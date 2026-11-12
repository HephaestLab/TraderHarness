"""TDX adapter contracts; all transport and request budgets stay offline."""

import json
import sys
from contextlib import nullcontext
from datetime import date
from types import SimpleNamespace

import pytest

from traderharness.data import minute_sources

# Actual unadjusted sz000001 category=0 response captured on 2026-09-28.
# Units were independently reconciled with the Go client and daily bars.
TDX_ROWS = [
    dict(datetime="2026-09-18 15:00", open=11.72, high=11.73, low=11.70, close=11.70, vol=5639600.0, amount=65999504.0),
    dict(datetime="2026-09-21 09:35", open=11.70, high=11.72, low=11.61, close=11.62, vol=8342300.0, amount=97136104.0),
    dict(datetime="2026-09-21 15:00", open=11.72, high=11.73, low=11.72, close=11.73, vol=1629200.0, amount=19105530.0),
    dict(datetime="2026-09-22 09:35", open=11.70, high=11.71, low=11.62, close=11.64, vol=6911500.0, amount=80568280.0),
]


@pytest.fixture
def tdx_transport(monkeypatch):
    state = SimpleNamespace(handshakes=[], requests=[], reservations=0, disconnected=False)

    class SetupCmd1:
        def __init__(self, client):
            self.client = client

        def call_api(self):
            state.handshakes.append("setup1")

    class TdxAPI:
        def __init__(self, **options):
            state.options = options
            self.client = object()

        def setup(self):
            # tdxpy 0.2.7's default setup has three commands. The adapter must
            # override this incompatible sequence, not change the installed SDK.
            state.handshakes.extend(["setup1", "setup2", "setup3"])

        def connect(self, endpoint, port, **options):
            state.connection = (endpoint, port, options)
            self.setup()
            return True

        def get_security_bars(self, *args):
            state.requests.append(args)
            if hasattr(state, "page_getter"):
                return state.page_getter(args[3])
            return [dict(row) for row in TDX_ROWS]

        def disconnect(self):
            state.disconnected = True

    class Budget:
        def __init__(self, supplier, interval):
            state.budget = (supplier, interval)

        def session(self, **options):
            return nullcontext()

        def reserve(self):
            state.reservations += 1

    monkeypatch.setitem(sys.modules, "mootdx.consts", SimpleNamespace(HQ_HOSTS=[("unused", "default-host")]))
    monkeypatch.setitem(sys.modules, "tdxpy.hq", SimpleNamespace(TdxHq_API=TdxAPI))
    monkeypatch.setitem(sys.modules, "tdxpy.parser.setup_commands", SimpleNamespace(SetupCmd1=SetupCmd1))
    monkeypatch.setattr(minute_sources, "ProviderBudget", Budget)
    monkeypatch.setenv("TRADERHARNESS_TDX_HOST", "configured-host")
    return state


def test_tdx_uses_single_handshake_on_the_configured_endpoint(tdx_transport):
    source = minute_sources.TdxShardSource()
    source.fetch(["000001"], date(2026, 9, 21), date(2026, 9, 21))

    assert tdx_transport.handshakes == ["setup1"]
    assert tdx_transport.connection == ("configured-host", 7709, {"time_out": 5})
    assert tdx_transport.options == {"heartbeat": False, "auto_retry": False, "raise_exception": True}
    assert tdx_transport.requests == [(0, 0, "000001", 0, 800)]
    assert tdx_transport.budget == ("tdx", 1)
    assert tdx_transport.reservations == 2
    assert tdx_transport.disconnected


def test_tdx_preserves_real_minute_share_and_yuan_units_with_inclusive_date_filter(tdx_transport):
    frame = minute_sources.TdxShardSource().fetch(["000001"], date(2026, 9, 21), date(2026, 9, 21))

    assert frame["datetime"].dt.strftime("%Y-%m-%d %H:%M").tolist() == ["2026-09-21 09:35", "2026-09-21 15:00"]
    assert frame["stock_code"].tolist() == ["000001", "000001"]
    assert frame["volume"].tolist() == [8342300.0, 1629200.0]
    assert frame["amount"].tolist() == [97136104.0, 19105530.0]
    vwap = frame["amount"] / frame["volume"]
    assert vwap.between(frame["low"], frame["high"]).all()


def test_sina_thin_adapter_uses_shared_budget_and_preserves_amount(monkeypatch):
    import httpx

    calls = []
    reservations = []
    payload = [
        {
            "day": "2026-09-21 09:35:00",
            "open": "11.70",
            "high": "11.72",
            "low": "11.61",
            "close": "11.62",
            "volume": "8342300",
            "amount": "97136104",
        }
    ]

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json=payload)

    class Gate(minute_sources.SharedRequestGate):
        def __init__(self, supplier, **options):
            assert supplier == "sina"
            self.stats = {"requests": 0}

        def acquire(self):
            reservations.append(True)

    monkeypatch.setattr(minute_sources, "SharedRequestGate", lambda supplier, interval, **options: Gate(supplier))
    source = minute_sources.SinaShardSource(client=httpx.Client(transport=httpx.MockTransport(handler)))
    frame = source.fetch(["000001"], date(2026, 9, 21), date(2026, 9, 21))
    assert len(calls) == len(reservations) == 1
    assert calls[0].url.params["scale"] == "5" and calls[0].url.params["symbol"] == "sz000001"
    assert calls[0].url.params["datalen"] == "1970"
    assert frame.iloc[0].amount == 97136104 and frame.iloc[0].volume == 8342300
    assert frame.attrs["coverage"]["oldest_available"] == "2026-09-21"
    assert "raw_response" in frame.attrs
    source.close()


@pytest.mark.parametrize("payload", [[], None])
def test_sina_empty_is_explicit_and_not_synthesized(monkeypatch, payload):
    import httpx

    monkeypatch.setattr(
        minute_sources,
        "SharedRequestGate",
        lambda *a, **k: SimpleNamespace(acquire=lambda: None, stats={"requests": 0}),
    )
    source = minute_sources.SinaShardSource(
        client=httpx.Client(
            transport=httpx.MockTransport(lambda request: httpx.Response(200, content=json.dumps(payload)))
        )
    )
    frame = source.fetch(["000001"], date(2026, 9, 1), date(2026, 9, 1))
    assert frame.empty and frame.attrs["coverage"]["status"] == "empty_response"
    assert "amount" in frame
    source.close()


def test_sina_missing_amount_retains_raw_error_and_never_uses_price_times_volume(monkeypatch):
    import httpx

    payload = [dict(day="2026-09-21 09:35:00", open="10", high="10", low="10", close="10", volume="100")]
    monkeypatch.setattr(
        minute_sources,
        "SharedRequestGate",
        lambda *a, **k: SimpleNamespace(acquire=lambda: None, stats={"requests": 0}),
    )
    source = minute_sources.SinaShardSource(
        client=httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, json=payload)))
    )
    with pytest.raises(ValueError, match="成交额") as error:
        source.fetch(["000001"], date(2026, 9, 21), date(2026, 9, 21))
    assert json.loads(error.value.raw_response) == payload
    source.close()


def test_sina_one_transport_reset_retries_through_same_gate(monkeypatch):
    import httpx

    from traderharness.data.network import AdaptiveRequestGate

    calls = []
    gate = AdaptiveRequestGate(min_interval=0, sleeper=lambda _: None)
    monkeypatch.setattr(minute_sources, "SharedRequestGate", lambda *a, **k: gate)

    def handler(request):
        calls.append(request)
        if len(calls) == 1:
            raise httpx.ConnectError("connection reset", request=request)
        return httpx.Response(200, json=[])

    source = minute_sources.SinaShardSource(client=httpx.Client(transport=httpx.MockTransport(handler)))
    frame = source.fetch(["000001"], date(2026, 9, 21), date(2026, 9, 21))
    assert frame.empty and len(calls) == 2
    assert gate.stats["requests"] == 2 and gate.stats["network_errors"] == 1
    assert gate.stats["retries"] == 1
    source.close()


def test_tdx_empty_history_preserves_observed_window(tdx_transport):
    frame = minute_sources.TdxShardSource().fetch(["000001"], date(2025, 1, 1), date(2025, 1, 2))
    assert frame.empty
    assert frame.attrs["coverage"]["status"] == "range_unavailable"
    assert frame.attrs["coverage"]["oldest_available"] == "2026-09-18"
    assert frame.attrs["coverage"]["kind"] == "bounded_pagination"


def _tdx_page(offset):
    """Pagination fixtures only; these are not market-data acceptance candles."""
    import pandas as pd

    times = pd.date_range(end=pd.Timestamp("2026-10-30 15:00") - pd.Timedelta(minutes=offset * 5),
                          periods=800, freq="5min")
    return [dict(TDX_ROWS[0], datetime=str(value)) for value in times]


def test_tdx_proves_only_local_window_from_retained_head_and_tail(tdx_transport):
    tdx_transport.page_getter = _tdx_page
    source = minute_sources.TdxShardSource()
    frame = source.fetch(["600519"], date(2023, 9, 1), date(2023, 9, 1))

    assert [args[3] for args in tdx_transport.requests] == [0, 23200]
    assert source.metrics["requests"] == tdx_transport.reservations == 3
    assert frame.empty
    coverage = frame.attrs["coverage"]
    assert coverage["status"] == "range_unavailable"
    assert coverage["limit_reached"] is True
    assert coverage["rows_returned"] == 1600
    assert coverage["pagination_strategy"] == "head_tail_boundary"
    assert coverage["offset_limit"] == 24000
    raw = frame.attrs["raw_response"]
    assert raw["endpoint"] == "configured-host"
    assert raw["code"] == "600519" and raw["market"] == 1 and raw["category"] == 0
    assert [page["offset"] for page in raw["pages"]] == [0, 23200]
    assert [page["rows"] for page in raw["pages"]] == [_tdx_page(0), _tdx_page(23200)]
    assert tdx_transport.disconnected


def test_tdx_empty_tail_keeps_sequential_fallback_and_never_refetches_pages(tdx_transport):
    tdx_transport.page_getter = lambda offset: [] if offset == 23200 else _tdx_page(offset)
    source = minute_sources.TdxShardSource()
    frame = source.fetch(["600519"], date(2023, 9, 1), date(2023, 9, 1))

    offsets = [args[3] for args in tdx_transport.requests]
    assert offsets[:3] == [0, 23200, 800]
    assert len(offsets) == len(set(offsets)) == 30
    assert source.metrics["requests"] == tdx_transport.reservations == 31
    assert frame.empty and frame.attrs["coverage"]["limit_reached"] is False
    assert frame.attrs["coverage"]["pagination_strategy"] == "sequential_after_probe"
    assert frame.attrs["raw_response"]["pages"][1]["rows"] == []


@pytest.mark.parametrize("bad_tail", ["empty_schema", "nat", "duplicate", "reverse", "same_head"])
def test_tdx_untrusted_tail_cannot_skip_requested_data(tdx_transport, bad_tail):
    tail = _tdx_page(23200)
    if bad_tail == "empty_schema":
        tail = [{"datetime": row["datetime"]} for row in tail]
    elif bad_tail == "nat":
        tail[0]["datetime"] = "invalid"
    elif bad_tail == "duplicate":
        tail[1]["datetime"] = tail[0]["datetime"]
    elif bad_tail == "reverse":
        tail.reverse()
    else:
        tail = _tdx_page(0)
    tdx_transport.page_getter = lambda offset: tail if offset == 23200 else _tdx_page(offset)
    frame = minute_sources.TdxShardSource().fetch(["600519"], date(2026, 10, 26), date(2026, 10, 26))

    assert not frame.empty
    assert [args[3] for args in tdx_transport.requests] == [0, 23200, 800]
    assert frame.attrs["raw_response"]["pages"][1]["rows"] == tail
    assert frame.attrs["coverage"]["pagination_strategy"] == "sequential_after_probe"


def test_tdx_tail_on_requested_end_does_not_prove_whole_range_absent(tdx_transport):
    tdx_transport.page_getter = _tdx_page
    from datetime import datetime

    day = datetime.fromisoformat(_tdx_page(23200)[0]["datetime"]).date()
    frame = minute_sources.TdxShardSource().fetch(["600519"], day, day)
    offsets = [args[3] for args in tdx_transport.requests]
    assert not frame.empty
    assert len(offsets) == len(set(offsets)) == 30
    assert frame.attrs["coverage"]["status"] == "available"


def test_tdx_probe_checkpoint_preserves_observed_pages_and_disconnects(tdx_transport):
    from traderharness.data.errors import CancelledError

    tdx_transport.page_getter = _tdx_page
    source = minute_sources.TdxShardSource()

    def checkpoint():
        if len(tdx_transport.requests) >= 2:
            raise CancelledError("cancel after tail")

    source.set_checkpoint(checkpoint)
    with pytest.raises(CancelledError, match="cancel after tail") as caught:
        source.fetch(["600519"], date(2023, 9, 1), date(2023, 9, 1))
    assert [page["offset"] for page in caught.value.raw_response["pages"]] == [0, 23200]
    assert caught.value.raw_response["pages"][1]["rows"] == _tdx_page(23200)
    assert tdx_transport.disconnected


def test_tdx_failed_tail_retains_head_and_failed_request(tdx_transport):
    def page(offset):
        if offset:
            raise ConnectionError("tail disconnected")
        return _tdx_page(0)

    tdx_transport.page_getter = page
    with pytest.raises(ConnectionError, match="tail disconnected") as caught:
        minute_sources.TdxShardSource().fetch(["600519"], date(2023, 9, 1), date(2023, 9, 1))
    raw = caught.value.raw_response
    assert raw["pages"][0]["rows"] == _tdx_page(0)
    assert raw["pages"][1]["offset"] == 23200
    assert raw["pages"][1]["status"] == "error"
    assert "rows" not in raw["pages"][1]
    assert tdx_transport.disconnected


def test_tdx_unchanged_opening_boundary_fetches_previous_page(tdx_transport):
    import pandas as pd

    head_times = pd.date_range("2026-10-20 09:40", periods=800, freq="5min")
    older_times = [*pd.date_range(end="2026-10-19 15:00", periods=799, freq="5min"),
                   pd.Timestamp("2026-10-20 09:35")]
    pages = {0: [dict(TDX_ROWS[0], datetime=str(t)) for t in head_times],
             800: [dict(TDX_ROWS[0], datetime=str(t)) for t in older_times]}
    tdx_transport.page_getter = pages.__getitem__
    frame = minute_sources.TdxShardSource().fetch(["600519"], date(2026, 10, 20), date(2026, 10, 20))

    assert [args[3] for args in tdx_transport.requests] == [0, 800]
    assert frame["datetime"].min() == pd.Timestamp("2026-10-20 09:35")


def test_tdx_unknown_response_schema_failure_keeps_received_raw(tdx_transport):
    page = [{"datetime": "2026-10-20 09:35", "unrecognized_volume": 100}]
    tdx_transport.page_getter = lambda offset: page
    with pytest.raises(KeyError) as caught:
        minute_sources.TdxShardSource().fetch(["600519"], date(2026, 10, 20), date(2026, 10, 20))

    assert caught.value.raw_response["pages"][0]["rows"] == page
    assert tdx_transport.disconnected
