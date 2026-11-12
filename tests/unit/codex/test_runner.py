from __future__ import annotations

from datetime import date

from traderharness.codex.gateway import DecisionGateway
from traderharness.codex.runner import CodexBacktestRunner
from traderharness.core.runner import RunConfig


def test_codex_runner_builds_external_clients_without_provider_credentials(tmp_path, monkeypatch):
    captured = []

    class FakeToolAgent:
        def __init__(self, **kwargs):
            captured.append(kwargs)
            self.agent_id = kwargs["agent_id"]
            self._loop = type("Loop", (), {"cancel_check": None})()

    monkeypatch.setattr("traderharness.agents.tool_agent.ToolAgent", FakeToolAgent)
    config = RunConfig(
        start_date=date(2024, 3, 4),
        end_date=date(2024, 3, 4),
        agents=[{"id": "agent-a", "name": "Agent A", "model": "must-not-be-used"}],
    )
    gateway = DecisionGateway(run_id="run-test", artifact_dir=tmp_path)

    runner = CodexBacktestRunner(config, run_id="run-test", gateway=gateway, artifact_dir=tmp_path)
    agents = runner._build_agents()

    assert len(agents) == 1
    assert captured[0]["llm_client"].model == "codex-host"
    assert captured[0]["llm_client"]._api_key is None
    assert captured[0]["prompt_contract_version"] == "v13"
    assert captured[0]["llm_client"].gateway is gateway
    assert agents[0]._loop.cancel_check is not None


def test_codex_result_provenance_never_contains_a_provider_key(tmp_path):
    config = RunConfig(
        start_date=date(2024, 3, 4),
        end_date=date(2024, 3, 4),
        agents=[{"id": "agent-a", "name": "Agent A"}],
    )
    gateway = DecisionGateway(run_id="run-test", artifact_dir=tmp_path)
    runner = CodexBacktestRunner(config, run_id="run-test", gateway=gateway, artifact_dir=tmp_path)

    persisted = runner._persisted_config()

    assert persisted["decision_provider"] == "codex_host"
    assert persisted["provenance"]["mode"] == "codex_host"
    assert persisted["provenance"]["traderharness_version"]
    assert "api_key" not in str(persisted).lower()


def test_codex_result_records_host_model_and_exact_agent_card_snapshot(tmp_path):
    card = {
        "id": "agent-a",
        "name": "Agent A",
        "persona": "Only buy confirmed breakouts and always define invalidation.",
        "model": "ignored-provider-model",
    }
    config = RunConfig(
        start_date=date(2024, 3, 4),
        end_date=date(2024, 3, 4),
        agents=[card],
        codex_model="gpt-5.6-terra",
        codex_reasoning_effort="medium",
    )
    gateway = DecisionGateway(run_id="run-test", artifact_dir=tmp_path)
    runner = CodexBacktestRunner(
        config,
        run_id="run-test",
        gateway=gateway,
        artifact_dir=tmp_path,
    )

    persisted = runner._persisted_config()

    assert persisted["codex_model"] == "gpt-5.6-terra"
    assert persisted["codex_reasoning_effort"] == "medium"
    assert persisted["agent_cards"]["agent-a"] == card
