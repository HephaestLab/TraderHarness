"""Decision budgets count accepted requests, not transport or lifecycle events."""
import copy
import hashlib
import json
from types import SimpleNamespace

import pytest

from traderharness.codex.experiment_bridge import ExperimentOperations


@pytest.mark.parametrize("cached", [False, True])
def test_finish_uses_gateway_budget_and_repairs_legacy_cached_count(tmp_path, monkeypatch, cached):
    result = tmp_path / "result.json"
    result.write_text("{}", encoding="utf-8")
    digest = hashlib.sha256(result.read_bytes()).hexdigest()
    legacy = {"result_sha256": digest, "actual_decision_calls": 341, "review_complete": True,
              "review": {"reviewer": "independent", "reviews": []}, "audit_passed": True}
    document = {"runs": [{"run_id": "run-a", **({"assessment": legacy} if cached else {})}]}
    recorded = []
    store = SimpleNamespace(read=lambda _: copy.deepcopy(document),
                            record_assessment=lambda *args: recorded.append(args[-1]))
    managed = SimpleNamespace(artifact_dir=tmp_path, runner=SimpleNamespace(result_path=result))
    pack = {"source": {"result_sha256": digest}, "run": {"codex": {"action_count": 341}, "trading_days": 2},
            "agents": {"a": {"metrics": {"total_return_pct": 1, "max_drawdown_pct": 2}, "trade_reviews": []}}}
    (tmp_path / "review-pack.json").write_text(json.dumps(pack), encoding="utf-8")
    monkeypatch.setattr("traderharness.codex.experiment_bridge.read_checkpoint",
                        lambda _: {"engine": {"data_fingerprint": "fixture"}})
    audits = []

    class Operations(ExperimentOperations):
        @property
        def experiments(self):
            return store

        def _require_run(self, _):
            return managed

        def get_run_state(self, _):
            return {"status": "complete", "budget": {"accepted_calls": 85}}

        def audit_run(self, **_):
            audits.append(True)
            return {"passed": True, "replay_verification": {"passed": True}}

        def build_run_review(self, **_):
            return {"review_file": str(tmp_path / "review-pack.json"), "review_sha256": "fixture"}

    assessment = Operations().finish_experiment_run(experiment_id="experiment", run_id="run-a")["assessment"]
    assert assessment["actual_decision_calls"] == 85
    assert assessment["decision_calls_source"] == "gateway.accepted_calls"
    if cached:
        assert not audits and not recorded
        assert assessment["review_complete"] and assessment["review"] == legacy["review"]
        assert legacy["actual_decision_calls"] == 341
    else:
        assert recorded[-1] == assessment


def test_legacy_experiment_reads_show_actual_budget_without_rewriting_evidence():
    document = {"runs": [{"run_id": "run-a", "assessment": {"actual_decision_calls": 341}}]}

    class Operations(ExperimentOperations):
        @property
        def experiments(self):
            return SimpleNamespace(read=lambda _: copy.deepcopy(document))

        def get_run_state(self, _):
            return {"budget": {"accepted_calls": 85}}

    read = Operations().get_experiment(experiment_id="experiment")["experiment"]
    assert read["runs"][0]["assessment"]["actual_decision_calls"] == 85
    assert document["runs"][0]["assessment"]["actual_decision_calls"] == 341


@pytest.mark.parametrize("connected", [False, True])
def test_web_experiment_catalog_uses_budget_or_unknown_for_unavailable_run(tmp_path, monkeypatch, connected):
    from fastapi.testclient import TestClient

    from traderharness.codex.gateway import ExternalProtocolError
    from traderharness.codex.session import CodexSessionManager
    from traderharness.server.app import create_app

    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path))
    (tmp_path / "fixture" / "a").mkdir(parents=True)
    (tmp_path / "fixture" / "a" / "experiment.json").write_text("{}", encoding="utf-8")
    document = {"runs": [{"run_id": identifier, "assessment": {"actual_decision_calls": 341}}
                         for identifier in ("run-a", "missing")]}
    store = SimpleNamespace(root=tmp_path / "fixture", read=lambda _: copy.deepcopy(document))
    monkeypatch.setattr("traderharness.codex.experiment_bridge.ExperimentStore", lambda: store)

    def state(self, identifier):
        if identifier == "missing":
            raise ExternalProtocolError("run_not_found", "No gateway evidence")
        return {"budget": {"accepted_calls": 85}}

    monkeypatch.setattr(CodexSessionManager, "get_run_state", state)
    app = create_app(codex_manager=CodexSessionManager() if connected else None)
    response = TestClient(app).get("/api/experiments")
    assert response.status_code == 200
    rows = response.json()[0]["runs"]
    assert rows[0]["assessment"]["actual_decision_calls"] == 85
    assert rows[1]["assessment"]["actual_decision_calls"] is None
    assert rows[1]["assessment"]["decision_calls_source"] == "unavailable"
