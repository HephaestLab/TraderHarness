from datetime import date

import pandas as pd
from click.testing import CliRunner

from traderharness.cli import main
from traderharness.data.updater import DataUpdater


def test_cli_default_selection_includes_summary_and_uses_production_factory(monkeypatch, tmp_path):
    calls = []

    class Updater:
        def update(self, **options):
            calls.append(options)
            return {}

    monkeypatch.setattr("traderharness.data.management.production_updater", lambda root: Updater())
    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path))
    result = CliRunner().invoke(main, ["data", "update", "--since", "2026-09-01", "--dry-run"])
    assert result.exit_code == 0, result.output
    assert "fundamentals_summary" in calls[0]["only"]


def test_new_summary_bootstrap_is_bounded_by_requested_end(tmp_path):
    updater = DataUpdater(tmp_path)
    plan = updater.update(only={"fundamentals_summary"}, end=date(2026, 9, 24), dry_run=True)
    assert plan["fundamentals_summary"].start == date(2025, 9, 24)
    assert plan["fundamentals_summary"].end == date(2026, 9, 24)


def test_cli_updater_calls_bulk_once_with_own_root_and_preserves_receipt(tmp_path):
    calls = []

    class Bulk:
        supports_bulk_disclosures = True

        def fetch(self, codes, start, end, *, checkpoint_root, resume_key, progress):
            calls.append((codes, checkpoint_root, resume_key))
            progress(completed_units=1, unit="page")
            frame = pd.DataFrame(
                [
                    dict(
                        stock_code="000001",
                        pub_date=pd.Timestamp(start),
                        stat_date="2026-06-30",
                        parent_net_profit=10.0,
                    )
                ]
            )
            frame.attrs["query_receipt"] = dict(
                version=1,
                complete=True,
                dataset="fundamentals_summary",
                start_date=str(start),
                end_date=str(end),
                source_scope="current_financial_summary_index",
            )
            return frame

    updater = DataUpdater(tmp_path, fundamentals_summary_provider=Bulk())
    result = updater.update(only={"fundamentals_summary"}, since=date(2026, 9, 24), end=date(2026, 9, 24))
    assert len(calls) == 1
    assert calls[0][1] == tmp_path
    assert calls[0][2]
    assert result["fundamentals_summary"].rows_added == 1
    import json

    state = json.loads((tmp_path / ".pipeline/latest.json").read_text(encoding="utf-8"))
    assert state["datasets"]["fundamentals_summary"]["query_receipt"]["complete"] is True
