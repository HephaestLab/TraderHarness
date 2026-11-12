import hashlib
import struct
import zipfile
from datetime import date
from io import BytesIO
from types import SimpleNamespace

import httpx
import pytest

from traderharness.data.daily_archive import TdxDailyArchiveSource, parse_tdx_day

FIRST, LAST = date(2022, 1, 5), date(2026, 9, 24)


def day_bytes():
    return b"".join(
        struct.pack("<IIIIIfII", day, 1000, 1100, 900, 1000, 100000.0, 10000, 0) for day in [20220105, 20260924]
    )


def archive():
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as output:
        output.writestr("sz000001.day", day_bytes())
        output.writestr("sz300750.day", day_bytes())
        output.writestr("../../outside.txt", b"never extract me")
    return buffer.getvalue()


def source(tmp_path, monkeypatch, *, data=None, max_cache_bytes=1024**3):
    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path / "limits"))
    data = archive() if data is None else data
    calls = []

    def handler(request):
        calls.append(request)
        headers = {
            "Content-Length": str(len(data)),
            "ETag": '"snapshot1"',
            "Last-Modified": "Mon, 28 Sep 2026 09:55:58 GMT",
        }
        if request.method == "HEAD":
            return httpx.Response(200, headers=headers)
        assert request.headers["If-Match"] == '"snapshot1"'
        return httpx.Response(200, headers=headers, content=data)

    item = TdxDailyArchiveSource(
        tmp_path,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        max_cache_bytes=max_cache_bytes,
        combined_url=None,
    )
    item.budget.interval = 0
    return item, calls


def test_zip_download_once_filters_requested_range_and_never_extracts(tmp_path, monkeypatch):
    item, calls = source(tmp_path, monkeypatch)
    frame, failed = item.fetch_many(["000001", "300750"], FIRST, FIRST)
    assert len(frame) == 2 and not failed and frame.volume.sum() == 20000
    assert len(calls) == 2 and len(item.fetch(["000001"], LAST, LAST)) == 1
    assert len(calls) == 2 and not (tmp_path / "outside.txt").exists()
    assert not item.authoritative_day_universe and not item.supports_day_batch
    assert frame.attrs["source"] == "tdx_daily_archive"
    assert (
        list(item.iter_frames(["000001"], FIRST, LAST))[0][1].attrs["raw_response"]["amount_encoding"]
        == "IEEE754 float32 CNY"
    )


def test_restarts_reuse_recent_hash_verified_zip_without_extra_request(tmp_path, monkeypatch):
    item, _ = source(tmp_path, monkeypatch)
    item.fetch(["000001"], FIRST, LAST)
    again, calls = source(tmp_path, monkeypatch)
    assert len(again.fetch(["000001"], FIRST, LAST)) == 2
    assert not calls


def test_missing_or_other_market_codes_are_reported_not_inferred_delisted(tmp_path, monkeypatch):
    item, _ = source(tmp_path, monkeypatch)
    rows = list(item.iter_frames(["000001", "000002", "920000"], FIRST, LAST))
    assert rows[0][2] is None
    assert rows[1][1].empty and "不在" in rows[1][2]
    assert rows[2][1].empty and "沪深" in rows[2][2]


def test_corrupted_zip_cache_is_refetched(tmp_path, monkeypatch):
    item, calls = source(tmp_path, monkeypatch)
    item.fetch(["000001"], FIRST, LAST)
    (item.cache / "szlday.zip").write_bytes(b"corrupt")
    assert len(item.fetch(["000001"], FIRST, LAST)) == 2
    assert len(calls) == 4


def test_size_and_disk_floor_fail_before_downloading(tmp_path, monkeypatch):
    item, calls = source(tmp_path, monkeypatch, max_cache_bytes=1)
    with pytest.raises(ValueError, match="上限"):
        item.fetch(["000001"], FIRST, LAST)
    assert len(calls) == 1 and calls[0].method == "HEAD"
    item, calls = source(tmp_path, monkeypatch)
    monkeypatch.setattr("traderharness.data.daily_archive.shutil.disk_usage", lambda _: SimpleNamespace(free=1))
    with pytest.raises(ValueError, match="磁盘"):
        item.fetch(["000001"], FIRST, LAST)
    assert len(calls) == 1


def test_partial_day_record_or_invalid_price_is_not_silently_dropped():
    with pytest.raises(ValueError, match="32"):
        parse_tdx_day(day_bytes() + b"x", "000001")
    damaged = bytearray(day_bytes())
    struct.pack_into("<I", damaged, 8, 800)
    with pytest.raises(ValueError, match="OHLC"):
        parse_tdx_day(damaged, "000001")


def test_window_filter_keeps_global_duplicate_guard_but_only_validates_requested_ohlc():
    damaged = bytearray(day_bytes())
    struct.pack_into("<I", damaged, 8, 800)
    frame = parse_tdx_day(damaged, "000001", start=LAST, end=LAST)
    assert len(frame) == 1 and frame.iloc[0].date.date() == LAST
    with pytest.raises(ValueError, match="OHLC"):
        parse_tdx_day(damaged, "000001", start=FIRST, end=FIRST)
    with pytest.raises(ValueError, match="重复"):
        parse_tdx_day(day_bytes() + day_bytes()[32:], "000001", start=FIRST, end=FIRST)


