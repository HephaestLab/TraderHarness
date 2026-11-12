import json
import runpy
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event, Lock

import pandas as pd
import pytest

from tests.unit.data.test_management import bars
from traderharness.data.management import DataManagement


def test_independent_sources_fetch_together_and_preserve_all_results_and_metadata(tmp_path):
    overlap = Barrier(3, timeout=3)
    (tmp_path / "metadata.json").write_text(
        json.dumps({"watermarks": {"daily": "old", "news": "old", "announcements": "old"}, "keep": 42})
    )

    class Daily:
        def fetch(self, codes, start, end):
            overlap.wait()
            return bars(["2026-09-08"])

    class News:
        def fetch(self, start, end):
            overlap.wait()
            return pd.DataFrame([{"id": "news", "display_time": pd.Timestamp(start), "ctime": 1}])

    class Announcements:
        def fetch(self, start, end):
            overlap.wait()
            return pd.DataFrame([{"stock_code": "000001", "announcement_time": pd.Timestamp(start), "title": "公告"}])

    manager = DataManagement(tmp_path, launch=False)
    job = manager.create(["daily", "news", "announcements"], "2026-09-08", "2026-09-08", codes=["000001"])
    manager.run(job["id"], providers={"daily": Daily(), "news": News(), "announcements": Announcements()})
    done = manager.get(job["id"])
    assert done["status"] == "completed", done["results"]
    assert set(done["results"]) == {"daily", "news", "announcements"}
    assert all(x["status"] == "completed" for x in done["sources"].values())
    assert (tmp_path / "daily.parquet").is_file()
    assert (tmp_path / "news_cls.parquet").is_file()
    assert (tmp_path / "announcements.parquet").is_file()
    metadata = json.loads((tmp_path / "metadata.json").read_text())
    assert metadata["watermarks"] == {} and metadata["keep"] == 42


def test_same_supplier_does_not_overlap_and_minutes_wait_for_written_daily(tmp_path, monkeypatch):
    manager = DataManagement(tmp_path, launch=False)
    entered = []
    running = set()
    mutex = Lock()
    daily_done = Event()

    def update(updater, name, job, checkpoint, progress, **kwargs):
        with mutex:
            if name in {"daily", "benchmark", "valuation"}:
                assert not running.intersection({"daily", "benchmark", "valuation"})
            if name == "5min":
                assert daily_done.is_set()
            running.add(name)
            entered.append(name)
        time.sleep(0.03)
        with mutex:
            running.remove(name)
            if name == "daily":
                daily_done.set()
        return {"status": "completed"}

    monkeypatch.setattr(manager, "_update_one", update)
    job = manager.create(["5min", "valuation", "benchmark", "daily"], "2026-09-08", "2026-09-08")
    manager.run(job["id"], providers={})
    assert manager.get(job["id"])["status"] == "completed"
    assert entered.index("daily") < entered.index("5min")


def test_valuation_coverage_detects_security_gaps_after_date_coverage_passes(tmp_path):
    pd.concat([bars(["2026-09-08"]), bars(["2026-09-08"]).assign(stock_code="000002")]).to_parquet(
        tmp_path / "daily.parquet"
    )
    pd.DataFrame([{"date": pd.Timestamp("2026-09-08"), "stock_code": "000001", "pe": 10}]).to_parquet(
        tmp_path / "valuation.parquet"
    )
    result = DataManagement(tmp_path).check(["valuation"], "2026-09-08", "2026-09-08")["checks"][0]
    assert result["coverage"] == "gaps", result
    assert result["missing_stock_days"] == 1
    assert result["missing_examples"] == [{"date": "2026-09-08", "stock_code": "000002"}]


def test_bulk_disclosures_do_not_wait_for_unrelated_historical_daily_discovery(tmp_path, monkeypatch):
    overlap = Barrier(2, timeout=2)
    manager = DataManagement(tmp_path, launch=False)

    class Dividends:
        supports_bulk_disclosures = True

    def update(updater, name, job, checkpoint, progress, **kwargs):
        overlap.wait()
        return {"status": "completed"}

    monkeypatch.setattr(manager, "_update_one", update)
    job = manager.create(["daily", "dividends"], "2026-09-08", "2026-09-08")
    manager.run(job["id"], providers={"dividends": Dividends()})
    assert manager.get(job["id"])["status"] == "completed"


def test_internally_governed_minute_pipeline_does_not_reserve_all_eastmoney_endpoints(tmp_path, monkeypatch):
    from traderharness.data.minute_pipeline import MinutePipeline

    overlap = Barrier(2, timeout=2)
    manager = DataManagement(tmp_path, launch=False)

    def update(updater, name, job, checkpoint, progress, **kwargs):
        overlap.wait()
        return {"status": "completed"}

    monkeypatch.setattr(manager, "_update_one", update)
    job = manager.create(["5min", "fundamentals_summary"], "2026-09-08", "2026-09-08")
    manager.run(job["id"], providers={"5min": MinutePipeline(tmp_path, providers={})})
    assert manager.get(job["id"])["status"] == "completed"


