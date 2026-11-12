from datetime import date

import pandas as pd
import pytest

from traderharness.data.management import DataManagement


def bars(days):
    return pd.DataFrame(
        [
            {
                "date": pd.Timestamp(day),
                "stock_code": "000001",
                "open": 10.0,
                "high": 11.0,
                "low": 9.0,
                "close": 10.0,
                "volume": 100.0,
                "amount": 1000.0,
            }
            for day in days
        ]
    )


def test_inventory_and_check_find_internal_holes_without_claiming_daily_disclosures(tmp_path):
    bars(["2026-09-07", "2026-09-09"]).to_parquet(tmp_path / "daily.parquet")
    pd.DataFrame({"pub_date": ["2026-08-20"], "stock_code": ["000001"]}).to_parquet(tmp_path / "fundamentals.parquet")
    manager = DataManagement(tmp_path)
    inventory = manager.inventory()
    daily = next(row for row in inventory["datasets"] if row["id"] == "daily")
    assert daily["first_date"] == "2026-09-07"
    assert daily["last_date"] == "2026-09-09"
    assert daily["rows"] == 2
    result = manager.check(["daily", "fundamentals"], "2026-09-07", "2026-09-09")
    assert result["checks"][0]["missing_dates"] == ["2026-09-08"]
    assert result["checks"][1]["coverage"] == "disclosure"


def test_selected_update_is_idempotent_and_does_not_touch_other_files(tmp_path):
    bars(["2026-09-07"]).to_parquet(tmp_path / "daily.parquet")
    untouched = tmp_path / "valuation.parquet"
    untouched.write_bytes(b"unchanged")

    class Provider:
        def fetch(self, codes, start, end):
            assert codes == ["000001"]
            assert (start, end) == (date(2026, 9, 8), date(2026, 9, 8))
            return bars(["2026-09-08"])

    manager = DataManagement(tmp_path, launch=False)
    job = manager.create(["daily"], "2026-09-08", "2026-09-08", request_id="test-request")
    assert manager.create(["daily"], "2026-09-08", "2026-09-08", request_id="test-request")["id"] == job["id"]
    with pytest.raises(ValueError, match="request_id"):
        manager.create(["daily"], "2026-09-09", "2026-09-09", request_id="test-request")
    manager.run(job["id"], providers={"daily": Provider()})
    assert manager.get(job["id"])["status"] == "completed"
    assert len(pd.read_parquet(tmp_path / "daily.parquet")) == 2
    assert untouched.read_bytes() == b"unchanged"


def test_partial_failure_can_retry_failed_source_and_cancel_without_writing(tmp_path):
    class Good:
        def fetch(self, start, end):
            return bars(["2026-09-08"]).drop(columns=["stock_code"])

    class Bad:
        def fetch(self, start, end):
            raise RuntimeError("upstream temporarily unavailable")

    manager = DataManagement(tmp_path, launch=False)
    job = manager.create(["benchmark", "news"], "2026-09-08", "2026-09-08")
    manager.run(job["id"], providers={"benchmark": Good(), "news": Bad()})
    assert manager.get(job["id"])["status"] == "partial"
    retry = manager.retry(job["id"])
    assert retry["datasets"] == ["news"]
    manager.cancel(retry["id"])
    manager.run(retry["id"], providers={"news": Bad()})
    assert manager.get(retry["id"])["status"] == "cancelled"
    assert not (tmp_path / "news_cls.parquet").exists()


def test_empty_price_response_cannot_be_a_success(tmp_path):
    class Empty:
        def fetch(self, start, end):
            return pd.DataFrame()

    manager = DataManagement(tmp_path, launch=False)
    job = manager.create(["benchmark"], "2026-09-08", "2026-09-08")
    manager.run(job["id"], providers={"benchmark": Empty()})
    assert manager.get(job["id"])["status"] == "failed"
    assert not (tmp_path / "index_300.parquet").exists()


