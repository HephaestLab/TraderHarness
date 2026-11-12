from datetime import date

import pandas as pd
import pytest

from traderharness.data import catalog
from traderharness.data.management import DataManagement


def rows():
    return pd.DataFrame(
        [
            dict(
                stock_code="000001",
                date=pd.Timestamp(day),
                open=10.0,
                high=10.0,
                low=10.0,
                close=10.0,
                volume=10000.0,
                amount=100000.0,
            )
            for day in ["2026-09-14", "2026-09-24"]
        ]
    )


@pytest.mark.parametrize("invalid", [None, float("nan"), -1, 10000000.0])
def test_daily_amount_is_required_finite_and_physically_consistent(tmp_path, invalid):
    frame = rows()
    frame.loc[0, "amount"] = invalid
    frame.to_parquet(tmp_path / "daily.parquet", index=False)
    check = catalog.check(tmp_path, ["daily"], "2026-09-14", "2026-09-14")["checks"][0]
    assert check["ready"] is False
    assert check["invalid_daily_rows"] == 1
    assert check["first_invalid_date"] == "2026-09-14"


def test_latest_daily_plan_rewinds_unrecorded_invalid_rows(tmp_path, monkeypatch):
    frame = rows()
    frame.loc[0, "amount"] = float("nan")
    frame.to_parquet(tmp_path / "daily.parquet", index=False)
    monkeypatch.setattr(catalog, "today", lambda: date(2026, 9, 24))
    monkeypatch.setattr(catalog, "latest_session", lambda: date(2026, 9, 24))
    result = DataManagement(tmp_path, launch=False).plan_latest(["daily"])
    assert result["ranges"]["daily"]["start_date"] == "2026-09-14"
    assert result["repair_windows"]["daily"][0]["invalid_daily_rows"] == 1


def test_daily_zero_volume_suspension_is_not_invalid(tmp_path):
    frame = rows().iloc[:1].assign(volume=0.0, amount=0.0)
    frame.to_parquet(tmp_path / "daily.parquet", index=False)
    assert catalog.check(tmp_path, ["daily"], "2026-09-14", "2026-09-14")["checks"][0]["ready"]


def test_latest_daily_plan_also_finds_entire_missing_sessions_without_ledger(tmp_path, monkeypatch):
    frame = rows()
    frame.loc[1, "date"] = pd.Timestamp("2026-09-16")
    frame.to_parquet(tmp_path / "daily.parquet", index=False)
    monkeypatch.setattr(catalog, "today", lambda: date(2026, 9, 16))
    monkeypatch.setattr(catalog, "latest_session", lambda: date(2026, 9, 16))
    result = DataManagement(tmp_path, launch=False).plan_latest(["daily"])
    assert result["ranges"]["daily"]["start_date"] == "2026-09-15"
    assert result["repair_windows"]["daily"][0]["missing_session_count"] == 1


def test_latest_daily_plan_finds_missing_security_rows_with_real_minute_anchor(tmp_path, monkeypatch):
    frame = rows()
    frame.to_parquet(tmp_path / "daily.parquet", index=False)
    folder = tmp_path / "5min_clean" / "year=2026"
    folder.mkdir(parents=True)
    pd.DataFrame([dict(stock_code="600000", datetime=pd.Timestamp("2026-09-14 09:35"))]).to_parquet(
        folder / "part.parquet", index=False
    )
    monkeypatch.setattr(catalog, "today", lambda: date(2026, 9, 24))
    monkeypatch.setattr(catalog, "latest_session", lambda: date(2026, 9, 24))
    result = DataManagement(tmp_path, launch=False).plan_latest(["daily"])
    assert result["ranges"]["daily"]["start_date"] == "2026-09-14"
    assert result["repair_windows"]["daily"][0]["missing_stock_days"] == 1
    assert result["check"]["checks"][0]["invalid_daily_rows"] == 0
