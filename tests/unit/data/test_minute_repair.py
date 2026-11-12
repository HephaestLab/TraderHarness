"""Repair a failed security-day without erasing its original evidence."""

import json
from datetime import date

import pandas as pd
import pytest

from tests.unit.data.test_minute_staging_commit import bars, daily
from traderharness.data.minute_conflicts import known_minute_conflicts, record_conflicts
from traderharness.data.minute_gaps import known_minute_gaps, update_minute_gaps

DAY = date(2026, 9, 8)


def setup_day(root, *, invalid=True):
    daily(["000001", "000002"]).to_parquet(root / "daily.parquet", index=False)
    old = bars("000001").assign(date=pd.Timestamp(DAY), data_source="sina", quality_version=2)
    if invalid:
        extra = old.iloc[:1].assign(datetime=pd.Timestamp("2026-09-08 09:30"))
        old = pd.concat([old, extra], ignore_index=True)
    other = bars("000002").assign(date=pd.Timestamp(DAY), data_source="sina", quality_version=2)
    folder = root / "5min_clean/year=2026"
    folder.mkdir(parents=True)
    pd.concat([old, other], ignore_index=True).to_parquet(folder / "old.parquet", index=False)
    candidate = root / "candidate.parquet"
    bars("000001").assign(date=pd.Timestamp(DAY), data_source="zzshare", quality_version=2).to_parquet(candidate)
    record_conflicts(root, [dict(code="000001", date=str(DAY), error="old conflict")])
    update_minute_gaps(root, [dict(code="000001", date=str(DAY), status="quality_failed", error="bad old day")])
    return candidate, old, other


def read_canonical(root):
    import duckdb

    with duckdb.connect() as con:
        return con.read_parquet([str(p) for p in root.glob("5min_clean/year=*/*.parquet")],
                                hive_partitioning=False).df()


def test_invalid_day_is_replaced_as_a_whole_and_can_be_restored(tmp_path):
    from traderharness.data.minute_repair import repair_invalid_days, restore_revision
    from traderharness.data.writers import Min5PartitionWriter

    candidate, old, other = setup_day(tmp_path)
    result = repair_invalid_days(tmp_path, Min5PartitionWriter(tmp_path / "5min_clean"), [candidate])
    assert result["repaired_days"] == 1
    current = read_canonical(tmp_path)
    assert len(current[current.stock_code == "000001"]) == 48
    pd.testing.assert_frame_equal(current[current.stock_code == "000002"].reset_index(drop=True), other,
                                  check_dtype=False, check_like=True)
    assert known_minute_gaps(tmp_path, DAY, DAY)["missing_stock_days"] == 0
    assert known_minute_conflicts(tmp_path, DAY, DAY) == []
    revision = result["revisions"][0]
    manifest = json.loads((tmp_path / ".minute_revisions" / revision / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["status"] == "committed"
    assert manifest["reason"] and manifest["old_sha256"] and manifest["new_sha256"]
    restore_revision(tmp_path, revision)
    restored = read_canonical(tmp_path)
    restored_day = restored[restored.stock_code == "000001"].sort_values("datetime").reset_index(drop=True)
    pd.testing.assert_frame_equal(restored_day,
                                  old.sort_values("datetime").reset_index(drop=True),
                                  check_dtype=False, check_like=True)
    assert known_minute_gaps(tmp_path, DAY, DAY)["missing_stock_days"] == 1


def test_valid_existing_day_is_never_repaired_automatically(tmp_path):
    from traderharness.data.minute_repair import repair_invalid_days
    from traderharness.data.writers import Min5PartitionWriter

    candidate, _, _ = setup_day(tmp_path, invalid=False)
    before = (tmp_path / "5min_clean/year=2026/old.parquet").read_bytes()
    result = repair_invalid_days(tmp_path, Min5PartitionWriter(tmp_path / "5min_clean"), [candidate])
    assert result["repaired_days"] == 0
    assert (tmp_path / "5min_clean/year=2026/old.parquet").read_bytes() == before
    assert known_minute_conflicts(tmp_path, DAY, DAY)


def test_invalid_candidate_preserves_canonical_and_ledgers(tmp_path):
    from traderharness.data.minute_repair import repair_invalid_days
    from traderharness.data.writers import Min5PartitionWriter

    candidate, _, _ = setup_day(tmp_path)
    frame = pd.read_parquet(candidate)
    frame["amount"] *= 2
    frame.to_parquet(candidate)
    before = (tmp_path / "5min_clean/year=2026/old.parquet").read_bytes()
    with pytest.raises(ValueError):
        repair_invalid_days(tmp_path, Min5PartitionWriter(tmp_path / "5min_clean"), [candidate])
    assert (tmp_path / "5min_clean/year=2026/old.parquet").read_bytes() == before
    assert known_minute_gaps(tmp_path, DAY, DAY)["missing_stock_days"] == 1


def test_modified_archive_cannot_be_restored(tmp_path):
    from traderharness.data.minute_repair import repair_invalid_days, restore_revision
    from traderharness.data.writers import Min5PartitionWriter

    candidate, _, _ = setup_day(tmp_path)
    result = repair_invalid_days(tmp_path, Min5PartitionWriter(tmp_path / "5min_clean"), [candidate])
    revision = result["revisions"][0]
    archive = tmp_path / ".minute_revisions" / revision / "old.parquet"
    archive.write_bytes(b"tampered")
    with pytest.raises(ValueError, match="hash"):
        restore_revision(tmp_path, revision)
    assert len(read_canonical(tmp_path).query("stock_code == '000001'")) == 48


def test_restore_interruption_after_data_write_recovers_bookkeeping(tmp_path, monkeypatch):
    import traderharness.data.minute_repair as repair
    from traderharness.data.writers import Min5PartitionWriter

    candidate, _, _ = setup_day(tmp_path)
    result = repair.repair_invalid_days(tmp_path, Min5PartitionWriter(tmp_path / "5min_clean"), [candidate])
    revision = result["revisions"][0]
    original_write = repair.atomic_json

    def interrupt(path, value):
        if value.get("status") == "restored":
            raise OSError("interrupted after restore installed")
        original_write(path, value)

    with monkeypatch.context() as patch:
        patch.setattr(repair, "atomic_json", interrupt)
        with pytest.raises(OSError):
            repair.restore_revision(tmp_path, revision)
    repair.recover_revisions(tmp_path)
    manifest = json.loads((tmp_path / ".minute_revisions" / revision / "manifest.json").read_text("utf-8"))
    assert manifest["status"] == "restored"
    assert len(read_canonical(tmp_path).query("stock_code == '000001'")) == 49
    assert known_minute_gaps(tmp_path, DAY, DAY)["missing_stock_days"] == 1
