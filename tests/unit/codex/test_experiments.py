"""Experiment orchestration contracts. All run results here are explicit fixtures."""

import pytest

from traderharness.codex.strategies import StrategyStore


def setup(tmp_path):
    from traderharness.codex.experiments import ExperimentStore

    strategies = StrategyStore(tmp_path / "agents")
    baseline = strategies.create({"id": "volume-test", "name": "Test", "persona": "fixture"})["card"]
    store = ExperimentStore(tmp_path / "experiments", strategies=strategies)
    return store, baseline["id"]


def test_split_and_budget_are_frozen_and_launch_is_reserved_before_callback(tmp_path):
    store, baseline = setup(tmp_path)
    with pytest.raises(ValueError, match="overlap"):
        store.create(
            baseline_id=baseline,
            discovery_start="2024-03-01",
            discovery_end="2024-03-14",
            validation_start="2024-03-14",
            validation_end="2024-03-29",
        )
    experiment = store.create(
        baseline_id=baseline,
        discovery_start="2024-03-01",
        discovery_end="2024-03-14",
        validation_start="2024-03-15",
        validation_end="2024-03-29",
    )
    seen = []

    def launch(**arguments):
        seen.append(arguments)
        assert len(store.read(experiment["id"])["runs"]) == 1
        return {"run_id": "run_fixture"}

    first = store.start_run(experiment["id"], stage="baseline", launch=launch)
    again = store.start_run(experiment["id"], stage="baseline", launch=launch)
    assert first["run_id"] == again["run_id"]
    assert len(seen) == 1
    assert seen[0]["mask_dates"] and seen[0]["mask_entities"]
    assert seen[0]["agent_ids"] == [baseline]
    assert store.read(experiment["id"])["reserved_decision_calls"] == 1000


def test_candidate_requires_audited_baseline_and_holdout_freezes_candidates(tmp_path):
    store, baseline = setup(tmp_path)
    experiment = store.create(
        baseline_id=baseline,
        discovery_start="2024-03-01",
        discovery_end="2024-03-14",
        validation_start="2024-03-15",
        validation_end="2024-03-29",
    )
    with pytest.raises(ValueError, match="baseline"):
        store.propose(experiment["id"], card_data={"persona": "new"}, hypothesis="filter noise")


def test_insufficient_sample_cannot_be_promoted_on_higher_return():
    from traderharness.codex.experiments import assess_candidate

    baseline = {"return_pct": 2, "drawdown_pct": 3, "completed_exits": 5}
    candidate = {"return_pct": 10, "drawdown_pct": 1, "completed_exits": 1}
    policy = {
        "min_validation_days": 20,
        "min_completed_exits": 5,
        "min_return_improvement_pct": 0,
        "max_drawdown_increase_pct": 0,
    }
    result = assess_candidate(
        baseline, candidate, validation_days=2, policy=policy, evidence_complete=True, validation_fresh=True
    )
    assert result["verdict"] == "insufficient_evidence"
    result = assess_candidate(
        baseline,
        {**candidate, "completed_exits": 8},
        validation_days=30,
        policy=policy,
        evidence_complete=True,
        validation_fresh=False,
    )
    assert result["verdict"] == "insufficient_evidence"


def test_holdout_freezes_versions_and_launch_retry_does_not_spend_twice(tmp_path, monkeypatch):
    store, baseline = setup(tmp_path)
    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path))
    experiment = store.create(
        baseline_id=baseline,
        discovery_start="2024-03-01",
        discovery_end="2024-03-14",
        validation_start="2024-03-15",
        validation_end="2024-03-29",
        max_runs=3,
    )
    def launch(**args):
        return {"run_id": args["request_id"]}
    first = store.start_run(experiment["id"], stage="baseline", launch=launch)
    store.record_assessment(experiment["id"], first["run_id"], {"audit_passed": True})
    candidate = store.propose(
        experiment["id"], card_data={"persona": "Require a retest"}, hypothesis="Filter false breaks"
    )
    second = store.start_run(experiment["id"], stage="candidate", candidate_id=candidate["card"]["id"], launch=launch)
    store.record_assessment(experiment["id"], second["run_id"], {"audit_passed": True})

    def crash(**arguments):
        raise OSError("lost response")

    with pytest.raises(OSError):
        store.start_run(experiment["id"], stage="validation", candidate_id=candidate["card"]["id"], launch=crash)
    before = store.read(experiment["id"])
    assert before["holdout_opened"]
    assert before["validation_fresh"]
    retried = store.start_run(experiment["id"], stage="validation", candidate_id=candidate["card"]["id"], launch=launch)
    assert retried["arguments"]["agent_ids"] == [baseline, candidate["card"]["id"]]
    assert store.read(experiment["id"])["reserved_decision_calls"] == before["reserved_decision_calls"]
    with pytest.raises(ValueError, match="opened"):
        store.propose(experiment["id"], card_data={"persona": "Try again"}, hypothesis="Second guess")
