from dataclasses import asdict
from datetime import date

import pytest

from traderharness.agents.execution_policy import CURRENT_POLICIES, LEGACY_POLICIES
from traderharness.codex.gateway import DecisionGateway
from traderharness.codex.runner import CodexBacktestRunner
from traderharness.codex.session import CodexSessionManager
from traderharness.core.checkpoint import read_checkpoint, write_checkpoint
from traderharness.core.runner import RunConfig
from traderharness.trajectory.bundle import ScopedReplayPlayer


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path / "home"))


def config(**kwargs):
    return RunConfig(start_date=date(2024, 3, 4), end_date=date(2024, 3, 4),
                     agents=[{"id": "policy-test"}], **kwargs)


def test_new_codex_bundle_and_agent_declare_identical_policy(tmp_path):
    runner = CodexBacktestRunner(config(), run_id="run-policy", artifact_dir=tmp_path,
                                gateway=DecisionGateway(run_id="run-policy", artifact_dir=tmp_path))
    agent = runner._build_agents()[0]
    assert {key: getattr(agent, key) for key in CURRENT_POLICIES} == CURRENT_POLICIES
    path = runner._save_replay_bundle()
    player = ScopedReplayPlayer(path.parent)
    assert {key: getattr(player.manifest, key) for key in CURRENT_POLICIES} == CURRENT_POLICIES
    assert player.scope("policy-test").execution_policy_declarations == CURRENT_POLICIES


def test_recovered_undeclared_codex_run_remains_legacy_without_rewrite(tmp_path):
    saved_config = asdict(config())
    for key in LEGACY_POLICIES:
        saved_config.pop(key, None)
    saved = tmp_path / "run-config.json"
    write_checkpoint(saved, {"config": saved_config})
    original = saved.read_bytes()
    runner = CodexBacktestRunner(config(), run_id="run-policy", artifact_dir=tmp_path,
                                gateway=DecisionGateway(run_id="run-policy", artifact_dir=tmp_path))
    agent = runner._build_agents()[0]
    assert {key: getattr(agent, key) for key in LEGACY_POLICIES} == LEGACY_POLICIES
    assert saved.read_bytes() == original


@pytest.mark.parametrize("policies", [None, CURRENT_POLICIES])
def test_saved_idempotent_request_uses_its_saved_policy_without_mutating(tmp_path, monkeypatch, policies):
    requested = config()
    saved_config = asdict(requested)
    for key in LEGACY_POLICIES:
        saved_config.pop(key)
    if policies:
        saved_config.update(policies)
    path = tmp_path / "run-config.json"
    write_checkpoint(path, {"config": saved_config})
    before = path.read_bytes()
    manager = CodexSessionManager()
    monkeypatch.setattr(manager, "get_run_state", lambda run_id: {"run_id": run_id})
    assert manager._start_configured_run(requested, "same-run", tmp_path, ["policy-test"]) == {"run_id": "same-run"}
    assert path.read_bytes() == before
    assert read_checkpoint(path)["config"] == saved_config
