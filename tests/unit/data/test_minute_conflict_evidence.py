"""A rejected cross-source comparison must identify the exact compared observations."""

import hashlib
import json
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from traderharness.data.minute_gaps import known_minute_gaps
from traderharness.data.minute_pipeline import MinutePipeline
from traderharness.data.minute_quality import compare_minute_shards, validate_minute_shard

DAY = date(2026, 10, 9)
CODE = "601958"


def fixtures(days):
    parts, anchors = [], []
    for day in days:
        times = list(pd.date_range(f"{day} 09:35", periods=24, freq="5min")) + list(
            pd.date_range(f"{day} 13:05", periods=24, freq="5min")
        )
        parts.append(pd.DataFrame(dict(stock_code=CODE, datetime=times, open=10.0,
                                       high=10.2, low=9.8, close=10.0, volume=100, amount=1000.0)))
        anchors.append(dict(stock_code=CODE, date=day, open=10.0, high=10.2, low=9.8,
                            close=10.0, volume=4800, amount=48000.0))
    return pd.concat(parts, ignore_index=True), pd.DataFrame(anchors)


class Source:
    def __init__(self, frame, source):
        self.frame, self.quality_source = frame, source
        self.calls = 0

    def fetch(self, codes, start, end):
        self.calls += 1
        dates = pd.to_datetime(self.frame.datetime).dt.date
        frame = self.frame.loc[dates.between(start, end)].copy()
        frame.attrs["raw_response"] = {
            "fixture_source": self.quality_source, "generation": self.calls,
            "rows": json.loads(frame.to_json(orient="records", date_format="iso")),
        }
        return frame


def sources(days):
    first, anchors = fixtures(days)
    second = first.copy()
    # Each source still satisfies the same daily OHLC, totals and bar economics.
    second.loc[second.index % 48 == 30, "open"] = 10.05
    return {"primary display": Source(first, "sina"), "alternate display": Source(second, "baostock")}, anchors


def replay(proof, anchor):
    assert proof["kind"] == "source_comparison" and proof["quality_version"] == 2
    assert proof["code"] == CODE
    start, end = date.fromisoformat(proof["start"]), date.fromisoformat(proof["end"])
    expected = anchor[anchor.date.between(start, end)]
    signature = hashlib.sha256(expected.to_json(orient="split", index=False).encode()).hexdigest()
    assert proof["anchor_signature"] == signature
    assert [p["source"] for p in proof["sources"]] == ["primary display", "alternate display"]
    assert [p["quality_source"] for p in proof["sources"]] == ["sina", "baostock"]
    selected, generations, raw_counts = [], [], []
    for observation in proof["sources"]:
        manifest, raw = Path(observation["record"]), Path(observation["raw"])
        assert hashlib.sha256(manifest.read_bytes()).hexdigest() == observation["sha256"]
        assert hashlib.sha256(raw.read_bytes()).hexdigest() == observation["raw_sha256"]
        record = json.loads(manifest.read_text(encoding="utf-8"))
        assert record["source"] == observation["source"]
        native = json.loads(record["raw_response"])
        assert native["fixture_source"] == observation["quality_source"]
        generations.append(native["generation"])
        frame = pd.read_parquet(raw)
        raw_counts.append(len(frame))
        frame = frame[pd.to_datetime(frame.datetime).dt.date.between(start, end)]
        clean, quality = validate_minute_shard(
            frame, expected, CODE, start, end, source=observation["quality_source"]
        )
        assert quality["daily_reconciled"] is True
        selected.append(clean)
    with pytest.raises(ValueError) as caught:
        compare_minute_shards(*selected)
    assert str(caught.value) == proof["error"]
    return generations, raw_counts


def persisted_proof(root, result, day):
    failed = next(row for row in result.failures if row["start"] == str(day))
    assert failed["status"] == "source_conflict"
    proof = failed["evidence"]
    path = root / ".minute_shards" / f"{CODE}_{day}_{day}.conflict.json"
    persisted = json.loads(path.read_text(encoding="utf-8"))
    assert persisted == failed
    gap = known_minute_gaps(root, day, day)["missing_examples"][0]
    assert gap["evidence"] == gap["last_quality_failure"]["evidence"] == proof
    assert gap["last_attempt"]["evidence"] == proof
    assert failed["error"] == proof["error"] == gap["error"]
    assert not result.paths
    return proof


def test_conflict_binds_each_current_generation_on_all_durable_surfaces(tmp_path):
    providers, anchor = sources([DAY])
    pipeline = MinutePipeline(tmp_path, providers=providers, crosscheck_every=1)
    old_proofs = []
    for generation in [1, 2]:
        result = pipeline.collect([CODE], DAY, DAY, daily=anchor)
        proof = persisted_proof(tmp_path, result, DAY)
        assert replay(proof, anchor) == ([generation, generation], [48, 48])
        if old_proofs:
            assert proof["sources"] != old_proofs[0]["sources"]
            assert replay(old_proofs[0], anchor) == ([1, 1], [48, 48])
        old_proofs.append(proof)


def test_multiday_raw_proof_binds_exact_day_subset_and_existing_anchor_signature(tmp_path):
    second = date(2026, 10, 12)
    providers, anchor = sources([DAY, second])
    result = MinutePipeline(tmp_path, providers=providers, crosscheck_every=1).collect(
        [CODE], DAY, second, daily=anchor
    )
    assert len(result.failures) == 2
    for day in [DAY, second]:
        proof = persisted_proof(tmp_path, result, day)
        assert proof["start"] == proof["end"] == str(day)
        _, raw_counts = replay(proof, anchor)
        assert raw_counts == [96, 48]


def test_empty_crosscheck_has_no_invented_two_observation_proof(tmp_path):
    providers, anchor = sources([DAY])
    providers["alternate display"].frame = providers["alternate display"].frame.iloc[:0]
    result = MinutePipeline(tmp_path, providers=providers, crosscheck_every=1).collect(
        [CODE], DAY, DAY, daily=anchor
    )
    assert not result.failures and len(result.paths) == 1
    assert not list((tmp_path / ".minute_shards").glob("*.conflict.json"))
