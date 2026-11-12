"""Unresolved comparisons remain isolated even when their proof is damaged."""

import copy
import hashlib
import json
import os
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from traderharness.data.minute_gaps import clear_minute_gaps, update_minute_gaps

CODE = "000001"
DAY = date(2026, 9, 8)
KEY = f"{CODE}_{DAY}_{DAY}"


def seed(root):
    folder = root / ".minute_shards/staging"
    folder.mkdir(parents=True)
    sources = []
    for name, origin in [("first supplier", "sina"), ("second supplier", "BaoStock")]:
        raw = folder / f"{origin}.parquet"
        pd.DataFrame([dict(stock_code=CODE, datetime=pd.Timestamp(f"{DAY} 09:35"),
                           open=10., high=10.2, low=9.8, close=10., volume=100, amount=1000.)]).to_parquet(raw)
        record = raw.with_suffix(".json")
        record.write_text(json.dumps(dict(source=name, parquet=raw.name)), encoding="utf-8")
        sources.append(dict(source=name, quality_source=origin, record=str(record),
                            sha256=hashlib.sha256(record.read_bytes()).hexdigest(), raw=str(raw),
                            raw_sha256=hashlib.sha256(raw.read_bytes()).hexdigest()))
    proof = dict(kind="source_comparison", version=1, code=CODE, start=str(DAY), end=str(DAY),
                 quality_version=2, anchor_signature="a" * 64, error="different intraday observations", sources=sources)
    update_minute_gaps(root, [dict(code=CODE, date=str(DAY), status="source_conflict", evidence=proof,
                                  error=proof["error"])])
    return proof


def read(root, **kwargs):
    from traderharness.data.minute_conflict_retry import unresolved_source_conflicts

    return unresolved_source_conflicts(root, DAY, DAY, **kwargs)


def test_source_ids_require_bound_retained_evidence_and_scope(tmp_path):
    proof = seed(tmp_path)
    found = read(tmp_path)
    assert found[KEY]["sources"] == ("sina", "baostock")
    assert found[KEY]["evidence"] == proof
    assert read(tmp_path, codes=["000002"]) == {}


@pytest.mark.parametrize("damage", ["missing", "raw_digest", "manifest_digest", "source_identity",
                                     "wrong_day", "same_source", "scope_absent", "outside_folder"])
def test_bad_or_missing_original_evidence_never_erases_unresolved_conflict(tmp_path, damage):
    proof = seed(tmp_path)
    changed = copy.deepcopy(proof)
    first = changed["sources"][0]
    if damage == "missing":
        changed = None
    elif damage == "raw_digest":
        first["raw_sha256"] = "0" * 64
    elif damage == "manifest_digest":
        first["sha256"] = "0" * 64
    elif damage == "source_identity":
        first["source"] = "different supplier"
    elif damage == "wrong_day":
        changed["start"] = "2026-09-09"
    elif damage == "same_source":
        changed["sources"][1]["quality_source"] = "sina"
    elif damage == "scope_absent":
        changed["code"] = "000002"
    else:
        first["raw"] = str(tmp_path / "outside.parquet")
    update_minute_gaps(tmp_path, [dict(code=CODE, date=str(DAY), status="source_conflict", evidence=changed,
                                      error="still unresolved")])
    found = read(tmp_path)
    assert KEY in found
    assert found[KEY]["sources"] == ()
    assert found[KEY]["error"]


def test_prior_source_conflict_survives_later_transport_failure(tmp_path):
    proof = seed(tmp_path)
    path = tmp_path / ".minute_shards/gaps.json"
    ledger = json.loads(path.read_text(encoding="utf-8"))
    ledger["items"][0].update(status="provider_unavailable", evidence=None)
    path.write_text(json.dumps(ledger), encoding="utf-8")
    assert read(tmp_path)[KEY]["sources"] == ("sina", "baostock")
    assert read(tmp_path)[KEY]["evidence"] == proof


def test_active_canonical_failure_uses_exact_conflict_sidecar_but_cleared_history_does_not(tmp_path):
    proof = seed(tmp_path)
    sidecar = tmp_path / ".minute_shards" / f"{KEY}.conflict.json"
    sidecar.write_text(json.dumps(dict(code=CODE, start=str(DAY), end=str(DAY),
                                     status="source_conflict", error=proof["error"], evidence=proof)), encoding="utf-8")
    ledger = tmp_path / ".minute_shards/gaps.json"
    ledger.write_text(json.dumps(dict(version=1, items=[dict(
        code=CODE, date=str(DAY), status="quality_failed", source="canonical", error="invalid old canonical"
    )])), encoding="utf-8")
    assert read(tmp_path)[KEY]["sources"] == ("sina", "baostock")
    clear_minute_gaps(tmp_path, [(CODE, str(DAY))])
    assert read(tmp_path) == {}
    assert sidecar.exists()


def test_same_size_evidence_rewrite_with_restored_mtime_during_read_stays_unresolved(tmp_path, monkeypatch):
    proof = seed(tmp_path)
    target = Path(proof["sources"][0]["record"])
    original_read = Path.read_text

    def read_then_mutate(path, *args, **kwargs):
        text = original_read(path, *args, **kwargs)
        if path == target:
            before = path.stat()
            replacement = text.replace("first supplier", "ghost supplier")
            assert len(replacement.encode()) == before.st_size
            path.write_text(replacement, encoding="utf-8")
            os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        return text

    monkeypatch.setattr(Path, "read_text", read_then_mutate)
    assert read(tmp_path)[KEY]["sources"] == ()
