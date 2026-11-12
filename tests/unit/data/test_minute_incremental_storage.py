"""Incremental commits scan only overlapping data and retain the atomic boundary."""

from pathlib import Path

import pandas as pd
import pyarrow.parquet as pq
import pytest

from traderharness.data.writers import Min5PartitionWriter


def bars(codes, day="2026-09-14"):
    return pd.DataFrame({
        "stock_code": codes, "date": pd.Timestamp(day),
        "datetime": pd.Timestamp(day + " 09:35"),
        "open": 10.0, "high": 10.1, "low": 9.9, "close": 10.0,
        "volume": 100.0, "amount": 1000.0,
        "data_source": "sina", "quality_version": 2,
    })


def install(root, name, frame, **kwargs):
    path = root / "year=2026" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    frame.to_parquet(path, index=False, **kwargs)
    return path


def read(root):
    return pd.concat([pd.read_parquet(p) for p in (root / "year=2026").glob("*.parquet")],
                     ignore_index=True).sort_values(["stock_code", "datetime"]).reset_index(drop=True)


def test_tail_append_keeps_existing_file_bytes_and_scans_only_incoming_rows(tmp_path, monkeypatch):
    root = tmp_path / "5min_clean"
    old = install(root, "part-old.parquet", bars([f"{i:06d}" for i in range(64)]))
    prior = old.read_bytes()
    incoming = tmp_path / "incoming.parquet"
    bars(["000001"], "2026-09-15").to_parquet(incoming, index=False)
    reads = []
    original = pq.ParquetFile.iter_batches

    def batches(source, *args, **kwargs):
        reads.append(source.metadata.num_rows)
        return original(source, *args, **kwargs)

    monkeypatch.setattr(pq.ParquetFile, "iter_batches", batches)
    progress = []
    writer = Min5PartitionWriter(root)
    with writer.prepared_files([incoming], progress=lambda **kw: progress.append(kw)) as prepared:
        result = writer.merge_files(prepared)

    assert old.read_bytes() == prior
    assert result.rows_before == 64 and result.rows_after == 65
    assert 64 not in reads, "A new tail date must not scan the historical year"
    assert any(p.get("merge_rows_total") == 1 for p in progress)
    assert writer.merge_files([incoming]).rows_added == 0
    assert old.read_bytes() == prior
    assert len(read(root)) == 65


def test_same_day_disjoint_codes_preserve_old_file_and_still_detect_overlap(tmp_path):
    root = tmp_path / "5min_clean"
    old = install(root, "part-old.parquet", bars(["000001"]))
    prior = old.read_bytes()
    incoming = tmp_path / "incoming.parquet"
    bars(["600519"]).to_parquet(incoming, index=False)
    writer = Min5PartitionWriter(root)
    assert writer.merge_files([incoming]).rows_added == 1
    assert old.read_bytes() == prior
    bars(["600519"]).assign(close=10.5).to_parquet(incoming, index=False)
    with pytest.raises(ValueError, match="冲突"):
        writer.merge_files([incoming])
    assert len(read(root)) == 2


def test_new_daily_append_packs_small_buckets_into_one_segment(tmp_path):
    root = tmp_path / "5min_clean"
    old = install(root, "part-old.parquet", bars(["000001"]))
    incoming = tmp_path / "incoming.parquet"
    bars([f"{i:06d}" for i in range(128)], "2026-09-15").to_parquet(incoming, index=False)
    assert Min5PartitionWriter(root).merge_files([incoming]).rows_added == 128
    assert len(list(old.parent.glob("*.parquet"))) == 2
    assert len(read(root)) == 129


def test_unknown_statistics_are_scanned_and_cannot_hide_a_conflict(tmp_path):
    root = tmp_path / "5min_clean"
    install(root, "no-stats.parquet", bars(["000001"]), write_statistics=False)
    incoming = tmp_path / "incoming.parquet"
    bars(["000001"]).assign(close=10.5).to_parquet(incoming, index=False)
    with pytest.raises(ValueError, match="冲突"):
        Min5PartitionWriter(root).merge_files([incoming])


def test_misplaced_year_observation_cannot_create_duplicate_canonical_key(tmp_path):
    root = tmp_path / "5min_clean"
    wrong = root / "year=2025" / "misplaced.parquet"
    wrong.parent.mkdir(parents=True)
    bars(["000001"]).to_parquet(wrong, index=False)
    prior = wrong.read_bytes()
    incoming = tmp_path / "incoming.parquet"
    bars(["000001"]).to_parquet(incoming, index=False)
    with pytest.raises(ValueError, match="冲突"):
        Min5PartitionWriter(root).merge_files([incoming])
    assert wrong.read_bytes() == prior
    assert not list((root / "year=2026").glob("*.parquet"))