def test_multi_supplier_provider_uses_its_request_governor_without_reserving_baostock(tmp_path, monkeypatch):
    from traderharness.data.parallel import GuardedProvider

    overlap = Barrier(2, timeout=2)
    manager = DataManagement(tmp_path, launch=False)

    class Benchmark:
        manages_shared_requests = True
        supplier_label = "腾讯指数 / BaoStock"

        def fetch(self):
            overlap.wait()

    class Fundamentals:
        def fetch(self):
            overlap.wait()

    def update(updater, name, job, checkpoint, progress, **kwargs):
        provider = updater.providers[name]
        if name == "benchmark":
            assert not isinstance(provider, GuardedProvider)
        provider.fetch()
        return {"status": "completed"}

    monkeypatch.setattr(manager, "_update_one", update)
    job = manager.create(["benchmark", "fundamentals"], "2026-09-08", "2026-09-08", codes=["000001"])
    manager.run(job["id"], providers={"benchmark": Benchmark(), "fundamentals": Fundamentals()})
    done = manager.get(job["id"])
    assert done["status"] == "completed", done["results"]
    assert done["sources"]["benchmark"]["supplier"] == Benchmark.supplier_label


def test_minute_fallback_waits_for_shared_baostock_lane_and_can_cancel():
    from traderharness.data.management import CancelledError
    from traderharness.data.parallel import GuardedProvider, SupplierLanes

    lanes = SupplierLanes()
    entered, waiting, release, cancel = Event(), Event(), Event(), Event()

    class Busy:
        def fetch(self):
            entered.set()
            assert release.wait(3)

    class Fallback:
        def fetch(self):
            raise AssertionError("A cancelled waiter must never hit the supplier")

    def checkpoint():
        if cancel.is_set():
            raise CancelledError()

    def progress(**values):
        if values.get("phase") == "waiting_provider":
            waiting.set()

    with ThreadPoolExecutor(2) as pool:
        busy = pool.submit(GuardedProvider(Busy(), "BaoStock", lanes, lambda: None, lambda **kw: None).fetch)
        assert entered.wait(3)
        fallback = pool.submit(GuardedProvider(Fallback(), "BaoStock", lanes, checkpoint, progress).fetch)
        try:
            assert waiting.wait(3)
            cancel.set()
            import pytest

            with pytest.raises(CancelledError):
                fallback.result(timeout=3)
        finally:
            release.set()
        busy.result(timeout=3)


def test_cancel_does_not_launch_queued_same_supplier_or_merge_inflight_response(tmp_path):
    manager = DataManagement(tmp_path, launch=False)
    job = manager.create(["daily", "benchmark"], "2026-09-08", "2026-09-08", codes=["000001"])

    class Daily:
        def fetch(self, *args):
            manager.cancel(job["id"])
            return bars(["2026-09-08"])

    class Benchmark:
        def fetch(self, *args):
            raise AssertionError("queued supplier request must not start after cancellation")

    manager.run(job["id"], providers={"daily": Daily(), "benchmark": Benchmark()})
    done = manager.get(job["id"])
    assert done["status"] == "cancelled"
    assert done["sources"]["benchmark"]["status"] == "cancelled"
    assert not (tmp_path / "daily.parquet").exists()
    assert "benchmark" not in done["results"]


@pytest.mark.parametrize("cli_module", [False, True])
def test_cancel_stops_active_queued_and_dependency_sources_without_failure(tmp_path, monkeypatch, cli_module):
    import traderharness.data.management as management

    manager_type = (
        runpy.run_path(management.__file__, run_name="test_management_cli")["DataManagement"]
        if cli_module
        else DataManagement
    )
    manager = manager_type(tmp_path, launch=False)
    job = manager.create(["daily", "benchmark", "valuation", "5min"], "2026-09-08", "2026-09-08")
    entered = []

    def update(updater, name, job, checkpoint, progress, **kwargs):
        entered.append(name)
        assert name == "daily", "no queued source may start after cancellation"
        progress(suppliers={"test": {"status": "fetching", "active_shard": "000001"}})
        manager.cancel(job["id"])
        checkpoint()

    monkeypatch.setattr(manager, "_update_one", update)
    manager.run(job["id"], providers={})
    done = manager.get(job["id"])
    assert done["status"] == "cancelled"
    assert entered == ["daily"]
    assert done["active_datasets"] == []
    for state in done["sources"].values():
        assert state["status"] == "cancelled", done
        assert state["phase"] == "stopped"
        assert not state.get("waiting_for")
        assert state.get("finished_at")
    assert done["results"]["daily"] == {"status": "cancelled"}
    assert done["sources"]["daily"]["suppliers"]["test"]["status"] == "cancelled"


def test_cancel_keeps_a_previously_completed_source(tmp_path, monkeypatch):
    manager = DataManagement(tmp_path, launch=False)
    job = manager.create(["daily", "benchmark"], "2026-09-08", "2026-09-08", codes=["000001"])

    def update(updater, name, job, checkpoint, progress, **kwargs):
        if name == "daily":
            return {"status": "completed", "rows_added": 48}
        manager.cancel(job["id"])
        checkpoint()

    monkeypatch.setattr(manager, "_update_one", update)
    manager.run(job["id"], providers={})
    done = manager.get(job["id"])
    assert done["status"] == "cancelled"
    assert done["sources"]["daily"]["status"] == "completed"
    assert done["results"]["daily"] == {"status": "completed", "rows_added": 48}
    assert done["results"]["benchmark"] == {"status": "cancelled"}
