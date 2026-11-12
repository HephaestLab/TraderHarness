from traderharness.server.app import RunRequest
from traderharness.server.run_manager import RunManager


def test_fixed_rule_demo_is_a_separate_frozen_replay_with_honest_provenance():
    runner = RunManager._build_runner(
        RunRequest(
            agents=["pit-fixed-policy"],
            start_date="2022-03-14",
            end_date="2022-03-15",
            initial_cash=100000,
            mask_dates=True,
            mask_entities=True,
            entity_mask_seed=42,
            replay=True,
        ),
        "demo-contract",
    )
    config = runner._persisted_config()
    assert config["prompt_contract_version"] == "v13"
    assert config["provenance"]["decision_source"] == "offline_fixed_rule"
    assert config["provenance"]["visibility_policy"] == "announcement_available_at_v1"
    assert config["provenance"]["model_calls"] == 0
    assert config["agent_cards"]["pit-fixed-policy"]["model"] == "offline-visible-rule"
    player = runner._build_agents()[0].llm_client._player
    assert player.total_entries == 20


def test_fixed_rule_demo_rejects_changed_execution_parameters():
    import pytest

    with pytest.raises(ValueError, match="固定规则演示"):
        RunManager._build_runner(
            RunRequest(
                agents=["pit-fixed-policy"],
                start_date="2024-03-14",
                end_date="2024-03-14",
                replay=True,
            ),
            "changed-demo",
        )
