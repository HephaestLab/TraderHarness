from datetime import date

import pandas as pd

from traderharness.data import catalog
from traderharness.data.management import DataManagement
from traderharness.data.updater import DataUpdater


def summary_rows():
    return pd.DataFrame(
        [
            dict(
                stock_code=code,
                pub_date=pd.Timestamp(day),
                stat_date=pd.Timestamp("2026-06-30"),
                parent_net_profit=100,
                total_operating_revenue=1000,
                basic_eps=1.0,
                source="eastmoney_cpd",
            )
            for code, day in [("000001", "2026-09-01"), ("600000", "2026-09-24")]
        ]
    )


def test_summary_is_separate_sparse_catalog_source_and_latest_honors_selection(tmp_path, monkeypatch):
    summary_rows().to_parquet(tmp_path / "fundamentals_summary.parquet", index=False)
    monkeypatch.setattr(catalog, "today", lambda: date(2026, 9, 24))
    monkeypatch.setattr(catalog, "latest_session", lambda: date(2026, 9, 24))
    manager = DataManagement(tmp_path, launch=False)
    item = next(row for row in manager.inventory()["datasets"] if row["id"] == "fundamentals_summary")
    assert item["label"] == "财报摘要·批量"
    assert "修订" in item["detail"]
    assert item["can_pull"] is True
    plan = manager.plan_latest(["fundamentals_summary"], ["000001"])
    assert plan["ranges"]["fundamentals_summary"]["start_date"] == "2026-09-01"
    assert plan["check"]["checks"][0]["ready"] is None
    assert "历史版本" in plan["check"]["checks"][0]["detail"]


def test_summary_updater_merges_to_own_table_without_touching_original(tmp_path):
    original = tmp_path / "fundamentals.parquet"
    pd.DataFrame({"stock_code": ["000001"], "pub_date": ["2026-08-20"], "net_profit": [700.0]}).to_parquet(
        original, index=False
    )
    original_bytes = original.read_bytes()
    pd.DataFrame({"stock_code": ["000001", "600000"], "date": pd.to_datetime(["2026-09-24"] * 2)}).to_parquet(
        tmp_path / "daily.parquet", index=False
    )
    calls = []

    class Provider:
        def fetch(self, codes, start, end):
            calls.append((codes, start, end))
            return summary_rows()

    updater = DataUpdater(tmp_path, fundamentals_summary_provider=Provider())
    assert "fundamentals_summary" in updater.DATASETS
    assert "fundamentals_summary" in updater.UPDATE_ORDER
    result = updater.update(only={"fundamentals_summary"}, since=date(2026, 9, 1), end=date(2026, 9, 24))
    assert len(calls) == 1
    assert result["fundamentals_summary"].rows_added == 2
    assert updater._watermark("fundamentals_summary") == date(2026, 9, 24)
    assert original.read_bytes() == original_bytes
