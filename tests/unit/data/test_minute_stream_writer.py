from pathlib import Path

import pandas as pd
import pyarrow.parquet as pq
import pytest

from traderharness.data.writers import Min5PartitionWriter


def shard(path, day, price=10, metadata=True):
    frame = pd.DataFrame(
        dict(
            stock_code=["000001"],
            date=[pd.Timestamp(day)],
            datetime=[pd.Timestamp(day + " 09:35")],
            open=[price],
            high=[price],
            low=[price],
            close=[price],
            volume=[1000.0],
            amount=[price * 1000.0],
        )
    )
    if metadata:
        frame = frame.assign(data_source="tdx", quality_version=2)
    path.parent.mkdir(parents=True, exist_ok=True)
    frame.to_parquet(path, index=False)
    return path


def test_original_shards_open_once_for_pack_isolate_merge_and_bounded_row_groups(tmp_path, monkeypatch):
    paths = [shard(tmp_path / f"s{i}.parquet", f"2024-03-{i + 1:02}", metadata=bool(i % 2)) for i in range(12)]
    opens = []
    original = pq.ParquetFile

    def opened(path, *args, **kwargs):
        if Path(path) in paths:
            opens.append(Path(path))
        return original(path, *args, **kwargs)

    monkeypatch.setattr(pq, "ParquetFile", opened)
    writer = Min5PartitionWriter(tmp_path / "5min_clean")
    progress = []
    with writer.prepared_files(paths, progress=lambda **kw: progress.append(kw)) as packed:
        assert original(packed.path).metadata.num_row_groups == 1
        kept, conflicts = writer.isolate_conflicts(packed)
        assert kept == paths and not conflicts
        assert writer.merge_files(packed).rows_added == 12
        assert packed.path.exists()
    assert len(opens) == len(paths) and set(opens) == set(paths)
    assert not packed.path.exists()
    packing = [item for item in progress if item.get("phase") == "packing_shards"]
    assert packing[-1]["merge_input_done"] == len(paths)
    assert all("completed_units" not in item for item in progress)
    saved = pd.read_parquet(writer.root / "year=2024")
    assert set(saved.data_source) == {"unknown", "tdx"}
    assert set(saved.quality_version) == {0, 2}


def test_packed_conflicts_exclude_entire_original_file_and_keep_provenance(tmp_path):
    root = tmp_path / "5min_clean"
    old = shard(root / "year=2024" / "part.parquet", "2024-03-01")
    prior = old.read_bytes()
    bad = shard(tmp_path / "bad.parquet", "2024-03-01", price=11)
    good = shard(tmp_path / "good.parquet", "2024-03-04")
    writer = Min5PartitionWriter(root)
    with writer.prepared_files([bad, good]) as packed:
        kept, conflicts = writer.isolate_conflicts(packed)
        assert kept == [good] and len(conflicts) == 1
        assert Path(conflicts[0]["path"]) == bad.resolve()
        assert pd.read_parquet(packed.path).stock_code.tolist() == ["000001"]
        assert old.read_bytes() == prior
        assert writer.merge_files(packed).rows_added == 1
    assert bad.exists() and good.exists()
    assert len(pd.read_parquet(root / "year=2024")) == 2


def test_zero_volume_conflict_is_checked_before_output_filtering(tmp_path):
    root = tmp_path / "5min_clean"
    shard(root / "year=2024" / "part.parquet", "2024-03-01")
    incoming = shard(tmp_path / "zero.parquet", "2024-03-01")
    frame = pd.read_parquet(incoming).assign(volume=0.0, amount=0.0)
    frame.to_parquet(incoming, index=False)
    writer = Min5PartitionWriter(root)
    with writer.prepared_files([incoming]) as packed:
        kept, conflicts = writer.isolate_conflicts(packed)
        assert not kept and len(conflicts) == 1


