"""Independent append guards: file selection must not become day replacement."""

from pathlib import Path

import pandas as pd
import pytest

from traderharness.data.writers import Min5PartitionWriter


def _write(path, observations):
    rows = []
    for code, stamp, price, volume in observations:
        timestamp = pd.Timestamp(stamp)
        rows.append(dict(stock_code=code, date=timestamp.normalize(), datetime=timestamp,
                         open=float(price), high=float(price), low=float(price), close=float(price),
                         volume=float(volume), amount=float(price * volume),
                         data_source="sina", quality_version=2))
    path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows).to_parquet(path, index=False)
    return path


def _read(root):
    return pd.concat([pd.read_parquet(path) for path in sorted(root.glob("year=*/*.parquet"))], ignore_index=True)


def test_partial_day_append_preserves_old_bars_in_overlapping_file(tmp_path):
    root = tmp_path / "5min_clean"
    _write(root / "year=2026/old.parquet", [
        ("000001", "2026-10-30 09:35", 10, 1000),
        ("000001", "2026-10-30 09:45", 12, 1000),
    ])
    delta = _write(tmp_path / "delta.parquet", [("000001", "2026-10-30 09:40", 11, 1000)])

    result = Min5PartitionWriter(root).merge_files([delta])

    current = _read(root).sort_values("datetime")
    assert result.rows_added == 1
    assert current.datetime.dt.strftime("%H:%M").tolist() == ["09:35", "09:40", "09:45"]
    assert current.close.tolist() == [10, 11, 12]


def test_same_day_disjoint_time_files_keep_their_exact_bytes(tmp_path):
    root = tmp_path / "5min_clean"
    paths = [_write(root / f"year=2026/old-{index}.parquet", [("000001", stamp, 10, 1000)])
             for index, stamp in enumerate(("2026-10-30 09:35", "2026-10-30 14:55"))]
    before = {path: path.read_bytes() for path in paths}
    delta = _write(tmp_path / "delta.parquet", [("000001", "2026-10-30 10:00", 11, 1000)])

    result = Min5PartitionWriter(root).merge_files([delta])

    assert result.rows_added == 1
    assert len(_read(root)) == 3
    assert all(path.read_bytes() == original for path, original in before.items())


@pytest.mark.parametrize("zero_volume", [False, True])
def test_existing_timestamp_conflicts_stay_isolated_including_zero_volume(tmp_path, zero_volume):
    root = tmp_path / "5min_clean"
    old = _write(root / "year=2026/old.parquet", [("000001", "2026-10-30 09:35", 10, 1000)])
    before = old.read_bytes()
    price, volume = (10, 0) if zero_volume else (11, 1000)
    delta = _write(tmp_path / "delta.parquet", [("000001", "2026-10-30 09:35", price, volume)])
    writer = Min5PartitionWriter(root)

    with writer.prepared_files([delta]) as prepared:
        kept, conflicts = writer.isolate_conflicts(prepared)
        assert kept == [] and len(conflicts) == 1
        assert Path(conflicts[0]["path"]) == delta.resolve()
        assert writer.merge_files(prepared).rows_added == 0

    assert old.read_bytes() == before
    assert len(_read(root)) == 1


def test_misplaced_year_observation_still_conflicts_even_with_equal_prices(tmp_path):
    root = tmp_path / "5min_clean"
    old = _write(root / "year=2025/misplaced.parquet", [("000001", "2026-10-30 09:35", 10, 1000)])
    before = old.read_bytes()
    delta = _write(tmp_path / "delta.parquet", [("000001", "2026-10-30 09:35", 10, 1000)])

    kept, conflicts = Min5PartitionWriter(root).isolate_conflicts([delta])

    assert kept == [] and len(conflicts) == 1
    assert old.read_bytes() == before
    assert not (root / "year=2026").exists()


def test_after_isolation_only_accepted_presence_keys_can_trigger_a_rewrite(tmp_path):
    root = tmp_path / "5min_clean"
    old = _write(root / "year=2026/wide.parquet", [
        ("000001", "2026-10-01 09:35", 10, 1000),
        ("600000", "2026-10-31 09:35", 12, 1000),
    ])
    before = old.read_bytes()
    bad = _write(tmp_path / "bad.parquet", [("000001", "2026-10-01 09:35", 11, 1000)])
    good = _write(tmp_path / "good.parquet", [("300555", "2026-10-15 09:35", 10, 1000)])
    writer = Min5PartitionWriter(root)

    with writer.prepared_files([bad, good]) as prepared:
        original_path = prepared.path
        kept, conflicts = writer.isolate_conflicts(prepared)
        assert kept == [good] and len(conflicts) == 1
        assert prepared.path != original_path
        assert writer.merge_files(prepared).rows_added == 1

    assert old.exists(), "The accepted day is absent from this file; retain the original bytes"
    assert old.read_bytes() == before
    current = _read(root).sort_values("stock_code")
    assert current.stock_code.tolist() == ["000001", "300555", "600000"]
    assert current.close.tolist() == [10, 10, 12]
