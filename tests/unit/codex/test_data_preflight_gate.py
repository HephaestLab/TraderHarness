from unittest.mock import Mock

import pytest

from traderharness.agents.agent_card import AgentCard
from traderharness.codex.gateway import ExternalProtocolError
from traderharness.codex.session import CodexSessionManager
from traderharness.data.coverage import DataCoverageError


def test_missing_data_never_starts_a_runner_or_creates_an_action_log(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path))
    monkeypatch.setattr("traderharness.codex.session.load_card", lambda _: AgentCard(id="aa", name="Test"))
    checker = Mock(side_effect=DataCoverageError("主营数据在所选区间不可用"))
    monkeypatch.setattr("traderharness.data.preflight.require_backtest_data", checker)
    factory = Mock()
    manager = CodexSessionManager(runner_factory=factory)
    with pytest.raises(ExternalProtocolError, match="主营数据") as error:
        manager.create_backtest(agent_ids=["aa"], start_date="2024-03-04", end_date="2024-03-05")
    assert error.value.code == "data_not_ready"
    factory.assert_not_called()
    assert not list(tmp_path.rglob("actions.jsonl"))
    assert not list(tmp_path.rglob("run-config.json"))


@pytest.mark.asyncio
async def test_engine_checks_live_sources_before_loading_or_calling_agents(tmp_path, monkeypatch):
    from datetime import date
    from types import SimpleNamespace

    from traderharness.core.engine import BacktestEngine, EngineConfig

    checker = Mock(side_effect=DataCoverageError("缺少分钟行情"))
    monkeypatch.setattr("traderharness.data.preflight.require_backtest_data", checker)
    agent = SimpleNamespace(
        allowed_tools=["get_business_segments"], llm_client=SimpleNamespace(_player=None), on_day=Mock()
    )
    engine = BacktestEngine(EngineConfig(dataset_dir=str(tmp_path)))
    with pytest.raises(DataCoverageError, match="缺少分钟行情"):
        await engine.run([agent], date(2024, 3, 4), date(2024, 3, 5))
    checker.assert_called_once()
    assert checker.call_args.args[-1] == [{"allowed_tools": ["get_business_segments"]}]
    agent.on_day.assert_not_called()


@pytest.mark.asyncio
async def test_recorded_replay_keeps_its_original_data_contract(tmp_path, monkeypatch):
    from datetime import date
    from types import SimpleNamespace

    from traderharness.core.engine import BacktestEngine, EngineConfig

    checker = Mock()
    monkeypatch.setattr("traderharness.data.preflight.require_backtest_data", checker)
    original_check = Mock(side_effect=DataCoverageError("original replay coverage"))
    monkeypatch.setattr("traderharness.data.coverage.DatasetCoverage.assert_backtest_ready", original_check)
    agent = SimpleNamespace(llm_client=SimpleNamespace(_player=object()))
    with pytest.raises(DataCoverageError, match="original replay coverage"):
        await BacktestEngine(EngineConfig(dataset_dir=str(tmp_path))).run([agent], date(2024, 3, 4), date(2024, 3, 5))
    checker.assert_not_called()
