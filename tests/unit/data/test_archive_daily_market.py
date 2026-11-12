import hashlib
import time
from datetime import date

import pandas as pd
import pytest

from traderharness.data.archive_daily_market import ArchiveDailyMarketSource

START, END = date(2022, 9, 5), date(2026, 9, 24)


class Archive:
    def __init__(self, root):
        self.path = root / "archive.zip"
        self.path.write_bytes(b"verified fixed archive")
        self.digest = hashlib.sha256(self.path.read_bytes()).hexdigest()
        self.calls = 0
        self.checkpoint = lambda: None

    def snapshot_proof(self):
        return dict(
            sha256=self.digest,
            etag='"fixed"',
            last_modified="Mon, 28 Sep 2026 07:58:05 GMT",
            cache_path=str(self.path),
            url="https://data.tdx.com.cn/vipdoc/hsjday.zip",
        )

    def iter_frames(self, codes, start, end, **kwargs):
        self.calls += 1
        for code in codes:
            if code == "000002":
                yield code, pd.DataFrame(), "missing quotes, not inferred suspended"
                continue
            frame = pd.DataFrame(
                [
                    dict(
                        stock_code=code,
                        date=pd.Timestamp(day),
                        open=10.0,
                        high=11.0,
                        low=9.0,
                        close=10.0,
                        volume=10000,
                        amount=100000.0,
                    )
                    for day in [START, END]
                    if start <= day <= end
                ]
            )
            frame.attrs["raw_response"] = dict(zip_sha256=self.digest, entry_sha256="a" * 64)
            yield code, frame, None

    def close(self):
        pass


class Universe:
    def __init__(self, root):
        self.path = root / "basic.json"
        self.path.write_text("raw verified universe")
        self.digest = hashlib.sha256(self.path.read_bytes()).hexdigest()

    def fetch_interval_lifetimes(self, start, end):
        frame = pd.DataFrame(
            [
                dict(stock_code=code, ipoDate=pd.Timestamp("2000-01-01"), outDate=pd.NaT)
                for code in ["000001", "000002", "300114", "302132"]
            ]
        )
        frame.loc[frame.stock_code.eq("300114"), "outDate"] = pd.Timestamp("2025-02-17")
        frame.attrs["universe_receipt"] = dict(
            complete=True,
            raw_sha256=self.digest,
            cache_path=str(self.path),
            snapshot_observed_at=time.time(),
            out_date_inclusive=True,
            includes_delisted=True,
        )
        return frame


def create(tmp_path):
    archive, universe = Archive(tmp_path), Universe(tmp_path)
    source = ArchiveDailyMarketSource(tmp_path, archive=archive, universe=universe, min_free_bytes=0)
    return source, archive, universe


def test_prepare_once_serves_two_dates_and_keeps_missing_quotes_as_members(tmp_path):
    source, archive, _ = create(tmp_path)
    assert not source.supports_day_batch and source.bulk_only
    source.prepare_interval(START, END)
    assert source.supports_day_batch and archive.calls == 1
    assert source.expected_members(START) == {"000001", "000002", "302132"}
    assert source.expected_members(END) == {"000001", "000002", "302132"}
    assert set(source.fetch_day(START).stock_code) == {"000001", "302132"}
    assert set(source.fetch_day(END).stock_code) == {"000001", "302132"}
    assert source.fetch_day(START).attrs["coverage"]["missing_members"] == ["000002"]
    source.close()
    assert len(source.fetch_day(START)) == 2


def test_compatible_completed_cache_reuses_without_archive_iteration(tmp_path):
    source, archive, universe = create(tmp_path)
    source.prepare_interval(START, END)
    again = ArchiveDailyMarketSource(tmp_path, archive=archive, universe=universe, min_free_bytes=0)
    again.prepare_interval(START, END)
    assert archive.calls == 1 and len(again.fetch_day(END)) == 2


