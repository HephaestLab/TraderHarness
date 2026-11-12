import pandas as pd

from traderharness.data.management import DataManagement


class BulkDividends:
    supports_bulk_disclosures = True

    def __init__(self, *, rejected=False, empty=False):
        self.calls, self.rejected, self.empty = [], rejected, empty

    def fetch(self, codes, start, end, **kwargs):
        self.calls.append((codes, kwargs))
        frame = pd.DataFrame() if self.empty else pd.DataFrame([dict(
            stock_code="000001", ann_date=pd.Timestamp(start), ex_date=pd.Timestamp(end),
            record_date=pd.Timestamp(end) - pd.Timedelta(days=1), cash_dividend=2.49,
            bonus_shares=0., transfer_shares=0., progress="实施",
        )])
        frame.attrs["query_receipt"] = dict(
            version=1, dataset="dividends", complete=True, source_scope="current_implemented_dividend_index",
            start_date=str(start), end_date=str(end), quality_complete=not self.rejected,
            rejected_records=[dict(stock_code="000002", reason="ambiguous ratio")] if self.rejected else [],
            limitation="当前实施方案索引，不包含被覆盖的历史修订版本。",
        )
        return frame


def test_all_market_dividends_use_one_bulk_query_and_preserve_scope_receipt(tmp_path):
    provider = BulkDividends()
    manager = DataManagement(tmp_path, launch=False)
    job = manager.create(["dividends"], "2026-09-01", "2026-09-28")
    manager.run(job["id"], providers={"dividends": provider})
    outcome = manager.get(job["id"])["results"]["dividends"]
    assert outcome["status"] == "completed", outcome
    assert len(provider.calls) == 1 and provider.calls[0][0] == []
    assert outcome["query_receipt"]["source_scope"] == "current_implemented_dividend_index"
    assert "历史修订" in outcome["detail"]


def test_rejected_dividends_save_valid_records_but_remain_incomplete(tmp_path):
    provider = BulkDividends(rejected=True)
    manager = DataManagement(tmp_path, launch=False)
    job = manager.create(["dividends"], "2026-09-01", "2026-09-28")
    manager.run(job["id"], providers={"dividends": provider})
    outcome = manager.get(job["id"])["results"]["dividends"]
    assert outcome["status"] == "incomplete", outcome
    assert outcome["failed_shards"] == 1
    assert outcome["missing_shards"][0]["code"] == "000002"
    assert len(pd.read_parquet(tmp_path / "dividends.parquet")) == 1


def test_empty_dividend_query_with_rejections_cannot_claim_completed(tmp_path):
    provider = BulkDividends(rejected=True, empty=True)
    manager = DataManagement(tmp_path, launch=False)
    job = manager.create(["dividends"], "2026-09-01", "2026-09-28")
    manager.run(job["id"], providers={"dividends": provider})
    assert manager.get(job["id"])["results"]["dividends"]["status"] == "incomplete"
