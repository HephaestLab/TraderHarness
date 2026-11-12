"""Bounded stock/day presence removes false footer overlaps without replacing days."""

import pandas as pd
import pyarrow.parquet as pq
import pytest

from tests.unit.data.test_minute_incremental_storage import bars, install, read
from traderharness.data import minute_storage as storage
from traderharness.data.errors import CancelledError
from traderharness.data.writers import Min5PartitionWriter


def test_historical_empty_day_append_retains_wide_footer_bytes_and_only_partitions_new_rows(tmp_path):
    root = tmp_path / "5min_clean"
    old = install(root, "wide.parquet", pd.concat([
        bars(["300750"], "2026-09-14"), bars(["000001", "600519"], "2026-09-15"),
        bars(["300750"], "2026-09-16"),
    ], ignore_index=True))
    original = old.read_bytes()
    incoming = tmp_path / "incoming.parquet"
    bars(["300750"], "2026-09-15").to_parquet(incoming, index=False)
    progress = []
    writer = Min5PartitionWriter(root)
    with writer.prepared_files([incoming], progress=lambda **value: progress.append(value)) as prepared:
        kept, conflicts = writer.isolate_conflicts(prepared)
        assert kept == [incoming] and not conflicts
        result = writer.merge_files(prepared)
    assert old.is_file() and old.read_bytes() == original
    assert result.rows_before == 4 and result.rows_after == 5
    assert any(value.get("merge_rows_total") == 1 for value in progress)
    assert any(value.get("merge_rewritten_files") == 0 for value in progress)
    assert len(read(root)) == 5


def test_presence_keys_do_not_expand_intraday_footer_bounds(tmp_path, monkeypatch):
    old = install(tmp_path, "morning.parquet", bars(["300750"]))
    incoming = tmp_path / "afternoon.parquet"
    bars(["300750"]).assign(datetime=pd.Timestamp("2026-09-14 13:05")).to_parquet(incoming, index=False)
    bounds = storage.incoming_bounds(incoming, 2026)

    def unexpected_scan(*args, **kwargs):
        raise AssertionError("Non-overlapping timestamp footers need no presence scan")

    monkeypatch.setattr(pq.ParquetFile, "iter_batches", unexpected_scan)
    selected = storage.select_files([old], bounds=bounds, presence_keys={("300750", "2026-09-14")})
    assert selected.untouched == [old] and not selected.affected


def test_incoming_presence_is_bounded_two_column_and_keeps_zero_volume_keys(tmp_path, monkeypatch):
    incoming = tmp_path / "incoming.parquet"
    frame = pd.concat([bars(["000001"]), bars(["600519"]).assign(volume=0, amount=0),
                       bars(["300750"], "2025-09-15")], ignore_index=True)
    frame.to_parquet(incoming, index=False)
    seen = []
    original = pq.ParquetFile.iter_batches

    def batches(source, *args, **kwargs):
        seen.append(kwargs)
        return original(source, *args, **kwargs)

    monkeypatch.setattr(pq.ParquetFile, "iter_batches", batches)
    keys = storage.incoming_presence_keys(incoming, 2026)
    assert set(keys) == {("000001", "2026-09-14"), ("600519", "2026-09-14")}
    assert seen and all(set(row["columns"]) == {"stock_code", "datetime"}
                        and row["batch_size"] <= 65536 and row["use_threads"] is False for row in seen)


def test_input_row_cap_disables_presence_without_decoding_or_truncating(tmp_path, monkeypatch):
    incoming = tmp_path / "incoming.parquet"
    bars(["000001", "600519"]).to_parquet(incoming, index=False)

    def unexpected_scan(*args, **kwargs):
        raise AssertionError("Oversized scope must fall back before materialization")

    monkeypatch.setattr(pq.ParquetFile, "iter_batches", unexpected_scan)
    assert storage.incoming_presence_keys(incoming, 2026, max_rows=1) is None


@pytest.mark.parametrize("damage", ["null_time", "null_code", "short_code", "timezone", "string_time"])
def test_uncertain_incoming_identity_disables_presence(tmp_path, damage):
    incoming = tmp_path / "incoming.parquet"
    frame = bars(["000001"])
    if damage == "null_time":
        frame["datetime"] = pd.NaT
    elif damage == "null_code":
        frame["stock_code"] = None
    elif damage == "short_code":
        frame["stock_code"] = "1"
    elif damage == "timezone":
        frame["datetime"] = frame.datetime.dt.tz_localize("Asia/Shanghai")
    else:
        frame["datetime"] = frame.datetime.astype(str)
    frame.to_parquet(incoming, index=False)
    assert storage.incoming_presence_keys(incoming, 2026) is None


@pytest.mark.parametrize("legacy", [True, False])
def test_append_presence_keeps_unknown_legacy_or_missing_stats_conservative(tmp_path, legacy):
    frame = bars(["000001", "600519"])
    if legacy:
        frame = frame.drop(columns=["data_source", "quality_version"])
    old = install(tmp_path, "uncertain.parquet", frame, write_statistics=legacy)
    incoming = tmp_path / "incoming.parquet"
    bars(["300750"]).to_parquet(incoming, index=False)
    selected = storage.select_files([old], bounds=storage.incoming_bounds(incoming, 2026),
                                    presence_keys={("300750", "2026-09-14")}, normalize_legacy=True)
    assert selected.affected == [old]


def test_incoming_presence_propagates_cancellation(tmp_path):
    incoming = tmp_path / "incoming.parquet"
    bars(["000001"]).to_parquet(incoming, index=False)

    def checkpoint():
        raise CancelledError()

    with pytest.raises(CancelledError):
        storage.incoming_presence_keys(incoming, 2026, checkpoint=checkpoint)