def test_non_conflicting_zero_volume_rows_stay_out_of_canonical(tmp_path):
    root = tmp_path / "5min_clean"
    incoming = shard(tmp_path / "zero.parquet", "2024-03-01")
    frame = pd.read_parquet(incoming)
    frame.loc[1] = frame.iloc[0]
    frame.loc[1, "datetime"] = pd.Timestamp("2024-03-01 09:40")
    frame.loc[1, ["volume", "amount"]] = 0.0
    frame.to_parquet(incoming, index=False)
    Min5PartitionWriter(root).merge_files([incoming])
    assert len(pd.read_parquet(root / "year=2024")) == 1


def test_cancel_before_year_commit_preserves_old_year_and_cleans_temporary(tmp_path):
    root = tmp_path / "5min_clean"
    old = shard(root / "year=2024" / "part.parquet", "2024-03-01")
    prior = old.read_bytes()
    incoming = shard(tmp_path / "new.parquet", "2024-03-04")
    writer = Min5PartitionWriter(root)

    def checkpoint():
        if list(root.glob(".year=2024-*/*.parquet")):
            raise RuntimeError("cancel before swap")

    with pytest.raises(RuntimeError, match="cancel"):
        with writer.prepared_files([incoming], checkpoint=checkpoint) as packed:
            writer.merge_files(packed)
    assert old.read_bytes() == prior
    assert not list(root.glob(".year=*"))
    assert not list(root.parent.glob(".min5-prepared-*"))


def test_duckdb_connections_always_have_memory_thread_and_spill_bounds(tmp_path, monkeypatch):
    import duckdb

    connections = []
    connect = duckdb.connect

    def bounded(*args, **kwargs):
        connections.append(kwargs.get("config", {}))
        return connect(*args, **kwargs)

    monkeypatch.setattr(duckdb, "connect", bounded)
    path = shard(tmp_path / "incoming.parquet", "2024-03-01")
    writer = Min5PartitionWriter(tmp_path / "5min_clean")
    with writer.prepared_files([path]) as packed:
        writer.isolate_conflicts(packed)
        writer.merge_files(packed)
    assert connections
    assert all(
        c.get("memory_limit") == "512MB"
        and c.get("threads") == 2
        and c.get("temp_directory")
        and c.get("preserve_insertion_order") is False
        for c in connections
    )


def test_failed_year_swap_restores_old_bytes_and_keeps_original_shards(tmp_path, monkeypatch):
    root = tmp_path / "5min_clean"
    old = shard(root / "year=2024" / "part.parquet", "2024-03-01")
    prior = old.read_bytes()
    incoming = shard(tmp_path / "incoming.parquet", "2024-03-04")
    rename = Path.rename

    def fail_swap(path, target):
        if path.name.startswith(".year=2024-") and "backup" not in path.name:
            raise OSError("simulated rename failure")
        return rename(path, target)

    monkeypatch.setattr(Path, "rename", fail_swap)
    with pytest.raises(OSError, match="rename failure"):
        Min5PartitionWriter(root).merge_files([incoming])
    assert old.read_bytes() == prior
    assert incoming.exists()
    assert not list(root.glob(".year=*"))


def test_cancel_on_second_year_keeps_completed_year_and_preserves_current_year(tmp_path):
    root = tmp_path / "5min_clean"
    first = shard(root / "year=2024" / "part.parquet", "2024-03-01")
    second = shard(root / "year=2025" / "part.parquet", "2025-03-03")
    prior = second.read_bytes()
    paths = [shard(tmp_path / "first.parquet", "2024-03-04"), shard(tmp_path / "second.parquet", "2025-03-04")]

    def checkpoint():
        if list(root.glob(".year=2025-*/*.parquet")):
            raise RuntimeError("cancel second year")

    with pytest.raises(RuntimeError, match="cancel"):
        Min5PartitionWriter(root).merge_files(paths, checkpoint=checkpoint)
    assert len(pd.read_parquet(first.parent)) == 2
    assert second.read_bytes() == prior
    assert not list(root.glob(".year=*"))
