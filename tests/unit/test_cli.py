"""CLI surface contracts."""

import json
from pathlib import Path

from click.testing import CliRunner

from traderharness import __version__
from traderharness.cli import main


def test_cli_version_reflects_package_version_not_hardcoded():
    result = CliRunner().invoke(main, ["--version"])

    assert result.exit_code == 0
    assert __version__ in result.output
    # Guard against regressing to the old hardcoded "0.1.0".
    if __version__ != "0.1.0":
        assert "0.1.0" not in result.output


def test_run_persists_resolved_model_not_hardcoded_default(monkeypatch, tmp_path):
    """The persisted run config must reflect the agent's actual model.

    momentum-dragon's card model is deepseek-v4-pro; if the CLI hardcodes
    "deepseek-chat" as the persisted default, this assertion catches it.
    """
    from traderharness.core.engine import BacktestEngine

    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    monkeypatch.setattr("traderharness.results.RESULTS_DIR", tmp_path)

    async def _boom(self, *args, **kwargs):
        raise RuntimeError("stop-before-backtest")

    monkeypatch.setattr(BacktestEngine, "run", _boom)

    result = CliRunner().invoke(
        main,
        [
            "run",
            "--agent",
            "momentum-dragon",
            "--start",
            "2024-03-14",
            "--end",
            "2024-03-14",
        ],
    )

    assert result.exit_code == 1
    saved_files = list(tmp_path.glob("*_result.json"))
    assert len(saved_files) == 1
    saved = json.loads(saved_files[0].read_text(encoding="utf-8"))
    assert saved["config"]["model"] == "deepseek-v4-pro"
    assert saved["config"]["model"] != "deepseek-chat"
    assert saved["config"]["agent_cards"]["momentum-dragon"]["id"] == "momentum-dragon"
    assert saved["config"]["agent_cards"]["momentum-dragon"]["persona"]


def test_run_propagates_all_agent_card_execution_controls(monkeypatch, tmp_path):
    from traderharness.agents.tool_agent import ToolAgent
    from traderharness.core.engine import BacktestEngine

    captured = {}
    original_init = ToolAgent.__init__

    def spy_init(self, *args, **kwargs):
        captured.update(kwargs)
        original_init(self, *args, **kwargs)

    async def _boom(self, *args, **kwargs):
        raise RuntimeError("stop-before-backtest")

    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    monkeypatch.setattr("traderharness.results.RESULTS_DIR", tmp_path)
    monkeypatch.setattr(ToolAgent, "__init__", spy_init)
    monkeypatch.setattr(BacktestEngine, "run", _boom)

    result = CliRunner().invoke(
        main,
        [
            "run",
            "--agent",
            "behavioral-cycle",
            "--start",
            "2024-03-14",
            "--end",
            "2024-03-14",
        ],
    )

    assert result.exit_code == 1
    assert captured["require_structured_plan"] is True
    assert captured["require_decision_card"] is True
    assert captured["minimum_holding_days"] == 0
    assert captured["research_interval_days"] == 5
    assert captured["sandbox_pre_market_only"] is True
    assert captured["sandbox_max_calls_per_day"] == 2
    assert captured["watchlist_ttl_days"] == 10
    assert captured["max_active_memories"] == 24
    assert captured["max_daily_memories"] == 2


def test_run_exposes_entity_masking_controls():
    result = CliRunner().invoke(main, ["run", "--help"])

    assert result.exit_code == 0
    assert "--mask-dates" in result.output
    assert "--no-mask-dates" in result.output
    assert "--mask-entities" in result.output
    assert "--no-mask-entities" in result.output
    assert "--entity-mask-seed" in result.output
    assert "--replay" in result.output
    assert "--record-replay" in result.output


def test_cli_exposes_artifact_audit_command():
    result = CliRunner().invoke(main, ["audit", "--help"])

    assert result.exit_code == 0
    assert "ARTIFACTS" in result.output
    assert "--json-output" in result.output


def test_cli_exposes_no_key_demo_command():
    result = CliRunner().invoke(main, ["--help"])

    assert result.exit_code == 0
    assert "demo" in result.output
    assert "without an API key" in result.output


def test_cli_exposes_sft_export_command():
    result = CliRunner().invoke(main, ["export", "sft", "--help"])

    assert result.exit_code == 0
    assert "--output" in result.output
    assert "--allow-unmasked" in result.output


