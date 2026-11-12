import os
from pathlib import Path

import pytest

from tests.unit.data.test_cninfo_partitions import DAY, mock_provider
from traderharness.data.cninfo_partitions import validate_cninfo_receipt


def test_unchanged_content_reuses_parsed_proof_and_canonical_membership(tmp_path, monkeypatch):
    from traderharness.data import announcement_writer, update_providers

    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path / "home"))
    provider, _ = mock_provider(monkeypatch)
    frame = provider.fetch(DAY, DAY, checkpoint_root=tmp_path)
    receipt = frame.attrs["collection_receipt"]
    announcement_writer.AnnouncementsWriter(tmp_path / "announcements.parquet").merge(frame)
    assert validate_cninfo_receipt(tmp_path, receipt, canonical=True)

    def unexpected(*args, **kwargs):
        raise AssertionError("unchanged bytes should reuse the verified result")

    monkeypatch.setattr(update_providers.CninfoAnnouncementsProvider, "_parse_items", unexpected)
    monkeypatch.setattr(announcement_writer, "missing_announcement_identities", unexpected)
    assert validate_cninfo_receipt(tmp_path, receipt, frame, canonical=True)


def test_same_size_restored_mtime_raw_edit_is_rejected_after_proof_warmed(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path / "home"))
    provider, _ = mock_provider(monkeypatch)
    frame = provider.fetch(DAY, DAY, checkpoint_root=tmp_path)
    receipt = frame.attrs["collection_receipt"]
    assert validate_cninfo_receipt(tmp_path, receipt, frame)
    raw = next(path for path in Path(receipt["checkpoint_path"]).glob("*.raw.json")
               if b"szse-0" in path.read_bytes())
    previous = raw.stat()
    raw.write_bytes(raw.read_bytes().replace(b"szse-0", b"szse-X", 1))
    os.utime(raw, ns=(previous.st_atime_ns, previous.st_mtime_ns))
    assert raw.stat().st_size == previous.st_size
    assert raw.stat().st_mtime_ns == previous.st_mtime_ns
    with pytest.raises(ValueError):
        validate_cninfo_receipt(tmp_path, receipt, frame)


def test_changed_canonical_content_rechecks_membership(tmp_path, monkeypatch):
    from traderharness.data.announcement_writer import AnnouncementsWriter

    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path / "home"))
    provider, _ = mock_provider(monkeypatch)
    frame = provider.fetch(DAY, DAY, checkpoint_root=tmp_path)
    receipt = frame.attrs["collection_receipt"]
    path = tmp_path / "announcements.parquet"
    AnnouncementsWriter(path).merge(frame)
    assert validate_cninfo_receipt(tmp_path, receipt, canonical=True)
    frame.iloc[:-1].to_parquet(path, index=False)
    with pytest.raises(ValueError):
        validate_cninfo_receipt(tmp_path, receipt, canonical=True)
