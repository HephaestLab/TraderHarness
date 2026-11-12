"""Idempotent, atomic writers used by incremental data updates."""

import pandas as pd

from traderharness.data.writers import DailyWriter, Min5PartitionWriter, TableWriter


def test_daily_writer_merges_and_deduplicates_by_stock_date(tmp_path):
    path = tmp_path / "daily.parquet"
    pd.DataFrame(
        {
            "stock_code": ["600519"],
            "date": pd.to_datetime(["2024-03-01"]),
            "close": [100.0],
        }
    ).to_parquet(path, index=False)
    delta = pd.DataFrame(
        {
            "stock_code": ["600519", "600519"],
            "date": pd.to_datetime(["2024-03-01", "2024-03-04"]),
            "close": [101.0, 102.0],
        }
    )

    result = DailyWriter(path).merge(delta)
    saved = pd.read_parquet(path).sort_values("date").reset_index(drop=True)

    assert result.rows_added == 1
    assert saved["close"].tolist() == [101.0, 102.0]
    assert not path.with_suffix(".parquet.tmp").exists()


def test_generic_table_writer_is_idempotent(tmp_path):
    path = tmp_path / "announcements.parquet"
    delta = pd.DataFrame(
        {
            "stock_code": ["600519"],
            "title": ["公告"],
            "announcement_time": pd.to_datetime(["2024-03-01 08:00:00"]),
        }
    )
    writer = TableWriter(path, ["stock_code", "title", "announcement_time"])

    first = writer.merge(delta)
    second = writer.merge(delta)

    assert first.rows_added == 1
    assert second.rows_added == 0
    assert len(pd.read_parquet(path)) == 1


def test_table_writer_aligns_mixed_provider_key_types_to_existing_schema(tmp_path):
    path = tmp_path / "news.parquet"
    pd.DataFrame({"id": ["1"], "content": ["old"]}).to_parquet(path, index=False)
    writer = TableWriter(path, ["id"])

    result = writer.merge(pd.DataFrame({"id": [1, 2], "content": ["new", "second"]}))

    merged = pd.read_parquet(path)
    assert result.rows_after == 2
    assert merged["id"].tolist() == ["1", "2"]
    assert merged["content"].tolist() == ["new", "second"]


def _min5(day: str, close: float, raw_time: bool = False) -> pd.DataFrame:
    timestamp = pd.Timestamp(f"{day} 09:35:00")
    return pd.DataFrame(
        {
            "stock_code": ["600519"],
            "date": [pd.Timestamp(day)],
            "datetime": [timestamp.strftime("%Y%m%d%H%M%S000") if raw_time else timestamp],
            "open": [100.0],
            "high": [102.0],
            "low": [99.0],
            "close": [close],
            "volume": [1000.0],
            "amount": [100_000.0],
        }
    )


def test_min5_writer_rebuilds_only_affected_year_and_deduplicates(tmp_path):
    root = tmp_path / "5min_clean"
    old_2023 = root / "year=2023"
    old_2024 = root / "year=2024"
    old_2023.mkdir(parents=True)
    old_2024.mkdir(parents=True)
    _min5("2023-12-29", 90.0).to_parquet(old_2023 / "part.parquet", index=False)
    _min5("2024-03-01", 100.0).to_parquet(old_2024 / "part.parquet", index=False)
    untouched_before = (old_2023 / "part.parquet").read_bytes()

    delta = pd.concat(
        [_min5("2024-03-01", 101.0, raw_time=True), _min5("2024-03-04", 102.0, raw_time=True)],
        ignore_index=True,
    )
    result = Min5PartitionWriter(root).merge(delta)

    saved = pd.read_parquet(root / "year=2024").sort_values("datetime")
    assert result.rows_added == 1
    assert saved["close"].tolist() == [101.0, 102.0]
    assert (root / "year=2023" / "part.parquet").read_bytes() == untouched_before


def test_minute_merge_retains_source_contract_across_legacy_and_new_shards(tmp_path):
    root = tmp_path / "5min_clean"
    old = root / "year=2024"
    old.mkdir(parents=True)
    _min5("2024-03-01", 100).to_parquet(old / "part.parquet", index=False)
    incoming = tmp_path / "validated.parquet"
    _min5("2024-03-04", 101).assign(data_source="tdx", quality_version=2).to_parquet(incoming, index=False)
    writer = Min5PartitionWriter(root)
    writer.merge_files([incoming])
    saved = pd.read_parquet(old).sort_values("datetime")
    assert saved["data_source"].tolist() == ["unknown", "tdx"]
    assert saved["quality_version"].tolist() == [0, 2]
    assert writer.merge_files([incoming]).rows_added == 0


def test_expensive_share_does_not_get_a_larger_price_conflict_allowance(tmp_path):
    root = tmp_path / "5min_clean"
    old = root / "year=2024"
    old.mkdir(parents=True)
    frame = _min5("2024-03-01", 1278).assign(open=1278, high=1278, low=1278)
    frame.to_parquet(old / "part.parquet", index=False)
    incoming = tmp_path / "other.parquet"
    frame.assign(close=1278.05, high=1278.05).to_parquet(incoming, index=False)
    kept, conflicts = Min5PartitionWriter(root).isolate_conflicts([incoming])
    assert not kept
    assert len(conflicts) == 1


def test_same_year_mixed_provenance_schema_remains_readable_during_conflict_scan_and_merge(tmp_path):
    root = tmp_path / "5min_clean"
    folder = root / "year=2024"
    folder.mkdir(parents=True)
    # New-format file first: the old file must not be forced to expose columns
    # it never had. Both historical rows must survive the year rebuild.
    _min5("2024-03-01", 100).assign(data_source="sina", quality_version=2).to_parquet(folder / "a.parquet", index=False)
    _min5("2024-03-04", 101).to_parquet(folder / "b.parquet", index=False)
    incoming = tmp_path / "incoming.parquet"
    _min5("2024-03-05", 101).assign(data_source="tdx", quality_version=2).to_parquet(incoming, index=False)
    writer = Min5PartitionWriter(root)
    kept, conflicts = writer.isolate_conflicts([incoming])
    assert kept == [incoming] and not conflicts
    assert writer.merge_files(kept).rows_added == 1
    saved = pd.read_parquet(folder).sort_values("datetime")
    assert saved.data_source.tolist() == ["sina", "unknown", "tdx"]
