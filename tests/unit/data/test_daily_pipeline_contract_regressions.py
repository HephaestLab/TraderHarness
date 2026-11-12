import json
from datetime import date

import pandas as pd
import pytest

from traderharness.data.catalog import check
from traderharness.data.daily_coverage import daily_integrity
from traderharness.data.daily_gaps import earliest_daily_gap, known_daily_gaps, record_missing
from traderharness.data.daily_pipeline import DailyPipeline, valid_daily_rows
from traderharness.data.historical_universe import FIELDS, _digest
from traderharness.data.writers import DailyWriter


def _bars(code, days):
    return pd.DataFrame([
        dict(stock_code=code, date=pd.Timestamp(day), open=10.0, high=11.0, low=9.0,
             close=10.0, volume=1000.0, amount=10000.0)
        for day in days
    ])


def _lifetimes(root, rows):
    payload = dict(fields=FIELDS, rows=rows)
    record = dict(version=1, endpoint="query_stock_basic", payload=payload, sha256=_digest(payload),
                  saved_at=1792022400.0, complete=True, last_page=1, per_page_count=1000,
                  last_page_rows=len(rows))
    path = root / ".daily_shards/baostock_stock_basic.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record), encoding="utf-8")


@pytest.mark.parametrize("ipo,out,status,expected", [
    ("2026-10-15", "", "1", [date(2026, 10, 15)]),
    ("1996-01-01", "2026-10-14", "0", [date(2026, 10, 13), date(2026, 10, 14)]),
])
def test_selected_collection_and_existing_gap_views_share_verified_listing_bounds(tmp_path, ipo, out, status, expected):
    start, end = date(2026, 10, 13), date(2026, 10, 15)
    _lifetimes(tmp_path, [["sh.603999", "stock", ipo, out, "1", status]])
    record_missing(tmp_path, {"603999": [start, date(2026, 10, 14), end]}, {})
    calls = []

    class Source:
        def fetch(self, codes, first, last):
            calls.append((first, last))
            return _bars("603999", expected)

    pipeline = DailyPipeline(tmp_path, providers={"source": Source()})
    result = pipeline.collect(["603999"], start, end)
    assert calls == [(min(expected), max(expected))]
    assert not result.failures
    DailyWriter(tmp_path / "daily.parquet").merge_files(result.paths)
    pipeline.confirm_committed(["603999"], start, end)
    assert known_daily_gaps(tmp_path, start, end)["missing_stock_days"] == 0
    assert earliest_daily_gap(tmp_path) is None
    assert check(tmp_path, ["daily"], str(start), str(end), ["603999"])["checks"][0]["ready"]
    retained = json.loads((tmp_path / ".daily_shards/gaps.json").read_text(encoding="utf-8"))
    assert retained["603999"] == sorted(str(day) for day in (start, date(2026, 10, 14), end)
                                        if day not in expected)


def test_unknown_listing_lifetime_does_not_exempt_unquoted_sessions(tmp_path):
    start, end = date(2026, 10, 13), date(2026, 10, 15)

    class Source:
        def fetch(self, codes, first, last):
            return _bars("603999", [end])

    result = DailyPipeline(tmp_path, providers={"source": Source()}).collect(["603999"], start, end)
    assert result.failures
    assert known_daily_gaps(tmp_path, start, end)["missing_stock_days"] == 3


def test_recent_quote_absence_cannot_withdraw_a_previously_observed_security(tmp_path):
    day = date(2026, 9, 8)
    _bars("000002", [date(2026, 9, 7)]).to_parquet(tmp_path / "daily.parquet", index=False)

    class Bulk:
        authoritative_day_universe = True
        bulk_only = True

        def fetch_day(self, requested):
            return _bars("000001", [requested])

    pipeline = DailyPipeline(tmp_path, providers={"bulk": Bulk()})
    result = pipeline.collect(["000001", "000002"], day, day, universe_mode="all")
    assert result.rows == 1
    assert {row["code"] for row in result.failures} == {"000002"}
    scope = json.loads((tmp_path / f".daily_shards/universes/{day}.json").read_text(encoding="utf-8"))
    assert "000002" not in scope["outside_snapshot"]
    DailyWriter(tmp_path / "daily.parquet").merge_files(result.paths)
    pipeline.confirm_committed(["000001", "000002"], day, day)
    gaps = known_daily_gaps(tmp_path, day, day)
    assert gaps["missing_examples"] == [dict(stock_code="000002", date=str(day))]


@pytest.mark.parametrize("state,volume,amount,invalid", [
    ("0", 1000.0, 10000.0, 1), ("2", 1000.0, 10000.0, 1),
    ("0", 0.0, 0.0, 0), ("1", 1000.0, 10000.0, 0), (None, 1000.0, 10000.0, 0),
])
def test_daily_integrity_enforces_the_same_trade_status_contract(tmp_path, state, volume, amount, invalid):
    day = date(2026, 9, 7)
    frame = _bars("000001", [day]).assign(tradestatus=state, volume=volume, amount=amount)
    frame.to_parquet(tmp_path / "daily.parquet", index=False)
    assert int((~valid_daily_rows(frame)).sum()) == invalid
    report = daily_integrity(tmp_path, day, day)
    assert report["invalid_daily_rows"] == invalid
    assert check(tmp_path, ["daily"], str(day), str(day), ["000001"])["checks"][0]["ready"] is (not invalid)