@pytest.mark.parametrize("problem", ["infinite_price", "wrong_code"])
def test_bad_provider_payload_cannot_replace_existing_prices(tmp_path, problem):
    old = tmp_path / "daily.parquet"
    bars(["2026-09-07"]).to_parquet(old)
    before = old.read_bytes()

    class Invalid:
        def fetch(self, codes, start, end):
            frame = bars(["2026-09-08"])
            frame.loc[0, "close" if problem == "infinite_price" else "stock_code"] = (
                float("inf") if problem == "infinite_price" else "600000"
            )
            return frame

    manager = DataManagement(tmp_path, launch=False)
    job = manager.create(["daily"], "2026-09-08", "2026-09-08", codes=["000001"])
    manager.run(job["id"], providers={"daily": Invalid()})
    assert manager.get(job["id"])["status"] == "failed"
    assert old.read_bytes() == before


def test_dividend_ex_date_can_be_in_requested_range_after_earlier_announcement(tmp_path):
    class Dividend:
        def fetch(self, codes, start, end):
            return pd.DataFrame(
                [{"stock_code": "000001", "ann_date": "2026-08-01", "ex_date": "2026-09-08",
                  "record_date": "2026-09-07", "cash_dividend": 1.0, "bonus_shares": 0.0,
                  "transfer_shares": 0.0, "progress": "实施"}]
            )

    manager = DataManagement(tmp_path, launch=False)
    job = manager.create(["dividends"], "2026-09-08", "2026-09-08", codes=["000001"])
    manager.run(job["id"], providers={"dividends": Dividend()})
    result = manager.get(job["id"])
    assert result["status"] == "completed"
    assert result["results"]["dividends"]["check"]["rows_in_range"] == 1


def test_null_date_and_invalid_price_never_report_coverage(tmp_path):
    frame = bars(["2026-09-08"])
    frame.loc[0, "date"] = pd.NaT
    frame.to_parquet(tmp_path / "daily.parquet")
    assert DataManagement(tmp_path).inventory()["datasets"][0]["status"] == "unreadable"
    frame = bars(["2026-09-08"])
    frame.loc[0, "close"] = float("inf")
    frame.to_parquet(tmp_path / "daily.parquet")
    assert DataManagement(tmp_path).check(["daily"], "2026-09-08", "2026-09-08")["checks"][0]["ready"] is False


def test_missing_sparse_source_with_empty_response_is_not_completed(tmp_path):
    class Empty:
        def fetch(self, start, end):
            return pd.DataFrame()

    manager = DataManagement(tmp_path, launch=False)
    job = manager.create(["news"], "2026-09-08", "2026-09-08")
    manager.run(job["id"], providers={"news": Empty()})
    assert manager.get(job["id"])["status"] == "failed"


def test_cancel_during_fetch_does_not_merge_returned_data(tmp_path):
    manager = DataManagement(tmp_path, launch=False)
    job = manager.create(["benchmark"], "2026-09-08", "2026-09-08")

    class Slow:
        def fetch(self, start, end):
            manager.cancel(job["id"])
            return bars(["2026-09-08"]).drop(columns="stock_code")

    manager.run(job["id"], providers={"benchmark": Slow()})
    assert manager.get(job["id"])["status"] == "cancelled"
    assert not (tmp_path / "index_300.parquet").exists()


def test_worker_ownership_distinguishes_slow_fetch_from_process_interruption(tmp_path):
    from traderharness.data.management import lease, write

    manager = DataManagement(tmp_path, launch=False)
    job = manager.create(["benchmark"], "2026-09-08", "2026-09-08")
    path = manager.jobs / f"{job['id']}.json"
    write(path, {**job, "status": "running", "updated_at": 1})
    with lease(path.with_suffix(".lock")):
        assert DataManagement(tmp_path).get(job["id"])["status"] == "running"
    assert DataManagement(tmp_path).get(job["id"])["status"] == "interrupted"
    assert manager.retry(job["id"])["datasets"] == ["benchmark"]


