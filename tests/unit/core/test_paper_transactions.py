"""Transactions coordinate portfolio state, event delivery, and live collection."""

import asyncio
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest

from traderharness.core.paper_runner import PaperRunConfig, PaperTradingRunner
from traderharness.core.portfolio import Portfolio
from traderharness.tools.registry import ToolContext


@pytest.mark.asyncio
async def test_acknowledgement_follows_state_commit_and_disk_failure_stops_next_action():
    sequence = []

    def save(**kwargs):
        sequence.append("state")
        return {"revision": 1}

    day = SimpleNamespace(save=save)
    runner = PaperTradingRunner(PaperRunConfig("test", [{}], date(2024, 3, 1)), account_day=day)
    runner.feed.set_audit_sink(lambda event: sequence.append(event.type))
    runner._emit_snapshot = lambda *_: runner.feed.push("snapshot")
    ctx = ToolContext(date(2024, 3, 1), "open_window", Portfolio(Decimal("1000")), Decimal("1000"))

    async def execute():
        runner.feed.push("order_placed", quantity=100)
        assert sequence == []
        return {"success": True}

    result = await runner._execute_live_tool("place_order", {}, ctx, execute)
    assert result["account_revision"] == 1
    assert sequence == ["state", "order_placed", "snapshot"]
    sequence.clear()

    def fail(**kwargs):
        raise OSError("disk full")

    day.save = fail
    with pytest.raises(OSError, match="disk full"):
        await runner._execute_live_tool("place_order", {}, ctx, execute)
    assert sequence == []
    with pytest.raises(OSError, match="disk full"):
        await runner._execute_live_tool("place_order", {}, ctx, execute)


@pytest.mark.asyncio
async def test_live_tool_calls_share_one_mutation_lock():
    runner = PaperTradingRunner(PaperRunConfig("test", [{}], date(2024, 3, 1)))
    runner._emit_snapshot = lambda *_: None
    ctx = SimpleNamespace(agent_id="test", current_phase="open_window")
    active = 0

    async def execute():
        nonlocal active
        active += 1
        assert active == 1
        await asyncio.sleep(0.01)
        active -= 1
        return {"success": True}

    await asyncio.gather(*(runner._execute_live_tool("get_portfolio", {}, ctx, execute) for _ in range(3)))
