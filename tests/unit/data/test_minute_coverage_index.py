from datetime import date

import pandas as pd
import pytest

from traderharness.data import catalog
from traderharness.data.management import DataManagement

START, END = date(2026, 9, 14), date(2026, 9, 24)


@pytest.fixture(autouse=True)
def isolate_home(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(catalog, "today", lambda: END)
    monkeypatch.setattr(catalog, "latest_session", lambda: END)


def minute_day(code, day):
    clock = pd.date_range(f"{day} 09:35", periods=24, freq="5min").append(
        pd.date_range(f"{day} 13:05", periods=24, freq="5min")
    )
    return pd.DataFrame(
        dict(stock_code=code, datetime=clock, open=10.0, high=10.0, low=10.0, close=10.0, volume=100, amount=1000)
    )


def seed(root):
    daily = pd.DataFrame(
        [
            dict(
                stock_code=code,
                date=pd.Timestamp(day),
                open=10.0,
                high=10.0,
                low=10.0,
                close=10.0,
                volume=0 if code == "000003" else 4800,
                amount=0 if code == "000003" else 48000,
            )
            for code in ["000001", "000002", "000003"]
            for day in [START, END]
        ]
    )
    daily.to_parquet(root / "daily.parquet", index=False)
    folder = root / "5min_clean/year=2026"
    folder.mkdir(parents=True)
    pd.concat([minute_day("000001", START), minute_day("000001", END)]).to_parquet(
        folder / "first.parquet", index=False
    )
    return daily, folder


def test_latest_all_market_finds_unrecorded_stock_day_hole_despite_newest_stock(tmp_path):
    seed(tmp_path)
    manager = DataManagement(tmp_path, launch=False)
    assert not (tmp_path / ".minute_shards/gaps.json").exists()
    assert manager.plan_latest(["5min"])["ranges"]["5min"]["start_date"] == str(START)
    assert manager.plan_latest(["5min"], ["000001"])["ranges"]["5min"]["start_date"] == str(END)
    assert manager.plan_latest(["5min"], ["000002"])["ranges"]["5min"]["start_date"] == str(START)


def test_presence_index_refreshes_changed_partition_and_current_daily_anchors(tmp_path):
    from traderharness.data.minute_coverage import minute_coverage

    daily, folder = seed(tmp_path)
    result = minute_coverage(tmp_path, START, END)
    assert result["expected_stock_days"] == 4  # Suspended stock 000003 is not a hole.
    assert result["missing_stock_days"] == 2
    assert result["first_missing_date"] == str(START)
    assert result["exact_48_grid_stock_days"] == 2
    minute_day("000002", START).to_parquet(folder / "second.parquet", index=False)
    result = minute_coverage(tmp_path, START, END)
    assert result["missing_stock_days"] == 1
    assert result["first_missing_date"] == str(END)
    before = date(2026, 9, 11)
    pd.concat([daily, daily.iloc[:1].assign(stock_code="000004", date=pd.Timestamp(before))]).to_parquet(
        tmp_path / "daily.parquet", index=False
    )
    result = minute_coverage(tmp_path, before, END)
    assert result["first_missing_date"] == str(before)
    assert result["missing_stock_days"] == 2


def test_sparse_and_bad_grid_are_reported_separately_from_absent_days(tmp_path):
    from traderharness.data.minute_coverage import minute_coverage

    _, folder = seed(tmp_path)
    sparse = minute_day("000002", START).iloc[:1]
    sparse.to_parquet(folder / "sparse.parquet", index=False)
    invalid = minute_day("000002", END)
    invalid.loc[0, "datetime"] = pd.Timestamp(f"{END} 09:30")
    invalid.to_parquet(folder / "invalid.parquet", index=False)
    result = minute_coverage(tmp_path, START, END)
    assert result["missing_stock_days"] == 0
    assert result["sparse_present_stock_days"] == 1
    assert result["invalid_grid_stock_days"] == 1


def test_catalog_counts_security_day_holes_even_when_entire_dates_are_absent(tmp_path):
    _, folder = seed(tmp_path)
    minute_day("000001", END).to_parquet(folder / "first.parquet", index=False)
    check = catalog.check(tmp_path, ["5min"], str(START), str(END))["checks"][0]
    assert check["ready"] is False
    assert check["missing_stock_days"] == 3
    assert check["first_missing_date"] == str(START)
