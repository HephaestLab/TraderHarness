import pandas as pd

from traderharness.data.management import DataManagement


class BulkSummary:
    supports_bulk_disclosures = True

    def __init__(self, *, complete=True, empty=False):
        self.calls, self.complete, self.empty = [], complete, empty

    def fetch(self, codes, start, end, **kwargs):
        self.calls.append((codes, start, end, kwargs))
        frame = pd.DataFrame() if self.empty else pd.DataFrame([dict(
            stock_code="000001", pub_date=pd.Timestamp(start), stat_date=pd.Timestamp("2026-06-30"),
            parent_net_profit=100.0, total_operating_revenue=500.0, source="eastmoney_cpd",
        )])
        frame.attrs["query_receipt"] = dict(
            version=1, dataset="fundamentals_summary", complete=self.complete,
            source_scope="current_financial_summary_index", start_date=str(start), end_date=str(end),
            limitation="当前摘要索引，不含被覆盖的旧版本。",
        )
        return frame


def test_summary_is_one_bulk_query_without_replacing_standard_fundamentals(tmp_path):
    old = tmp_path / "fundamentals.parquet"
    old.write_bytes(b"original financial data")
    provider = BulkSummary()
    manager = DataManagement(tmp_path, launch=False)
    job = manager.create(["fundamentals_summary"], "2026-09-08", "2026-09-09", codes=["000001"])
    manager.run(job["id"], providers={"fundamentals_summary": provider})
    result = manager.get(job["id"])
    assert result["status"] == "completed", result
    assert len(provider.calls) == 1
    assert provider.calls[0][0] == ["000001"]
    assert provider.calls[0][3]["resume_key"] == job["id"]
    assert result["results"]["fundamentals_summary"]["query_receipt"]["complete"]
    assert "旧版本" in result["results"]["fundamentals_summary"]["detail"]
    assert old.read_bytes() == b"original financial data"
    assert len(pd.read_parquet(tmp_path / "fundamentals_summary.parquet")) == 1


def test_incomplete_summary_query_does_not_commit(tmp_path):
    provider = BulkSummary(complete=False)
    manager = DataManagement(tmp_path, launch=False)
    job = manager.create(["fundamentals_summary"], "2026-09-08", "2026-09-09")
    manager.run(job["id"], providers={"fundamentals_summary": provider})
    result = manager.get(job["id"])
    assert result["status"] == "failed", result
    assert not (tmp_path / "fundamentals_summary.parquet").exists()


def test_successful_empty_summary_is_a_completed_query_not_complete_history(tmp_path):
    provider = BulkSummary(empty=True)
    manager = DataManagement(tmp_path, launch=False)
    job = manager.create(["fundamentals_summary"], "2026-09-08", "2026-09-09")
    manager.run(job["id"], providers={"fundamentals_summary": provider})
    result = manager.get(job["id"])
    assert result["status"] == "completed", result
    outcome = result["results"]["fundamentals_summary"]
    assert outcome["rows_received"] == 0
    assert "旧版本" in outcome["detail"]
    assert outcome["check"]["ready"] is not True
    assert provider.calls[0][0] == []
