from datetime import date, timedelta

import pandas as pd

from traderharness.data import catalog

DAY = date(2026, 11, 4)


def test_legacy_business_future_and_unnamed_rows_do_not_look_available(tmp_path, monkeypatch):
    monkeypatch.setattr(catalog, "today", lambda: DAY)
    monkeypatch.setattr(catalog, "latest_session", lambda: DAY)
    pd.DataFrame([dict(stock_code="000001", pub_date=date(2027, 4, 30),
                       report_date=date(2027, 3, 31), segment_name=None,
                       revenue=None, revenue_pct=None)]).to_parquet(tmp_path / "business_segments.parquet")
    row = next(item for item in catalog.inventory(tmp_path)["datasets"] if item["id"] == "business_segments")
    assert row["status"] == "unreadable"
    assert row["invalid_disclosure_rows"] == row["future_report_rows"] == row["unnamed_segment_rows"] == 1
    assert row["field_quality"]["missing_by_field"]["revenue"] == 1


def test_observed_business_snapshot_next_day_availability_is_valid(tmp_path, monkeypatch):
    monkeypatch.setattr(catalog, "today", lambda: DAY)
    monkeypatch.setattr(catalog, "latest_session", lambda: DAY)
    pd.DataFrame([dict(stock_code="000001", pub_date=DAY + timedelta(days=1), observed_on=DAY,
                       report_date=date(2026, 6, 30), segment_name="retail", revenue=100.,
                       revenue_pct=50.)]).to_parquet(tmp_path / "business_segments_v2.parquet")
    row = next(item for item in catalog.inventory(tmp_path)["datasets"] if item["id"] == "business_snapshot")
    assert row["status"] == "available"
    assert row["invalid_disclosure_rows"] == 0
    assert row["field_quality"]["complete"] is True


def test_fundamental_scope_reports_absent_source_field_without_claiming_complete_history(tmp_path, monkeypatch):
    monkeypatch.setattr(catalog, "today", lambda: DAY)
    pd.DataFrame([dict(stock_code="000001", pub_date=DAY, stat_date=date(2026, 9, 30),
                       net_profit=100., revenue=None)]).to_parquet(tmp_path / "fundamentals.parquet")
    row = catalog.check(tmp_path, ["fundamentals"], str(DAY), str(DAY))["checks"][0]
    assert row["ready"] is None
    assert row["field_quality"]["complete"] is False
    assert row["field_quality"]["missing_by_field"]["revenue"] == 1
    assert row["field_quality"]["missing_by_field"]["net_profit"] == 0
