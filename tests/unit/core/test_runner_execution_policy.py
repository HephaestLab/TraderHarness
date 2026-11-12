"""Creation and replay select immutable input contracts before model execution."""
from dataclasses import asdict
from datetime import date

import pytest

from traderharness.agents.execution_policy import CURRENT_POLICIES, LEGACY_POLICIES
from traderharness.core.runner import BacktestRunner, RunConfig
from traderharness.trajectory.replay import ReplayRecorder


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path / "home"))


def config(**kwargs):
    return RunConfig(start_date=date(2024, 3, 4), end_date=date(2024, 3, 4),
                     agents=[{"id": "policy-test"}], **kwargs)


@pytest.mark.parametrize("policies", [LEGACY_POLICIES, CURRENT_POLICIES])
def test_recorded_policy_reaches_agent_loop_and_checkpoint(tmp_path, policies):
    path = tmp_path / "recording.jsonl"
    ReplayRecorder(**policies).save(path)
    runner = BacktestRunner(config(replay_path=path))
    agent = runner._build_agents()[0]
    assert {key: getattr(agent, key) for key in policies} == policies
    assert agent._loop.phase_input_policy == policies["phase_input_policy"]
    identity = agent.checkpoint_identity()
    if policies == CURRENT_POLICIES:
        assert identity["execution_policies"] == policies
        assert {key: runner._persisted_config()[key] for key in policies} == policies
    else:
        assert "execution_policies" not in identity
        assert not any(key in runner._persisted_config() for key in policies)


def test_absent_old_recording_is_explicit_legacy_without_rewriting(tmp_path):
    path = tmp_path / "old.jsonl"
    ReplayRecorder().save(path)
    before = path.read_bytes()
    agent = BacktestRunner(config(replay_path=path))._build_agents()[0]
    assert {key: getattr(agent, key) for key in LEGACY_POLICIES} == LEGACY_POLICIES
    assert path.read_bytes() == before


def test_new_run_resolves_current_policies_before_credentials(monkeypatch):
    captured = []
    monkeypatch.setattr("traderharness.agents.llm_client.LLMClient", lambda **kwargs: object())
    monkeypatch.setattr("traderharness.agents.tool_agent.ToolAgent", lambda **kwargs: captured.append(kwargs))
    runner = BacktestRunner(config())
    runner._build_agents()
    assert {key: captured[0][key] for key in CURRENT_POLICIES} == CURRENT_POLICIES
    assert {key: runner._persisted_config()[key] for key in CURRENT_POLICIES} == CURRENT_POLICIES


def test_explicit_config_cannot_reinterpret_old_recording(tmp_path):
    path = tmp_path / "old.jsonl"
    ReplayRecorder().save(path)
    requested = config(replay_path=path, **CURRENT_POLICIES)
    with pytest.raises(ValueError, match="conflict"):
        BacktestRunner(requested)._build_agents()
    assert asdict(requested)["phase_input_policy"] == CURRENT_POLICIES["phase_input_policy"]


def test_direct_agent_uses_recording_declaration_and_rejects_override(tmp_path):
    from traderharness.agents.llm_client import LLMClient
    from traderharness.agents.tool_agent import ToolAgent
    from traderharness.trajectory.replay import ReplayPlayer

    path = tmp_path / "new.jsonl"
    ReplayRecorder(**CURRENT_POLICIES).save(path)
    client = LLMClient(api_key="replay", replay_player=ReplayPlayer(path))
    agent = ToolAgent("direct", "Direct", client)
    assert {key: getattr(agent, key) for key in CURRENT_POLICIES} == CURRENT_POLICIES
    with pytest.raises(ValueError, match="conflict"):
        ToolAgent("override", "Override", client, **LEGACY_POLICIES)
