"""Manager contracts around committed repairs and conflict-only outcomes."""

import json
from pathlib import Path

import pandas as pd
import pytest

from tests.unit.data.test_minute_repair import DAY, read_canonical, setup_day
from traderharness.data.management import DataManagement
from traderharness.data.minute_pipeline import MinuteCollection, MinutePipeline
from traderharness.data.writers import Min5PartitionWriter


class RetainedCandidates(MinutePipeline):
    def __init__(self, root, candidates):
        super().__init__(root, providers={})
        self.candidates = candidates

    def collect(self, *args, **kwargs):
        return MinuteCollection(paths=list(self.candidates), rows=sum(
            len(pd.read_parquet(path)) for path in self.candidates
        ))


def run_job(root, candidate, codes=None):
    manager = DataManagement(root, launch=False)
    job = manager.create(["5min"], str(DAY), str(DAY), codes=codes or ["000001"])
    manager.run(job["id"], providers={"5min": RetainedCandidates(root, [candidate])})
    return manager.get(job["id"])


def test_manager_does_not_rebuild_a_fully_committed_repair_twice(tmp_path, monkeypatch):
    candidate, _, _ = setup_day(tmp_path)
    rebuilds = []
    original = Min5PartitionWriter._rebuild_year

    def observed(self, year, staging, **kwargs):
        rebuilds.append(kwargs.get("replacement_keys"))
        return original(self, year, staging, **kwargs)

    monkeypatch.setattr(Min5PartitionWriter, "_rebuild_year", observed)
    job = run_job(tmp_path, candidate)
    assert job["status"] == "completed"
    outcome = job["results"]["5min"]
    assert outcome["rows_after_scope"] == "affected_years"
    assert outcome["repair"]["committed_input_paths"] == [str(candidate.resolve())]
    assert rebuilds == [{("000001", str(DAY))}]
    assert len(read_canonical(tmp_path).query("stock_code == '000001'")) == 48
    assert len(list((tmp_path / ".minute_revisions").glob("*/old.parquet"))) == 1


def test_mixed_repaired_and_new_days_count_each_committed_bar_once(tmp_path):
    candidate, _, _ = setup_day(tmp_path)
    frame = pd.read_parquet(candidate)
    pd.concat([frame, frame.assign(stock_code="000003")], ignore_index=True).to_parquet(candidate, index=False)
    anchor = pd.read_parquet(tmp_path / "daily.parquet")
    pd.concat([anchor, anchor.iloc[:1].assign(stock_code="000003")], ignore_index=True).to_parquet(
        tmp_path / "daily.parquet", index=False
    )

    job = run_job(tmp_path, candidate, codes=["000001", "000003"])

    assert job["status"] == "completed"
    outcome = job["results"]["5min"]
    assert outcome["repair"]["committed_input_paths"] == []
    assert outcome["committed_rows"] == outcome["rows_received"] == 96
    assert outcome["rows_repaired"] == 48
    assert outcome["rows_added"] == 47
    assert len(read_canonical(tmp_path)) == 144


def test_all_candidates_conflicting_with_valid_canonical_are_failed_not_partial(tmp_path):
    candidate, _, _ = setup_day(tmp_path, invalid=False)
    canonical = tmp_path / "5min_clean/year=2026/old.parquet"
    old = pd.read_parquet(canonical)
    old.loc[old.stock_code.eq("000001"), ["high", "low"]] = [10.2, 9.8]
    old.to_parquet(canonical, index=False)
    anchor = pd.read_parquet(tmp_path / "daily.parquet")
    anchor.loc[anchor.stock_code.eq("000001"), ["high", "low"]] = [10.2, 9.8]
    anchor.to_parquet(tmp_path / "daily.parquet", index=False)
    delta = pd.read_parquet(candidate)
    delta[["high", "low"]] = [10.2, 9.8]
    delta.loc[delta.index[30], "open"] = 10.05
    delta.to_parquet(candidate, index=False)
    before = canonical.read_bytes()

    job = run_job(tmp_path, candidate)

    assert canonical.read_bytes() == before
    assert job["results"]["5min"]["failed_shards"] == 1
    assert job["status"] == "failed"
    assert job["results"]["5min"]["status"] == "failed"


def test_failure_after_repair_commit_reports_preserved_progress(tmp_path, monkeypatch):
    import traderharness.data.management as management

    candidate, _, _ = setup_day(tmp_path)
    write = management.write

    def fail_metadata(path, value):
        if Path(path) == tmp_path / "metadata.json":
            raise OSError("metadata publication interrupted after canonical repair")
        return write(path, value)

    monkeypatch.setattr(management, "write", fail_metadata)
    job = run_job(tmp_path, candidate)

    assert len(read_canonical(tmp_path).query("stock_code == '000001'")) == 48
    assert job["status"] == "partial"
    assert job["results"]["5min"]["status"] == "incomplete"
    assert job["results"]["5min"]["rows_received"] == 48
    assert job["results"]["5min"]["committed_rows"] == 48
    assert job["results"]["5min"]["rows_repaired"] == 48
    assert job["results"]["5min"]["repaired_days"] == 1
    assert job["results"]["5min"]["rows_added"] == -1


def test_valid_canonical_reuse_and_failed_remaining_scope_is_partial(tmp_path):
    setup_day(tmp_path, invalid=False)
    anchor = pd.read_parquet(tmp_path / "daily.parquet")
    pd.concat([anchor, anchor.iloc[:1].assign(stock_code="000003")], ignore_index=True).to_parquet(
        tmp_path / "daily.parquet", index=False
    )
    manager = DataManagement(tmp_path, launch=False)
    job = manager.create(["5min"], str(DAY), str(DAY), codes=["000001", "000002", "000003"])
    manager.run(job["id"], providers={"5min": MinutePipeline(tmp_path, providers={})})
    stored = manager.get(job["id"])
    assert stored["status"] == "partial"
    assert stored["results"]["5min"]["status"] == "incomplete"
    assert stored["results"]["5min"]["canonical_reused_rows"] == 96
    assert stored["results"]["5min"]["committed_rows"] == 0
    assert stored["results"]["5min"]["rows_added"] == 0


def test_committed_repair_interruption_recovers_without_losing_archived_original(tmp_path, monkeypatch):
    import traderharness.data.minute_repair as repair

    candidate, old, _ = setup_day(tmp_path)
    raw_candidate = candidate.read_bytes()
    publish = repair.atomic_json

    def interrupt_commit(path, value):
        if value.get("status") == "committed":
            raise OSError("interrupted after replacement and before revision completion")
        return publish(path, value)

    writer = Min5PartitionWriter(tmp_path / "5min_clean")
    with monkeypatch.context() as patch:
        patch.setattr(repair, "atomic_json", interrupt_commit)
        with pytest.raises(OSError, match="interrupted"):
            repair.repair_invalid_days(tmp_path, writer, [candidate])
    manifest_path = next((tmp_path / ".minute_revisions").glob("*/manifest.json"))
    assert json.loads(manifest_path.read_text(encoding="utf-8"))["status"] == "prepared"

    resumed = repair.repair_invalid_days(tmp_path, writer, [candidate])

    assert resumed["repaired_days"] == 0
    assert json.loads(manifest_path.read_text(encoding="utf-8"))["status"] == "committed"
    assert len(read_canonical(tmp_path).query("stock_code == '000001'")) == 48
    archived = pd.read_parquet(manifest_path.parent / "old.parquet")
    pd.testing.assert_frame_equal(archived.reset_index(drop=True), old.reset_index(drop=True),
                                  check_dtype=False, check_like=True)
    assert candidate.read_bytes() == raw_candidate
