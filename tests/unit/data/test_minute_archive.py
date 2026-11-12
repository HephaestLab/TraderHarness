import hashlib
import json
from datetime import date
from io import BytesIO
from types import SimpleNamespace

import httpx
import pandas as pd
import pytest

from traderharness.data.minute_archive import ArchiveMinuteSource, aggregate_archive_minutes, normalize_archive_days

DAY = date(2021, 7, 6)
COMMIT = "ba589a11534825044fe5a6b84838f50ba8d8d188"


def minute_day(day=DAY, code="000001", exchange="SZ"):
    times = pd.date_range(f"{day} 09:30", f"{day} 11:30", freq="min").append(
        pd.date_range(f"{day} 13:01", f"{day} 15:00", freq="min")
    )
    return pd.DataFrame(
        dict(
            symbol=code,
            exchange=exchange,
            timestamp=times,
            open=10.0,
            high=10.1,
            low=9.9,
            close=10.0,
            volume=100,
            turnover=1000.0,
        )
    )


def test_auction_and_completed_session_aggregate_without_losing_volume():
    normalized, rejected = normalize_archive_days(minute_day(), "000001", "SZ", DAY, DAY)
    assert not rejected and len(normalized) == 241
    five = aggregate_archive_minutes(normalized)
    assert len(five) == 48
    assert five.datetime.iloc[0] == pd.Timestamp(f"{DAY} 09:35")
    assert five.datetime.iloc[-1] == pd.Timestamp(f"{DAY} 15:00")
    assert five.volume.iloc[0] == 600
    assert five.volume.sum() == 24100 and five.amount.sum() == 241000
    assert not five.datetime.dt.strftime("%H:%M").isin(["09:30", "13:00"]).any()


@pytest.mark.parametrize("problem", ["duplicate", "missing", "partial_last_day", "nan", "vwap", "wrong_exchange"])
def test_bad_archive_day_is_rejected_whole_without_hiding_bad_minutes(problem):
    first = minute_day()
    second_day = date(2021, 7, 7)
    bad = minute_day(second_day)
    if problem == "duplicate":
        bad = pd.concat([bad, bad.iloc[:1]])
    elif problem == "missing":
        bad = bad.drop(bad.index[10])
    elif problem == "partial_last_day":
        bad = bad.iloc[:52]
    elif problem == "nan":
        bad.loc[10, "turnover"] = float("nan")
    elif problem == "vwap":
        bad.loc[10, "turnover"] = 2000
    else:
        bad["exchange"] = "SH"
    good, failures = normalize_archive_days(pd.concat([first, bad]), "000001", "SZ", DAY, second_day)
    assert len(good) == 241
    assert set(good.datetime.dt.date) == {DAY}
    assert list(failures) == [str(second_day)]


def test_archive_requires_expected_schema_and_does_not_accept_other_symbol():
    with pytest.raises(ValueError, match="字段"):
        normalize_archive_days(minute_day().drop(columns="turnover"), "000001", "SZ", DAY, DAY)
    result, failures = normalize_archive_days(minute_day(code="000002"), "000001", "SZ", DAY, DAY)
    assert result.empty and str(DAY) in failures


def test_bj_is_explicit_identity_not_a_synthetic_alias():
    frame, failures = normalize_archive_days(minute_day(code="920000", exchange="BJ"), "920000", "BJ", DAY, DAY)
    assert not failures and len(aggregate_archive_minutes(frame)) == 48


def mocked_source(tmp_path, monkeypatch, *, parquet_bytes=None, status=200, limit=64000000):
    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path / "limits"))
    raw = BytesIO()
    minute_day().to_parquet(raw, index=False)
    data = raw.getvalue() if parquet_bytes is None else parquet_bytes
    requests = []
    coverage = (
        "symbol,exchange,file,records,first_timestamp,last_timestamp\n"
        "000001,SZ,data/stock_1m/SZ/000001.parquet,241,2021-07-06 09:30:00,2021-07-06 15:00:00\n"
    )

    def handler(request):
        requests.append(str(request.url))
        assert f"/resolve/{COMMIT}/" in str(request.url)
        if str(request.url).endswith("coverage_by_instrument.csv"):
            return httpx.Response(200, text=coverage)
        return httpx.Response(status, content=data)

    source = ArchiveMinuteSource(
        tmp_path / "data", client=httpx.Client(transport=httpx.MockTransport(handler)), max_file_bytes=limit
    )
    source.budget.interval = 0
    return source, requests


