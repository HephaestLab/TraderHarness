from datetime import date

import pytest

from traderharness.data.update_providers import _fetch_baostock_fundamentals


class Result:
    error_code = "0"
    error_msg = ""

    def __init__(self, records):
        self.fields = list(records[0]) if records else []
        self.records = iter(records)

    def next(self):
        self.current = next(self.records, None)
        return self.current is not None

    def get_row_data(self):
        return [self.current[key] for key in self.fields]


class LateReportSource:
    def __init__(self):
        self.calls = []
        self.fail_growth = False

    def query_profit_data(self, code, *, year, quarter):
        self.calls.append(("profit", year, quarter))
        return Result(
            [{"pubDate": "2026-09-24", "statDate": "2026-06-30", "netProfit": "123"}]
            if (year, quarter) == (2026, 2)
            else []
        )

    def query_growth_data(self, code, *, year, quarter):
        self.calls.append(("growth", year, quarter))
        if self.fail_growth and (year, quarter) == (2026, 2):
            raise RuntimeError("interrupted growth request")
        return Result([])


def test_late_fundamental_publication_is_not_skipped_outside_customary_months():
    source = LateReportSource()
    frame = _fetch_baostock_fundamentals(source, "000001", date(2026, 9, 24), date(2026, 9, 24), 0)
    assert len(frame) == 1
    assert frame.iloc[0].pub_date == "2026-09-24"
    assert ("profit", 2026, 2) in source.calls
    assert all((year, quarter) <= (2026, 2) for _, year, quarter in source.calls)


def test_quarter_queries_resume_independently_but_new_namespace_refreshes(tmp_path):
    source = LateReportSource()
    source.fail_growth = True
    args = (source, "000001", date(2026, 9, 24), date(2026, 9, 24), 0)
    with pytest.raises(RuntimeError, match="interrupted"):
        _fetch_baostock_fundamentals(*args, query_cache=tmp_path / "job-a")
    before = list(source.calls)
    source.fail_growth = False
    frame = _fetch_baostock_fundamentals(*args, query_cache=tmp_path / "job-a")
    assert len(frame) == 1
    assert source.calls[len(before) :] == [("growth", 2026, 2)]
    _fetch_baostock_fundamentals(*args, query_cache=tmp_path / "job-b")
    assert source.calls.count(("profit", 2026, 2)) == 2


@pytest.mark.parametrize("dataset", ["fundamentals", "dividends"])
def test_empty_successful_sparse_query_is_complete_work_not_complete_content(tmp_path, dataset):
    import pandas as pd

    from traderharness.data.management import DataManagement

    class Provider:
        supports_query_checkpoints = True

        def fetch(self, codes, start, end, **kwargs):
            assert kwargs["checkpoint_root"] == tmp_path
            return pd.DataFrame()

    manager = DataManagement(tmp_path, launch=False)
    job = manager.create([dataset], "2026-09-24", "2026-09-24", codes=["000001"])
    manager.run(job["id"], providers={dataset: Provider()})
    result = manager.get(job["id"])["results"][dataset]
    assert result["status"] == "completed"
    assert result["query_receipt"]["complete"] is True
    assert result["query_receipt"]["source_scope"] == "selected_securities_report_periods"
    assert "不证明全部披露" in result["detail"]
