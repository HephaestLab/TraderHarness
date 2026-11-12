"""Repair memory and commit receipts are bounded by whole security-day batches."""
import json

import pandas as pd
import pytest

from tests.unit.data.test_minute_repair import DAY, read_canonical
from tests.unit.data.test_minute_repair_management_review import RetainedCandidates
from tests.unit.data.test_minute_staging_commit import bars, daily
from traderharness.data import minute_repair as repair
from traderharness.data.errors import CancelledError
from traderharness.data.management import DataManagement
from traderharness.data.minute_gaps import known_minute_gaps, update_minute_gaps
from traderharness.data.writers import Min5PartitionWriter


def seed(root, *, partial_file=False):
    codes = [f"{i:06}" for i in range(1, 7 if partial_file else 6)]
    daily(codes).to_parquet(root / "daily.parquet", index=False)
    incoming, old = [], []
    for code in codes:
        frame = bars(code).assign(date=pd.Timestamp(DAY), data_source="sina", quality_version=2)
        incoming.append(frame)
        old.append(pd.concat([frame, frame.iloc[:1].assign(datetime=pd.Timestamp("2026-09-08 09:30"))]))
    folder = root / "5min_clean/year=2026"
    folder.mkdir(parents=True)
    pd.concat(old, ignore_index=True).to_parquet(folder / "old.parquet", index=False)
    candidate = root / "candidate.parquet"
    pd.concat(incoming, ignore_index=True).to_parquet(candidate, index=False)
    update_minute_gaps(root, [dict(code=code, date=str(DAY), status="quality_failed", error="bad timestamp")
                              for code in codes[:5]])
    return candidate


def limits(monkeypatch, *, days=2, rows=130):
    monkeypatch.setattr(repair, "MAX_REPAIR_DAYS", days, raising=False)
    monkeypatch.setattr(repair, "MAX_REPAIR_ROWS", rows, raising=False)


def test_every_materialized_frame_and_fingerprint_stays_within_batch_row_limit(tmp_path, monkeypatch):
    candidate = seed(tmp_path)
    limits(monkeypatch)
    connect = repair.duckdb.connect
    materialized = []

    class CheckedConnection:
        def __init__(self, *args, **kwargs):
            self.con = connect(*args, **kwargs)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.con.close()

        def __getattr__(self, name):
            return getattr(self.con, name)

        def execute(self, *args, **kwargs):
            self.con.execute(*args, **kwargs)
            return self

        def df(self):
            frame = self.con.df()
            materialized.append(len(frame))
            assert len(frame) <= repair.MAX_REPAIR_ROWS, "whole-month frame escaped bounded repair"
            return frame

    fingerprint = repair._fingerprint

    def bounded_fingerprint(frame):
        assert len(frame) <= repair.MAX_REPAIR_ROWS, "whole-month fingerprint escaped bounded repair"
        return fingerprint(frame)

    events = []
    with monkeypatch.context() as patch:
        patch.setattr(repair.duckdb, "connect", CheckedConnection)
        patch.setattr(repair, "_fingerprint", bounded_fingerprint)
        result = repair.repair_invalid_days(tmp_path, Min5PartitionWriter(tmp_path / "5min_clean"),
                                             [candidate], progress=lambda **value: events.append(value))
    assert materialized
    assert result["repaired_days"] == 5 and result["rows_repaired"] == 240
    assert result["rows_added"] == -5 and result["rows_after"] == 240
    assert len(result["revisions"]) == 3
    assert result["committed_input_paths"] == [str(candidate.resolve())]
    commits = [value for value in events if "committed_rows" in value and not value.get("repair_verification_pending")]
    assert [value["committed_rows"] for value in commits] == [96, 192, 240]
    assert [len(value["repair_revisions"]) for value in commits] == [1, 2, 3]


def test_row_cap_splits_batches_even_when_security_day_cap_would_allow_all(tmp_path, monkeypatch):
    candidate = seed(tmp_path)
    limits(monkeypatch, days=10, rows=100)
    result = repair.repair_invalid_days(tmp_path, Min5PartitionWriter(tmp_path / "5min_clean"), [candidate])
    assert len(result["revisions"]) == 3
    assert result["rows_after"] == 240
    for revision in result["revisions"]:
        folder = tmp_path / ".minute_revisions" / revision
        assert len(pd.read_parquet(folder / "old.parquet")) <= 100
        assert len(pd.read_parquet(folder / "new.parquet")) <= 100


@pytest.mark.parametrize("oversized", ["incoming", "old"])
def test_one_oversized_security_day_is_rejected_before_materialization_or_commit(tmp_path, monkeypatch, oversized):
    candidate = seed(tmp_path)
    limits(monkeypatch, rows=100)
    path = candidate if oversized == "incoming" else tmp_path / "5min_clean/year=2026/old.parquet"
    frame = pd.read_parquet(path)
    frame = pd.concat([frame, frame[frame.stock_code.eq("000001")], frame[frame.stock_code.eq("000001")]])
    frame.to_parquet(path, index=False)
    before = (tmp_path / "5min_clean/year=2026/old.parquet").read_bytes()
    with pytest.raises(ValueError, match="(?i)(bound|limit|oversiz|上限)"):
        repair.repair_invalid_days(tmp_path, Min5PartitionWriter(tmp_path / "5min_clean"), [candidate])
    assert (tmp_path / "5min_clean/year=2026/old.parquet").read_bytes() == before
    assert not list((tmp_path / ".minute_revisions").glob("*/manifest.json"))


