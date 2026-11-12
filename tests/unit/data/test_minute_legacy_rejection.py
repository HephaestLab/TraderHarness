"""A legacy misclassified provider rejection needs replayable original evidence."""

import base64
import hashlib
import json
import os
import time
from pathlib import Path

import pytest

from tests.unit.data.test_minute_conflict_evidence import CODE, DAY, Source, fixtures
from traderharness.data.management import DataManagement
from traderharness.data.minute_conflict_retry import legacy_rejection_unchanged, unresolved_source_conflicts
from traderharness.data.minute_gaps import known_minute_gaps, update_minute_gaps
from traderharness.data.minute_pipeline import MinutePipeline
from traderharness.data.zzshare_minute import ZzshareMinuteSource

KEY = f"{CODE}_{DAY}_{DAY}"


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


def seed_legacy(root):
    created = time.time()
    frame, anchors = fixtures([DAY])
    records = [dict(code=CODE + ".SH", trade_time=row.datetime.strftime("%Y%m%d%H%M"),
                    open=row.open, high=row.high, low=row.low, close=row.close,
                    vol=row.volume, amount=row.amount) for row in frame.itertuples()]
    records[4]["amount"] = 5000.0
    raw = json.dumps(dict(code=200, data=records)).encode()
    with pytest.raises(ValueError, match="VWAP") as caught:
        ZzshareMinuteSource._parse(object.__new__(ZzshareMinuteSource), raw, CODE, DAY, DAY)
    error = str(caught.value)
    request = dict(url=f"https://api.zizizaizai.com/v3/market/kline/minute/{CODE}.SH", params=dict(
        freq="5min", start_time=DAY.strftime("%Y%m%d") + " 09:30:00",
        end_time=DAY.strftime("%Y%m%d") + " 15:00:00", count=500, candle_mode=0))
    raw_digest = hashlib.sha256(raw).hexdigest()
    request_digest = hashlib.sha256(json.dumps(request, sort_keys=True).encode()).hexdigest()
    raw_path = root / ".minute_shards/zzshare/raw" / f"{request_digest}-{raw_digest}.json"
    receipt = dict(version=1, request=request, status=200, headers={}, raw_sha256=raw_digest,
                   raw_base64=base64.b64encode(raw).decode(), acquired_at=created)
    write(raw_path, receipt)
    rejected_path = root / ".minute_shards/rejected" / f"{KEY}.original.json"
    write(rejected_path, dict(source="自在量化分钟", saved_at=created + 0.001, error=error,
                             status="provider_error", raw_response=json.dumps(
                                 ZzshareMinuteSource._proof(raw_path, receipt))))
    sidecar = root / ".minute_shards" / f"{KEY}.conflict.json"
    write(sidecar, dict(code=CODE, start=str(DAY), end=str(DAY), status="source_conflict", error=error))
    update_minute_gaps(root, [dict(code=CODE, date=str(DAY), status="source_conflict", error=error,
                                  source="新浪", quality_version=2)])
    return frame, anchors, dict(raw=raw_path, rejected=rejected_path, sidecar=sidecar)


def read(root):
    return unresolved_source_conflicts(root, DAY, DAY, [CODE])[KEY]


def test_original_provider_rejection_can_be_proven_read_only(tmp_path):
    _, _, paths = seed_legacy(tmp_path)
    before = {path: digest(path) for path in paths.values()}
    found = read(tmp_path)
    assert found["sources"] == () and found["evidence"] is None
    proof = found["recovery"]
    assert proof["kind"] == "legacy_provider_rejection"
    assert proof["reproduced_error"] == proof["original_conflict"]["content"]["error"]
    assert proof["rejected_source"] == "zzshare"
    assert proof["original_gap"]["status"] == "source_conflict"
    assert {path: digest(path) for path in paths.values()} == before
    assert known_minute_gaps(tmp_path, DAY, DAY)["gap_status_counts"] == {"source_conflict": 1}


@pytest.mark.parametrize("damage", ["missing_raw", "raw_digest", "wrong_request", "adjusted",
                                     "wrong_error", "wrong_scope", "bad_pair", "sidecar_pair",
                                     "raw_business_error", "ambiguous_rejection", "unrelated_time", "future_raw"])
