from datetime import date
from threading import Barrier

import pandas as pd
import pytest

from traderharness.data.minute_pipeline import MinutePipeline, validate_minute_shard

DAY = date(2026, 9, 8)


def bars(code="000001"):
    times = list(pd.date_range("2026-09-08 09:35", periods=24, freq="5min")) + list(
        pd.date_range("2026-09-08 13:05", periods=24, freq="5min")
    )
    return pd.DataFrame(
        {
            "stock_code": code,
            "datetime": times,
            "open": 10.0,
            "high": 10.0,
            "low": 10.0,
            "close": 10.0,
            "volume": 100,
            "amount": 1000.0,
        }
    )


def daily(codes):
    return pd.DataFrame(
        [
            dict(stock_code=c, date=DAY, open=10.0, high=10.0, low=10.0, close=10.0, volume=4800, amount=48000.0)
            for c in codes
        ]
    )


class Provider:
    def __init__(self, barrier=None, fail=False):
        self.calls = []
        self.barrier, self.fail = barrier, fail

    def fetch(self, codes, start, end):
        self.calls.append(codes[0])
        if self.barrier and len(self.calls) == 1:
            self.barrier.wait(timeout=3)
        if self.fail:
            raise ConnectionError("disconnected")
        return bars(codes[0])


def test_supplier_current_metrics_do_not_relabel_previous_job_failure(tmp_path):
    import json

    cache = tmp_path / ".minute_shards"
    cache.mkdir()
    (cache / "suppliers.json").write_text(json.dumps({
        "one": {"last_error": "previous job quality rejection", "last_outcome": "quality_failed"},
    }), encoding="utf-8")
    pipeline = MinutePipeline(tmp_path, providers={"one": Provider()}, crosscheck_every=0)
    pipeline.collect(["000001"], DAY, DAY, daily=daily(["000001"]))
    state = pipeline.metrics["suppliers"]["one"]
    assert state["quality_rejections"] == state["errors"] == 0
    assert state["last_error"] is None
    assert state["last_outcome"] == "accepted"
    assert state["previous_health"]["last_outcome"] == "quality_failed"


def test_supplier_counts_one_rejected_day_inside_one_mixed_response(tmp_path):
    second = date(2026, 9, 9)
    good, bad = bars(), bars()
    bad["datetime"] += pd.Timedelta(days=1)
    anchor = pd.concat([daily(["000001"]), daily(["000001"]).assign(date=second)], ignore_index=True)
    anchor.loc[anchor.date.eq(second), "volume"] = 9000

    class MixedProvider:
        def fetch(self, *args):
            return pd.concat([good, bad], ignore_index=True)

    pipeline = MinutePipeline(tmp_path, providers={"one": MixedProvider()}, crosscheck_every=0)
    result = pipeline.collect(["000001"], DAY, second, daily=anchor)
    state = pipeline.metrics["suppliers"]["one"]
    assert len(result.paths) == len(result.failures) == 1
    assert state["completed_shards"] == state["quality_rejections"] == state["errors"] == 1


def test_independent_sources_work_in_parallel_and_resume_saved_shards(tmp_path):
    barrier = Barrier(2)
    sources = {"one": Provider(barrier), "two": Provider(barrier)}
    codes = ["000001", "600000", "300750", "688001"]
    anchor = daily(codes)
    pipeline = MinutePipeline(tmp_path, providers=sources, crosscheck_every=0)
    result = pipeline.collect(codes, DAY, DAY, daily=anchor)
    assert len(result.paths) == 4
    assert not result.failures
    assert len(set(sources["one"].calls + sources["two"].calls)) == 4
    before = sum(len(p.calls) for p in sources.values())
    resumed = pipeline.collect(codes, DAY, DAY, daily=anchor)
    assert resumed.reused == 4
    assert sum(len(p.calls) for p in sources.values()) == before


def test_failing_supplier_is_stopped_without_repeating_for_every_code(tmp_path):
    broken, good = Provider(fail=True), Provider()
    codes = [str(i).zfill(6) for i in range(20)]
    result = MinutePipeline(tmp_path, providers={"broken": broken, "good": good}, crosscheck_every=0).collect(
        codes, DAY, DAY, daily=daily(codes)
    )
    assert len(result.paths) == 20
    assert len(broken.calls) <= 2
    assert not result.failures


