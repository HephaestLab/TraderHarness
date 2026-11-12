from datetime import date

import pandas as pd
import pytest

from traderharness.data.update_providers import BaostockFundamentalsProvider, _fetch_baostock_fundamentals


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


class Source:
    def __init__(self):
        self.calls = []

    def query_profit_data(self, code, *, year, quarter):
        self.calls.append(("profit", year, quarter))
        return Result([dict(code=code, pubDate="2026-10-28", statDate="2026-09-30", netProfit="123")]
                      if (year, quarter) == (2026, 3) else [])

    def query_growth_data(self, code, *, year, quarter):
        self.calls.append(("growth", year, quarter))
        return Result([])


def options(tmp_path, job, now=1000):
    return dict(shared_root=str(tmp_path / "shared"), resume_root=str(tmp_path / job),
                now=now, max_age_seconds=60)


def test_raw_quarter_cache_reuses_new_jobs_but_expires_and_keeps_job_snapshot(tmp_path):
    source = Source()
    args = (source, "000001", date(2026, 10, 15), date(2026, 11, 2), 0)
    first = _fetch_baostock_fundamentals(*args, query_cache=options(tmp_path, "a"))
    assert len(source.calls) == 14
    second = _fetch_baostock_fundamentals(*args, query_cache=options(tmp_path, "b", 1030))
    assert len(source.calls) == 14
    assert first.equals(second)
    assert second.attrs["query_receipt"]["cache"]["reused_queries"] == 14
    _fetch_baostock_fundamentals(*args, query_cache=options(tmp_path, "c", 1100))
    assert len(source.calls) == 28
    _fetch_baostock_fundamentals(*args, query_cache=options(tmp_path, "a", 2000))
    assert len(source.calls) == 28


def test_warm_fundamentals_provider_does_not_open_worker_or_socket(tmp_path, monkeypatch):
    source = Source()
    first = BaostockFundamentalsProvider(max_attempts=1)

    def fake_once(codes, start, end):
        return [_fetch_baostock_fundamentals(source, code, start, end, 0, query_cache=first._query_cache)
                for code in codes], []

    monkeypatch.setattr(first, "_fetch_once", fake_once)
    args = (["000001"], date(2026, 10, 15), date(2026, 11, 2))
    initial = first.fetch(*args, checkpoint_root=tmp_path, resume_key="a")
    assert len(source.calls) == 14
    second = BaostockFundamentalsProvider(max_attempts=1)
    monkeypatch.setattr(second, "_fetch_once", lambda *a: pytest.fail("warm cache opened network worker"))
    warm = second.fetch(*args, checkpoint_root=tmp_path, resume_key="b")
    assert warm.equals(initial)
    receipt = warm.attrs["query_receipt"]
    assert receipt["field_quality"]["missing_by_field"]["revenue"] == 1
    assert receipt["field_quality"]["complete"] is False
    assert receipt["complete"] is True


def test_batch_callback_commits_success_before_later_failure(tmp_path):
    from traderharness.data.batch_checkpoints import collect_batches

    class Provider:
        calls = 0

        def fetch(self, codes, start, end):
            self.calls += 1
            if self.calls == 2:
                raise RuntimeError("quota")
            return pd.DataFrame(dict(stock_code=codes, pub_date=[start] * len(codes)))

    committed = []
    codes = [f"{i:06d}" for i in range(26)]
    with pytest.raises(RuntimeError, match="quota"):
        collect_batches(tmp_path, "fundamentals", dict(id="a"), Provider(), codes,
                        date(2026, 1, 1), date(2026, 1, 2), checkpoint=lambda: None,
                        progress=lambda **kw: None, validate=lambda *a: None,
                        on_batch=lambda frame, batch: committed.extend(batch))
    assert committed == codes[:25]


def test_untrusted_or_nonfinite_financial_values_are_rejected():
    from traderharness.data.update_providers import parse_baostock_fundamentals

    with pytest.raises(ValueError, match="finite"):
        parse_baostock_fundamentals("000001", [dict(pubDate="2026-10-28", statDate="2026-09-30",
                                                    netProfit="inf")], [])


def test_bad_raw_response_never_becomes_a_reusable_financial_checkpoint(tmp_path):
    from traderharness.data.financial_checkpoints import FinancialQueryCache

    cache = FinancialQueryCache(options(tmp_path, "a"))
    key = ["profit", "000001", 2026, 3]
    with pytest.raises(ValueError, match="finite"):
        cache.query(key, lambda: [dict(code="sz.000001", statDate="2026-09-30", pubDate="2026-10-28",
                                      netProfit="inf")])
    assert not list((tmp_path / "shared").glob("*.json"))
    assert list((tmp_path / "shared" / "raw").glob("*.json"))
    with pytest.raises(ValueError, match="security"):
        cache.query(key, lambda: [dict(code="sh.600519", statDate="2026-09-30", pubDate="2026-10-28")])


def test_force_refresh_requeries_even_a_fresh_cross_job_cache(tmp_path):
    source = Source()
    args = (source, "000001", date(2026, 10, 15), date(2026, 11, 2), 0)
    _fetch_baostock_fundamentals(*args, query_cache=options(tmp_path, "a"))
    _fetch_baostock_fundamentals(*args, query_cache={**options(tmp_path, "b"), "force_refresh": True})
    assert len(source.calls) == 28


def test_recent_cache_before_new_requested_end_is_refreshed(tmp_path):
    from traderharness.data.financial_checkpoints import FinancialQueryCache

    calls = []

    def fetch():
        calls.append(1)
        return []

    key = ["profit", "000001", 2026, 3]
    FinancialQueryCache(options(tmp_path, "a", 1000)).query(key, fetch)
    FinancialQueryCache({**options(tmp_path, "b", 1030), "min_observed_at": 1020}).query(key, fetch)
    assert len(calls) == 2


def test_batch_checkpoint_hash_detects_parseable_changed_parquet(tmp_path):
    from traderharness.data.batch_checkpoints import collect_batches

    class Provider:
        calls = 0

        def fetch(self, codes, start, end):
            self.calls += 1
            return pd.DataFrame(dict(stock_code=codes, pub_date=[start], revenue=[100]))

    provider = Provider()
    args = (tmp_path, "fundamentals", dict(id="a"), provider, ["000001"], date(2026, 1, 1), date(2026, 1, 2))
    kwargs = dict(checkpoint=lambda: None, progress=lambda **kw: None, validate=lambda *a: None)
    collect_batches(*args, **kwargs)
    path = next(tmp_path.rglob("*.parquet"))
    altered = pd.read_parquet(path)
    altered["revenue"] = 999
    altered.to_parquet(path)
    result = collect_batches(*args, **kwargs)
    assert provider.calls == 2
    assert result.revenue.tolist() == [100]
