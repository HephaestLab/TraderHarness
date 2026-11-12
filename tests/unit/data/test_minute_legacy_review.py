"""Independent boundaries across retries and the collection-to-commit handoff."""

import pandas as pd
import pytest

from tests.unit.data.test_minute_conflict_evidence import CODE, DAY, Source
from tests.unit.data.test_minute_legacy_rejection import digest, seed_legacy
from traderharness.data.management import DataManagement
from traderharness.data.minute_gaps import known_minute_gaps
from traderharness.data.minute_pipeline import MinutePipeline


def test_later_real_pair_disagreement_preserves_original_legacy_sidecar(tmp_path):
    frame, anchors, paths = seed_legacy(tmp_path)
    original = digest(paths["sidecar"])
    other = frame.copy()
    other.loc[30, "open"] = 10.05
    providers = {"primary": Source(frame, "sina"), "alternate": Source(other, "baostock")}
    pipeline = MinutePipeline(tmp_path, providers=providers, crosscheck_every=1)

    for generation in (1, 2):
        result = pipeline.collect([CODE], DAY, DAY, daily=anchors)
        assert not result.paths
        assert result.failures[0]["evidence"]["kind"] == "source_comparison"
        assert providers["primary"].calls == providers["alternate"].calls == generation
        assert digest(paths["sidecar"]) == original


@pytest.mark.parametrize("changed", ["original_raw", "validated_candidate"])
def test_bound_evidence_changed_after_collection_blocks_canonical_commit(tmp_path, changed):
    frame, anchors, paths = seed_legacy(tmp_path)
    anchors.to_parquet(tmp_path / "daily.parquet", index=False)

    class ChangedEvidencePipeline(MinutePipeline):
        def collect(self, *args, **kwargs):
            result = super().collect(*args, **kwargs)
            assert len(result.paths) == 1
            if changed == "original_raw":
                paths["raw"].write_text("{}", encoding="utf-8")
            else:
                # This remains economically valid and keeps the same daily
                # aggregates, but is not the source observation we validated.
                candidate = pd.read_parquet(result.paths[0])
                candidate.loc[30, "open"] = 10.05
                candidate.to_parquet(result.paths[0], index=False)
            return result

    manager = DataManagement(tmp_path, launch=False)
    job = manager.create(["5min"], str(DAY), str(DAY), codes=[CODE])
    pipeline = ChangedEvidencePipeline(tmp_path, providers={"fresh": Source(frame, "sina")}, crosscheck_every=0)
    manager.run(job["id"], providers={"5min": pipeline})

    assert manager.get(job["id"])["status"] == "failed"
    assert known_minute_gaps(tmp_path, DAY, DAY)["gap_status_counts"] == {"source_conflict": 1}
    assert not list((tmp_path / "5min_clean").rglob("*.parquet"))


def test_postwrite_mismatch_keeps_legacy_gap_and_reports_physical_commit(tmp_path, monkeypatch):
    from traderharness.data.writers import Min5PartitionWriter

    frame, anchors, paths = seed_legacy(tmp_path)
    original = digest(paths["sidecar"])
    anchors.to_parquet(tmp_path / "daily.parquet", index=False)
    merge = Min5PartitionWriter.merge_files

    def write_different_observation(writer, *args, **kwargs):
        result = merge(writer, *args, **kwargs)
        files = list((tmp_path / "5min_clean").rglob("*.parquet"))
        assert len(files) == 1
        actual = pd.read_parquet(files[0])
        assert len(actual) == 48
        actual.loc[30, "open"] = 10.05
        actual.to_parquet(files[0], index=False)
        return result

    monkeypatch.setattr(Min5PartitionWriter, "merge_files", write_different_observation)
    manager = DataManagement(tmp_path, launch=False)
    job = manager.create(["5min"], str(DAY), str(DAY), codes=[CODE])
    provider = Source(frame, "sina")
    pipeline = MinutePipeline(tmp_path, providers={"fresh": provider}, crosscheck_every=0)
    manager.run(job["id"], providers={"5min": pipeline})

    terminal = manager.get(job["id"])
    assert terminal["status"] == "partial"
    assert terminal["results"]["5min"]["status"] == "incomplete"
    assert terminal["results"]["5min"]["committed_rows"] == 48
    assert known_minute_gaps(tmp_path, DAY, DAY)["gap_status_counts"] == {"source_conflict": 1}
    assert digest(paths["sidecar"]) == original
