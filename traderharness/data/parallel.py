"""Bounded source scheduling, shared supplier lanes and serial canonical commits."""

import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import contextmanager
from threading import Lock, RLock

from traderharness.data.errors import CancelledError

SUPPLIERS = {
    "daily": "BaoStock",
    "benchmark": "BaoStock",
    "valuation": "BaoStock",
    "fundamentals": "BaoStock",
    "fundamentals_summary": "东方财富",
    "dividends": "东方财富",
    "5min": "东方财富",
    "business_snapshot": "东方财富",
    "announcements": "巨潮资讯",
    "news": "财联社",
}


class SupplierLanes:
    """Do not multiply the existing provider's workers or request-rate allowance."""

    def __init__(self):
        self.locks = {name: Lock() for name in set(SUPPLIERS.values())}

    @contextmanager
    def hold(self, supplier, checkpoint, progress):
        lock = self.locks[supplier]
        if not lock.acquire(blocking=False):
            progress(phase="waiting_provider", waiting_for=supplier)
            while not lock.acquire(timeout=0.2):
                checkpoint()
        try:
            checkpoint()
            progress(phase="fetching", waiting_for=None, active_supplier=supplier)
            yield
        finally:
            lock.release()


class GuardedProvider:
    def __init__(self, provider, supplier, lanes, checkpoint, progress):
        self.provider, self.supplier = provider, supplier
        self.lanes, self.checkpoint, self.progress = lanes, checkpoint, progress

    def fetch(self, *args, **kwargs):
        with self.lanes.hold(self.supplier, self.checkpoint, self.progress):
            return self.provider.fetch(*args, **kwargs)

    def __getattr__(self, name):
        return getattr(self.provider, name)