def test_fixed_snapshot_download_cache_and_provenance(tmp_path, monkeypatch):
    source, requests = mocked_source(tmp_path, monkeypatch)
    first = source.fetch(["000001"], DAY, DAY)
    second = source.fetch(["000001"], DAY, DAY)
    pd.testing.assert_frame_equal(first, second)
    assert len(first) == 48 and len(requests) == 2
    assert first.attrs["raw_response"]["revision"] == COMMIT
    assert len(first.attrs["raw_response"]["sha256"]) == 64
    assert first.attrs["source"] == "hf_ashare_1m"
    assert first.attrs["coverage"]["kind"] == "pinned_public_archive"


def test_unknown_or_out_of_snapshot_range_does_not_download_stock_file(tmp_path, monkeypatch):
    source, requests = mocked_source(tmp_path, monkeypatch)
    assert source.fetch(["000001"], date(2026, 9, 1), date(2026, 9, 2)).empty
    assert source.fetch(["000002"], DAY, DAY).empty
    assert len(requests) == 1


def test_corrupt_cached_bytes_are_refetched_not_silently_accepted(tmp_path, monkeypatch):
    source, requests = mocked_source(tmp_path, monkeypatch)
    source.fetch(["000001"], DAY, DAY)
    path = source.cache / "data/stock_1m/SZ/000001.parquet"
    path.write_bytes(b"broken")
    assert len(source.fetch(["000001"], DAY, DAY)) == 48
    assert len(requests) == 3


def test_oversized_or_denied_download_leaves_no_complete_cache(tmp_path, monkeypatch):
    source, requests = mocked_source(tmp_path, monkeypatch, limit=1)
    with pytest.raises(ValueError, match="大小"):
        source.fetch(["000001"], DAY, DAY)
    assert not list(source.cache.glob("data/**/*.parquet"))
    assert not list(source.cache.glob("**/*.download"))


def test_mutable_revision_and_path_like_codes_are_rejected(tmp_path):
    with pytest.raises(ValueError, match="commit"):
        ArchiveMinuteSource(tmp_path, revision="main")
    source = ArchiveMinuteSource(tmp_path)
    with pytest.raises(ValueError, match="证券"):
        source.fetch(["../x"], DAY, DAY)


def seed_cache(source, relative, data, accessed=1, *, valid=True):
    path = source.cache / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    path.with_suffix(path.suffix + ".json").write_text(
        json.dumps(
            dict(
                revision=COMMIT,
                file=relative,
                bytes=len(data),
                last_access=accessed,
                sha256=hashlib.sha256(data).hexdigest() if valid else "invalid",
            )
        ),
        encoding="utf-8",
    )
    return path


def test_low_disk_blocks_new_download_but_verified_cache_remains_readable(tmp_path, monkeypatch):
    source, requests = mocked_source(tmp_path, monkeypatch)
    source.fetch(["000001"], DAY, DAY)
    monkeypatch.setattr("traderharness.data.minute_archive.shutil.disk_usage", lambda _: SimpleNamespace(free=1))
    assert len(source.fetch(["000001"], DAY, DAY)) == 48
    with pytest.raises(ValueError, match="磁盘"):
        source._file("data/stock_1m/SZ/000002.parquet", 100)
    assert len(requests) == 2


def test_cache_lru_only_evicts_hash_verified_files_in_own_revision(tmp_path, monkeypatch):
    source, _ = mocked_source(tmp_path, monkeypatch)
    source.max_cache_bytes = 12
    old = seed_cache(source, "data/stock_1m/SZ/000003.parquet", b"1234", 1)
    recent = seed_cache(source, "data/stock_1m/SZ/000004.parquet", b"5678", 5)
    unverified = seed_cache(source, "data/stock_1m/SZ/000005.parquet", b"9999", 0, valid=False)
    canonical = tmp_path / "data" / "5min_clean" / "000003.parquet"
    canonical.parent.mkdir(parents=True)
    canonical.write_bytes(b"canonical")
    source._ensure_capacity(4, source.cache / "data/stock_1m/SZ/000006.parquet")
    assert not old.exists() and not old.with_suffix(".parquet.json").exists()
    assert recent.exists() and unverified.exists() and canonical.read_bytes() == b"canonical"
    with pytest.raises(ValueError, match="缓存"):
        source._ensure_capacity(13, source.cache / "data/stock_1m/SZ/000006.parquet")
    assert unverified.exists()


def test_cached_reader_runs_inside_cache_lease_and_refreshes_access(tmp_path, monkeypatch):
    source, _ = mocked_source(tmp_path, monkeypatch)
    path = seed_cache(source, "data/stock_1m/SZ/000003.parquet", b"1234", 1)
    result, receipt = source._file("data/stock_1m/SZ/000003.parquet", 100, reader=lambda p: p.read_bytes())
    assert result == b"1234" and receipt["last_access"] > 1
    assert json.loads(path.with_suffix(".parquet.json").read_text())["last_access"] > 1