def test_incomplete_or_inconsistent_original_proof_remains_isolated(tmp_path, damage):
    _, _, paths = seed_legacy(tmp_path)
    raw = json.loads(paths["raw"].read_text(encoding="utf-8"))
    sidecar = json.loads(paths["sidecar"].read_text(encoding="utf-8"))
    if damage == "missing_raw":
        paths["raw"].unlink()
    elif damage == "raw_digest":
        raw["raw_sha256"] = "0" * 64
        write(paths["raw"], raw)
    elif damage == "wrong_request":
        raw["request"]["params"]["start_time"] = "20261008 09:30:00"
        write(paths["raw"], raw)
    elif damage == "adjusted":
        raw["request"]["params"]["candle_mode"] = 1
        write(paths["raw"], raw)
    elif damage == "wrong_error":
        sidecar["error"] = sidecar["error"].replace("09:55", "10:00")
        write(paths["sidecar"], sidecar)
    elif damage == "wrong_scope":
        sidecar["code"] = "000001"
        write(paths["sidecar"], sidecar)
    elif damage == "bad_pair":
        update_minute_gaps(tmp_path, [dict(code=CODE, date=str(DAY), status="source_conflict",
                                          error=sidecar["error"], quality_version=2,
                                          evidence=dict(kind="source_comparison", sources=[]))])
    elif damage == "sidecar_pair":
        sidecar["evidence"] = dict(kind="source_comparison", sources=[])
        write(paths["sidecar"], sidecar)
    elif damage == "raw_business_error":
        raw["raw_base64"] = base64.b64encode(b'{"code":429}').decode()
        write(paths["raw"], raw)
    elif damage == "unrelated_time":
        rejected = json.loads(paths["rejected"].read_text(encoding="utf-8"))
        rejected["saved_at"] -= 100
        write(paths["rejected"], rejected)
    elif damage == "future_raw":
        raw["acquired_at"] = time.time() + 100
        write(paths["raw"], raw)
    else:
        write(paths["rejected"].with_name(f"{KEY}.another.json"),
              json.loads(paths["rejected"].read_text(encoding="utf-8")))
    found = read(tmp_path)
    assert found["sources"] == ()
    assert not found.get("recovery")
    assert known_minute_gaps(tmp_path, DAY, DAY)["missing_stock_days"] == 1


@pytest.mark.parametrize("local", ["none", "checkpoint", "canonical"])
def test_recovery_requires_a_fresh_candidate_and_preserves_gap_until_commit(tmp_path, local):
    frame, anchors = fixtures([DAY])
    if local == "checkpoint":
        MinutePipeline(tmp_path, providers={"fresh": Source(frame, "sina")}, crosscheck_every=0).collect(
            [CODE], DAY, DAY, daily=anchors)
    if local == "canonical":
        folder = tmp_path / "5min_clean/2026"
        folder.mkdir(parents=True)
        frame.assign(data_source="sina").to_parquet(folder / "part.parquet", index=False)
    frame, anchors, paths = seed_legacy(tmp_path)
    original = {path: digest(path) for path in paths.values()}
    provider = Source(frame, "sina")
    result = MinutePipeline(tmp_path, providers={"fresh": provider}, crosscheck_every=0).collect(
        [CODE], DAY, DAY, daily=anchors)
    assert provider.calls == 1 and len(result.paths) == 1 and not result.failures
    assert result.reused == 0
    assert known_minute_gaps(tmp_path, DAY, DAY)["gap_status_counts"] == {"source_conflict": 1}
    manifest = json.loads(result.paths[0].with_suffix(".json").read_text(encoding="utf-8"))
    proof = manifest["quality"]["legacy_source_conflict_resolution"]
    assert proof["cross_source_agreement"] is False
    correction = Path(proof["correction"]["record"])
    assert digest(correction) == proof["correction"]["sha256"]
    retained = json.loads(correction.read_text(encoding="utf-8"))["correction"]
    assert retained["original_gap"]["status"] == "source_conflict"
    assert digest(Path(proof["candidate"]["raw"])) == proof["candidate"]["raw_sha256"]
    assert {path: digest(path) for path in paths.values()} == original