def test_partition_inventory_ignores_staging_and_backup_files(tmp_path):
    for directory in ["5min_clean/year=2026", "5min_clean/.year=2026-backup"]:
        target = tmp_path / directory
        target.mkdir(parents=True)
        bars(["2026-09-08"]).rename(columns={"date": "datetime"}).to_parquet(target / "part.parquet")
    manager = DataManagement(tmp_path)
    minute = next(x for x in manager.inventory()["datasets"] if x["id"] == "5min")
    assert minute["rows"] == 1 and minute["file_count"] == 1


def test_latest_plan_uses_source_dates_and_never_requests_unfinished_market_day(tmp_path, monkeypatch):
    from datetime import datetime

    from traderharness.core.paper_execution import MARKET_TIMEZONE
    from traderharness.data import catalog

    monkeypatch.setattr(catalog, "market_now", lambda: datetime(2026, 9, 14, 10, tzinfo=MARKET_TIMEZONE))
    bars(["2026-09-09"]).to_parquet(tmp_path / "daily.parquet")
    bars(["2026-09-10"]).drop(columns="stock_code").to_parquet(tmp_path / "index_300.parquet")
    pd.DataFrame({"display_time": ["2026-09-08"], "ctime": [1]}).to_parquet(tmp_path / "news_cls.parquet")
    manager = DataManagement(tmp_path, launch=False)
    plan = manager.plan_latest(["daily", "benchmark", "news"])
    assert plan["ranges"]["daily"] == {"start_date": "2026-09-09", "end_date": "2026-09-11"}
    assert plan["ranges"]["benchmark"] == {"start_date": "2026-09-10", "end_date": "2026-09-11"}
    assert plan["ranges"]["news"]["end_date"] == "2026-09-14"
    assert "business_segments" not in manager.plan_latest()["datasets"]
    assert catalog.latest_session() == date(2026, 9, 11)
    monkeypatch.setattr(catalog, "market_now", lambda: datetime(2026, 9, 14, 16, tzinfo=MARKET_TIMEZONE))
    assert catalog.latest_session() == date(2026, 9, 14)


def test_latest_plan_respects_lagging_selected_security(tmp_path):
    recent = bars(["2026-09-11"]).assign(stock_code="000001")
    lagging = bars(["2026-09-07"]).assign(stock_code="000002")
    pd.concat([recent, lagging]).to_parquet(tmp_path / "daily.parquet")
    plan = DataManagement(tmp_path).plan_latest(["daily"], codes=["000002"])
    assert plan["ranges"]["daily"]["start_date"] == "2026-09-07"


def test_ranges_are_persisted_and_retry_preserves_only_unfinished_source_range(tmp_path):
    manager = DataManagement(tmp_path, launch=False)
    ranges = {
        "benchmark": {"start_date": "2026-09-08", "end_date": "2026-09-08"},
        "news": {"start_date": "2026-09-09", "end_date": "2026-09-10"},
    }

    class Good:
        def fetch(self, start, end):
            assert start == end == date(2026, 9, 8)
            return bars(["2026-09-08"]).drop(columns="stock_code")

    class Bad:
        def fetch(self, start, end):
            assert (start, end) == (date(2026, 9, 9), date(2026, 9, 10))
            raise RuntimeError("upstream unavailable")

    job = manager.create(["benchmark", "news"], "2026-09-08", "2026-09-10", ranges=ranges)
    manager.run(job["id"], providers={"benchmark": Good(), "news": Bad()})
    assert manager.get(job["id"])["status"] == "partial"
    retry = manager.retry(job["id"])
    assert retry["ranges"] == {"news": ranges["news"]}
    with pytest.raises(ValueError, match="区间"):
        manager.create(["benchmark"], "2026-09-08", "2026-09-08", ranges={"news": ranges["news"]})
