"""A job retry cannot erase a proven two-source conflict by shifting the sample."""

from datetime import date

import pandas as pd
import pytest

from tests.unit.data.test_minute_conflict_evidence import CODE, DAY, sources
from traderharness.data.management import DataManagement
from traderharness.data.minute_gaps import known_minute_gaps
from traderharness.data.minute_pipeline import MinutePipeline


def test_retry_keeps_proven_source_conflict_when_earlier_day_is_now_canonical(tmp_path):
    second = date(2026, 10, 12)
    providers, anchor = sources([DAY, second])
    anchor.to_parquet(tmp_path / "daily.parquet", index=False)
    manager = DataManagement(tmp_path, launch=False)
    initial = manager.create(["5min"], str(DAY), str(second), codes=[CODE])
    manager.run(initial["id"], providers={
        "5min": MinutePipeline(tmp_path, providers=providers, crosscheck_every=2)
    })
    first = manager.get(initial["id"])
    assert first["status"] == "partial"
    assert first["results"]["5min"]["failed_shards"] == 1
    assert known_minute_gaps(tmp_path, second, second)["gap_status_counts"] == {"source_conflict": 1}
    evidence = tmp_path / ".minute_shards" / f"{CODE}_{second}_{second}.conflict.json"
    proof = evidence.read_bytes()
    alternate_calls = providers["alternate display"].calls

    # Same scope, source frames and sampling period; only the first day became
    # canonical after the initial partial job. This is the ordinary retry API.
    retry = manager.retry(initial["id"])
    manager.run(retry["id"], providers={
        "5min": MinutePipeline(tmp_path, providers=providers, crosscheck_every=2)
    })
    done = manager.get(retry["id"])

    assert evidence.read_bytes() == proof or providers["alternate display"].calls > alternate_calls
    assert done["status"] != "completed", done["results"]["5min"]
    assert done["results"]["5min"]["check"]["ready"] is False
    assert known_minute_gaps(tmp_path, second, second)["gap_status_counts"] == {"source_conflict": 1}


@pytest.mark.parametrize("local", ["checkpoint", "canonical"])
def test_preexisting_valid_local_observation_cannot_resolve_known_source_conflict(tmp_path, local):
    from traderharness.data.minute_quality import validate_minute_shard
    from traderharness.data.writers import Min5PartitionWriter

    providers, anchor = sources([DAY])
    pipeline = MinutePipeline(tmp_path, providers=providers, crosscheck_every=1)
    first = pipeline.collect([CODE], DAY, DAY, daily=anchor)
    assert first.failures[0]["status"] == "source_conflict"
    evidence = tmp_path / ".minute_shards" / f"{CODE}_{DAY}_{DAY}.conflict.json"
    proof = evidence.read_bytes()
    if local == "checkpoint":
        independent = tmp_path / "independent-checkpoint"
        staged = MinutePipeline(independent, providers={"primary display": providers["primary display"]},
                                crosscheck_every=0).collect([CODE], DAY, DAY, daily=anchor)
        for path in (staged.paths[0], staged.paths[0].with_suffix(".json")):
            (tmp_path / ".minute_shards" / path.name).write_bytes(path.read_bytes())
    else:
        clean, _ = validate_minute_shard(providers["primary display"].frame, anchor, CODE, DAY, DAY, source="sina")
        Min5PartitionWriter(tmp_path / "5min_clean").merge(clean)
    # The original other source is now unavailable. Neither a cached receipt nor
    # a valid canonical candle can silently choose one side of that disagreement.
    providers["alternate display"].frame = providers["alternate display"].frame.iloc[:0]
    retry = MinutePipeline(tmp_path, providers=providers, crosscheck_every=100).collect(
        [CODE], DAY, DAY, daily=anchor
    )
    assert not retry.paths
    assert retry.canonical_rows == 0
    assert retry.failures[0]["status"] == "source_conflict"
    assert known_minute_gaps(tmp_path, DAY, DAY)["gap_status_counts"] == {"source_conflict": 1}
    assert evidence.read_bytes() == proof


def test_missing_alternate_preserves_prior_two_source_evidence(tmp_path):
    providers, anchor = sources([DAY])
    first = MinutePipeline(tmp_path, providers=providers, crosscheck_every=1).collect(
        [CODE], DAY, DAY, daily=anchor
    )
    proof = first.failures[0]["evidence"]
    providers["alternate display"].frame = pd.DataFrame()
    retry = MinutePipeline(tmp_path, providers=providers, crosscheck_every=100).collect(
        [CODE], DAY, DAY, daily=anchor
    )
    assert not retry.paths
    assert retry.failures[0]["status"] == "source_conflict"
    assert retry.failures[0]["evidence"] == proof
    assert known_minute_gaps(tmp_path, DAY, DAY)["missing_stock_days"] == 1