def test_normal_manager_commit_clears_only_proven_legacy_rejection(tmp_path):
    frame, anchors, paths = seed_legacy(tmp_path)
    anchors.to_parquet(tmp_path / "daily.parquet", index=False)
    original = {path: digest(path) for path in paths.values()}
    manager = DataManagement(tmp_path, launch=False)
    job = manager.create(["5min"], str(DAY), str(DAY), codes=[CODE])
    manager.run(job["id"], providers={"5min": MinutePipeline(
        tmp_path, providers={"fresh": Source(frame, "sina")}, crosscheck_every=0)})
    assert manager.get(job["id"])["status"] == "completed"
    assert known_minute_gaps(tmp_path, DAY, DAY)["missing_stock_days"] == 0
    assert {path: digest(path) for path in paths.values()} == original


def test_failed_fresh_candidate_does_not_change_original_legacy_gap(tmp_path):
    frame, anchors, paths = seed_legacy(tmp_path)
    ledger = tmp_path / ".minute_shards/gaps.json"
    original = {path: digest(path) for path in [ledger, *paths.values()]}
    invalid = frame.copy()
    invalid.loc[0, "amount"] = 5000.0
    provider = Source(invalid, "sina")
    result = MinutePipeline(tmp_path, providers={"fresh": provider}, crosscheck_every=0).collect(
        [CODE], DAY, DAY, daily=anchors)
    assert provider.calls == 1
    assert not result.paths and result.failures
    assert {path: digest(path) for path in [ledger, *paths.values()]} == original


def test_source_evidence_changed_after_replay_cannot_authorize_recovery(tmp_path):
    frame, anchors, paths = seed_legacy(tmp_path)

    class MutatingSource(Source):
        def fetch(self, *args):
            paths["raw"].write_text("{}", encoding="utf-8")
            return super().fetch(*args)

    result = MinutePipeline(tmp_path, providers={"fresh": MutatingSource(frame, "sina")},
                            crosscheck_every=0).collect([CODE], DAY, DAY, daily=anchors)
    assert not result.paths
    assert known_minute_gaps(tmp_path, DAY, DAY)["missing_stock_days"] == 1


def test_matching_diagnostic_strings_cannot_replace_replaying_original_raw(tmp_path):
    _, _, paths = seed_legacy(tmp_path)
    ledger = tmp_path / ".minute_shards/gaps.json"
    # Rewriting all diagnostic copies to agree still cannot make the unchanged
    # original response fail at a different candle than it actually did.
    for path in [ledger, paths["sidecar"], paths["rejected"]]:
        text = path.read_text(encoding="utf-8").replace("09:55:00", "10:00:00")
        path.write_text(text, encoding="utf-8")
    assert not read(tmp_path).get("recovery")


def test_same_size_original_raw_mutation_with_restored_mtime_fails_closed(tmp_path, monkeypatch):
    _, _, paths = seed_legacy(tmp_path)
    target = paths["raw"].resolve()
    original_read = Path.read_bytes

    def mutate_after_read(path):
        raw = original_read(path)
        if path == target:
            before = path.stat()
            changed = raw.replace(b'"status": 200', b'"status": 201')
            assert len(changed) == len(raw) and changed != raw
            path.write_bytes(changed)
            os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        return raw

    monkeypatch.setattr(Path, "read_bytes", mutate_after_read)
    assert not read(tmp_path).get("recovery")