def test_agent_create_validates_and_installs_a_card(monkeypatch, tmp_path):
    home = tmp_path / "home"
    source = tmp_path / "swing-card.json"
    source.write_text(
        json.dumps(
            {
                "id": "swing-confirmation",
                "name": "Swing Confirmation",
                "description": "Trade confirmed swings with explicit invalidation.",
                "persona": "Only enter after confirmation. Define the invalidation and exit plan.",
                "strategy_tags": ["swing", "confirmation"],
                "allowed_tools": ["get_kline", "get_market_overview"],
                "model": "deepseek-v4-pro",
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("TRADERHARNESS_HOME", str(home))

    result = CliRunner().invoke(main, ["agent", "create", str(source)])

    assert result.exit_code == 0, result.output
    installed = home / "agents" / "swing-confirmation.json"
    assert installed.is_file()
    payload = json.loads(installed.read_text(encoding="utf-8"))
    assert payload["id"] == "swing-confirmation"
    assert "get_portfolio" in payload["allowed_tools"]
    assert "place_order" in payload["allowed_tools"]


def test_agent_create_rejects_invalid_card_without_writing(monkeypatch, tmp_path):
    home = tmp_path / "home"
    source = tmp_path / "bad.json"
    source.write_text('{"id":"Bad ID","name":"Bad","persona":"x"}', encoding="utf-8")
    monkeypatch.setenv("TRADERHARNESS_HOME", str(home))

    result = CliRunner().invoke(main, ["agent", "create", str(source)])

    assert result.exit_code == 1
    assert "Agent Card" in result.output
    assert not (home / "agents").exists()


def test_review_command_writes_a_codex_ready_evidence_pack(tmp_path):
    result_path = tmp_path / "result.json"
    output_path = tmp_path / "review.json"
    result_path.write_text(
        json.dumps(
            {
                "status": "done",
                "start_date": "2024-03-04",
                "end_date": "2024-03-06",
                "trading_days": 3,
                "config": {
                    "initial_cash": 1000,
                    "agent_cards": {
                        "agent-a": {
                            "id": "agent-a",
                            "name": "Agent A",
                            "persona": "Only buy confirmed breakouts.",
                        }
                    },
                },
                "agent_data": {
                    "agent-a": {
                        "equity_curve": [
                            ["2024-03-04", 1100],
                            ["2024-03-05", 880],
                            ["2024-03-06", 990],
                        ],
                        "metrics": {"total_return_pct": -1, "max_drawdown_pct": 20},
                        "behavior": {},
                        "trades": [],
                        "trajectory": {"steps": []},
                    }
                },
                "benchmark": {"name": "CSI 300", "equity_curve": []},
            }
        ),
        encoding="utf-8",
    )

    result = CliRunner().invoke(
        main,
        ["review", str(result_path), "--output", str(output_path)],
    )

    assert result.exit_code == 0, result.output
    pack = json.loads(output_path.read_text(encoding="utf-8"))
    agent = pack["agents"]["agent-a"]
    assert agent["agent_card"]["persona"] == "Only buy confirmed breakouts."
    assert agent["equity_attribution"]["max_drawdown"]["peak_date"] == "2024-03-04"
    assert agent["equity_attribution"]["max_drawdown"]["trough_date"] == "2024-03-05"
    assert agent["equity_attribution"]["max_drawdown"]["drawdown_pct"] == -20.0
    assert agent["equity_attribution"]["worst_days"][0]["date"] == "2024-03-05"
    assert Path(pack["source"]["result_file"]).resolve() == result_path.resolve()


def test_ui_defaults_to_localhost_and_requires_explicit_public_opt_in():
    help_result = CliRunner().invoke(main, ["ui", "--help"])
    assert help_result.exit_code == 0
    assert "--host" in help_result.output
    assert "--allow-public" in help_result.output

    rejected = CliRunner().invoke(main, ["ui", "--host", "0.0.0.0"])
    assert rejected.exit_code == 2
    assert "local-only" in rejected.output


def test_run_rejects_simultaneous_record_and_replay(tmp_path):
    cassette = tmp_path / "demo.jsonl"
    cassette.write_text("", encoding="utf-8")

    result = CliRunner().invoke(
        main,
        [
            "run",
            "--agent",
            "unused",
            "--start",
            "2024-03-04",
            "--end",
            "2024-03-04",
            "--replay",
            str(cassette),
            "--record-replay",
            str(tmp_path / "new.jsonl"),
        ],
    )

    assert result.exit_code == 2
    assert "mutually exclusive" in result.output


def test_data_exposes_incremental_update_command():
    result = CliRunner().invoke(main, ["data", "--help"])

    assert result.exit_code == 0
    assert "update" in result.output
    assert "download" in result.output
    assert "list" in result.output

    download_help = CliRunner().invoke(main, ["data", "download", "--help"])
    assert download_help.exit_code == 0
    assert "--full" in download_help.output
    assert "--force" in download_help.output

    update_help = CliRunner().invoke(main, ["data", "update", "--help"])
    assert update_help.exit_code == 0
    assert "valuation" in update_help.output


def test_compare_exposes_repeatable_agents_and_entity_masking():
    result = CliRunner().invoke(main, ["compare", "--help"])

    assert result.exit_code == 0
    assert "--agent" in result.output
    assert "--mask-dates" in result.output
    assert "--mask-entities" in result.output
    assert "--output" in result.output
    assert "--replay" in result.output
    assert "--record-replay" in result.output


def test_cli_exposes_masking_ab_command():
    result = CliRunner().invoke(main, ["masking-ab", "--help"])

    assert result.exit_code == 0
    assert "--repetitions" in result.output
    assert "--output" in result.output
    assert "--model" in result.output


def test_compare_rejects_simultaneous_record_and_replay(tmp_path):
    bundle_dir = tmp_path / "bundle"
    bundle_dir.mkdir()

    result = CliRunner().invoke(
        main,
        [
            "compare",
            "--agent",
            "unused-a",
            "--agent",
            "unused-b",
            "--start",
            "2024-03-04",
            "--end",
            "2024-03-04",
            "--replay",
            str(bundle_dir),
            "--record-replay",
            str(tmp_path / "new_bundle"),
        ],
    )

    assert result.exit_code == 2
    assert "mutually exclusive" in result.output


def test_compare_replay_requires_a_bundle_directory_not_a_single_cassette(tmp_path):
    cassette = tmp_path / "legacy.jsonl"
    cassette.write_text("", encoding="utf-8")

    result = CliRunner().invoke(
        main,
        [
            "compare",
            "--agent",
            "unused-a",
            "--agent",
            "unused-b",
            "--start",
            "2024-03-04",
            "--end",
            "2024-03-04",
            "--replay",
            str(cassette),
        ],
    )

    assert result.exit_code == 2
    assert "Replay Bundle directory" in result.output


def test_run_replay_accepts_a_bundle_directory():
    result = CliRunner().invoke(main, ["run", "--help"])

    assert result.exit_code == 0
    assert "Replay Bundle" in result.output


def test_compare_reports_agent_execution_error_without_a_raw_traceback(monkeypatch):
    """compare must fail closed with a readable message, not an unhandled traceback.

    ``BacktestEngine.run`` raises ``AgentExecutionError`` (not a bare exception) when
    one or more agents fail, precisely so callers can report which agent failed and
    why. The CLI previously let this propagate uncaught.
    """
    from traderharness.core.engine import AgentExecutionError, BacktestEngine, EngineResult

    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")

    async def _boom(self, agents, start_date, end_date, **kwargs):
        result = EngineResult(trading_days=0, start_date=start_date, end_date=end_date)
        result.failed_agents["momentum-dragon"] = "RuntimeError: sandbox timeout"
        raise AgentExecutionError(
            "1 agent(s) failed during backtest; "
            "first failure (momentum-dragon): RuntimeError: sandbox timeout",
            result=result,
        )

    monkeypatch.setattr(BacktestEngine, "run", _boom)

    result = CliRunner().invoke(
        main,
        [
            "compare",
            "--agent",
            "momentum-dragon",
            "--agent",
            "value-sage",
            "--start",
            "2024-03-14",
            "--end",
            "2024-03-14",
        ],
    )

    assert result.exit_code == 1
    assert "Traceback" not in result.output
    assert "momentum-dragon" in result.output
    assert "sandbox timeout" in result.output
