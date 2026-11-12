"""Prepare closed-session research data before starting a continuous paper day."""

from __future__ import annotations

import asyncio
import contextvars
import inspect
import threading
import time
from concurrent.futures import Future
from datetime import date, timedelta

from traderharness.core.calendar import TradingCalendar
from traderharness.data.management import ACTIVE, DataManagement


async def prepare_paper_data(
    root,
    session_date,
    *,
    stopped,
    progress,
    manager=None,
    timeout=300,
    poll_seconds=1,
):
    try:
        return await _prepare_paper_data(
            root,
            session_date,
            stopped=stopped,
            progress=progress,
            manager=manager,
            timeout=timeout,
            poll_seconds=poll_seconds,
        )
    except _PreparationStoppedError:
        return None


class _PreparationStoppedError(Exception):
    pass


def _covers_preparation(job, pending, ranges):
    if job.get('codes') or not set(pending).issubset(job.get('datasets', [])):
        return False
    for name in pending:
        bounds = job.get('ranges', {}).get(name, job)
        if (bounds.get('start_date', '9999') > ranges[name]['start_date']
                or bounds.get('end_date', '') < ranges[name]['end_date']):
            return False
        if job.get('results', {}).get(name, {}).get('status') in {'failed', 'cancelled', 'incomplete'}:
            return False
    return True


async def _prepare_paper_data(root, session_date, *, stopped, progress, manager, timeout, poll_seconds):
    manager = manager or DataManagement(root)
    previous = TradingCalendar(strict=True).prev_trading_day(session_date)
    end = previous.isoformat()
    deadline = time.monotonic() + timeout

    async def call(method, *args, **kwargs):
        def check_wait():
            if stopped():
                raise _PreparationStoppedError
            if time.monotonic() >= deadline:
                raise RuntimeError("研究数据准备超时；账户已停止决策，请在数据管理查看补数进度后恢复。")

        check_wait()
        # One thread per operation, never one per poll. It may finish its local
        # scan / shared job creation after the account stops, but cannot advance
        # the account. A daemon avoids asyncio.run waiting on a stuck default
        # executor during shutdown; shared data jobs are deliberately not killed.
        future = Future()
        context = contextvars.copy_context()

        def invoke():
            try:
                future.set_result(context.run(method, *args, **kwargs))
            except BaseException as exc:
                future.set_exception(exc)

        threading.Thread(target=invoke, name="paper-data-preparation", daemon=True).start()
        while not future.done():
            check_wait()
            await asyncio.sleep(min(max(poll_seconds, 0.001), 0.2, max(0, deadline - time.monotonic())))
        check_wait()
        return future.result()

    if stopped():
        return None
    inventory = await call(manager.inventory)
    available = {item["id"]: item for item in inventory["datasets"]}
    ranges = {}
    for name in ("daily", "benchmark"):
        latest = available.get(name, {}).get("last_date")
        if not latest:
            raise RuntimeError(f"模拟盘缺少初始{name}研究数据，请先在数据管理安装历史数据，再恢复账户。")
        start = min(date.fromisoformat(latest) + timedelta(days=1), previous)
        ranges[name] = {"start_date": str(start), "end_date": end}

    async def missing():
        result = []
        for name, bounds in ranges.items():
            report = await call(manager.check, [name], bounds["start_date"], end)
            if any(row["ready"] is not True for row in report["checks"]):
                result.append(name)
        return result

    job_id = None
    while not stopped():
        pending = await missing()
        if not pending:
            result = dict(status="ready", as_of=end, data_job_id=job_id)
            progress(state="data_ready", message=f"研究数据已核对至 {end}", **result)
            return result
        if time.monotonic() >= deadline:
            raise RuntimeError("开盘前补数等待超时；账户已停止决策，请在数据管理查看补数进度后恢复。")
        jobs = await call(manager.list)
        if stopped():
            return None
        active_jobs = [job for job in jobs if job['status'] in ACTIVE]
        active = next((job for job in active_jobs if _covers_preparation(job, pending, ranges)), None)
        parameters = inspect.signature(manager.create).parameters
        priority_supported = 'purpose' in parameters or any(
            parameter.kind == inspect.Parameter.VAR_KEYWORD for parameter in parameters.values())
        # Compatibility for injected legacy managers; real jobs carry range and
        # dataset metadata and support a dedicated preparation acquisition lane.
        if active is None and not priority_supported:
            active = next(iter(active_jobs), None)
        own_job = active is None
        if own_job:
            selected_ranges = {name: ranges[name] for name in pending}
            try:
                active = await call(
                    manager.create,
                    pending,
                    min(x["start_date"] for x in selected_ranges.values()),
                    end,
                    ranges=selected_ranges,
                    **({'purpose': 'paper_preparation'} if priority_supported else {}),
                )
            except RuntimeError:
                # Another account may win the control lease/create race.
                await asyncio.sleep(poll_seconds)
                continue
        job_id = active["id"]
        progress(
            state="preparing_data",
            status="preparing",
            as_of=end,
            data_job_id=job_id,
            message=f"正在补齐至 {end} 的日线和基准；完成后开始决策"
            if own_job
            else "正在复用覆盖所需交易日的补数任务",
        )
        current = active
        while not stopped() and time.monotonic() < deadline:
            current = await call(manager.get, job_id)
            if current["status"] not in ACTIVE:
                break
            await asyncio.sleep(poll_seconds)
        if stopped():
            return None  # Shared data jobs continue independently of this account.
        if time.monotonic() >= deadline and current["status"] in ACTIVE:
            raise RuntimeError(f"研究数据准备超时；请在数据管理查看任务 {job_id}，补齐后恢复账户。")
        if own_job and await missing():
            detail = current.get("error") or current["status"]
            raise RuntimeError(f"研究数据尚未补齐（{detail}）；请在数据管理查看任务 {job_id} 后恢复账户。")
    return None
