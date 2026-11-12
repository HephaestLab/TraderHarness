"""Optional, serial HTTP Range reader of the official personal TDX daily ZIP.

This reads whole requested security files, not concurrent transfer segments. A
strong ETag pins the directory and each member to one snapshot. Missing members
are not evidence about historical listing/market membership.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import struct
import time
import zlib
from pathlib import Path

import httpx
import pandas as pd

from traderharness.core.checkpoint import read_state_text
from traderharness.data.daily_archive import FIELDS, PERSONAL_URL, TdxDailyArchiveSource, _entry_name, parse_tdx_day
from traderharness.data.governance import atomic_json

MAX_MEMBER_BYTES = 2_000_000


def _directory_entries(raw, count, directory_offset):
    entries, position = [], 0
    while position < len(raw):
        if position + 46 > len(raw):
            raise ValueError("通达信 ZIP 中央目录截断")
        record = struct.unpack_from("<4s6H3I5H2I", raw, position)
        if record[0] != b"PK\x01\x02" or record[13] != 0:
            raise ValueError("通达信 ZIP 中央目录格式不支持")
        length = 46 + record[10] + record[11] + record[12]
        if position + length > len(raw):
            raise ValueError("通达信 ZIP 中央目录文件名截断")
        name = raw[position + 46 : position + 46 + record[10]].decode("utf-8" if record[3] & 2048 else "gbk")
        entries.append(
            dict(
                name=name,
                flags=record[3],
                method=record[4],
                crc32=record[7],
                compressed=record[8],
                uncompressed=record[9],
                offset=record[16],
            )
        )
        position += length
    if len(entries) != count or len({e["offset"] for e in entries}) != len(entries):
        raise ValueError("通达信 ZIP 中央目录计数/偏移重复")
    ordered = sorted(entries, key=lambda e: e["offset"])
    for index, entry in enumerate(ordered):
        entry["end"] = (ordered[index + 1]["offset"] if index + 1 < len(ordered) else directory_offset) - 1
        if not 0 <= entry["offset"] <= entry["end"] < directory_offset:
            raise ValueError("通达信 ZIP 文件偏移越界")
    return entries


class TdxDailyRangeSource(TdxDailyArchiveSource):
    """Known-security history fallback; deliberately not a universe authority."""

    historical_prefill = False

    def __init__(self, root, *, url=PERSONAL_URL, **kwargs):
        super().__init__(root, **kwargs)
        self.cache = Path(root) / ".daily_shards/tdx_daily_ranges"
        self.url = url
        self._snapshot = None

    def _request(self, method, market=None, **kwargs):
        self.checkpoint()
        if self.client is None:
            self.client = httpx.Client(timeout=httpx.Timeout(30, connect=10), follow_redirects=False)
        self.budget.reserve(scope="daily_archive")
        self.requests += 1
        return self.client.stream(method, self.url, **kwargs)

    def _range(self, first, last, snapshot):
        expected = last - first + 1
        if not 0 < expected <= 4 * 1024**2 or not 0 <= first <= last < snapshot["bytes"]:
            raise ValueError("通达信 ZIP Range 超过单次读取范围")
        deadline = time.monotonic() + self.download_timeout
        with self.budget.session(timeout=120, checkpoint=self.checkpoint):
            with self._request(
                "GET",
                headers={"Range": f"bytes={first}-{last}", "If-Range": snapshot["etag"], "Accept-Encoding": "identity"},
            ) as response:
                self._check_response(response)
                if (
                    response.status_code != 206
                    or response.headers.get("ETag") != snapshot["etag"]
                    or response.headers.get("Content-Range") != f"bytes {first}-{last}/{snapshot['bytes']}"
                    or response.headers.get("Content-Encoding", "identity") != "identity"
                ):
                    raise ValueError("通达信 ZIP 快照变更或服务器未返回精确 Range")
                raw = bytearray()
                for chunk in response.iter_bytes():
                    self.checkpoint()
                    if time.monotonic() > deadline:
                        raise TimeoutError("通达信 ZIP Range 超过时间上限")
                    raw.extend(chunk)
                    if len(raw) > expected:
                        raise ValueError("通达信 ZIP Range 响应超出范围")
                if len(raw) != expected:
                    raise ValueError("通达信 ZIP Range 响应截断")
        self.downloaded_bytes += len(raw)
        return bytes(raw)

    def _ensure_directory(self):
        if self._snapshot:
            return self._snapshot
        self.cache.mkdir(parents=True, exist_ok=True)
        with self.budget.session(timeout=120, checkpoint=self.checkpoint):
            with self._request("HEAD") as response:
                self._check_response(response)
                size, etag = int(response.headers.get("Content-Length", 0)), response.headers.get("ETag")
                if not 22 <= size < 2**32 or not etag or etag.startswith("W/"):
                    raise ValueError("通达信 ZIP 缺少固定快照 ETag/有效大小，或为不支持的 ZIP64")
                proof = dict(url=self.url, etag=etag, bytes=size, last_modified=response.headers.get("Last-Modified"))
        revision = hashlib.sha256((self.url + etag).encode()).hexdigest()[:24]
        folder = self.cache / revision
        folder.mkdir(exist_ok=True)
        receipt, directory = folder / "directory.json", folder / "directory.bin"
        try:
            saved = json.loads(read_state_text(receipt))
            raw = directory.read_bytes()
            if (
                saved["url"] != self.url
                or saved["etag"] != etag
                or saved["bytes"] != size
                or saved["directory_sha256"] != hashlib.sha256(raw).hexdigest()
            ):
                raise ValueError("缓存快照不匹配")
            entries = _directory_entries(raw, saved["count"], saved["directory_offset"])
            proof = saved
        except (OSError, ValueError, KeyError, TypeError):
            start = max(0, size - 65557)
            tail = self._range(start, size - 1, proof)
            offset = tail.rfind(b"PK\x05\x06")
            if offset < 0 or offset + 22 > len(tail):
                raise ValueError("通达信 ZIP 缺少结束目录")
            end = struct.unpack_from("<4s4H2IH", tail, offset)
            if (
                end[1]
                or end[2]
                or end[3] != end[4]
                or end[4] == 65535
                or offset + 22 + end[7] != len(tail)
                or end[6] + end[5] != start + offset
            ):
                raise ValueError("通达信 ZIP 多卷/ZIP64/目录不完整")
            if end[5] <= 0 or end[5] > 4 * 1024**2:
                raise ValueError("通达信 ZIP 中央目录超过上限")
            raw = (
                tail[end[6] - start : end[6] - start + end[5]]
                if end[6] >= start
                else self._range(end[6], end[6] + end[5] - 1, proof)
            )
            entries = _directory_entries(raw, end[4], end[6])
            proof.update(directory_sha256=hashlib.sha256(raw).hexdigest(), count=end[4], directory_offset=end[6])
            self._space(len(raw))
            temporary = directory.with_suffix(".download")
            temporary.write_bytes(raw)
            temporary.replace(directory)
            atomic_json(receipt, proof)
        index = {}
        for entry in entries:
            name = _entry_name(entry["name"])
            if re.fullmatch(r"(?:sz[03]|sh6)\d{5}\.day", name):
                index.setdefault(name[2:8], []).append(entry)
        self._snapshot = dict(proof=proof, index=index, folder=folder)
        return self._snapshot

    def _space(self, amount):
        used = sum(path.stat().st_size for path in self.cache.rglob("*") if path.is_file())
        if used + amount > self.max_cache_bytes:
            raise ValueError("通达信按需日线缓存达到上限，请先管理本源缓存")
        if shutil.disk_usage(self.cache).free - amount < self.min_free_bytes:
            raise ValueError("磁盘不足：通达信日线缓存需要保留至少 2 GiB（默认）")

    def _member(self, entry, snapshot, code):
        path = snapshot["folder"] / f"{code}.day"
        receipt = path.with_suffix(".json")
        try:
            proof = json.loads(read_state_text(receipt))
            raw = path.read_bytes()
            if (
                len(raw) != entry["uncompressed"]
                or zlib.crc32(raw) != entry["crc32"]
                or proof["entry_sha256"] != hashlib.sha256(raw).hexdigest()
                or proof["etag"] != snapshot["proof"]["etag"]
            ):
                raise ValueError("缓存校验失败")
            return raw, proof
        except (OSError, ValueError, KeyError, TypeError):
            pass
        if (
            entry["flags"] & 1
            or entry["method"] not in (0, 8)
            or not 0 < entry["uncompressed"] <= MAX_MEMBER_BYTES
            or entry["end"] - entry["offset"] + 1 > MAX_MEMBER_BYTES
        ):
            raise ValueError("通达信 ZIP 证券文件过大/为空/加密/压缩格式不支持")
        self._space(entry["uncompressed"] + 2048)
        chunk = self._range(entry["offset"], entry["end"], snapshot["proof"])
        if len(chunk) < 30:
            raise ValueError("通达信 ZIP 证券文件头截断")
        header = struct.unpack_from("<4s5H3I2H", chunk)
        payload = 30 + header[9] + header[10]
        if (
            header[0] != b"PK\x03\x04"
            or header[2] != entry["flags"]
            or header[3] != entry["method"]
            or payload + entry["compressed"] > len(chunk)
        ):
            raise ValueError("通达信 ZIP 本地头和中央目录不一致")
        name = chunk[30 : 30 + header[9]].decode("utf-8" if header[2] & 2048 else "gbk")
        if name != entry["name"]:
            raise ValueError("通达信 ZIP 本地文件名不一致")
        packed = chunk[payload : payload + entry["compressed"]]
        if entry["method"] == 8:
            inflater = zlib.decompressobj(-15)
            raw = inflater.decompress(packed, entry["uncompressed"] + 1)
            if not inflater.eof or inflater.unused_data or inflater.unconsumed_tail:
                raise ValueError("通达信 ZIP 压缩内容不完整/超限")
        else:
            raw = packed
        if len(raw) != entry["uncompressed"] or zlib.crc32(raw) != entry["crc32"]:
            raise ValueError("通达信 ZIP 证券文件 CRC/大小校验失败")
        parse_tdx_day(raw, code)
        proof = dict(
            **snapshot["proof"],
            entry=entry["name"],
            entry_crc32=entry["crc32"],
            entry_sha256=hashlib.sha256(raw).hexdigest(),
            retrieval="serial_http_range",
            adjustment="unadjusted",
            volume_unit="shares",
            amount_encoding="IEEE754 float32 CNY",
            historical_universe_verified=False,
        )
        temporary = path.with_suffix(".download")
        temporary.write_bytes(raw)
        temporary.replace(path)
        atomic_json(receipt, proof)
        return raw, proof

    def iter_frames(self, codes, start, end):
        if start > end:
            raise ValueError("日线请求开始晚于结束")
        lock = "daily-ranges-" + hashlib.sha256(str(self.cache.resolve()).encode()).hexdigest()[:16]
        with self.budget.session(timeout=120, checkpoint=self.checkpoint, suffix=lock):
            snapshot = self._ensure_directory()
            for code in dict.fromkeys(map(str, codes)):
                self.checkpoint()
                try:
                    if not self.supports_code(code):
                        raise ValueError("通达信按需日线当前仅验收沪深 A 股")
                    entries = snapshot["index"].get(code, [])
                    if len(entries) != 1:
                        raise ValueError("当前 ZIP 证券不在目录/重复，不能认定历史退市或未上市")
                    raw, proof = self._member(entries[0], snapshot, code)
                    frame = parse_tdx_day(raw, code)
                    first, last = frame.date.min(), frame.date.max()
                    frame = frame[frame.date.between(pd.Timestamp(start), pd.Timestamp(end))].copy()
                    frame.attrs.update(
                        source="tdx_daily_archive",
                        raw_response=proof,
                        coverage=dict(
                            oldest_available=str(first.date()),
                            newest_available=str(last.date()),
                            historical_universe_verified=False,
                        ),
                    )
                    yield code, frame, None
                except InterruptedError:
                    raise
                except (ValueError, OSError, KeyError, zlib.error) as exc:
                    yield code, pd.DataFrame(columns=FIELDS), str(exc)
