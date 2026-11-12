import json

import pytest


def test_share_chart_starts_at_initial_capital_and_explains_small_rounded_return(tmp_path):
    from traderharness.result_share import export_share_package

    source = tmp_path / "result.json"
    source.write_text(json.dumps({"status": "done", "config": {"initial_cash": 1_000_000},
        "agent_data": {"a": {"equity_curve": [["2024-03-14", 999710], ["2024-03-15", 999975.86]],
                              "metrics": {"total_return_pct": -0.0}}}}), encoding="utf-8")
    export_share_package(source, tmp_path / "share", audit=lambda paths: {"passed": True, "finding_count": 0})
    rendered = (tmp_path / "share/index.html").read_text(encoding="utf-8")
    assert "999,975.86" in rendered and "-24.14" in rendered
    assert "初始资金" in rendered and "2024-03-15" in rendered
    import re
    points = re.search(r'<polyline points="([^"]+)"', rendered).group(1).split()
    assert len(points) == 3
    assert float(points[0].split(',')[1]) < float(points[1].split(',')[1])


def test_offline_export_omits_credentials_paths_and_raw_reasoning(tmp_path):
    from traderharness.result_share import export_share_package

    source = tmp_path / "result.json"
    source.write_text(
        json.dumps(
            {
                "status": "done",
                "start_date": "2024-03-01",
                "end_date": "2024-03-05",
                "trading_days": 3,
                "config": {
                    "initial_cash": 1000,
                    "api_key": "secret-fixture-key",
                    "dataset_root": "C:/private/work",
                    "agent_cards": {"a": {"persona": "private thesis"}},
                },
                "agent_data": {
                    "a": {
                        "metrics": {"total_return_pct": 2, "max_drawdown_pct": 1},
                        "equity_curve": [["2024-03-01", 1000], ["2024-03-05", 1020]],
                        "trades": [],
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    bundle = export_share_package(
        source, tmp_path / "share", audit=lambda paths: {"passed": True, "finding_count": 0, "findings": []}
    )
    rendered = (tmp_path / "share" / "index.html").read_text(encoding="utf-8")
    assert "secret-fixture-key" not in rendered
    assert "C:/private" not in rendered
    assert "private thesis" not in rendered
    assert "2.00%" in rendered
    assert "未验证" in rendered
    assert "https://cdn" not in rendered
    assert bundle["source_sha256"]
    assert (tmp_path / "share" / "manifest.json").exists()
    assert (tmp_path / "share" / "report.md").exists()


def test_incomplete_result_cannot_be_presented_as_shareable_complete_run(tmp_path):
    from traderharness.result_share import export_share_package

    source = tmp_path / "partial.json"
    source.write_text('{"status":"running"}', encoding="utf-8")
    with pytest.raises(ValueError, match="complete"):
        export_share_package(source, tmp_path / "share")


def test_share_preserves_reproduction_provenance_without_private_strategy(tmp_path):
    from traderharness.result_share import export_share_package

    source = tmp_path / "result.json"
    source.write_text(
        json.dumps(
            {
                "status": "done",
                "trading_days": 2,
                "codex": {"action_count": 341, "budget": {"accepted_calls": 85, "max_calls": 300,
                                                         "private_key": "private-budget-field"}},
                "config": {
                    "initial_cash": 1000,
                    "entity_mask_seed": 42,
                    "decision_provider": "codex_host",
                    "codex_model": "inherit",
                    "provenance": {
                        "traderharness_version": "1.2.0rc1",
                        "data_fingerprint": "a" * 64,
                        "prompt_contract_version": "v6",
                        "replay_manifest_sha256": "b" * 64,
                    },
                    "agent_cards": {
                        "a": {
                            "persona": "private thesis",
                            "version_metadata": {
                                "number": 2,
                                "content_sha256": "c" * 64,
                                "hypothesis": "private hypothesis",
                            },
                        }
                    },
                },
                "agent_data": {"a": {"trades": [{"commission": "5.00", "stamp_tax": "2.00"}], "metrics": {}}},
            }
        ),
        encoding="utf-8",
    )
    export_share_package(source, tmp_path / "share", audit=lambda paths: {"passed": True, "finding_count": 0})
    summary = json.loads((tmp_path / "share" / "summary.json").read_text(encoding="utf-8"))
    assert summary["provenance"]["data_fingerprint"] == "a" * 64
    assert summary["agents"][0]["strategy_version_sha256"] == "c" * 64
    assert summary["agents"][0]["recorded_fees"] == 7
    assert summary["codex_model_declared"] == "inherit"
    assert summary["entity_mask_seed"] == 42
    assert summary["decision_budget"] == {"accepted_calls": 85, "max_calls": 300}
    assert "private-budget-field" not in json.dumps(summary)
    assert "private hypothesis" not in json.dumps(summary)
    assert (tmp_path / "share" / "reproduce.md").exists()
