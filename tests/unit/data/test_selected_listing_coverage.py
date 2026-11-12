import json
from datetime import datetime
from zoneinfo import ZoneInfo

import pandas as pd

from traderharness.data.catalog import check
from traderharness.data.historical_universe import FIELDS, _digest


def registry(root, code="001246", ipo="2026-09-30", out=""):
    payload = dict(fields=FIELDS, rows=[
        ["sz." + code, "Independent lifetime fixture", ipo, out, "1", "1"],
        ["sz.000001", "Older listing fixture", "2000-01-01", "", "1", "1"],
    ])
    value = dict(version=1, endpoint="query_stock_basic", payload=payload,
                 sha256=_digest(payload), complete=True, last_page=1,
                 per_page_count=100, last_page_rows=2,
                 saved_at=datetime(2026, 10, 15, 12, tzinfo=ZoneInfo("Asia/Shanghai")).timestamp())
    target = root / ".daily_shards/baostock_stock_basic.json"
    target.parent.mkdir(parents=True)
    target.write_text(json.dumps(value), encoding="utf-8")


def daily(root, codes_days):
    pd.DataFrame([dict(stock_code=code, date=pd.Timestamp(day), open=10.0, high=11.0,
                       low=9.0, close=10.0, volume=1000.0, amount=10000.0)
                  for code, day in codes_days]).to_parquet(root / "daily.parquet")


def daily_check(root, start, end, codes):
    return check(root, ["daily"], start, end, codes)["checks"][0]


def test_new_listing_does_not_require_a_pre_ipo_candle(tmp_path):
    registry(tmp_path)
    daily(tmp_path, [("001246", "2026-09-30")])
    row = daily_check(tmp_path, "2026-09-29", "2026-09-30", ["001246"])
    assert row["ready"] is True
    assert row["missing_dates"] == []
    assert row["missing_session_count"] == 0


def test_missing_listing_day_is_still_a_real_gap(tmp_path):
    registry(tmp_path, ipo="2026-09-29")
    daily(tmp_path, [("001246", "2026-09-30")])
    row = daily_check(tmp_path, "2026-09-29", "2026-09-30", ["001246"])
    assert row["ready"] is False
    assert row["missing_codes"] == ["001246"]
    assert row["missing_dates"] == ["2026-09-29"]


def test_a_first_quote_is_not_listing_evidence(tmp_path):
    daily(tmp_path, [("001246", "2026-09-30")])
    row = daily_check(tmp_path, "2026-09-29", "2026-09-30", ["001246"])
    assert row["ready"] is False
    assert row["missing_codes"] == ["001246"]


def test_pre_ipo_exemption_does_not_hide_another_selected_stock_gap(tmp_path):
    registry(tmp_path)
    daily(tmp_path, [("001246", "2026-09-30"), ("000001", "2026-09-30")])
    row = daily_check(tmp_path, "2026-09-29", "2026-09-30", ["001246", "000001"])
    assert row["ready"] is False
    assert row["missing_codes"] == ["000001"]
    assert row["missing_dates"] == ["2026-09-29"]
