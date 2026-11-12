import hashlib
import json
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from traderharness.data.minute_pipeline import MinutePipeline

DAY = date(2026, 10, 15)


def anchor():
    return pd.DataFrame([dict(stock_code="000001", date=DAY, open=10., high=10., low=10.,
                              close=10., volume=4800., amount=48000.)])


def checkpoint(root, filename, *, corrupt=False):
    folder = root / ".minute_shards"
    folder.mkdir(exist_ok=True)
    times = pd.date_range("2026-10-15 09:35", periods=24, freq="5min").append(
        pd.date_range("2026-10-15 13:05", periods=24, freq="5min"))
    frame = pd.DataFrame(dict(stock_code="000001", datetime=times, open=10., high=10., low=10.,
                              close=10., volume=100., amount=1000.))
    path = folder / filename
    frame.to_parquet(path, index=False)
    path.with_suffix(".json").write_text(json.dumps(dict(version=1, source="eastmoney",
        sha256="incorrect" if corrupt else hashlib.sha256(path.read_bytes()).hexdigest())), encoding="utf-8")
    return path


@pytest.mark.parametrize("filename", ["000001_2021-01-01_2021-12-31.parquet",
                                      "000001_2027-01-01_2027-12-31.parquet"])
def test_outside_named_scope_is_never_opened_or_counted_as_coverage(tmp_path, monkeypatch, filename):
    # Deliberately wrong filename: ignoring this cache must leave the current
    # day unavailable even though its bytes actually contain the requested day.
    path = checkpoint(tmp_path, filename)
    original_text, original_bytes = Path.read_text, Path.read_bytes

    def read_text(candidate, *args, **kwargs):
        assert candidate != path.with_suffix(".json"), "Out-of-scope manifest must not be opened"
        return original_text(candidate, *args, **kwargs)

    def read_bytes(candidate, *args, **kwargs):
        assert candidate != path, "Out-of-scope checkpoint must not be hashed"
        return original_bytes(candidate, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_text)
    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    pipeline = MinutePipeline(tmp_path, providers={})
    events = []
    result = pipeline.collect(["000001"], DAY, DAY, daily=anchor(), progress=lambda **row: events.append(row))
    assert result.reused == 0 and result.rows == 0 and not result.paths
    assert len(result.failures) == 1
    assert events[0]["phase"] == "checking_local" and events[0]["local_checked_securities"] == 0
    assert pipeline.metrics["local_checked_securities"] == pipeline.metrics["local_total_securities"] == 1
    assert pipeline.metrics["saved_shards"] == 0
    assert pipeline.metrics["checkpoint_candidates"] == 0
    assert pipeline.metrics["checkpoint_skipped_outside_scope"] == 1


@pytest.mark.parametrize("filename", ["000001_2026-10-01_2026-10-31.parquet",
                                      "000001_2026-10-01_2026-10-15.parquet",
                                      "000001_2026-10-15_2026-10-31.parquet",
                                      "000001_legacy.parquet", "000001_bad_dates.parquet"])
def test_legacy_multiday_boundary_and_unknown_names_still_validate_actual_content(tmp_path, filename):
    checkpoint(tmp_path, filename)
    result = MinutePipeline(tmp_path, providers={}).collect(["000001"], DAY, DAY, daily=anchor())
    assert result.reused == 1 and result.rows == 48 and not result.failures


def test_scope_candidate_with_corrupt_content_proof_is_still_rejected(tmp_path):
    checkpoint(tmp_path, "000001_2026-10-01_2026-10-31.parquet", corrupt=True)
    result = MinutePipeline(tmp_path, providers={}).collect(["000001"], DAY, DAY, daily=anchor())
    assert result.reused == 0 and not result.paths and len(result.failures) == 1
