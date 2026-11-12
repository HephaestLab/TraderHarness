"""A missing Codex response must not stall the account past a live window."""

import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from traderharness.codex.gateway import DecisionGateway, ExternalProtocolError


def test_expired_paper_turn_rejects_late_response_and_allows_next_phase(tmp_path):
    from traderharness.core.paper_execution import PaperDecisionDeadlineError

    gateway = DecisionGateway(run_id="paper", artifact_dir=tmp_path)
    with ThreadPoolExecutor() as pool:
        pending = pool.submit(
            gateway.exchange,
            agent_id="a",
            messages=[],
            tools=[],
            phase={"date": "2026-09-07", "phase": "open_window", "sub_window": "open_1"},
            deadline_at=time.time() + 0.3,
        )
        turn = gateway.wait_for_turn("a", timeout=1)
        assert turn["deadline_at"] > 0
        with pytest.raises(PaperDecisionDeadlineError):
            pending.result(timeout=2)
        with pytest.raises(ExternalProtocolError, match="expired"):
            gateway.submit_response(
                agent_id="a",
                phase_token=turn["phase_token"],
                request_id="late",
                response={"role": "assistant", "content": "too late"},
            )
        next_turn = pool.submit(
            gateway.exchange,
            agent_id="a",
            messages=[],
            tools=[],
            phase={"date": "2026-09-07", "phase": "open_window", "sub_window": "open_2"},
            deadline_at=time.time() + 2,
        )
        current = gateway.wait_for_turn("a", after_revision=turn["revision"], timeout=1)
        gateway.submit_response(
            agent_id="a",
            phase_token=current["phase_token"],
            request_id="now",
            response={"role": "assistant", "content": "stay in cash"},
        )
        assert next_turn.result(timeout=1)["content"] == "stay in cash"


@pytest.mark.asyncio
async def test_missing_close_summary_records_environment_gap_without_waiting_for_codex():
    from datetime import date
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from traderharness.agents.tool_agent import ToolAgent

    client = SimpleNamespace(chat=AsyncMock())
    agent = ToolAgent("deadline", "Deadline", client)
    ctx = SimpleNamespace(phase_expired=lambda: True, tool_call_cache={}, current_date=date(2026, 9, 7))
    summary = await agent._loop._ensure_finish(ctx)
    assert "环境结算记录" in summary
    assert ctx.tool_call_cache["_finish_day_protocol_failure"]["error_code"] == "paper_summary_missing"
    client.chat.assert_not_awaited()