def test_cancel_between_batches_preserves_commits_and_retry_repairs_only_remaining_days(tmp_path, monkeypatch):
    candidate = seed(tmp_path)
    limits(monkeypatch)
    events = []

    def checkpoint():
        if any(value.get("repaired_days", 0) >= 2 for value in events):
            raise CancelledError("cancel between repair batches")

    with pytest.raises(CancelledError):
        repair.repair_invalid_days(tmp_path, Min5PartitionWriter(tmp_path / "5min_clean"), [candidate],
                                   checkpoint=checkpoint, progress=lambda **value: events.append(value))
    manifests = list((tmp_path / ".minute_revisions").glob("*/manifest.json"))
    assert len(manifests) == 1
    assert json.loads(manifests[0].read_text(encoding="utf-8"))["status"] == "committed"
    assert known_minute_gaps(tmp_path, DAY, DAY)["missing_stock_days"] == 3
    assert read_canonical(tmp_path).groupby("stock_code").size().tolist() == [48, 48, 49, 49, 49]
    resumed = repair.repair_invalid_days(tmp_path, Min5PartitionWriter(tmp_path / "5min_clean"), [candidate])
    assert resumed["repaired_days"] == 3
    assert resumed["rows_after"] == 240
    assert known_minute_gaps(tmp_path, DAY, DAY)["missing_stock_days"] == 0


def test_manager_late_batch_failure_reports_actual_earlier_committed_progress(tmp_path, monkeypatch):
    candidate = seed(tmp_path)
    limits(monkeypatch)
    frame = pd.read_parquet(candidate)
    frame.loc[frame.stock_code.eq("000005"), "amount"] *= 2
    frame.to_parquet(candidate, index=False)
    manager = DataManagement(tmp_path, launch=False)
    job = manager.create(["5min"], str(DAY), str(DAY), codes=[f"{i:06}" for i in range(1, 6)])
    manager.run(job["id"], providers={"5min": RetainedCandidates(tmp_path, [candidate])})
    result = manager.get(job["id"])
    assert result["status"] == "partial"
    outcome = result["results"]["5min"]
    assert outcome["committed_rows"] == outcome["rows_repaired"] == 192
    assert outcome["repaired_days"] == 4 and outcome["rows_added"] == -4
    assert len(outcome["repair_revisions"]) == 2
    assert known_minute_gaps(tmp_path, DAY, DAY)["missing_stock_days"] == 1


def test_mixed_input_file_is_not_excluded_when_only_its_tracked_days_were_repaired(tmp_path, monkeypatch):
    candidate = seed(tmp_path, partial_file=True)
    limits(monkeypatch)
    result = repair.repair_invalid_days(tmp_path, Min5PartitionWriter(tmp_path / "5min_clean"), [candidate])
    assert result["repaired_days"] == 5
    assert result["committed_input_paths"] == []
    assert result["rows_after"] == 289


def test_postwrite_read_failure_keeps_prepared_evidence_and_reports_physical_commit(tmp_path, monkeypatch):
    candidate = seed(tmp_path)
    limits(monkeypatch)
    original_replace, original_days = Min5PartitionWriter.replace_days, repair._days
    installed = []

    def replace(self, *args, **kwargs):
        value = original_replace(self, *args, **kwargs)
        installed.append(True)
        return value

    def read_after_commit(*args, **kwargs):
        if installed:
            raise OSError("postwrite validation read failed")
        return original_days(*args, **kwargs)

    manager = DataManagement(tmp_path, launch=False)
    job = manager.create(["5min"], str(DAY), str(DAY), codes=[f"{i:06}" for i in range(1, 6)])
    with monkeypatch.context() as patch:
        patch.setattr(Min5PartitionWriter, "replace_days", replace)
        patch.setattr(repair, "_days", read_after_commit)
        manager.run(job["id"], providers={"5min": RetainedCandidates(tmp_path, [candidate])})
    result = manager.get(job["id"])
    assert result["status"] == "partial"
    outcome = result["results"]["5min"]
    assert outcome["status"] == "incomplete" and outcome["committed_rows"] == 96
    assert outcome.get("rows_repaired", 0) == 0
    assert len(outcome["repair_revisions"]) == 1
    manifest = next((tmp_path / ".minute_revisions").glob("*/manifest.json"))
    assert json.loads(manifest.read_text(encoding="utf-8"))["status"] == "prepared"
    assert known_minute_gaps(tmp_path, DAY, DAY)["missing_stock_days"] == 5
    repair.recover_revisions(tmp_path)
    assert json.loads(manifest.read_text(encoding="utf-8"))["status"] == "committed"
    assert known_minute_gaps(tmp_path, DAY, DAY)["missing_stock_days"] == 3
