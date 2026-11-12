"""Fresh runs and explicit replay contracts select the correct preload."""

import json
from datetime import date
from types import SimpleNamespace

import pandas as pd
import pytest

from traderharness.core.engine import BacktestEngine, EngineConfig
from traderharness.trajectory.replay import ReplayPlayer


class QuoteFixture:
    async def get_stock_list(self):
        return [{"code": "000001"}]

    async def get_daily_bars(self, code, start, end):
        return pd.DataFrame([dict(date=date(2024, 3, 4), open=10., high=10., low=10., close=10., volume=100)])


class NewsProbe:
    def __init__(self, name, player):
        self.agent_id = self.name = name
        self.llm_client = SimpleNamespace(_player=player)
        self.loaded = None

    async def on_day(self, bus, current_date):
        self.loaded = bus._news_manager.news["id"].tolist()


def player(tmp_path, name, policy):
    path = tmp_path / (name + ".jsonl")
    metadata = {"type": "meta"}
    if policy is not None:
        metadata["news_load_policy"] = policy
    path.write_text(json.dumps(metadata), encoding="utf-8")
    return ReplayPlayer(path)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode,expected", [("fresh", [1]), ("legacy", []), ("current", [1]), ("mixed_live", [1])])
async def test_engine_uses_recording_contract_only_for_fully_recorded_runs(tmp_path, mode, expected):
    pd.DataFrame({"id": [1], "display_time": pd.to_datetime(["2024-03-04 09:00"])}).to_parquet(
        tmp_path / "news_cls.parquet", index=False,
    )
    policy = "inclusive_end_day_v2" if mode == "current" else None
    replay = None if mode == "fresh" else player(tmp_path, "recorded", policy)
    agents = [NewsProbe("probe", replay)]
    if mode == "mixed_live":
        agents.append(NewsProbe("live", None))
    engine = BacktestEngine(EngineConfig(dataset_dir=str(tmp_path)), data_provider=QuoteFixture())

    result = await engine.run(agents, date(2024, 3, 4), date(2024, 3, 4))

    assert all(agent.loaded == expected for agent in agents)
    expected_policy = "legacy_end_midnight_v1" if mode == "legacy" else "inclusive_end_day_v2"
    assert result.data_visibility["news"]["load_policy"] == expected_policy


@pytest.mark.asyncio
async def test_shared_preload_rejects_incompatible_replay_contracts(tmp_path):
    agents = [NewsProbe("old", player(tmp_path, "old", None)),
              NewsProbe("new", player(tmp_path, "new", "inclusive_end_day_v2"))]
    engine = BacktestEngine(EngineConfig(dataset_dir=str(tmp_path)), data_provider=QuoteFixture())

    with pytest.raises(ValueError, match="news.*policy"):
        await engine.run(agents, date(2024, 3, 4), date(2024, 3, 4))
