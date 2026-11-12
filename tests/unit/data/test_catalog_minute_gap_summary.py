from datetime import date

import pandas as pd

from traderharness.data import catalog
from traderharness.data.minute_gaps import update_minute_gaps


def test_minute_summary_keeps_absence_integrity_and_ledger_counts_separate(tmp_path, monkeypatch):
    day = date(2026, 10, 15)
    monkeypatch.setattr(catalog, "today", lambda: day)
    folder = tmp_path / "5min_clean"
    folder.mkdir()
    pd.DataFrame([dict(stock_code="000001", datetime=pd.Timestamp(day), close=10.)]).to_parquet(folder / "bars.parquet")
    import traderharness.data.minute_coverage as presence
    import traderharness.data.minute_integrity as integrity

    absent = [dict(stock_code="000002", date=str(day))]
    monkeypatch.setattr(presence, "minute_coverage", lambda *args: dict(
        anchor_available=True, expected_stock_days=73031, present_stock_days=5313,
        missing_stock_days=67718, missing_examples=absent, invalid_grid_stock_days=0))
    monkeypatch.setattr(integrity, "minute_integrity", lambda *args: dict(
        invalid_minute_stock_days=7, observed_minute_stock_days=5313))
    update_minute_gaps(tmp_path, [dict(code="000001", date=str(day), status="quality_failed")])

    row = catalog.check(tmp_path, ["5min"], str(day), str(day))["checks"][0]
    assert row["ready"] is False
    assert row["missing_stock_days"] == 67718
    assert row["invalid_minute_stock_days"] == 7
    assert row["quality_gap_stock_days"] == 1
    assert row["missing_examples"] == absent
    assert row["quality_gap_examples"][0]["stock_code"] == "000001"
    assert "67718" in row["detail"] and "7" in row["detail"] and "1" in row["detail"]
    assert "不相加" in row["detail"]
