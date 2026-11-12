"""Paper agents advance phase by phase without concurrent market access."""

import asyncio
from datetime import date
from types import SimpleNamespace

import pytest

from tests.unit.core.test_engine import FakeDataProvider
from traderharness.agents.tool_agent import ToolAgent
from traderharness.core.engine import AgentExecutionError, BacktestEngine, EngineConfig


@pytest.mark.asyncio
@pytest.mark.parametrize("broken", [False, True])
async def test_phase_schedule_preserves_order_and_isolates_agent_failure(broken):
    visits = []
    phases = ["pre_market", "open_1", "open_2", "close_1", "close_2"]
    active = set()
    barriers = []

    def agent(identifier):
        result = ToolAgent(identifier, identifier, SimpleNamespace(), mask_dates=False, persistent_memory=True)

        async def phase(ctx, **kwargs):
            assert not active
            active.add(identifier)
            stage = getattr(ctx, "_current_sub_window", "pre_market")
            visits.append((identifier, stage))
            await asyncio.sleep(0)
            active.remove(identifier)
            if broken and identifier == "a" and stage == "open_1":
                raise RuntimeError("agent a failed at open")
            if stage == "close_2":
                ctx.tool_call_cache["finish_day_summary"] = identifier + " journal"

        result._loop._run_phase = phase

        async def barrier(stage, ctx):
            barriers.append((identifier, stage))

        result.phase_barrier = barrier
        result.settlement_barrier = barrier
        return result

    agents = [agent("a"), agent("b")]
    engine = BacktestEngine(EngineConfig(phase_schedule=True), data_provider=FakeDataProvider())
    run = engine.run(agents, date(2024, 3, 4), date(2024, 3, 4))
    if broken:
        with pytest.raises(AgentExecutionError) as failure:
            await run
        assert set(failure.value.result.failed_agents) == {"a"}
    else:
        await run
    assert visits == [
        (identifier, stage)
        for stage in phases
        for identifier in ["a", "b"]
        if not (broken and identifier == "a" and stage in phases[2:])
    ]
    assert len(agents[1].day_results) == 1
    assert agents[1]._memory.audit_events()
    assert barriers[-1] == ("b", "settlement")
