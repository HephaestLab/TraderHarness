import json
from datetime import date

import pandas as pd
import pytest

from traderharness.data.daily_gaps import known_daily_gaps
from traderharness.data.daily_pipeline import DailyPipeline
from traderharness.data.errors import CancelledError
from traderharness.data.historical_universe import FIELDS, _digest

DAY = date(2026, 10, 26)


def _bars(code, day):
    return pd.DataFrame([dict(stock_code=code, date=pd.Timestamp(day), open=10.0, high=11.0, low=9.0,
                              close=10.0, volume=1000.0, amount=10000.0)])


def _basic(root, out_date="", *, saved_at=1792022400.0):
    payload = dict(fields=FIELDS, rows=[
        ["sz.000001", "active", "1991-04-03", "", "1", "1"],
        ["sz.000002", "retired", "1991-01-29", out_date, "1", "0" if out_date else "1"],
    ])
    record = dict(version=1, endpoint="query_stock_basic", payload=payload, sha256=_digest(payload),
                  saved_at=saved_at, complete=True, last_page=1, per_page_count=1000, last_page_rows=2)
    path = root / ".daily_shards/baostock_stock_basic.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record), encoding="utf-8")


class Bulk:
    bulk_only = True
    authoritative_day_universe = True

    def fetch_day(self, day):
        return _bars("000001", day)


def _receipt(start, end, rows=None):
    rows = rows or [("000001", "1991-04-03", None)]
    frame = pd.DataFrame(rows, columns=["stock_code", "ipoDate", "outDate"])
    frame["ipoDate"] = pd.to_datetime(frame.ipoDate)
    frame["outDate"] = pd.to_datetime(frame.outDate)
    frame.attrs["universe_receipt"] = dict(complete=True, start_date=str(start), end_date=str(end),
                                            endpoint="query_stock_basic", raw_sha256="verified-test-digest")
    return frame


def test_short_all_market_collection_refreshes_before_scheduling_retired_codes(tmp_path):
    _basic(tmp_path)
    _bars("000002", date(2026, 10, 22)).to_parquet(tmp_path / "daily.parquet", index=False)
    calls = []

    class Registry:
        def fetch_interval_lifetimes(self, start, end):
            calls.append((start, end))
            _basic(tmp_path, "2026-10-23", saved_at=1793690165.0)
            return _receipt(start, end)

    pipeline = DailyPipeline(tmp_path, providers={"bulk": Bulk()})
    pipeline.universe = Registry()
    result = pipeline.collect(["000001", "000002"], DAY, DAY, universe_mode="all")
    assert calls == [(DAY, DAY)]
    assert not result.failures
    assert pipeline.metrics["membership_registry"]["status"] == "verified"
    assert known_daily_gaps(tmp_path, DAY, DAY)["missing_examples"] == [
        dict(stock_code="000001", date=str(DAY)),
    ]


def test_failed_registry_refresh_keeps_unconfirmed_tail_gap_and_reports_warning(tmp_path):
    _basic(tmp_path)
    _bars("000002", date(2026, 10, 22)).to_parquet(tmp_path / "daily.parquet", index=False)

    class Registry:
        def fetch_interval_lifetimes(self, start, end):
            raise ConnectionError("registry unavailable")

    pipeline = DailyPipeline(tmp_path, providers={"bulk": Bulk()})
    pipeline.universe = Registry()
    updates = []
    result = pipeline.collect(["000001", "000002"], DAY, DAY, universe_mode="all",
                              progress=lambda **values: updates.append(values))
    assert {item["code"] for item in result.failures} == {"000002"}
    assert pipeline.metrics["membership_registry"]["status"] == "refresh_failed"
    assert "registry unavailable" in pipeline.metrics["warnings"][0]
    assert any("registry unavailable" in " ".join(item.get("warnings", [])) for item in updates)
    assert json.loads((tmp_path / ".daily_shards/latest.json").read_text(encoding="utf-8"))["warnings"]
    gaps = known_daily_gaps(tmp_path, DAY, DAY)
    assert gaps["missing_stock_days"] == 2
    assert not json.loads((tmp_path / f".daily_shards/universes/{DAY}.json").read_text(encoding="utf-8"))[
        "outside_snapshot"
    ]


