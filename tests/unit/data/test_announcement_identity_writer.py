import hashlib

import pandas as pd
import pytest

from traderharness.data.updater import DataUpdater


def row(code="600001", title="同名公告", pdf="finalpage/2026-09-30/123456.PDF", day="2026-09-30", **extra):
    return dict(stock_code=code, title=title, pdf_url=pdf, announcement_time=pd.Timestamp(day), **extra)


def test_distinct_pdf_identities_with_identical_stock_title_and_time_are_retained(tmp_path):
    writer = DataUpdater(tmp_path)._writer("announcements")
    incoming = pd.DataFrame([row(), row(pdf="finalpage/2026-09-30/123457.PDF")])
    result = writer.merge(incoming)
    assert result.rows_added == 2
    assert writer.merge(incoming).rows_added == 0
    assert len(pd.read_parquet(tmp_path / "announcements.parquet")) == 2


def test_existing_archive_multiset_is_preserved_including_unknown_and_known_historical_versions(tmp_path):
    path = tmp_path / "announcements.parquet"
    old = pd.DataFrame([
        row(pdf="", day="2022-01-04", old_note="one"), row(pdf="", day="2022-01-04", old_note="two"),
        row(pdf="", day="2022-01-04", old_note="one"),
        row(pdf="finalpage/2022-01-04/777.PDF", title="旧版本一", day="2022-01-04", old_note="a"),
        row(pdf="finalpage/2022-01-04/777.PDF", title="旧版本二", day="2022-01-04", old_note="b"),
    ])
    old.to_parquet(path, index=False)
    writer = DataUpdater(tmp_path)._writer("announcements")
    writer.merge(pd.DataFrame([row()]))
    after = pd.read_parquet(path)
    pd.testing.assert_frame_equal(after.iloc[:len(old)].reset_index(drop=True), old, check_dtype=False)
    assert len(after) == len(old) + 1


def test_unknown_identity_records_only_skip_exact_duplicates_and_never_guess_title_time_merge(tmp_path):
    path = tmp_path / "announcements.parquet"
    old = pd.DataFrame([row(pdf="", extra_text="original"), row(pdf="", extra_text="original")])
    old.to_parquet(path, index=False)
    writer = DataUpdater(tmp_path)._writer("announcements")
    result = writer.merge(pd.DataFrame([row(pdf="", extra_text="original"), row(pdf="", extra_text="distinct")]))
    assert result.rows_added == 1
    after = pd.read_parquet(path)
    assert len(after) == 3 and after.extra_text.tolist() == ["original", "original", "distinct"]


def test_same_pdf_can_belong_to_two_securities_without_id_only_collapse(tmp_path):
    writer = DataUpdater(tmp_path)._writer("announcements")
    assert writer.merge(pd.DataFrame([row(), row(code="600002")])).rows_added == 2


def test_same_identity_conflict_keeps_original_archive_bytes_and_preserves_incoming_evidence(tmp_path):
    path = tmp_path / "announcements.parquet"
    pd.DataFrame([row(title="原始披露")]).to_parquet(path, index=False)
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    writer = DataUpdater(tmp_path)._writer("announcements")
    with pytest.raises(ValueError, match="身份冲突"):
        writer.merge(pd.DataFrame([row(title="同身份的新标题")]))
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before
    report = writer.last_report
    assert report["identity_conflicts"] == 1
    assert pd.read_parquet(report["incoming_evidence_path"]).iloc[0].title == "同身份的新标题"


def test_equivalent_official_relative_and_absolute_pdf_url_never_rewrites_existing_row(tmp_path):
    path = tmp_path / "announcements.parquet"
    old = pd.DataFrame([row()])
    old.to_parquet(path, index=False)
    writer = DataUpdater(tmp_path)._writer("announcements")
    incoming = pd.DataFrame([row(pdf="https://static.cninfo.com.cn/finalpage/2026-09-30/123456.PDF")])
    assert writer.merge(incoming).rows_added == 0
    pd.testing.assert_frame_equal(pd.read_parquet(path), old)


def test_same_publisher_id_with_different_actual_pdf_path_is_a_preserved_conflict(tmp_path):
    path = tmp_path / "announcements.parquet"
    old = pd.DataFrame([row()])
    old.to_parquet(path, index=False)
    with pytest.raises(ValueError, match="身份冲突"):
        DataUpdater(tmp_path)._writer("announcements").merge(pd.DataFrame([
            row(pdf="finalpage/2026-10-01/123456.PDF"),
        ]))
    pd.testing.assert_frame_equal(pd.read_parquet(path), old)


def test_archive_scan_does_not_build_full_table_record_dicts(tmp_path, monkeypatch):
    path = tmp_path / "announcements.parquet"
    old = pd.DataFrame([row(pdf=f"finalpage/2022-01-04/{number}.PDF") for number in range(100)])
    old.to_parquet(path, index=False)
    original = pd.DataFrame.to_dict

    def bounded(frame, *args, **kwargs):
        assert len(frame) < 10, "archive-wide Python record dictionaries are unbounded"
        return original(frame, *args, **kwargs)

    monkeypatch.setattr(pd.DataFrame, "to_dict", bounded)
    writer = DataUpdater(tmp_path)._writer("announcements")
    assert writer.merge(pd.DataFrame([row()])).rows_added == 1


def test_canonical_identity_gate_reads_bounded_batches(tmp_path, monkeypatch):
    import pyarrow.parquet as pq

    from traderharness.data.announcement_writer import missing_announcement_identities

    path = tmp_path / "announcements.parquet"
    pd.DataFrame([row() for _ in range(100)]).to_parquet(path, index=False)
    original = pq.ParquetFile.iter_batches
    calls = []

    def bounded(file, *args, **kwargs):
        assert kwargs["batch_size"] <= 16384
        calls.append(kwargs)
        return original(file, *args, **kwargs)

    monkeypatch.setattr(pq.ParquetFile, "iter_batches", bounded)
    assert missing_announcement_identities(path, pd.DataFrame([row()])) == []
    assert calls