def test_fetch_outside_prepared_or_snapshot_range_is_rejected(tmp_path):
    source, _, _ = create(tmp_path)
    with pytest.raises(ValueError):
        source.fetch_day(START)
    with pytest.raises(ValueError):
        source.prepare_interval(START, date(2026, 9, 29))
    source.prepare_interval(START, END)
    with pytest.raises(ValueError):
        source.fetch_day(date(2022, 9, 2))


def test_changed_source_or_cached_file_cannot_keep_claiming_prepared(tmp_path):
    source, archive, _ = create(tmp_path)
    source.prepare_interval(START, END)
    archive.path.write_bytes(b"new unverified snapshot")
    with pytest.raises(ValueError, match="快照"):
        source.fetch_day(START)


def test_cancelled_build_does_not_publish_complete_cache(tmp_path):
    source, _, _ = create(tmp_path)

    def cancelled():
        raise InterruptedError("cancel")

    source.checkpoint = cancelled
    with pytest.raises(InterruptedError):
        source.prepare_interval(START, END)
    assert not source.supports_day_batch
    assert not list(source.cache.glob("*.json"))


def test_corrupt_partition_is_rejected_and_rebuilt_with_sha_check(tmp_path):
    source, archive, universe = create(tmp_path)
    source.prepare_interval(START, END)
    target = next(source.cache.rglob("2022-09.parquet"))
    target.write_bytes(b"corruption")
    with pytest.raises(ValueError, match="分片"):
        source.fetch_day(START)
    again = ArchiveDailyMarketSource(tmp_path, archive=archive, universe=universe, min_free_bytes=0)
    again.prepare_interval(START, END)
    assert archive.calls == 2 and len(again.fetch_day(START)) == 2


def test_new_universe_hash_rebuilds_cache_and_publishes_current_receipt(tmp_path):
    source, archive, universe = create(tmp_path)
    source.prepare_interval(START, END)
    universe.digest = "b" * 64
    source.prepare_interval(START, END)
    assert archive.calls == 2
    assert source.fetch_day(START).attrs["raw_response"]["universe"]["raw_sha256"] == "b" * 64


def test_cache_budget_prevents_publishing_oversized_result(tmp_path):
    source, _, _ = create(tmp_path)
    source.max_cache_bytes = 1
    with pytest.raises(ValueError, match="上限"):
        source.prepare_interval(START, END)
    assert not source.supports_day_batch and not list(source.cache.glob("*.json"))


def test_progress_and_keyword_checkpoint_are_observed(tmp_path):
    source, _, _ = create(tmp_path)
    checks = []
    events = []
    source.prepare_interval(
        START, END, checkpoint=lambda: checks.append(True), progress=lambda **event: events.append(event)
    )
    assert checks and events[-1]["completed_units"] == events[-1]["total_units"] == 3
    assert all(event["phase"] == "preparing_history" for event in events)


def test_mid_build_cancel_cleans_own_generation_without_publishing(tmp_path):
    source, _, _ = create(tmp_path)

    def cancel(**event):
        if event.get("completed_units") == 1:
            raise InterruptedError("cancel while iterating")

    with pytest.raises(InterruptedError):
        source.prepare_interval(START, END, progress=cancel)
    assert not source.supports_day_batch
    assert not list(source.cache.iterdir())


def test_source_changed_during_build_cannot_publish_cache(tmp_path):
    source, _, universe = create(tmp_path)

    def change(**event):
        if event.get("completed_units") == 1:
            universe.path.write_text("replaced basic snapshot")

    with pytest.raises(ValueError, match="快照"):
        source.prepare_interval(START, END, progress=change)
    assert not source.supports_day_batch and not list(source.cache.glob("*.json"))


def test_changed_archive_proof_in_frame_fails_closed(tmp_path):
    source, archive, _ = create(tmp_path)
    original = archive.iter_frames

    def changed(*args, **kwargs):
        for code, frame, error in original(*args, **kwargs):
            if not error:
                frame.attrs["raw_response"]["zip_sha256"] = "b" * 64
            yield code, frame, error

    archive.iter_frames = changed
    with pytest.raises(ValueError, match="快照"):
        source.prepare_interval(START, END)
    assert not source.supports_day_batch