def test_two_disagreeing_incoming_shards_are_both_quarantined(tmp_path):
    root = tmp_path / "5min_clean"
    paths = [tmp_path / name for name in ("first.parquet", "second.parquet", "good.parquet")]
    bars(["000001"]).to_parquet(paths[0], index=False)
    bars(["000001"]).assign(close=10.5).to_parquet(paths[1], index=False)
    bars(["000002"]).to_parquet(paths[2], index=False)
    writer = Min5PartitionWriter(root)
    kept, rejected = writer.isolate_conflicts(paths)
    assert kept == [paths[2]]
    assert {Path(item["path"]) for item in rejected} == {path.resolve() for path in paths[:2]}
    assert writer.merge_files(kept).rows_added == 1
    assert read(root).stock_code.tolist() == ["000002"]


def test_whole_day_replace_removes_extra_bars_preserves_unrelated_duplicates_and_can_restore(tmp_path):
    root = tmp_path / "5min_clean"
    old_day = pd.concat([bars(["000001"]), bars(["000001"]).assign(
        datetime=pd.Timestamp("2026-09-14 09:30"), volume=0.0, amount=0.0),
        bars(["000001"])], ignore_index=True)
    unrelated = pd.concat([bars(["000002"]), bars(["000002"])], ignore_index=True)
    install(root, "part-old.parquet", pd.concat([old_day, unrelated], ignore_index=True))
    archive = tmp_path / "archived-day.parquet"
    old_day.to_parquet(archive, index=False)
    incoming = tmp_path / "incoming.parquet"
    bars(["000001"]).assign(close=10.05).to_parquet(incoming, index=False)
    writer = Min5PartitionWriter(root)
    result = writer.replace_days([incoming], {("000001", "2026-09-14")})
    assert result.rows_before == 5 and result.rows_after == 3
    saved = read(root)
    assert len(saved[saved.stock_code == "000001"]) == 1
    pd.testing.assert_frame_equal(saved[saved.stock_code == "000002"].reset_index(drop=True), unrelated,
                                  check_dtype=False)
    restored = writer.replace_days([archive], {("000001", "2026-09-14")},
                                   preserve_replacement_rows=True)
    assert restored.rows_added == 2
    pd.testing.assert_frame_equal(read(root), pd.concat([old_day, unrelated], ignore_index=True)
                                  .sort_values(["stock_code", "datetime"]).reset_index(drop=True),
                                  check_dtype=False)


def test_replacement_uses_exact_pairs_not_a_cross_product_of_codes_and_days(tmp_path):
    root = tmp_path / "5min_clean"
    original = pd.concat([bars(["000001", "000002"], day)
                          for day in ("2026-09-14", "2026-09-15")], ignore_index=True)
    install(root, "part-old.parquet", original)
    incoming = tmp_path / "incoming.parquet"
    changed = pd.concat([bars(["000001"]), bars(["000002"], "2026-09-15")], ignore_index=True)
    changed.assign(close=10.05).to_parquet(incoming, index=False)
    result = Min5PartitionWriter(root).replace_days([incoming], {
        ("000001", "2026-09-14"), ("000002", "2026-09-15")})
    assert result.rows_added == 0
    saved = read(root)
    assert saved.close.tolist() == [10.05, 10.0, 10.0, 10.05]


@pytest.mark.parametrize("scope", [{("000002", "2026-09-14")},
                                  {("000001", "2026-09-14"), ("000002", "2026-09-14")}])
def test_replacement_rejects_missing_or_out_of_scope_keys_before_mutation(tmp_path, scope):
    root = tmp_path / "5min_clean"
    old = install(root, "part-old.parquet", bars(["000001"]))
    prior = old.read_bytes()
    incoming = tmp_path / "incoming.parquet"
    bars(["000001"]).to_parquet(incoming, index=False)
    with pytest.raises(ValueError, match="scope"):
        Min5PartitionWriter(root).replace_days([incoming], scope)
    assert old.read_bytes() == prior


def test_tail_append_swap_failure_preserves_old_bytes(tmp_path, monkeypatch):
    root = tmp_path / "5min_clean"
    old = install(root, "part-old.parquet", bars(["000001"]))
    prior = old.read_bytes()
    incoming = tmp_path / "incoming.parquet"
    bars(["000001"], "2026-09-15").to_parquet(incoming, index=False)
    rename = Path.rename

    def fail(path, target):
        if path.name.startswith(".year=2026-") and "backup" not in path.name:
            raise OSError("atomic swap failure")
        return rename(path, target)

    monkeypatch.setattr(Path, "rename", fail)
    with pytest.raises(OSError, match="swap failure"):
        Min5PartitionWriter(root).merge_files([incoming])
    assert old.read_bytes() == prior
    assert len(read(root)) == 1
    assert not list(root.glob(".*"))