def test_missing_bars_and_wrong_volume_never_pass_quality_gate():
    with pytest.raises(ValueError, match="成交量|分钟|缺"):
        validate_minute_shard(bars().iloc[:-1], daily(["000001"]), "000001", DAY, DAY)
    frame = bars()
    frame["volume"] *= 100
    with pytest.raises(ValueError, match="成交量"):
        validate_minute_shard(frame, daily(["000001"]), "000001", DAY, DAY)


def test_resume_revalidates_corrupt_or_outdated_daily_anchor(tmp_path):
    source = Provider()
    pipeline = MinutePipeline(tmp_path, providers={"one": source}, crosscheck_every=0)
    first = pipeline.collect(["000001"], DAY, DAY, daily=daily(["000001"]))
    first.paths[0].write_bytes(b"corrupted")
    second = pipeline.collect(["000001"], DAY, DAY, daily=daily(["000001"]))
    assert len(second.paths) == 1 and len(source.calls) == 2
    anchor = daily(["000001"])
    anchor["volume"] *= 2
    third = pipeline.collect(["000001"], DAY, DAY, daily=anchor)
    assert not third.paths and third.failures


def test_unchanged_verified_checkpoint_resumes_without_rewriting_or_revalidating(tmp_path, monkeypatch):
    source = Provider()
    pipeline = MinutePipeline(tmp_path, providers={"one": source}, crosscheck_every=0)
    first = pipeline.collect(["000001"], DAY, DAY, daily=daily(["000001"]))
    path = first.paths[0]
    before = (path.read_bytes(), path.stat().st_mtime_ns, path.with_suffix(".json").read_bytes())

    def unexpected(*args, **kwargs):
        raise AssertionError("unchanged hash, anchor and quality version should reuse its receipt")

    monkeypatch.setattr("traderharness.data.minute_pipeline.validate_minute_shard", unexpected)
    second = pipeline.collect(["000001"], DAY, DAY, daily=daily(["000001"]))
    assert second.reused == 1 and second.rows == 48 and second.paths == [path]
    assert len(source.calls) == 1
    assert (path.read_bytes(), path.stat().st_mtime_ns, path.with_suffix(".json").read_bytes()) == before


def test_successful_shard_survives_cancel(tmp_path):
    source = Provider()
    checks = []

    def checkpoint():
        if checks:
            raise InterruptedError("cancelled")

    def progress(**value):
        if value.get("saved_shards", 0):
            checks.append(True)

    pipeline = MinutePipeline(tmp_path, providers={"one": source}, crosscheck_every=0)
    with pytest.raises(InterruptedError):
        pipeline.collect(
            ["000001", "600000"], DAY, DAY, daily=daily(["000001", "600000"]), checkpoint=checkpoint, progress=progress
        )
    result = pipeline.collect(["000001", "600000"], DAY, DAY, daily=daily(["000001", "600000"]))
    assert result.reused == 1 and len(result.paths) == 2


def test_partial_legacy_cache_only_fetches_missing_days(tmp_path):
    yesterday = date(2026, 9, 7)
    anchor = pd.concat([daily(["000001"]).assign(date=yesterday), daily(["000001"])])
    cached = tmp_path / ".update_cache/eastmoney_5min" / f"{yesterday}_{DAY}"
    cached.mkdir(parents=True)
    bars().to_parquet(cached / "000001.parquet", index=False)

    class GapSource:
        calls = []

        def fetch(self, codes, start, end):
            self.calls.append((start, end))
            frame = bars()
            frame["datetime"] -= pd.Timedelta(days=1)
            return frame

    source = GapSource()
    result = MinutePipeline(tmp_path, providers={"one": source}).collect(["000001"], yesterday, DAY, daily=anchor)
    assert not result.failures
    assert result.rows == 96 and result.reused == 1
    assert source.calls == [(yesterday, yesterday)]


def test_existing_canonical_minutes_are_validated_and_not_downloaded_again(tmp_path):
    yesterday = date(2026, 9, 7)
    anchor = pd.concat([daily(["000001"]).assign(date=yesterday), daily(["000001"])])
    folder = tmp_path / "5min_clean/year=2026"
    folder.mkdir(parents=True)
    bars().to_parquet(folder / "part.parquet", index=False)

    class MissingDay:
        calls = []

        def fetch(self, codes, start, end):
            self.calls.append((start, end))
            assert start == end == yesterday
            result = bars()
            result["datetime"] -= pd.Timedelta(days=1)
            return result

    source = MissingDay()
    result = MinutePipeline(tmp_path, providers={"one": source}).collect(["000001"], yesterday, DAY, daily=anchor)
    assert result.rows == 96 and result.reused == 1 and not result.failures
    # A full-history repair must not create millions of duplicate checkpoint
    # files or rewrite already-valid canonical years.
    assert len(result.paths) == 1
    assert source.calls == [(yesterday, yesterday)]


