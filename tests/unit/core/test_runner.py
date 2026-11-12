"""BacktestRunner agent construction — v1 single-file replay stays limited to
one executor agent; a Replay Bundle directory unlocks multi-agent replay,
matching each agent's cassette to its own agent id.
"""

from datetime import date

import pytest

from traderharness.core.runner import BacktestRunner, RunConfig
from traderharness.trajectory.bundle import (
    AgentManifestEntry,
    ReplayBundleManifest,
    ScopedReplayRecorder,
)


def _make_bundle(tmp_path, agent_ids: list[str]) -> "Path":  # noqa: F821
    recorder = ScopedReplayRecorder()
    for agent_id in agent_ids:
        recorder.scope(agent_id).record_llm_call(
            messages=[{"role": "user", "content": f"{agent_id} prompt"}],
            tools=None,
            output={"role": "assistant", "content": f"{agent_id} response"},
        )
    manifest = ReplayBundleManifest(
        start_date=date(2024, 3, 4),
        end_date=date(2024, 3, 4),
        agents=[AgentManifestEntry(id=agent_id) for agent_id in agent_ids],
    )
    bundle_dir = tmp_path / "bundle"
    recorder.save_bundle(bundle_dir, manifest)
    return bundle_dir


class TestBundleMultiAgentReplay:
    def test_agent_execution_controls_are_propagated(self, tmp_path):
        from traderharness.trajectory.replay import ReplayRecorder

        cassette = tmp_path / "controls.jsonl"
        ReplayRecorder().save(cassette)
        config = RunConfig(
            start_date=date(2024, 3, 4),
            end_date=date(2024, 3, 4),
            agents=[
                {
                    "id": "controlled",
                    "require_structured_plan": True,
                    "minimum_holding_days": 5,
                    "research_interval_days": 5,
                    "sandbox_pre_market_only": True,
                    "sandbox_max_calls_per_day": 2,
                }
            ],
            replay_path=cassette,
        )

        agent = BacktestRunner(config)._build_agents()[0]

        assert agent.require_structured_plan is True
        assert agent.minimum_holding_days == 5
        assert agent.research_interval_days == 5
        assert agent.sandbox_pre_market_only is True
        assert agent.sandbox_max_calls_per_day == 2

    def test_bundle_directory_builds_one_agent_per_config_scoped_by_id(self, tmp_path):
        bundle_dir = _make_bundle(tmp_path, ["trend-breakout", "quality-compounder"])
        config = RunConfig(
            start_date=date(2024, 3, 4),
            end_date=date(2024, 3, 4),
            agents=[
                {"id": "trend-breakout", "name": "Trend Breakout"},
                {"id": "quality-compounder", "name": "Quality Compounder"},
            ],
            replay_path=bundle_dir,
        )
        runner = BacktestRunner(config)

        agents = runner._build_agents()

        assert {a.agent_id for a in agents} == {"trend-breakout", "quality-compounder"}
        for agent in agents:
            assert agent.llm_client._player is not None

    def test_single_file_cassette_still_limited_to_one_agent(self, tmp_path):
        from traderharness.trajectory.replay import ReplayRecorder

        cassette = tmp_path / "legacy.jsonl"
        ReplayRecorder().save(cassette)
        config = RunConfig(
            start_date=date(2024, 3, 4),
            end_date=date(2024, 3, 4),
            agents=[{"id": "a"}, {"id": "b"}],
            replay_path=cassette,
        )
        runner = BacktestRunner(config)

        with pytest.raises(ValueError, match="exactly one"):
            runner._build_agents()

    def test_replay_propagates_prompt_contract_version_to_agents(self, tmp_path):
        """Regression: the server/demo path built ToolAgents without the
        cassette's prompt_contract_version, so a v2-recorded cassette fell
        back to the legacy player heuristic (contract suppressed) and every
        replay through the Web UI mismatched at LLM call 0."""
        from traderharness.agents.tool_agent import CONTRACT_VERSION
        from traderharness.trajectory.replay import ReplayRecorder

        cassette = tmp_path / "v2.jsonl"
        ReplayRecorder(prompt_contract_version=CONTRACT_VERSION).save(cassette)
        config = RunConfig(
            start_date=date(2024, 3, 4),
            end_date=date(2024, 3, 4),
            agents=[{"id": "momentum-dragon"}],
            replay_path=cassette,
        )

        agents = BacktestRunner(config)._build_agents()

        assert agents[0].prompt_contract_version == CONTRACT_VERSION

    def test_bundle_replay_propagates_manifest_contract_version(self, tmp_path):
        from traderharness.agents.tool_agent import CONTRACT_VERSION

        recorder = ScopedReplayRecorder()
        recorder.scope("trend-breakout").record_llm_call(
            messages=[{"role": "user", "content": "prompt"}],
            tools=None,
            output={"role": "assistant", "content": "response"},
        )
        manifest = ReplayBundleManifest(
            start_date=date(2024, 3, 4),
            end_date=date(2024, 3, 4),
            agents=[AgentManifestEntry(id="trend-breakout")],
            prompt_contract_version=CONTRACT_VERSION,
        )
        bundle_dir = tmp_path / "bundle"
        recorder.save_bundle(bundle_dir, manifest)
        config = RunConfig(
            start_date=date(2024, 3, 4),
            end_date=date(2024, 3, 4),
            agents=[{"id": "trend-breakout"}],
            replay_path=bundle_dir,
        )

        agents = BacktestRunner(config)._build_agents()

        assert agents[0].prompt_contract_version == CONTRACT_VERSION

    def test_bundle_directory_resolves_entity_mask_style_from_manifest(self, tmp_path):
        bundle_dir = _make_bundle(tmp_path, ["trend-breakout"])
        manifest_path = bundle_dir / "manifest.json"
        manifest = ReplayBundleManifest.load(manifest_path)
        manifest.entity_mask_style = "opaque"
        manifest.save(manifest_path)
        config = RunConfig(
            start_date=date(2024, 3, 4),
            end_date=date(2024, 3, 4),
            agents=[{"id": "trend-breakout"}],
            replay_path=bundle_dir,
        )

        assert BacktestRunner(config)._resolved_entity_mask_style() == "opaque"

    def test_bundle_missing_agent_scope_raises_file_not_found(self, tmp_path):
        bundle_dir = _make_bundle(tmp_path, ["trend-breakout"])
        config = RunConfig(
            start_date=date(2024, 3, 4),
            end_date=date(2024, 3, 4),
            agents=[{"id": "trend-breakout"}, {"id": "unknown-agent"}],
            replay_path=bundle_dir,
        )
        runner = BacktestRunner(config)

        with pytest.raises(FileNotFoundError):
            runner._build_agents()

    def test_masked_result_provenance_does_not_leak_date_from_replay_filename(self, tmp_path):
        cassette = tmp_path / "agent_2024-03-04.jsonl"
        cassette.write_text("", encoding="utf-8")
        config = RunConfig(
            start_date=date(2024, 3, 4),
            end_date=date(2024, 3, 4),
            agents=[{"id": "trend-breakout"}],
            replay_path=cassette,
            mask_dates=True,
        )

        persisted = BacktestRunner(config)._persisted_config()

        assert persisted["provenance"]["artifact"] == "agent_D+0.jsonl"
        assert "2024-03-04" not in str(persisted["provenance"])