def test_failed_commit_keeps_gap_and_retry_fetches_fresh_again(tmp_path, monkeypatch):
    from traderharness.data.writers import Min5PartitionWriter

    frame, anchors, paths = seed_legacy(tmp_path)
    anchors.to_parquet(tmp_path / "daily.parquet", index=False)
    original = digest(paths["sidecar"])
    provider = Source(frame, "sina")
    pipeline = MinutePipeline(tmp_path, providers={"fresh": provider}, crosscheck_every=0)
    manager = DataManagement(tmp_path, launch=False)
    job = manager.create(["5min"], str(DAY), str(DAY), codes=[CODE])

    def fail_commit(*args, **kwargs):
        raise OSError("fixture commit unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(Min5PartitionWriter, "merge_files", fail_commit)
        manager.run(job["id"], providers={"5min": pipeline})
    assert manager.get(job["id"])["status"] == "failed"
    assert known_minute_gaps(tmp_path, DAY, DAY)["missing_stock_days"] == 1
    assert provider.calls == 1
    retry = manager.retry(job["id"])
    manager.run(retry["id"], providers={"5min": pipeline})
    assert manager.get(retry["id"])["status"] == "completed"
    assert provider.calls == 2
    assert digest(paths["sidecar"]) == original


def test_new_real_comparison_after_correction_requires_its_original_pair(tmp_path):
    frame, anchors, paths = seed_legacy(tmp_path)
    original = digest(paths["sidecar"])
    other = frame.copy()
    other.loc[30, "open"] = 10.05
    providers = {"primary": Source(frame, "sina"), "alternate": Source(other, "baostock")}
    result = MinutePipeline(tmp_path, providers=providers, crosscheck_every=1).collect(
        [CODE], DAY, DAY, daily=anchors)
    assert not result.paths and result.failures[0]["status"] == "source_conflict"
    found = read(tmp_path)
    assert not found.get("recovery")
    assert set(found["sources"]) == {"sina", "baostock"}
    assert digest(paths["sidecar"]) == original
    third = Source(frame, "eastmoney")
    retry = MinutePipeline(tmp_path, providers={"primary": providers["primary"], "third": third},
                           crosscheck_every=0).collect([CODE], DAY, DAY, daily=anchors)
    assert not retry.paths and third.calls == 0
    assert digest(paths["sidecar"]) == original


def test_another_gap_update_does_not_invalidate_unchanged_legacy_target(tmp_path):
    seed_legacy(tmp_path)
    original = read(tmp_path)
    update_minute_gaps(tmp_path, [dict(code="000001", date=str(DAY), status="provider_error", error="other")])
    assert legacy_rejection_unchanged(original)
    # Unlike an unrelated update, a changed target requires a new scoped read.
    update_minute_gaps(tmp_path, [dict(code=CODE, date=str(DAY), status="source_conflict", error="changed")])
    assert not legacy_rejection_unchanged(original)


def test_unrelated_failure_in_prior_batch_does_not_block_legacy_recovery(tmp_path):
    import pandas as pd

    frame, anchors, _ = seed_legacy(tmp_path)
    other = frame.assign(stock_code="000001")
    other.loc[0, "amount"] = 5000.0
    daily = pd.concat([anchors.assign(stock_code="000001"), anchors], ignore_index=True)

    class MultipleSecurities(Source):
        def fetch(self, codes, *args):
            self.frame = other if codes == ["000001"] else frame
            return super().fetch(codes, *args)

    provider = MultipleSecurities(frame, "sina")
    result = MinutePipeline(tmp_path, providers={"fresh": provider}, crosscheck_every=0).collect(
        ["000001", CODE], DAY, DAY, daily=daily)
    assert len(result.paths) == 1
    assert result.paths[0].stem == KEY
    assert {failure["code"] for failure in result.failures} == {"000001"}


def test_conflict_diagnostics_remain_json_serializable(tmp_path):
    seed_legacy(tmp_path)
    json.dumps(read(tmp_path))


def test_postwrite_fingerprint_respects_existing_zero_volume_canonical_contract(tmp_path):
    frame, anchors, _ = seed_legacy(tmp_path)
    frame.loc[[10, 11], ["volume", "amount"]] = 0
    anchors.loc[0, ["volume", "amount"]] = [4600, 46000.0]
    anchors.to_parquet(tmp_path / "daily.parquet", index=False)
    manager = DataManagement(tmp_path, launch=False)
    job = manager.create(["5min"], str(DAY), str(DAY), codes=[CODE])
    manager.run(job["id"], providers={"5min": MinutePipeline(
        tmp_path, providers={"fresh": Source(frame, "sina")}, crosscheck_every=0)})
    assert manager.get(job["id"])["status"] == "completed"
    assert manager.get(job["id"])["results"]["5min"]["committed_rows"] == 46
    assert known_minute_gaps(tmp_path, DAY, DAY)["missing_stock_days"] == 0