def test_bad_existing_minutes_are_refetched_instead_of_assumed_covered(tmp_path):
    folder = tmp_path / "5min_clean/year=2026"
    folder.mkdir(parents=True)
    bars().iloc[:-1].to_parquet(folder / "part.parquet", index=False)
    source = Provider()
    result = MinutePipeline(tmp_path, providers={"one": source}).collect(["000001"], DAY, DAY, daily=daily(["000001"]))
    assert result.reused == 0 and result.rows == 48
    assert source.calls == ["000001"]


def test_invalid_existing_day_is_archived_repaired_and_other_valid_shards_commit(tmp_path):
    from traderharness.data.management import DataManagement
    from traderharness.data.preflight import session_check

    daily(["000001", "000002"]).to_parquet(tmp_path / "daily.parquet", index=False)
    folder = tmp_path / "5min_clean/year=2026"
    folder.mkdir(parents=True)
    original, _ = validate_minute_shard(bars(), daily(["000001"]), "000001", DAY, DAY)
    original["amount"] = 2000.0
    original.to_parquet(folder / "part.parquet", index=False)
    manager = DataManagement(tmp_path, launch=False)
    job = manager.create(["5min"], str(DAY), str(DAY), codes=["000001", "000002"])
    manager.run(job["id"], providers={"5min": MinutePipeline(tmp_path, providers={"one": Provider()})})
    done = manager.get(job["id"])
    assert done["status"] == "completed", done["results"]
    assert done["results"]["5min"]["failed_shards"] == 0
    assert done["results"]["5min"]["repair"]["repaired_days"] == 1
    assert done["results"]["5min"]["rows_added"] == 48
    import duckdb

    with duckdb.connect() as con:
        rows = con.execute(
            "SELECT stock_code, sum(amount) FROM read_parquet(?) GROUP BY stock_code", [str(folder / "*.parquet")]
        ).fetchall()
    assert dict(rows) == {"000001": 48000.0, "000002": 48000.0}
    archived = next((tmp_path / ".minute_revisions").glob("*/old.parquet"))
    assert pd.read_parquet(archived)["amount"].sum() == 96000.0
    assert manager.check(["5min"], str(DAY), str(DAY))["checks"][0]["ready"] is True
    assert session_check(tmp_path, "5min", [DAY])["ready"] is True


def test_minute_file_merge_is_idempotent_and_rejects_amount_conflict(tmp_path):
    from traderharness.data.writers import Min5PartitionWriter

    clean, _ = validate_minute_shard(bars(), daily(["000001"]), "000001", DAY, DAY)
    path = tmp_path / "shard.parquet"
    clean.to_parquet(path, index=False)
    writer = Min5PartitionWriter(tmp_path / "5min_clean")
    assert writer.merge_files([path]).rows_added == 48
    assert writer.merge_files([path]).rows_added == 0
    original = next((tmp_path / "5min_clean").rglob("*.parquet")).read_bytes()
    clean["amount"] *= 100
    clean.to_parquet(path, index=False)
    with pytest.raises(ValueError, match="冲突"):
        writer.merge_files([path])
    assert next((tmp_path / "5min_clean").rglob("*.parquet")).read_bytes() == original