def test_metadata_cache_expiry_rechecks_head_without_redownloading(tmp_path, monkeypatch):
    item, _ = source(tmp_path, monkeypatch)
    item.fetch(["000001"], FIRST, LAST)
    again, calls = source(tmp_path, monkeypatch)
    again.max_age = 0
    assert len(again.fetch(["000001"], FIRST, LAST)) == 2
    assert len(calls) == 1 and calls[0].method == "HEAD"


def test_stock_archive_does_not_claim_index_or_fund_codes():
    assert all(TdxDailyArchiveSource.supports_code(code) for code in ["000001", "300750", "600519", "688001"])
    assert not any(TdxDailyArchiveSource.supports_code(code) for code in ["399001", "395001", "510300", "920000"])


def test_stock_archive_rejects_inconsistent_turnover_without_guessing_units():
    damaged = bytearray(day_bytes())
    struct.pack_into("<f", damaged, 20, 1000.0)
    with pytest.raises(ValueError, match="量额"):
        parse_tdx_day(damaged, "000001")
    struct.pack_into("<fI", damaged, 20, 0.0, 0)
    assert parse_tdx_day(damaged, "000001").iloc[0].close == 10


def test_default_archive_url_is_current_official_personal_package(tmp_path):
    item = TdxDailyArchiveSource(tmp_path)
    assert item.combined_archive and item.historical_prefill
    assert set(item.urls.values()) == {"https://data.tdx.com.cn/vipdoc/hsjday.zip"}
    assert item.max_age == 3600


def test_explicit_partial_mode_reports_bad_days_and_retains_other_real_quotes():
    damaged = bytearray(day_bytes())
    struct.pack_into("<f", damaged, 20, 1000.0)
    frame = parse_tdx_day(damaged, "000001", allow_partial=True)
    assert len(frame) == 1 and frame.iloc[0].date.date() == LAST
    assert frame.attrs["rejected_days"] == {"2022-01-05": "daily_ohlcva_invalid"}
    with pytest.raises(ValueError, match="重复"):
        parse_tdx_day(day_bytes() + day_bytes(), "000001", allow_partial=True)


def test_source_preserves_exact_zip_and_entry_hash_proof(tmp_path, monkeypatch):
    item, _ = source(tmp_path, monkeypatch)
    row = next(item.iter_frames(["000001"], FIRST, LAST))
    proof = row[1].attrs["raw_response"]
    assert proof["zip_sha256"] == hashlib.sha256((item.cache / "szlday.zip").read_bytes()).hexdigest()
    assert proof["entry_sha256"] == hashlib.sha256(day_bytes()).hexdigest()
    assert proof["adjustment"] == "unadjusted" and proof["volume_unit"] == "shares"


@pytest.mark.parametrize("problem", ["short", "changed_etag", "cancelled"])
def test_incomplete_or_changed_download_never_replaces_valid_archive(tmp_path, monkeypatch, problem):
    item, _ = source(tmp_path, monkeypatch)
    data = archive()

    def handler(request):
        headers = {"Content-Length": str(len(data)), "ETag": '"new-snapshot"'}
        if request.method == "HEAD":
            return httpx.Response(200, headers=headers)
        if problem == "changed_etag":
            headers["ETag"] = '"changed-again"'
        return httpx.Response(200, headers=headers, content=data[:-4] if problem == "short" else data)

    item.client = httpx.Client(transport=httpx.MockTransport(handler))
    item.cache.mkdir(parents=True)
    previous = item.cache / "szlday.zip"
    previous.write_bytes(b"previous snapshot must survive")
    if problem == "cancelled":

        def checkpoint():
            if (item.cache / "szlday.zip.download").exists():
                raise InterruptedError("cancel")

        item.checkpoint = checkpoint
    with pytest.raises((ValueError, InterruptedError)):
        item.fetch(["000001"], FIRST, LAST)
    assert previous.read_bytes() == b"previous snapshot must survive"
    assert not (item.cache / "szlday.zip.download").exists()


def test_bad_entry_crc_is_reported_without_hiding_other_good_security(tmp_path, monkeypatch):
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_STORED) as output:
        output.writestr("sz000001.day", day_bytes())
        output.writestr("sz300750.day", day_bytes())
    data = bytearray(buffer.getvalue())
    data[30 + len("sz000001.day") + 4] ^= 1
    item, _ = source(tmp_path, monkeypatch, data=bytes(data))
    frame, failed = item.fetch_many(["000001", "300750"], FIRST, LAST)
    assert failed == ["000001"] and set(frame.stock_code) == {"300750"}


def test_official_personal_combined_zip_is_downloaded_once_for_both_markets(tmp_path, monkeypatch):
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as output:
        output.writestr("sz\\lday\\sz000001.day", day_bytes())
        output.writestr("sh\\lday\\sh600519.day", day_bytes())
    item, calls = source(tmp_path, monkeypatch, data=buffer.getvalue())
    item.combined_archive = True
    item.urls = {market: "https://data.tdx.com.cn/vipdoc/hsjday.zip" for market in ("sz", "sh")}
    frame, failed = item.fetch_many(["000001", "600519"], FIRST, LAST)
    assert not failed and len(frame) == 4
    assert len(calls) == 2
    assert (item.cache / "hsjday.zip").is_file()
    assert all(str(request.url) == item.urls["sz"] for request in calls)
