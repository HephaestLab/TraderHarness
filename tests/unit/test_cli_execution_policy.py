"""CLI policy propagation through injected, non-model recording workflows."""

import json
from datetime import date
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from traderharness.agents.agent_card import AgentCard
from traderharness.agents.execution_policy import CURRENT_POLICIES, LEGACY_POLICIES
from traderharness.cli import main
from traderharness.trajectory.bundle import ReplayBundleManifest, ScopedReplayRecorder
from traderharness.trajectory.replay import ReplayPlayer, ReplayRecorder


@pytest.fixture
def workflow(monkeypatch, tmp_path):
    from traderharness.core.engine import BacktestEngine

    captured = {"agents": [], "configs": [], "load_cards": []}
    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fixture-key")
    monkeypatch.setattr("traderharness.results.RESULTS_DIR", tmp_path)
    monkeypatch.setattr("traderharness.config.llm_settings.resolve_llm_credentials",
                        lambda *args: ("fixture-key", None))
    def load_card(agent_id):
        captured["load_cards"].append(agent_id)
        return AgentCard(id=agent_id, name=agent_id, model="fixture-model")
    monkeypatch.setattr("traderharness.agents.agent_card.load_card", load_card)
    async def run_engine(self, agents, start_date, end_date, **kwargs):
        captured["agents"].extend(agents)
        for agent in agents:
            recorder = getattr(agent.llm_client, "_recorder", None)
            if recorder is not None:
                recorder.record_llm_call(messages=[{"role": "user", "content": "fixture input"}],
                                         tools=[], output={"role": "assistant", "content": "hold"})
        if len(agents) > 1 and not captured.get("allow_compare_save"):
            raise RuntimeError("stop-after-compare-policy-capture")
        return SimpleNamespace(trading_days=1, agent_data={})
    def result_document(result, *, config, **kwargs):
        captured["configs"].append(dict(config))
        return {"config": config, "agent_data": {config["agent_id"]: {
            "metrics": {"total_return_pct": 0, "sharpe_ratio": 0, "max_drawdown_pct": 0, "total_trades": 0},
            "vs_benchmark": None}}}
    monkeypatch.setattr(BacktestEngine, "run", run_engine)
    monkeypatch.setattr("traderharness.metrics.benchmark.load_csi300_curve", lambda *args, **kwargs: [])
    monkeypatch.setattr("traderharness.run_results.build_result_document", result_document)
    monkeypatch.setattr("traderharness.audit.audit_artifacts", lambda *args, **kwargs: {"passed": True})
    return captured


def _run_arguments(agent="one"):
    return ["run", "--agent", agent, "--start", "2024-03-04", "--end", "2024-03-04"]


def _policies(agent):
    return {key: getattr(agent, key) for key in LEGACY_POLICIES}


def test_cli_card_new_run_explicitly_selects_current(workflow):
    result = CliRunner().invoke(main, _run_arguments())
    assert result.exit_code == 0, result.output
    assert _policies(workflow["agents"][0]) == CURRENT_POLICIES
    assert {key: workflow["configs"][0][key] for key in CURRENT_POLICIES} == CURRENT_POLICIES


def test_cli_yaml_new_run_explicitly_selects_current(workflow, tmp_path):
    path = tmp_path / "persona.yaml"
    path.write_text("id: yaml-agent\nname: YAML\nmodel: fixture-model\npersona: local fixture\n", "utf-8")
    result = CliRunner().invoke(main, _run_arguments(str(path)))
    assert result.exit_code == 0, result.output
    assert _policies(workflow["agents"][0]) == CURRENT_POLICIES


@pytest.mark.parametrize("suffix", [".jsonl", ""])
def test_cli_recording_persists_current_policy_at_actual_save_boundary(workflow, tmp_path, suffix):
    path = tmp_path / ("recording" + suffix)
    result = CliRunner().invoke(main, [*_run_arguments(), "--record-replay", str(path)])
    assert result.exit_code == 0, result.output
    if suffix:
        player = ReplayPlayer(path)
    else:
        manifest = ReplayBundleManifest.load(path / "manifest.json")
        assert manifest.execution_policy_declarations == CURRENT_POLICIES
        player = ReplayPlayer(path / "agents/one.jsonl")
    assert player.execution_policy_declarations == CURRENT_POLICIES
    assert player.prompt_contract_version == workflow["agents"][0].prompt_contract_version


def test_cli_compare_new_agents_explicitly_select_current(workflow):
    result = CliRunner().invoke(main, ["compare", "--agent", "one", "--agent", "two",
                                     "--start", "2024-03-04", "--end", "2024-03-04"])
    assert result.exit_code == 1
    assert len(workflow["agents"]) == 2
    assert all(_policies(agent) == CURRENT_POLICIES for agent in workflow["agents"])


