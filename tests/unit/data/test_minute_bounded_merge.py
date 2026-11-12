"""Year rebuilds stay bounded and preserve the canonical commit boundary."""

import json
from pathlib import Path

import pandas as pd
import pytest

from traderharness.data.writers import Min5PartitionWriter


def candles(codes, day="2026-09-14", source="old"):
    return pd.DataFrame({
        "stock_code": codes, "date": pd.Timestamp(day),
        "datetime": pd.Timestamp(day + " 09:35"),
        "open": 10.0, "high": 10.1, "low": 9.9, "close": 10.0,
        "volume": 100.0, "amount": 1000.0,
        "data_source": source, "quality_version": 2,
    })


def test_year_rebuild_partitions_work_and_deduplicates_old_and_new(tmp_path, monkeypatch):
    root = tmp_path / "5min_clean"
    target = root / "year=2026"
    target.mkdir(parents=True)
    codes = [f"{i:06d}" for i in range(1, 129)]
    old = candles(codes)
    pd.concat([old, old.iloc[:4]]).to_parquet(target / "part.parquet", index=False)
    incoming = tmp_path / "incoming.parquet"
    pd.concat([candles(codes[:4], source="new"),
               candles(codes, "2026-09-15", "new")]).to_parquet(incoming, index=False)
    monkeypatch.setattr(Min5PartitionWriter, "_MERGE_BUCKETS", 8, raising=False)

    writer = Min5PartitionWriter(root)
    progress = []
    with writer.prepared_files([incoming], progress=lambda **kw: progress.append(kw)) as prepared:
        result = writer.merge_files(prepared)

    parts = list(target.glob("*.parquet"))
    assert len(parts) == 8, "A whole-year window must not return as a single global merge"
    for part in parts:
        frame = pd.read_parquet(part)
        assert len(frame) <= 32
        assert not frame.duplicated(["stock_code", "datetime"]).any()
    saved = pd.read_parquet(target)
    assert result.rows_before == 132 and result.rows_after == 256
    assert len(saved) == 256
    replaced = saved[(saved.stock_code.isin(codes[:4])) & (saved.date == pd.Timestamp("2026-09-14"))]
    assert set(replaced.data_source) == {"new"}
    assert not list(root.glob(".*"))
    assert not list(tmp_path.glob(".min5-prepared-*"))
    assert progress[-1]["merge_buckets_done"] == progress[-1]["merge_buckets_total"] == 8
    assert any(item.get("merge_rows_processed") == item.get("merge_rows_total")
               for item in progress if item.get("merge_stage") == "partitioning")


def test_cancel_after_first_output_bucket_preserves_original_year(tmp_path, monkeypatch):
    root = tmp_path / "5min_clean"
    target = root / "year=2026"
    target.mkdir(parents=True)
    old = target / "part.parquet"
    candles(["000001", "000002"]).to_parquet(old, index=False)
    original = old.read_bytes()
    incoming = tmp_path / "incoming.parquet"
    candles(["000001", "000002"], "2026-09-15").to_parquet(incoming, index=False)
    monkeypatch.setattr(Min5PartitionWriter, "_MERGE_BUCKETS", 2, raising=False)

    def cancel():
        if any(p.name.startswith("part-") for folder in root.glob(".year=2026-*")
               for p in folder.glob("*.parquet")):
            raise InterruptedError("cancel after one bounded bucket")

    with pytest.raises(InterruptedError, match="bounded bucket"):
        Min5PartitionWriter(root).merge_files([incoming], checkpoint=cancel)
    assert old.read_bytes() == original
    assert list(target.glob("*.parquet")) == [old]
    assert not list(root.glob(".*"))


def test_failed_year_swap_rolls_back_original_hard_link(tmp_path, monkeypatch):
    root = tmp_path / "5min_clean"
    target = root / "year=2026"
    target.mkdir(parents=True)
    old = target / "part.parquet"
    candles(["000001"]).to_parquet(old, index=False)
    original = old.read_bytes()
    incoming = tmp_path / "incoming.parquet"
    candles(["000001"], "2026-09-15").to_parquet(incoming, index=False)
    real_rename = Path.rename

    def fail_swap(path, destination):
        if path.name.startswith(".year=2026-") and "backup" not in path.name:
            raise PermissionError("injected year swap failure")
        return real_rename(path, destination)

    monkeypatch.setattr(Path, "rename", fail_swap)
    with pytest.raises(PermissionError, match="swap failure"):
        Min5PartitionWriter(root).merge_files([incoming])
    assert old.read_bytes() == original
    assert not list(root.glob(".*"))


def test_interrupted_swap_recovers_old_year_before_conflict_check(tmp_path):
    root = tmp_path / "5min_clean"
    target = root / "year=2026"
    target.mkdir(parents=True)
    old = target / "part.parquet"
    candles(["000001"]).to_parquet(old, index=False)
    original = old.read_bytes()
    suffix = "a" * 32
    backup = root / f".year=2026-backup-{suffix}"
    staged = root / f".year=2026-{suffix}"
    staged.mkdir()
    candles(["000001"], "2026-09-15").to_parquet(staged / "part-000.parquet", index=False)
    target.rename(backup)
    (root / ".year=2026-commit.json").write_text(json.dumps({
        "version": 1, "year": 2026, "temporary": staged.name, "backup": backup.name,
    }), encoding="utf-8")
    incoming = tmp_path / "conflict.parquet"
    candles(["000001"]).assign(close=10.05).to_parquet(incoming, index=False)

    with pytest.raises(ValueError, match="冲突"):
        Min5PartitionWriter(root).merge_files([incoming])
    assert old.read_bytes() == original
    assert not list(root.glob(".*"))


def test_partial_backup_cleanup_never_rolls_back_a_committed_year(tmp_path, monkeypatch):
    import shutil

    root = tmp_path / "5min_clean"
    target = root / "year=2026"
    target.mkdir(parents=True)
    candles(["000001"]).to_parquet(target / "part.parquet", index=False)
    incoming = tmp_path / "incoming.parquet"
    candles(["000001"], "2026-09-15").to_parquet(incoming, index=False)
    real_remove = shutil.rmtree

    def partial_cleanup(path, *args, **kwargs):
        if "backup" in Path(path).name:
            for item in Path(path).glob("*.parquet"):
                item.unlink()
            raise PermissionError("backup cleanup interrupted after partial deletion")
        return real_remove(path, *args, **kwargs)

    monkeypatch.setattr(shutil, "rmtree", partial_cleanup)
    assert Min5PartitionWriter(root).merge_files([incoming]).rows_added == 1
    assert len(pd.read_parquet(target)) == 2
    assert (root / ".year=2026-commit.json").exists()
    monkeypatch.setattr(shutil, "rmtree", real_remove)
    assert Min5PartitionWriter(root).merge_files([incoming]).rows_added == 0
    assert len(pd.read_parquet(target)) == 2
    assert not list(root.glob(".*"))
