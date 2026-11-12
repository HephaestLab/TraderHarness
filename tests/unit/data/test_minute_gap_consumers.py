from datetime import date, datetime

import pandas as pd
import pytest

from traderharness.data import catalog
from traderharness.data.coverage import DataCoverageError, DatasetCoverage
from traderharness.data.management import DataManagement
from traderharness.data.minute_gaps import update_minute_gaps
from traderharness.data.preflight import minute_stock_check, session_check

START, END = date(2026, 9, 7), date(2026, 9, 8)


def seed(root):
    rows = [
        dict(
            stock_code=code,
            date=pd.Timestamp(day),
            open=10.0,
            high=10.0,
            low=10.0,
            close=10.0,
            volume=100.0,
            amount=1000.0,
        )
        for code in ("000001", "000002")
        for day in (START, END)
    ]
    daily = pd.DataFrame(rows)
    daily.to_parquet(root / "daily.parquet")
    daily[daily.stock_code.eq("000001")].to_parquet(root / "index_300.parquet")
    minute = daily.rename(columns={"date": "datetime"})
    minute["datetime"] += pd.Timedelta(hours=9, minutes=35)
    (root / "5min_clean").mkdir()
    minute.to_parquet(root / "5min_clean/bars.parquet")
    update_minute_gaps(
        root,
        [dict(code="000002", date=str(START), status="quality_failed", error="量额与价格不自洽", source="canonical")],
    )


def test_quality_gap_blocks_ui_and_both_backtest_gates_despite_present_rows(tmp_path):
    seed(tmp_path)
    check = catalog.check(tmp_path, ["5min"], str(START), str(END))["checks"][0]
    assert check["ready"] is False
    assert check["missing_stock_days"] == 0
    assert check["quality_gap_stock_days"] == 1
    assert session_check(tmp_path, "5min", [START, END])["ready"] is False
    assert minute_stock_check(tmp_path, START, END)["ready"] is False
    row = next(row for row in catalog.inventory(tmp_path)["datasets"] if row["id"] == "5min")
    assert row["status"] == "unreadable" and "质量" in row["detail"]
    with pytest.raises(DataCoverageError, match="minute"):
        DatasetCoverage(tmp_path).assert_backtest_ready(START, END)


def test_quality_gap_filter_does_not_block_unrelated_stock_or_date(tmp_path):
    seed(tmp_path)
    assert catalog.check(tmp_path, ["5min"], str(START), str(END), ["000001"])["checks"][0]["ready"]
    assert catalog.check(tmp_path, ["5min"], str(END), str(END), ["000002"])["checks"][0]["ready"]


def test_latest_plan_rewinds_only_selected_security_quality_gaps(tmp_path, monkeypatch):
    seed(tmp_path)
    monkeypatch.setattr(catalog, "today", lambda: END)
    monkeypatch.setattr(catalog, "latest_session", lambda: END)
    manager = DataManagement(tmp_path, launch=False)
    assert manager.plan_latest(["5min"], ["000002"])["ranges"]["5min"]["start_date"] == str(START)
    assert manager.plan_latest(["5min"], ["000001"])["ranges"]["5min"]["start_date"] == str(END)


def test_corrupt_quality_gap_record_fails_closed(tmp_path):
    seed(tmp_path)
    (tmp_path / ".minute_shards/gaps.json").write_text('{"items": null}', encoding="utf-8")
    assert catalog.check(tmp_path, ["5min"], str(START), str(END))["checks"][0]["ready"] is False
    assert session_check(tmp_path, "5min", [START, END])["ready"] is False
    with pytest.raises(DataCoverageError, match="minute"):
        DatasetCoverage(tmp_path).assert_backtest_ready(START, END)


def test_2026_afterhours_must_finish_before_day_is_closed(monkeypatch):
    monkeypatch.setattr(catalog, "market_now", lambda: datetime(2026, 9, 8, 15, 10))
    assert catalog.latest_session() == START
    monkeypatch.setattr(catalog, "market_now", lambda: datetime(2026, 9, 8, 15, 30))
    assert catalog.latest_session() == END