class TestLLMCredentialWiring:
    """Server-side runs must resolve credentials via llm_settings
    (env > settings.json > default) instead of relying on env only."""

    @pytest.fixture(autouse=True)
    def _isolated(self, tmp_path, monkeypatch):
        monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path))
        for var in ("DEEPSEEK_API_KEY", "DEEPSEEK_BASE_URL"):
            monkeypatch.delenv(var, raising=False)

    def _capture_clients(self, monkeypatch) -> list[dict]:
        captured: list[dict] = []

        class FakeLLMClient:
            def __init__(self, **kwargs):
                captured.append(kwargs)

        class FakeToolAgent:
            def __init__(self, **kwargs):
                self.agent_id = kwargs["agent_id"]

        monkeypatch.setattr("traderharness.agents.llm_client.LLMClient", FakeLLMClient)
        monkeypatch.setattr("traderharness.agents.tool_agent.ToolAgent", FakeToolAgent)
        return captured

    def test_non_replay_agents_receive_settings_credentials(self, monkeypatch):
        from traderharness.config.llm_settings import save_llm_settings

        save_llm_settings(api_key="sk-fromsettings", base_url="https://proxy.example.com/v1")
        captured = self._capture_clients(monkeypatch)
        config = RunConfig(
            start_date=date(2024, 3, 4),
            end_date=date(2024, 3, 4),
            agents=[{"id": "agent-a", "model": "deepseek-chat"}],
        )

        BacktestRunner(config)._build_agents()

        assert captured[0]["api_key"] == "sk-fromsettings"
        assert captured[0]["base_url"] == "https://proxy.example.com/v1"

    def test_non_replay_agents_fall_back_to_deepseek_default_base_url(self, monkeypatch):
        captured = self._capture_clients(monkeypatch)
        config = RunConfig(
            start_date=date(2024, 3, 4),
            end_date=date(2024, 3, 4),
            agents=[{"id": "agent-a"}],
        )

        BacktestRunner(config)._build_agents()

        assert captured[0]["api_key"] == ""
        assert captured[0]["base_url"] == "https://api.deepseek.com"

    def test_replay_agents_keep_replay_key(self, tmp_path, monkeypatch):
        from traderharness.trajectory.replay import ReplayRecorder

        cassette = tmp_path / "cassette.jsonl"
        ReplayRecorder().save(cassette)
        captured = self._capture_clients(monkeypatch)
        config = RunConfig(
            start_date=date(2024, 3, 4),
            end_date=date(2024, 3, 4),
            agents=[{"id": "agent-a"}],
            replay_path=cassette,
        )

        BacktestRunner(config)._build_agents()

        assert captured[0]["api_key"] == "replay"