def test_job_uses_pipeline_and_reports_partial_when_one_security_fails(tmp_path):
    from traderharness.data.management import DataManagement

    codes = ["000001", "600000"]
    daily(codes).to_parquet(tmp_path / "daily.parquet", index=False)

    class Mixed(Provider):
        def fetch(self, codes, start, end):
            frame = bars(codes[0])
            return frame if codes[0] == "000001" else frame.iloc[:-2]

    manager = DataManagement(tmp_path, launch=False)
    job = manager.create(["5min"], str(DAY), str(DAY), codes=codes)
    manager.run(job["id"], providers={"5min": MinutePipeline(tmp_path, providers={"one": Mixed()})})
    stored = manager.get(job["id"])
    assert stored["status"] == "partial", stored
    assert stored["sources"]["5min"]["saved_shards"] == 1
    assert stored["sources"]["5min"]["merged_shards"] == 1
    assert stored["results"]["5min"]["check"]["ready"] is False
    assert stored["results"]["5min"]["failed_shards"] == 1
    assert list((tmp_path / ".minute_shards/rejected").glob("*.parquet"))
    import hashlib
    from pathlib import Path

    from traderharness.data.minute_gaps import known_minute_gaps

    example = known_minute_gaps(tmp_path, DAY, DAY)["missing_examples"][0]
    proof = example["last_quality_failure"]["evidence"]
    assert hashlib.sha256(Path(proof["record"]).read_bytes()).hexdigest() == proof["sha256"]
    assert hashlib.sha256(Path(proof["raw"]).read_bytes()).hexdigest() == proof["raw_sha256"]


def test_one_bad_day_keeps_other_days_and_falls_back_only_for_bad_day(tmp_path):
    days = [d.date() for d in pd.bdate_range("2026-09-08", periods=9)]
    anchor = pd.concat([daily(["000001"]).assign(date=d) for d in days], ignore_index=True)

    class Days:
        def __init__(self, bad=False):
            self.calls = []
            self.bad = bad

        def fetch(self, codes, start, end):
            self.calls.append((start, end))
            parts = []
            for day in days:
                if not start <= day <= end:
                    continue
                f = bars().copy()
                f["datetime"] += pd.Timedelta(days=(day - DAY).days)
                if self.bad and day == days[4]:
                    # Totals and daily OHLC still match: only bar semantics fail.
                    f.loc[0, "amount"], f.loc[1, "amount"] = 1500, 500
                parts.append(f)
            return pd.concat(parts, ignore_index=True)

    first, backup = Days(bad=True), Days()
    pipeline = MinutePipeline(tmp_path, providers={"first": first, "backup": backup}, crosscheck_every=0)
    result = pipeline.collect(["000001"], days[0], days[-1], daily=anchor)
    assert len(result.paths) == 9 and result.rows == 9 * 48 and not result.failures
    assert first.calls == [(days[0], days[-1])]
    assert backup.calls == [(days[4], days[4])]
    assert list((tmp_path / ".minute_shards/staging").glob("*.parquet"))
    assert list((tmp_path / ".minute_shards/rejected").glob("*.parquet"))
    resumed = pipeline.collect(["000001"], days[0], days[-1], daily=anchor)
    assert resumed.reused == 9
    assert len(first.calls) == len(backup.calls) == 1


def test_missing_returned_days_are_not_misreported_as_quality_corruption(tmp_path):
    yesterday = date(2026, 9, 7)
    anchor = pd.concat([daily(["000001"]).assign(date=yesterday), daily(["000001"])])
    result = MinutePipeline(tmp_path, providers={"rolling": Provider()}, crosscheck_every=0).collect(
        ["000001"], yesterday, DAY, daily=anchor
    )
    assert len(result.paths) == 1 and result.rows == 48
    assert len(result.failures) == 1
    assert result.failures[0]["start"] == str(yesterday)
    assert result.failures[0]["status"] == "range_unavailable"


