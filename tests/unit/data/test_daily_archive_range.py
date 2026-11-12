import hashlib
import re
import struct
import zipfile
from datetime import date
from io import BytesIO

import httpx
import pytest

from traderharness.data.daily_archive_range import TdxDailyRangeSource


def make_archive():
    raw = struct.pack("<IIIIIfII", 20220105, 1000, 1100, 900, 1000, 100000.0, 10000, 0)
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("sz\\lday\\sz000001.day", raw)
        archive.writestr("sz300750.day", raw)
        archive.writestr("padding.bin", b"x" * 100000)
    return buffer.getvalue(), raw


def make_source(tmp_path, monkeypatch, fault=None):
    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path / "limits"))
    data, raw = make_archive()
    calls = []

    def handler(request):
        calls.append(request)
        headers = {"ETag": '"fixed"', "Content-Length": str(len(data))}
        if request.method == "HEAD":
            return httpx.Response(200, headers=headers)
        match = re.fullmatch(r"bytes=(\d+)-(\d+)", request.headers["Range"])
        start, end = map(int, match.groups())
        assert request.headers["If-Range"] == '"fixed"'
        body = data[start : end + 1]
        headers.update({"Content-Range": f"bytes {start}-{end}/{len(data)}", "Content-Length": str(len(body))})
        status = 206
        if fault == "etag":
            headers["ETag"] = '"changed"'
        elif fault == "range":
            headers["Content-Range"] = f"bytes {start}-{end + 1}/{len(data)}"
        elif fault == "whole":
            status, body = 200, data
        elif fault == "short":
            body = body[:-1]
        return httpx.Response(status, headers=headers, content=body)

    source = TdxDailyRangeSource(tmp_path, client=httpx.Client(transport=httpx.MockTransport(handler)))
    source.budget.interval = 0
    return source, calls, raw


def test_range_reads_only_requested_entries_and_retains_integrity_proof(tmp_path, monkeypatch):
    source, calls, raw = make_source(tmp_path, monkeypatch)
    frame, failed = source.fetch_many(["000001", "300750"], date(2022, 1, 5), date(2022, 1, 5))
    assert not failed and len(frame) == 2
    assert all(r.method == "HEAD" or "Range" in r.headers for r in calls)
    assert frame.attrs["raw_response"][0]["entry_sha256"] == hashlib.sha256(raw).hexdigest()
    assert not source.authoritative_day_universe
    count = len(calls)
    assert len(source.fetch(["000001"], date(2022, 1, 5), date(2022, 1, 5))) == 1
    assert len(calls) == count


def test_restart_reuses_hash_checked_directory_and_entry(tmp_path, monkeypatch):
    source, _, _ = make_source(tmp_path, monkeypatch)
    source.fetch(["000001"], date(2022, 1, 5), date(2022, 1, 5))
    again, calls, _ = make_source(tmp_path, monkeypatch)
    assert len(again.fetch(["000001"], date(2022, 1, 5), date(2022, 1, 5))) == 1
    assert len(calls) == 1


@pytest.mark.parametrize("fault", ["etag", "range", "whole", "short"])
def test_invalid_range_responses_fail_without_cached_success(tmp_path, monkeypatch, fault):
    source, _, _ = make_source(tmp_path, monkeypatch, fault)
    with pytest.raises(ValueError):
        source.fetch(["000001"], date(2022, 1, 5), date(2022, 1, 5))
    assert not list(source.cache.rglob("*.day"))
