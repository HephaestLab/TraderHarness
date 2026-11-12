from datetime import datetime
from types import SimpleNamespace

import pytest

from traderharness.core.continuous_paper import ContinuousPaperRunner
from traderharness.core.paper_execution import MARKET_TIMEZONE


@pytest.mark.asyncio
@pytest.mark.parametrize("after", [datetime(2026, 9, 28, 15, 3), datetime(2026, 9, 29, 9, 2)])
async def test_preparation_cannot_start_an_expired_day_or_replace_the_account(tmp_path, after):
    document = {"id": "same-account", "options": {}, "card": {}, "initial_cash": 1000}
    owner = SimpleNamespace(
        desired="running",
        account_id="same-account",
        document=document,
        store=SimpleNamespace(directory=lambda account_id: tmp_path / account_id),
    )
    current = [datetime(2026, 9, 28, 9, 2, tzinfo=MARKET_TIMEZONE)]
    prepared, started = [], []

    async def prepare(root, session_date, *, stopped, progress):
        prepared.append(session_date)
        current[0] = after.replace(tzinfo=MARKET_TIMEZONE)
        if len(prepared) > 1:
            owner.desired = "paused"
            return None
        return {"status": "ready"}

    def factory(*args, **kwargs):
        started.append(args)
        raise AssertionError("Expired daily runner must never be constructed")

    runner = ContinuousPaperRunner(owner, dataset_root=tmp_path, runner_factory=factory, data_preparer=prepare)
    runner.now = lambda: current[0]

    def status(value, error=None):
        # Stop after it correctly reschedules tomorrow instead of sleeping.
        if value == "waiting" and len(prepared) and current[0].hour >= 15:
            owner.desired = "paused"

    runner._status = status
    await runner._run_days()
    assert not started
    assert owner.document["id"] == "same-account"
    if after.day == 29:
        assert [day.isoformat() for day in prepared] == ["2026-09-28", "2026-09-29"]
