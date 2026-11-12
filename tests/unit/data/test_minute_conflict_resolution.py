import hashlib
import json
from datetime import date
from pathlib import Path

from tests.unit.data.test_minute_conflict_evidence import CODE, DAY, Source, sources
from traderharness.data.management import DataManagement
from traderharness.data.minute_gaps import known_minute_gaps
from traderharness.data.minute_pipeline import MinutePipeline


def test_original_sources_can_resolve_conflict_with_new_bound_proof_without_deleting_old_evidence(tmp_path):
    second = date(2026, 10, 12)
    providers, anchor = sources([DAY, second])
    anchor.to_parquet(tmp_path / "daily.parquet", index=False)
    manager = DataManagement(tmp_path, launch=False)
    job = manager.create(["5min"], str(DAY), str(second), codes=[CODE])
    manager.run(job["id"], providers={"5min": MinutePipeline(tmp_path, providers=providers, crosscheck_every=2)})
    conflict = tmp_path / ".minute_shards" / f"{CODE}_{second}_{second}.conflict.json"
    old_bytes = conflict.read_bytes()
    previous = json.loads(old_bytes)["evidence"]
    providers["alternate display"].frame = providers["primary display"].frame.copy()
    retry = manager.retry(job["id"])
    # Disabling routine sampling must not disable an unresolved conflict's gate.
    manager.run(retry["id"], providers={"5min": MinutePipeline(tmp_path, providers=providers, crosscheck_every=0)})
    assert manager.get(retry["id"])["status"] == "completed"
    assert known_minute_gaps(tmp_path, second, second)["missing_stock_days"] == 0
    assert conflict.read_bytes() == old_bytes
    manifest = json.loads(conflict.with_name(f"{CODE}_{second}_{second}.json").read_text(encoding="utf-8"))
    proof = manifest["quality"]["resolved_source_conflict"]
    assert proof["previous_evidence"] == previous
    assert proof["anchor_signature"] == manifest["signature"]
    assert {item["quality_source"] for item in proof["sources"]} == {"sina", "baostock"}
    for item in proof["sources"]:
        assert hashlib.sha256(Path(item["record"]).read_bytes()).hexdigest() == item["sha256"]
        assert hashlib.sha256(Path(item["raw"]).read_bytes()).hexdigest() == item["raw_sha256"]


def test_agreeing_third_source_cannot_replace_one_of_original_conflicting_sources(tmp_path):
    providers, anchor = sources([DAY])
    initial = MinutePipeline(tmp_path, providers=providers, crosscheck_every=1).collect(
        [CODE], DAY, DAY, daily=anchor)
    assert initial.failures[0]["status"] == "source_conflict"
    third = Source(providers["primary display"].frame.copy(), "eastmoney")
    result = MinutePipeline(tmp_path, providers={"primary display": providers["primary display"], "third": third},
                            crosscheck_every=1).collect([CODE], DAY, DAY, daily=anchor)
    assert not result.paths and result.failures[0]["status"] == "source_conflict"
    assert third.calls == 0
    assert result.failures[0]["evidence"] == initial.failures[0]["evidence"]
    assert known_minute_gaps(tmp_path, DAY, DAY)["gap_status_counts"] == {"source_conflict": 1}
