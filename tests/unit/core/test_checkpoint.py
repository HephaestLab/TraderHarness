"""Durable state contracts; these fixtures are not real-market acceptance."""

import json
from datetime import date
from decimal import Decimal

import pytest

from traderharness.core.portfolio import Portfolio


def test_checkpoint_round_trip_preserves_cash_t1_and_types(tmp_path):
    from traderharness.core.checkpoint import read_checkpoint, write_checkpoint

    portfolio = Portfolio(Decimal("123456.78"))
    portfolio.buy("600519", "test", Decimal("100.01"), 100, date(2024, 3, 4))
    portfolio.buy("600519", "test", Decimal("101.02"), 200, date(2024, 3, 5))
    payload = {
        "portfolio": portfolio.export_state(),
        "tuple": (date(2024, 3, 5), Decimal("0.10")),
        "set": {"a", "b"},
        "literal": {"$decimal": "ordinary user text"},
    }
    path = tmp_path / "state.json"
    write_checkpoint(path, payload)
    restored = read_checkpoint(path)
    assert restored == payload
    other = Portfolio(Decimal("1"))
    other.restore_state(restored["portfolio"])
    assert other.cash == portfolio.cash
    assert other.positions["600519"].sellable_quantity(date(2024, 3, 5)) == 100
    assert other.positions["600519"].sellable_quantity(date(2024, 3, 6)) == 300


def test_checkpoint_corruption_and_failed_write_keep_previous_state(tmp_path, monkeypatch):
    from traderharness.core import checkpoint

    path = tmp_path / "state.json"
    checkpoint.write_checkpoint(path, {"cash": Decimal("10")})
    previous = path.read_bytes()

    def disk_full(*args):
        raise OSError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(checkpoint.os, "replace", disk_full)
        with pytest.raises(OSError, match="disk full"):
            checkpoint.write_checkpoint(path, {"cash": Decimal("11")})
    assert path.read_bytes() == previous
    content = json.loads(previous)
    content["sha256"] = "0" * 64
    path.write_text(json.dumps(content), encoding="utf-8")
    with pytest.raises(ValueError, match="checksum"):
        checkpoint.read_checkpoint(path)


def test_portfolio_view_cannot_mutate_environment_positions():
    from traderharness.core.portfolio import PortfolioView

    portfolio = Portfolio(Decimal("100000"))
    portfolio.buy("600519", "test", Decimal("100"), 100, date(2024, 3, 4))
    view = PortfolioView(portfolio)
    view.positions["600519"].quantity = 999
    assert portfolio.positions["600519"].quantity == 100


def test_tool_agent_restore_keeps_memory_ids_watchlist_plans_and_evidence(tmp_path):
    from types import SimpleNamespace

    from traderharness.agents.loop import DayResult
    from traderharness.agents.tool_agent import ToolAgent
    from traderharness.core.checkpoint import read_checkpoint, write_checkpoint

    def agent():
        return ToolAgent("strategy", "Strategy", SimpleNamespace(), memory_dir=str(tmp_path / "memory"))

    original = agent()
    record = original._memory.remember(date(2024, 3, 4), "hypothesis", tags=["test"])
    original._memory.add(date(2024, 3, 4), "daily journal")
    original._watchlist_codes = {"600519"}
    original._watchlist_meta = {"600519": {"expires_day_index": 5}}
    original._position_plans = {"600519": {"exit": "invalidate thesis"}}
    original.trajectory.start_day(date(2024, 3, 4), {"cash": Decimal("1000")})
    original.trajectory.record_step(date(2024, 3, 4), "tool_result", {"evidence_id": "news:1"})
    original.trajectory.end_day([], 0.0)
    original.day_results.append(DayResult(summary="done"))
    path = tmp_path / "agent.json"
    write_checkpoint(path, original.export_state())
    # A partial later day must be discarded when restoring the completed-day point.
    original._memory.remember(date(2024, 3, 5), "partial future state")
    restored = agent()
    restored.restore_state(read_checkpoint(path))
    assert restored.export_state() == read_checkpoint(path)
    assert restored._loop.memory is restored._memory
    assert restored._loop.trajectory is restored.trajectory
    next_record = restored._memory.remember(date(2024, 3, 5), "new evidence", supersedes_id=record["memory_id"])
    assert next_record["memory_id"] == "mem-0002"
    reloaded = agent()
    assert reloaded._memory.audit_events() == restored._memory.audit_events()
    assert "partial future state" not in str(reloaded._memory.audit_events())


