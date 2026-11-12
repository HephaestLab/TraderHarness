"""A source's invalid observation is not a disagreement between two valid sources."""

import hashlib
import json
from pathlib import Path

from tests.unit.data.test_minute_conflict_evidence import CODE, DAY, Source, fixtures, sources
from traderharness.data.minute_gaps import known_minute_gaps
from traderharness.data.minute_pipeline import MinutePipeline


class RejectedSource:
    quality_source = "baostock"

    def __init__(self):
        self.calls = 0
        self.raw_response = {"fixture_source": self.quality_source, "invalid_bar": "retained unchanged"}

    def fetch(self, codes, start, end):
        self.calls += 1
        error = ValueError("source-local VWAP validation failed")
        error.raw_response = self.raw_response
        raise error


def test_backup_parser_rejection_preserves_evidence_without_inventing_conflict_or_cooldown(tmp_path):
    frame, anchor = fixtures([DAY])
    backup = RejectedSource()
    pipeline = MinutePipeline(
        tmp_path, providers={"primary display": Source(frame, "sina"), "alternate display": backup},
        crosscheck_every=1,
    )
    result = pipeline.collect([CODE], DAY, DAY, daily=anchor)

    assert len(result.paths) == 1 and not result.failures
    assert backup.calls == 1
    assert pipeline.metrics["crosscheck_attempts"] == 1
    assert pipeline.metrics["crosscheck_conflicts"] == 0
    assert pipeline.metrics["crosschecked_shards"] == 0
    state = pipeline.metrics["suppliers"]["alternate display"]
    assert state["errors"] == state["quality_rejections"] == 1
    assert state["last_outcome"] == "quality_failed"
    assert state.get("cooldown_until", 0) == state.get("consecutive_errors", 0) == 0
    assert not list((tmp_path / ".minute_shards").glob("*.conflict.json"))
    manifest = json.loads(Path(result.paths[0]).with_suffix(".json").read_text(encoding="utf-8"))
    unavailable = manifest["quality"]["crosscheck_unavailable"]
    assert unavailable["source"] == "alternate display"
    assert unavailable["status"] == "quality_failed"
    proof = unavailable["evidence"]
    record_path = Path(proof["record"])
    assert record_path.parent == tmp_path / ".minute_shards" / "rejected"
    assert hashlib.sha256(record_path.read_bytes()).hexdigest() == proof["sha256"]
    record = json.loads(record_path.read_text(encoding="utf-8"))
    assert record["status"] == "quality_failed"
    assert record["error"] == unavailable["error"] == "source-local VWAP validation failed"
    assert json.loads(record["raw_response"]) == backup.raw_response


def test_backup_parser_rejection_cannot_resolve_existing_valid_original_pair(tmp_path):
    providers, anchor = sources([DAY])
    initial = MinutePipeline(tmp_path, providers=providers, crosscheck_every=1).collect(
        [CODE], DAY, DAY, daily=anchor,
    )
    original = initial.failures[0]["evidence"]
    conflict_path = tmp_path / ".minute_shards" / f"{CODE}_{DAY}_{DAY}.conflict.json"
    old_bytes = conflict_path.read_bytes()
    backup = RejectedSource()
    pipeline = MinutePipeline(
        tmp_path, providers={"primary display": providers["primary display"], "alternate display": backup},
        crosscheck_every=0,
    )
    result = pipeline.collect([CODE], DAY, DAY, daily=anchor)

    assert backup.calls == 1
    assert not result.paths
    assert result.failures[0]["status"] == "source_conflict"
    assert result.failures[0]["evidence"] == original
    assert conflict_path.read_bytes() == old_bytes
    assert known_minute_gaps(tmp_path, DAY, DAY)["gap_status_counts"] == {"source_conflict": 1}
    assert pipeline.metrics["crosscheck_conflicts"] == 0
    assert pipeline.metrics["suppliers"]["alternate display"]["quality_rejections"] == 1


def test_two_valid_disagreeing_observations_still_create_bound_pair_conflict(tmp_path):
    providers, anchor = sources([DAY])
    pipeline = MinutePipeline(tmp_path, providers=providers, crosscheck_every=1)
    result = pipeline.collect([CODE], DAY, DAY, daily=anchor)

    assert not result.paths
    assert len(result.failures) == 1
    failure = result.failures[0]
    assert failure["status"] == "source_conflict"
    assert failure["evidence"]["kind"] == "source_comparison"
    assert {row["quality_source"] for row in failure["evidence"]["sources"]} == {"sina", "baostock"}
    assert pipeline.metrics["crosscheck_conflicts"] == 1
    assert pipeline.metrics["crosschecked_shards"] == 0