def test_resume_revalidates_old_quality_proof_and_records_provider_provenance(tmp_path):
    import hashlib
    import json

    source = Provider()
    pipeline = MinutePipeline(tmp_path, providers={"one": source}, crosscheck_every=0)
    initial = pipeline.collect(["000001"], DAY, DAY, daily=daily(["000001"]))
    path = initial.paths[0]
    old = pd.read_parquet(path)
    old.loc[0, "amount"], old.loc[1, "amount"] = 1500, 500
    old["quality_version"] = 1
    old.to_parquet(path, index=False)
    proof = json.loads(path.with_suffix(".json").read_text())
    proof["quality"]["version"] = 1
    proof["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    path.with_suffix(".json").write_text(json.dumps(proof))
    resumed = pipeline.collect(["000001"], DAY, DAY, daily=daily(["000001"]))
    assert resumed.reused == 0 and source.calls == ["000001", "000001"]
    clean = pd.read_parquet(resumed.paths[0])
    assert clean["data_source"].eq("one").all() and clean["quality_version"].eq(2).all()
    assert clean["amount"].eq(1000).all()


def test_bad_canonical_gap_survives_valid_staging_until_writer_commits(tmp_path):
    import json

    from traderharness.data.minute_gaps import clear_minute_gaps

    folder = tmp_path / "5min_clean/year=2026"
    folder.mkdir(parents=True)
    old = bars()
    old.loc[0, "amount"], old.loc[1, "amount"] = 1500, 500
    old.to_parquet(folder / "bad.parquet", index=False)
    pipeline = MinutePipeline(tmp_path, providers={"one": Provider()}, crosscheck_every=0)
    result = pipeline.collect(["000001"], DAY, DAY, daily=daily(["000001"]))
    assert len(result.paths) == 1
    path = tmp_path / ".minute_shards/gaps.json"
    ledger = json.loads(path.read_text(encoding="utf-8"))
    assert len(ledger["items"]) == 1
    assert ledger["items"][0]["source"] == "canonical"
    assert ledger["items"][0]["status"] == "quality_failed"
    clear_minute_gaps(tmp_path, [("000001", DAY)])
    assert json.loads(path.read_text(encoding="utf-8"))["items"] == []


def test_empty_response_remains_failure_and_records_retryable_day_gap(tmp_path):
    import json

    class Empty:
        def fetch(self, *args):
            return bars().iloc[:0]

    pipeline = MinutePipeline(tmp_path, providers={"empty": Empty()}, crosscheck_every=0)
    result = pipeline.collect(["000001"], DAY, DAY, daily=daily(["000001"]))
    assert not result.paths and result.failures[0]["status"] == "empty_response"
    path = tmp_path / ".minute_shards/gaps.json"
    assert json.loads(path.read_text(encoding="utf-8"))["items"][0]["date"] == str(DAY)
    repaired = MinutePipeline(tmp_path, providers={"good": Provider()}, crosscheck_every=0).collect(
        ["000001"], DAY, DAY, daily=daily(["000001"])
    )
    assert len(repaired.paths) == 1
    # A valid checkpoint still needs the ordinary writer commit before it can
    # resolve even a retryable, non-quality gap.
    assert json.loads(path.read_text(encoding="utf-8"))["items"][0]["status"] == "empty_response"


def test_old_multiday_checkpoint_is_reused_as_days_without_network(tmp_path):
    import hashlib
    import json

    yesterday = date(2026, 9, 7)
    anchor = pd.concat([daily(["000001"]).assign(date=yesterday), daily(["000001"])])
    cache = tmp_path / ".minute_shards"
    cache.mkdir()
    path = cache / f"000001_{yesterday}_{DAY}.parquet"
    pd.concat([bars().assign(datetime=bars().datetime - pd.Timedelta(days=1)), bars()]).to_parquet(path, index=False)
    path.with_suffix(".json").write_text(
        json.dumps(
            dict(version=1, source="sina", quality={"version": 1}, sha256=hashlib.sha256(path.read_bytes()).hexdigest())
        )
    )
    source = Provider()
    result = MinutePipeline(tmp_path, providers={"one": source}, crosscheck_every=0).collect(
        ["000001"], yesterday, DAY, daily=anchor
    )
    assert result.reused == 2 and len(result.paths) == 2 and not source.calls
    assert all(pd.read_parquet(p).data_source.eq("sina").all() for p in result.paths)


def test_valid_staging_preserves_quality_cause_until_normal_writer_commit(tmp_path):
    from traderharness.data.management import DataManagement
    from traderharness.data.minute_gaps import known_minute_gaps, update_minute_gaps

    anchor = daily(["000001"])
    anchor.to_parquet(tmp_path / "daily.parquet", index=False)
    update_minute_gaps(tmp_path, [dict(code="000001", date=str(DAY), status="quality_failed",
                                      source="other", error="previous raw volume mismatch")])
    pipeline = MinutePipeline(tmp_path, providers={"one": Provider()}, crosscheck_every=0)
    staged = pipeline.collect(["000001"], DAY, DAY)
    assert len(staged.paths) == 1
    assert known_minute_gaps(tmp_path, DAY, DAY)["missing_stock_days"] == 1
    manager = DataManagement(tmp_path, launch=False)
    job = manager.create(["5min"], str(DAY), str(DAY), codes=["000001"])
    manager.run(job["id"], providers={"5min": pipeline})
    assert manager.get(job["id"])["status"] == "completed"
    assert known_minute_gaps(tmp_path, DAY, DAY)["missing_stock_days"] == 0
