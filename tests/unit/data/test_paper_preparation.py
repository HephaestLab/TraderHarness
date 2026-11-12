import asyncio
import threading
from datetime import date

import pytest

from traderharness.data.paper_preparation import prepare_paper_data


@pytest.mark.parametrize('active_spec', [
    dict(datasets=['news'], start_date='2020-01-01', end_date='2026-10-14', codes=[]),
    dict(datasets=['daily','benchmark'], start_date='2026-09-01', end_date='2026-09-23', codes=[]),
])
def test_paper_preparation_does_not_wait_for_unrelated_or_insufficient_history_job(tmp_path, active_spec):
    class PriorityManager(Manager):
        def list(self):
            return [dict(id='unrelated',status='running',**active_spec)]

        def create(self,datasets,start,end,*,ranges,purpose):
            assert purpose=='paper_preparation'
            return super().create(datasets,start,end,ranges=ranges)

        def get(self,job_id):
            assert job_id=='prep', 'An unrelated history job must not delay today\'s paper preparation'
            return super().get(job_id)

    manager=PriorityManager()
    result=asyncio.run(prepare_paper_data(tmp_path,date(2026,9,28),stopped=lambda:False,
        progress=lambda **event:None,manager=manager,poll_seconds=0))
    assert result['status']=='ready'
    assert len(manager.created)==1


class Manager:
    def __init__(self, *, fail=False, active=False):
        self.ready, self.fail, self.active = False, fail, active
        self.created = []

    def inventory(self):
        return {"datasets": [{"id": name, "last_date": "2026-09-22"} for name in ["daily", "benchmark"]]}

    def check(self, datasets, start, end):
        return {"checks": [{"id": name, "ready": self.ready, "detail": "missing"} for name in datasets]}

    def list(self):
        return [{"id": "existing", "status": "running"}] if self.active else []

    def create(self, datasets, start, end, *, ranges):
        self.created.append((datasets, start, end, ranges))
        return {"id": "prep", "status": "queued"}

    def get(self, job_id):
        if job_id == "existing":
            self.active = False
            return {"id": job_id, "status": "completed"}
        self.ready = not self.fail
        return {"id": job_id, "status": "failed" if self.fail else "completed", "error": "source unavailable"}


def test_preparation_uses_previous_exchange_day_and_waits_for_existing_job(tmp_path):
    manager, events = Manager(active=True), []
    result = asyncio.run(
        prepare_paper_data(
            tmp_path,
            date(2026, 9, 28),
            stopped=lambda: False,
            progress=lambda **event: events.append(event),
            manager=manager,
            poll_seconds=0,
        )
    )
    assert result["as_of"] == "2026-09-24"  # Mid-autumn closure and weekend.
    assert len(manager.created) == 1
    assert manager.created[0][1:3] == ("2026-09-23", "2026-09-24")
    assert events[0]["data_job_id"] == "existing"
    assert result["status"] == "ready"


def test_failed_update_never_allows_paper_to_start_on_stale_research(tmp_path):
    manager = Manager(fail=True)
    with pytest.raises(RuntimeError, match="数据管理"):
        asyncio.run(
            prepare_paper_data(
                tmp_path,
                date(2026, 9, 28),
                stopped=lambda: False,
                progress=lambda **event: None,
                manager=manager,
                poll_seconds=0,
            )
        )
    assert len(manager.created) == 1


def test_paused_account_never_starts_a_data_job(tmp_path):
    manager = Manager()
    assert (
        asyncio.run(
            prepare_paper_data(
                tmp_path,
                date(2026, 9, 28),
                stopped=lambda: True,
                progress=lambda **event: None,
                manager=manager,
            )
        )
        is None
    )
    assert not manager.created


def test_ready_local_data_does_not_create_another_job(tmp_path):
    manager = Manager()
    manager.ready = True
    result = asyncio.run(
        prepare_paper_data(
            tmp_path,
            date(2026, 9, 28),
            stopped=lambda: False,
            progress=lambda **event: None,
            manager=manager,
        )
    )
    assert result["status"] == "ready"
    assert result["data_job_id"] is None
    assert not manager.created


def test_pause_while_waiting_for_shared_job_leaves_it_running(tmp_path):
    manager, paused = Manager(active=True), threading.Event()
    manager.get = lambda job_id: {"id": job_id, "status": "running"}
    result = asyncio.run(
        prepare_paper_data(
            tmp_path,
            date(2026, 9, 28),
            stopped=paused.is_set,
            progress=lambda **event: paused.set(),
            manager=manager,
        )
    )
    assert result is None
    assert not manager.created
    assert manager.active


@pytest.mark.asyncio
async def test_slow_inventory_is_bounded_by_preparation_deadline_without_starting_a_job(tmp_path):
    manager, entered, release = Manager(), threading.Event(), threading.Event()
    inventory = manager.inventory

    def slow_inventory():
        entered.set()
        release.wait(1)
        return inventory()

    manager.inventory = slow_inventory
    try:
        with pytest.raises(RuntimeError, match="超时"):
            await asyncio.wait_for(
                prepare_paper_data(
                    tmp_path,
                    date(2026, 9, 28),
                    stopped=lambda: False,
                    progress=lambda **event: None,
                    manager=manager,
                    timeout=0.03,
                    poll_seconds=0.001,
                ),
                timeout=0.3,
            )
    finally:
        release.set()
    assert entered.is_set()
    assert not manager.created


@pytest.mark.asyncio
async def test_pause_during_check_returns_without_starting_or_cancelling_shared_data_job(tmp_path):
    manager, entered, release, paused = Manager(active=True), threading.Event(), threading.Event(), threading.Event()
    check = manager.check

    def slow_check(*args):
        entered.set()
        release.wait(1)
        return check(*args)

    manager.check = slow_check
    task = asyncio.create_task(
        prepare_paper_data(
            tmp_path,
            date(2026, 9, 28),
            stopped=paused.is_set,
            progress=lambda **event: None,
            manager=manager,
            poll_seconds=0.001,
        )
    )
    try:
        while not entered.is_set():
            await asyncio.sleep(0.001)
        paused.set()
        assert await asyncio.wait_for(task, timeout=0.3) is None
    finally:
        release.set()
    assert not manager.created
    assert manager.active