def test_refreshed_out_date_does_not_excuse_its_inclusive_boundary(tmp_path):
    _basic(tmp_path)
    _bars("000002", date(2026, 10, 22)).to_parquet(tmp_path / "daily.parquet", index=False)

    class Registry:
        def fetch_interval_lifetimes(self, start, end):
            _basic(tmp_path, str(DAY), saved_at=1793690165.0)
            return _receipt(start, end)

    pipeline = DailyPipeline(tmp_path, providers={"bulk": Bulk()}, universe=Registry())
    result = pipeline.collect(["000001", "000002"], DAY, DAY, universe_mode="all")
    assert {item["code"] for item in result.failures} == {"000002"}
    assert known_daily_gaps(tmp_path, DAY, DAY)["missing_stock_days"] == 2
    assert pipeline.metrics["membership_registry"]["status"] == "verified"


def test_selected_collection_does_not_request_a_full_market_registry(tmp_path):
    class Registry:
        def fetch_interval_lifetimes(self, start, end):
            pytest.fail("A selected collection must not add a whole-market query")

    class Selected:
        def fetch(self, codes, start, end):
            return _bars(codes[0], start)

    pipeline = DailyPipeline(tmp_path, providers={"selected": Selected()})
    pipeline.universe = Registry()
    assert not pipeline.collect(["000001"], DAY, DAY).failures
    assert pipeline.metrics["membership_registry"]["status"] == "not_requested"


def test_cancellation_during_registry_refresh_is_not_hidden_as_a_warning(tmp_path):
    class Registry:
        def fetch_interval_lifetimes(self, start, end):
            raise CancelledError()

    pipeline = DailyPipeline(tmp_path, providers={"bulk": Bulk()})
    pipeline.universe = Registry()
    with pytest.raises(CancelledError):
        pipeline.collect(["000001"], DAY, DAY, universe_mode="all")
    assert not (tmp_path / ".daily_shards/gaps.json").exists()


def test_production_pipeline_owns_an_independent_refresh_service(tmp_path, monkeypatch):
    pipeline = DailyPipeline(tmp_path)
    assert pipeline.universe is pipeline.providers["通达信历史市场"].universe
    pipeline.providers = {"bulk": Bulk()}
    calls = []

    def refresh(start, end):
        calls.append((start, end))
        return _receipt(start, end)

    monkeypatch.setattr(pipeline.universe, "fetch_interval_lifetimes", refresh)
    assert not pipeline.collect(["000001"], DAY, DAY, universe_mode="all").failures
    assert calls == [(DAY, DAY)]


def test_verified_new_ipo_is_expected_even_if_seed_and_quotes_omit_it(tmp_path):
    class Registry:
        def fetch_interval_lifetimes(self, start, end):
            return _receipt(start, end, [("000001", "1991-04-03", None), ("000002", str(DAY), None)])

    pipeline = DailyPipeline(tmp_path, providers={"bulk": Bulk()}, universe=Registry())
    result = pipeline.collect(["000001"], DAY, DAY, universe_mode="all")
    assert {item["code"] for item in result.failures} == {"000002"}
    assert known_daily_gaps(tmp_path, DAY, DAY)["missing_stock_days"] == 2
    scope = json.loads((tmp_path / f".daily_shards/universes/{DAY}.json").read_text(encoding="utf-8"))
    assert scope["members"] == ["000001", "000002"]
    assert not scope["outside_snapshot"]


def test_verified_old_symbol_membership_uses_the_canonical_identity(tmp_path):
    day = date(2022, 1, 4)

    class Registry:
        def fetch_interval_lifetimes(self, start, end):
            return _receipt(start, end, [("300114", "2010-08-27", "2025-02-14")])

    pipeline = DailyPipeline(tmp_path, providers={"bulk": Bulk()}, universe=Registry())
    result = pipeline.collect(["000001"], day, day, universe_mode="all")
    assert {item["code"] for item in result.failures} == {"302132"}
    assert "300114" not in {item["stock_code"] for item in known_daily_gaps(tmp_path, day, day)["missing_examples"]}