def test_structured_strategy_rules_reach_the_decision_agent():
    from types import SimpleNamespace

    from traderharness.agents.tool_agent import ToolAgent

    spec = {"entry": "Only enter after a confirmed retest", "cash_allowed": True}
    agent = ToolAgent("spec-test", "spec-test", SimpleNamespace(), strategy_spec=spec)
    assert "Only enter after a confirmed retest" in agent._loop.system_prompt
    assert "strategy_spec" in agent.checkpoint_identity()["system_prompt"]


def test_atomic_checkpoint_retries_windows_sharing_violation_without_losing_previous(tmp_path, monkeypatch):
    from traderharness.core import checkpoint

    path = tmp_path / "state.json"
    checkpoint.write_checkpoint(path, {"cash": Decimal("10")})
    previous = path.read_bytes()
    replace = checkpoint.os.replace
    attempts = []

    def temporarily_busy(source, destination):
        attempts.append(1)
        if len(attempts) < 3:
            assert path.read_bytes() == previous
            error = PermissionError("Windows file reader holds the destination")
            error.winerror = 5
            raise error
        return replace(source, destination)

    monkeypatch.setattr(checkpoint.os, "replace", temporarily_busy)
    checkpoint.write_checkpoint(path, {"cash": Decimal("11")})
    assert len(attempts) == 3
    assert checkpoint.read_checkpoint(path) == {"cash": Decimal("11")}


def test_research_evidence_missing_numbers_can_be_checkpointed_but_cash_stays_strict(tmp_path):
    import math
    from types import SimpleNamespace

    from traderharness.agents.tool_agent import ToolAgent
    from traderharness.core.checkpoint import read_checkpoint, write_checkpoint

    agent = ToolAgent("research", "Research", SimpleNamespace(), memory_dir=str(tmp_path / "memory"))
    result = {"result": [{"evidence_rank": float("nan"), "coverage": float("inf"), "score": 1.25}]}
    agent.trajectory.record_step(date(2025, 9, 15), "tool_result", {"result": result})
    path = tmp_path / "research.json"
    write_checkpoint(path, agent.export_state())
    saved = read_checkpoint(path)
    evidence = saved["trajectory"]["steps"][0]["data"]["result"]["result"][0]
    assert evidence == {"evidence_rank": None, "coverage": None, "score": 1.25}
    assert math.isnan(result["result"][0]["evidence_rank"])
    agent.restore_state(saved)
    assert agent.export_state() == saved
    with pytest.raises(ValueError, match="non-finite"):
        write_checkpoint(tmp_path / "invalid-cash.json", {"cash": Decimal("NaN")})


def test_permanent_windows_write_failure_keeps_previous_checkpoint(tmp_path, monkeypatch):
    import time

    from traderharness.core import checkpoint

    path = tmp_path / "state.json"
    checkpoint.write_checkpoint(path, {"cash": Decimal("10")})
    previous = path.read_bytes()
    attempts = []
    def busy(*args):
        attempts.append(1)
        error = PermissionError("permanent")
        error.winerror = 32
        raise error
    monkeypatch.setattr(checkpoint.os, "replace", busy)
    monkeypatch.setattr(time, "sleep", lambda seconds: None)
    with pytest.raises(PermissionError):
        checkpoint.write_checkpoint(path, {"cash": Decimal("11")})
    assert 1 < len(attempts) < 10
    assert path.read_bytes() == previous