def run_sources(manager, updater, job, path, checkpoint, publish):
    from traderharness.data.daily_pipeline import DailyPipeline
    from traderharness.data.management import write
    from traderharness.data.minute_pipeline import MinutePipeline
    from traderharness.data.update_providers import CascadingMinuteProvider
    from traderharness.data.updater import DataUpdater
    from traderharness.data.write_lock import CanonicalWriteLock

    ordered = [name for name in (*DataUpdater.UPDATE_ORDER, "business_snapshot") if name in job["datasets"]]
    state_lock, merge_lock = RLock(), CanonicalWriteLock(manager.root, checkpoint)
    lanes = SupplierLanes()

    def internally_governed(name):
        provider = updater.providers.get(name)
        return isinstance(provider, (MinutePipeline, DailyPipeline)) or bool(
            getattr(provider, "manages_shared_requests", False)
        )

    def supplier_label(name):
        provider = updater.providers.get(name)
        if isinstance(provider, DailyPipeline):
            return "通达信历史整包 / BaoStock / 自在量化 / 腾讯"
        return getattr(provider, "supplier_label", SUPPLIERS[name])

    sources = {
        name: {
            "status": "queued",
            "phase": "queued",
            "supplier": supplier_label(name),
            "completed_units": 0,
            "total_units": None,
        }
        for name in ordered
    }
    publish(scheduler="supplier_parallel_v2", max_parallel_sources=4, sources=sources)

    def source_progress(name, result=None, **values):
        with state_lock:
            item = sources[name]
            item.update(values, updated_at=time.time())
            if result is not None:
                job["results"][name] = result
                item.update(
                    status=result["status"],
                    phase="stopped" if result["status"] == "cancelled" else "done",
                    finished_at=time.time(),
                )
            if item["status"] == "cancelled":
                item.update(phase="stopped", waiting_for=None, active_supplier=None, finished_at=time.time())
                for supplier in item.get("suppliers", {}).values():
                    if supplier.get("status") in {"fetching", "running", "queued", "waiting_provider"}:
                        supplier.update(status="cancelled", active_shard=None)
            active = [key for key, row in sources.items() if row["status"] == "running"]
            job.update(
                active_datasets=active,
                current_dataset=active[0] if len(active) == 1 else None,
                phase="parallel" if len(active) > 1 else sources[active[0]]["phase"] if active else "queued",
                updated_at=time.time(),
            )
            if len(active) == 1:
                job.update(
                    completed_units=sources[active[0]]["completed_units"], total_units=sources[active[0]]["total_units"]
                )
            write(path, job)

    def work(name):
        def progress(**values):
            source_progress(name, **values)

        def preserved_progress():
            state = sources[name]
            committed, reused = state.get("committed_rows", 0), state.get("canonical_reused_rows", 0)
            if not committed and not reused:
                return {}
            return dict(rows_received=committed + reused, rows_added=state.get("committed_rows_added", 0),
                        committed_rows=committed, canonical_reused_rows=reused,
                        **{field: state[field] for field in ("rows_repaired", "repaired_days", "repair_revisions")
                           if field in state})

        source_progress(name, status="running", phase="fetching", started_at=time.time())
        # Each source owns its provider instance; fallback shares the BaoStock lane
        # with daily/valuation/fundamentals, including their child processes.
        provider = updater.providers.get(name)
        if isinstance(provider, CascadingMinuteProvider):
            updater.providers[name] = CascadingMinuteProvider(
                GuardedProvider(provider.primary, "东方财富", lanes, checkpoint, progress),
                GuardedProvider(provider.fallback, "BaoStock", lanes, checkpoint, progress),
            )
        elif provider is not None and not internally_governed(name):
            updater.providers[name] = GuardedProvider(provider, SUPPLIERS[name], lanes, checkpoint, progress)
        try:
            checkpoint()
            result = manager._update_one(updater, name, job, checkpoint, progress, merge_lock=merge_lock, lanes=lanes)
        except CancelledError:
            result = {"status": "cancelled", **preserved_progress()}
            source_progress(name, result=result)
            raise
        except Exception as exc:
            result = {"status": "failed", "error": str(exc) or type(exc).__name__}
            preserved = preserved_progress()
            if preserved:
                result.update(status="incomplete", **preserved,
                              detail="已提交或验证的数据保留；后续步骤失败，重试会复用已验证断点。")
        source_progress(name, result=result)

    pending, running, cancelled = list(ordered), {}, False
    # A completed historical anchor range is independent of a newer daily job.
    # Only bypass the dependency when the ranges are disjoint AND that exact
    # historical interval passes the normal daily coverage gate.
    independent_minutes = False
    if "5min" in sources and "daily" in sources:
        minute_range = job.get("ranges", {}).get("5min", job)
        daily_range = job.get("ranges", {}).get("daily", job)
        if (
            minute_range["end_date"] < daily_range["start_date"]
            or minute_range["start_date"] > daily_range["end_date"]
        ):
            independent_minutes = (
                manager.check(["daily"], minute_range["start_date"], minute_range["end_date"], job["codes"])["checks"][
                    0
                ]["ready"]
                is True
            )
    with ThreadPoolExecutor(max_workers=4, thread_name_prefix="data-source") as pool:
        while pending or running:
            try:
                if cancelled:
                    raise CancelledError()
                checkpoint()
            except CancelledError:
                cancelled = True
                for name in pending:
                    source_progress(name, status="cancelled", phase="stopped")
                pending.clear()
            # Pipeline providers already govern each real request across all
            # processes. A long multi-source task must not reserve an entire
            # supplier for hours while its other endpoints sit idle.
            busy = {SUPPLIERS[name] for name in running.values() if not internally_governed(name)}
            for name in list(pending):
                try:
                    checkpoint()
                except CancelledError:
                    cancelled = True
                    break
                bulk_dividends = name == "dividends" and getattr(
                    updater.providers.get(name), "supports_bulk_disclosures", False
                )
                needs_daily = (name == "5min" and not independent_minutes) or (
                    not job["codes"] and name in {"valuation", "fundamentals", "dividends", "business_snapshot"}
                    and not bulk_dividends
                )
                if needs_daily and "daily" in sources and sources["daily"]["status"] in {"queued", "running"}:
                    if sources[name]["phase"] != "waiting_dependency":
                        source_progress(name, phase="waiting_dependency", waiting_for="日线行情")
                    continue
                if (
                    name == "5min"
                    and not independent_minutes
                    and "daily" in sources
                    and sources["daily"]["status"] != "completed"
                ):
                    source_progress(
                        name, result={"status": "failed", "error": "日线未通过覆盖检查，请先修复日线后重试分钟数据。"}
                    )
                    pending.remove(name)
                    continue
                if (not internally_governed(name) and SUPPLIERS[name] in busy) or len(running) >= 4:
                    continue
                pending.remove(name)
                if not internally_governed(name):
                    busy.add(SUPPLIERS[name])
                running[pool.submit(work, name)] = name
            if running:
                done, _ = wait(running, timeout=0.2, return_when=FIRST_COMPLETED)
                for future in done:
                    running.pop(future)
                    try:
                        future.result()
                    except CancelledError:
                        cancelled = True
    if cancelled:
        raise CancelledError()
    return ordered