@pytest.mark.parametrize("bundle", [False, True])
def test_cli_old_recording_remains_legacy_and_byte_identical(workflow, tmp_path, bundle):
    path = tmp_path / ("old_bundle" if bundle else "old.jsonl")
    if bundle:
        recorder = ScopedReplayRecorder()
        recorder.scope("one")
        recorder.save_bundle(path, ReplayBundleManifest(start_date=date(2024, 3, 4), end_date=date(2024, 3, 4)))
        before = {item.relative_to(path): item.read_bytes() for item in path.rglob("*") if item.is_file()}
    else:
        ReplayRecorder().save(path)
        before = path.read_bytes()
    result = CliRunner().invoke(main, [*_run_arguments(), "--replay", str(path)])
    assert result.exit_code == 0, result.output
    assert _policies(workflow["agents"][0]) == LEGACY_POLICIES
    assert not (set(LEGACY_POLICIES) & workflow["configs"][0].keys())
    after = ({item.relative_to(path): item.read_bytes() for item in path.rglob("*") if item.is_file()}
             if bundle else path.read_bytes())
    assert before == after


def test_cli_explicit_recording_policy_conflict_rejects_before_agent_creation(workflow, tmp_path):
    path = tmp_path / "current.jsonl"
    ReplayRecorder(**CURRENT_POLICIES).save(path)
    result = CliRunner().invoke(main, [*_run_arguments(), "--replay", str(path),
                                     "--security-resolution-policy", "exact_v1"])
    assert result.exit_code == 2
    assert "policy conflict" in result.output
    assert workflow["load_cards"] == []
    assert workflow["agents"] == []


def test_cli_compare_actual_save_boundary_persists_matching_scope_policies(workflow, tmp_path, monkeypatch):
    workflow["allow_compare_save"] = True
    def stop_after_recording(*args, **kwargs):
        raise RuntimeError("stop-after-bundle-save")
    monkeypatch.setattr("traderharness.metrics.benchmark.load_csi300_curve", stop_after_recording)
    path = tmp_path / "comparison_bundle"
    result = CliRunner().invoke(main, ["compare", "--agent", "one", "--agent", "two",
                                     "--start", "2024-03-04", "--end", "2024-03-04",
                                     "--record-replay", str(path)])
    assert result.exit_code == 1
    assert str(result.exception) == "stop-after-bundle-save"
    manifest = ReplayBundleManifest.load(path / "manifest.json")
    assert manifest.execution_policy_declarations == CURRENT_POLICIES
    for name in ("one", "two"):
        player = ReplayPlayer(path / "agents" / (name + ".jsonl"))
        assert player.execution_policy_declarations == CURRENT_POLICIES
        assert player.prompt_contract_version == manifest.prompt_contract_version


@pytest.mark.parametrize("bundle", [False, True])
def test_cli_current_replay_propagates_recording_policies_and_prompt(workflow, tmp_path, bundle):
    path = tmp_path / ("current_bundle" if bundle else "current.jsonl")
    if bundle:
        recorder = ScopedReplayRecorder(**CURRENT_POLICIES)
        recorder.scope("one")
        recorder.save_bundle(path, ReplayBundleManifest(start_date=date(2024, 3, 4), end_date=date(2024, 3, 4),
                                                        prompt_contract_version="v13", **CURRENT_POLICIES))
    else:
        ReplayRecorder(prompt_contract_version="v13", **CURRENT_POLICIES).save(path)
    result = CliRunner().invoke(main, [*_run_arguments(), "--replay", str(path)])
    assert result.exit_code == 0, result.output
    assert _policies(workflow["agents"][0]) == CURRENT_POLICIES
    assert workflow["agents"][0].prompt_contract_version == "v13"


def test_cli_compare_scope_conflict_rejects_before_loading_cards(workflow, tmp_path):
    path = tmp_path / "invalid_bundle"
    recorder = ScopedReplayRecorder()
    recorder.scope("one")
    recorder.scope("two")
    recorder.save_bundle(path, ReplayBundleManifest(start_date=date(2024, 3, 4), end_date=date(2024, 3, 4)))
    meta = path / "manifest.json"
    payload = json.loads(meta.read_text("utf-8"))
    payload.update(CURRENT_POLICIES)
    meta.write_text(json.dumps(payload), "utf-8")
    result = CliRunner().invoke(main, ["compare", "--agent", "one", "--agent", "two",
                                     "--start", "2024-03-04", "--end", "2024-03-04", "--replay", str(path)])
    assert result.exit_code == 2
    assert "policy conflict" in result.output
    assert workflow["load_cards"] == []


def test_cli_can_explicitly_create_legacy_without_changing_implicit_old_recordings(workflow):
    result = CliRunner().invoke(main, [*_run_arguments(), "--security-resolution-policy", "exact_v1",
                                     "--phase-input-policy", "recorded_messages_v1"])
    assert result.exit_code == 0, result.output
    assert _policies(workflow["agents"][0]) == LEGACY_POLICIES


def test_cli_unknown_policy_is_rejected_before_loading_card(workflow):
    result = CliRunner().invoke(main, [*_run_arguments(), "--phase-input-policy", "unknown"])
    assert result.exit_code == 2
    assert workflow["load_cards"] == []
