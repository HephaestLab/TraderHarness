"""Official TDX unadjusted daily ZIP snapshots for known-universe backfills.

These are provider daily records, never aggregates of our minute inventory.
Snapshot membership cannot prove a historical market universe: missing delisted
securities and omitted suspension days must remain ordinary unresolved gaps.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import time
import zipfile
import zlib
from pathlib import Path, PurePosixPath

import httpx
import numpy as np
import pandas as pd

from traderharness.core.checkpoint import read_state_text
from traderharness.data.governance import ProviderBudget, ProviderCooldownError, atomic_json
from traderharness.data.network import _retry_after

URLS = {market: f"https://www.tdx.com.cn/products/data/data/vipdoc/{market}lday.zip" for market in ("sh", "sz")}
PERSONAL_URL = "https://data.tdx.com.cn/vipdoc/hsjday.zip"
DAY_DTYPE = np.dtype(
    [
        ("date", "<u4"),
        ("open", "<u4"),
        ("high", "<u4"),
        ("low", "<u4"),
        ("close", "<u4"),
        ("amount", "<f4"),
        ("volume", "<u4"),
        ("reserved", "<u4"),
    ]
)
FIELDS = ["stock_code", "date", "open", "high", "low", "close", "volume", "amount"]


def _entry_name(name):
    return PurePosixPath(name.replace("\\", "/")).name.lower()


def _sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def parse_tdx_day(data, code, *, start=None, end=None, allow_partial=False):
    if not data or len(data) % 32:
        raise ValueError("通达信日线 .day 必须由完整 32 字节记录组成")
    records = np.frombuffer(data, dtype=DAY_DTYPE)
    dates = records["date"]
    if np.any(dates[1:] <= dates[:-1]):
        raise ValueError("通达信日线日期重复或未按时间排序")
    # Monthly repair windows must not build/validate the full historical frame
    # 50 times per security. ZIP CRC and record/date uniqueness remain global;
    # requested rows still pass all economic quality checks before egress.
    if start is not None or end is not None:
        lower = int(pd.Timestamp(start).strftime("%Y%m%d")) if start is not None else 0
        upper = int(pd.Timestamp(end).strftime("%Y%m%d")) if end is not None else 99991231
        records = records[(dates >= lower) & (dates <= upper)]
    frame = pd.DataFrame(records)
    frame["date"] = pd.to_datetime(frame.date.astype(str), format="%Y%m%d", errors="coerce")
    if frame.date.isna().any() or frame.date.duplicated().any():
        raise ValueError("通达信日线日期无效或重复")
    for field in ["open", "high", "low", "close"]:
        frame[field] = frame[field].astype("float64") / 100
    frame["amount"] = frame.amount.astype("float64")
    frame["volume"] = frame.volume.astype("int64")
    amount_valid = np.isfinite(frame.amount) & frame.amount.ge(0)
    if not amount_valid.all() and not allow_partial:
        raise ValueError("通达信日线成交额无效")
    prices = frame[["open", "high", "low", "close"]]
    prices_valid = prices.gt(0).all(axis=1) & frame.high.ge(prices.max(axis=1)) & frame.low.le(prices.min(axis=1))
    if not prices_valid.all() and not allow_partial:
        raise ValueError("通达信日线 OHLC 价格关系无效")
    volume, amount = frame.volume, frame.amount
    lower = (frame.low - 0.011).clip(lower=0) * (volume - 100).clip(lower=0)
    upper = (frame.high + 0.011) * (volume + 100)
    turnover_valid = (volume.eq(0) & amount.eq(0)) | (
        volume.gt(0) & amount.gt(0) & amount.ge(lower - 1) & amount.le(upper + 1)
    )
    if not turnover_valid.all() and not allow_partial:
        raise ValueError("通达信日线量额不符合股/元及价格范围，拒绝猜测转换")
    frame["stock_code"] = code
    valid = amount_valid & prices_valid & turnover_valid
    rejected = {str(day.date()): "daily_ohlcva_invalid" for day in frame.loc[~valid, "date"]}
    result = frame.loc[valid, FIELDS].sort_values("date").reset_index(drop=True)
    if rejected:
        result.attrs["rejected_days"] = rejected
    return result


class TdxDailyArchiveSource:
    """One bounded verified personal ZIP, streamed as individual securities.

    `iter_frames` yields `(code, frame, error)` so successful securities can be
    committed before another market download fails. No archive is extracted to
    disk. `fetch_many` is a convenience collector for smaller callers.
    `max_age` bounds metadata reuse; complete cached ZIP SHA256 is checked once
    per source instance. Set `combined_url=None` only for explicit legacy probes.
    """

    supports_day_batch = False
    historical_prefill = True
    full_market_archive = True
    authoritative_day_universe = False
    universe_markets = ("SH", "SZ")
    batch_size = 100

    def __init__(
        self,
        root,
        *,
        client=None,
        max_cache_bytes=1024**3,
        min_free_bytes=2 * 1024**3,
        download_timeout=600,
        checkpoint=lambda: None,
        combined_url=PERSONAL_URL,
        max_age=3600,
    ):
        self.cache = Path(root) / ".daily_shards/tdx_archives"
        self.client = client
        self.max_cache_bytes, self.min_free_bytes = max_cache_bytes, min_free_bytes
        self.download_timeout, self.checkpoint = download_timeout, checkpoint
        if not 0 <= max_age <= 86400:
            raise ValueError("通达信归档元数据缓存时效必须在 0..86400 秒之间")
        self.max_age = max_age
        self.urls = {market: combined_url or url for market, url in URLS.items()}
        self.combined_archive = bool(combined_url)
        self.budget = ProviderBudget("tdx", interval=2)
        self._snapshots = {}
        self.requests = self.downloaded_bytes = 0

    @staticmethod
    def supports_code(code):
        return bool(re.fullmatch(r"(?:00\d|30\d|60\d|68\d)\d{3}", str(code)))

    @property
    def metrics(self):
        return dict(
            requests=self.requests,
            downloaded_bytes=self.downloaded_bytes,
            cached_markets=list(self._snapshots),
            historical_universe_verified=False,
        )

    def _request(self, method, market, **kwargs):
        self.checkpoint()
        if self.client is None:
            self.client = httpx.Client(timeout=httpx.Timeout(30, connect=10), follow_redirects=False)
        self.budget.reserve(scope="daily_archive")
        self.requests += 1
        return self.client.stream(method, self.urls[market], **kwargs)

    def _check_response(self, response):
        if response.status_code in {401, 403, 429}:
            delay = max(300, _retry_after(response) or 0)
            self.budget.defer(delay, scope=None if response.status_code == 429 else "daily_archive")
            raise ProviderCooldownError("tdx", delay)
        response.raise_for_status()

    def _ensure_market(self, market):
        cache_key = "hsjday" if self.combined_archive else f"{market}lday"
        path = self.cache / f"{cache_key}.zip"
        receipt = path.with_suffix(".zip.json")
        previous = self._snapshots.get(cache_key)
        if (
            previous
            and path.exists()
            and previous["stat"] == (path.stat().st_mtime_ns, path.stat().st_size)
            and 0 <= time.time() - previous["checked_at"] < self.max_age
        ):
            return path, previous["proof"]
        self.cache.mkdir(parents=True, exist_ok=True)
        # A recent verified receipt can be reused by a restarted worker without
        # hitting HEAD for every repair window. Hash once per loaded snapshot.
        try:
            proof = json.loads(read_state_text(receipt))
            checked_at = proof.get("checked_at", proof["downloaded_at"])
            if (
                proof["version"] == 1
                and proof["url"] == self.urls[market]
                and 0 <= time.time() - checked_at < self.max_age
                and proof["bytes"] == path.stat().st_size <= self.max_cache_bytes
                and proof["sha256"] == _sha256(path)
            ):
                self._snapshots[cache_key] = dict(
                    proof=proof, stat=(path.stat().st_mtime_ns, path.stat().st_size), checked_at=checked_at
                )
                return path, proof
        except (OSError, ValueError, KeyError, TypeError):
            pass
        with self._request("HEAD", market) as response:
            self._check_response(response)
            size = int(response.headers.get("Content-Length", 0))
            etag, modified = response.headers.get("ETag"), response.headers.get("Last-Modified")
            if not size or not etag or etag.startswith("W/"):
                raise ValueError("通达信整包缺少大小或固定快照 ETag")
        if size > self.max_cache_bytes:
            raise ValueError("通达信日线整包超过缓存大小上限")
        try:
            proof = json.loads(read_state_text(receipt))
            if (
                proof["version"] == 1
                and proof["url"] == self.urls[market]
                and proof["etag"] == etag
                and proof["bytes"] == size == path.stat().st_size
                and proof["sha256"] == _sha256(path)
            ):
                proof["checked_at"] = time.time()
                atomic_json(receipt, proof)
                self._snapshots[cache_key] = dict(
                    proof=proof, stat=(path.stat().st_mtime_ns, size), checked_at=proof["checked_at"]
                )
                return path, proof
        except (OSError, ValueError, KeyError, TypeError):
            pass
        total = sum(p.stat().st_size for p in self.cache.glob("*.zip") if p != path)
        if total + size > self.max_cache_bytes:
            raise ValueError("通达信沪深日线整包总量超过缓存上限")
        if shutil.disk_usage(self.cache).free - size < self.min_free_bytes:
            raise ValueError("磁盘不足：下载通达信日线整包需要保留至少 2 GiB（默认）")
        temporary = path.with_suffix(".zip.download")
        digest, received, deadline = hashlib.sha256(), 0, time.monotonic() + self.download_timeout
        try:
            with self._request("GET", market, headers={"If-Match": etag, "Accept-Encoding": "identity"}) as response:
                self._check_response(response)
                if (
                    response.status_code != 200
                    or response.headers.get("ETag") != etag
                    or response.headers.get("Content-Encoding", "identity") != "identity"
                ):
                    raise ValueError("通达信日线整包快照在下载前发生变化")
                with temporary.open("wb") as output:
                    # Unbuffered chunks prevent a slow drip from postponing the
                    # wall-clock check until an application chunk fills.
                    for chunk in response.iter_bytes():
                        self.checkpoint()
                        if time.monotonic() > deadline:
                            raise TimeoutError("通达信日线整包下载超过时间上限")
                        received += len(chunk)
                        if received > size:
                            raise ValueError("通达信日线整包超出声明大小")
                        output.write(chunk)
                        digest.update(chunk)
            if received != size:
                raise ValueError("通达信日线整包下载不完整")
            with zipfile.ZipFile(temporary) as archive:
                entries = archive.infolist()
                if not any(re.fullmatch(rf"{market}[036]\d{{5}}\.day", _entry_name(i.filename)) for i in entries):
                    raise ValueError("通达信整包没有可用沪深证券日线")
            proof = dict(
                version=1,
                url=self.urls[market],
                etag=etag,
                last_modified=modified,
                bytes=size,
                sha256=digest.hexdigest(),
                downloaded_at=time.time(),
                checked_at=time.time(),
                adjustment="unadjusted",
                volume_unit="shares",
                amount_encoding="IEEE754 float32 CNY",
                historical_universe_verified=False,
                market="SH/SZ" if self.combined_archive else market.upper(),
            )
            temporary.replace(path)
            atomic_json(receipt, proof)
            self.downloaded_bytes += received
            self._snapshots[cache_key] = dict(
                proof=proof, stat=(path.stat().st_mtime_ns, size), checked_at=proof["checked_at"]
            )
            return path, proof
        finally:
            temporary.unlink(missing_ok=True)

    def iter_frames(self, codes, start, end, *, allow_partial=False):
        if start > end:
            raise ValueError("日线请求开始晚于结束")
        codes = list(dict.fromkeys(str(code) for code in codes))
        lock = "daily-archive-" + hashlib.sha256(str(self.cache.resolve()).encode()).hexdigest()[:16]
        with self.budget.session(timeout=120, checkpoint=self.checkpoint, suffix=lock):
            # Deterministic order, one archive open/central-directory parse per
            # market per batch. CRC is checked by ZipFile.read for each entry.
            for market in ("sz", "sh"):
                selected = [
                    code for code in codes if self.supports_code(code) and (code.startswith("6") == (market == "sh"))
                ]
                if not selected:
                    continue
                path, proof = self._ensure_market(market)
                with zipfile.ZipFile(path) as archive:
                    index = {}
                    for entry in archive.infolist():
                        name = _entry_name(entry.filename)
                        if re.fullmatch(rf"{market}\d{{6}}\.day", name):
                            index.setdefault(name[2:8], []).append(entry)
                    for code in selected:
                        self.checkpoint()
                        try:
                            entries = index.get(code, [])
                            if len(entries) != 1:
                                raise ValueError("证券不在当前整包或存在重复文件；不能据此认定历史未上市/退市")
                            entry = entries[0]
                            if entry.file_size > 2_000_000 or entry.flag_bits & 1:
                                raise ValueError("日线证券文件超过大小上限或为加密内容")
                            raw = archive.read(entry)
                            if not raw or len(raw) % 32:
                                raise ValueError("通达信日线 .day 必须由完整 32 字节记录组成")
                            records = np.frombuffer(raw, dtype=DAY_DTYPE)
                            first = pd.Timestamp(str(int(records["date"][0])))
                            last = pd.Timestamp(str(int(records["date"][-1])))
                            frame = parse_tdx_day(raw, code, start=start, end=end, allow_partial=allow_partial)
                            rejected_days = frame.attrs.get("rejected_days", {})
                            frame.attrs.update(
                                source="tdx_daily_archive",
                                raw_response=dict(
                                    url=proof["url"],
                                    etag=proof["etag"],
                                    zip_sha256=proof["sha256"],
                                    entry=entry.filename,
                                    entry_crc32=entry.CRC,
                                    entry_sha256=hashlib.sha256(raw).hexdigest(),
                                    adjustment="unadjusted",
                                    volume_unit="shares",
                                    amount_encoding="IEEE754 float32 CNY",
                                    historical_universe_verified=False,
                                    rejected_days=rejected_days,
                                ),
                                coverage=dict(
                                    kind="current_zip_membership",
                                    oldest_available=str(first.date()),
                                    newest_available=str(last.date()),
                                    historical_universe_verified=False,
                                    rejected_days=rejected_days,
                                ),
                            )
                            yield code, frame, None
                        except InterruptedError:
                            raise
                        except (ValueError, KeyError, OSError, zipfile.BadZipFile, zlib.error) as exc:
                            yield code, pd.DataFrame(columns=FIELDS), str(exc)
            for code in codes:
                if not self.supports_code(code):
                    yield code, pd.DataFrame(columns=FIELDS), "通达信日线整包当前仅验收沪深 A 股"

    def fetch_many(self, codes, start, end):
        frames, failures, proofs = [], [], []
        for code, frame, error in self.iter_frames(codes, start, end):
            if error or frame.empty:
                failures.append(code)
                continue
            proofs.append(frame.attrs["raw_response"])
            frame.attrs = {}
            frames.append(frame)
        result = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=FIELDS)
        result.attrs.update(source="tdx_daily_archive", raw_response=proofs, historical_universe_verified=False)
        return result, failures

    def fetch(self, codes, start, end):
        frame, failed = self.fetch_many(codes, start, end)
        if failed:
            raise ConnectionError(f"通达信日线整包未提供证券/日期: {', '.join(failed)}")
        return frame

    def close(self):
        if self.client is not None:
            self.client.close()
            self.client = None

    def snapshot_proof(self):
        """Verify and expose the current combined snapshot for derived caches."""
        if not self.combined_archive:
            raise ValueError("组合日线缓存需要当前官方个人完整包")
        lock = "daily-archive-" + hashlib.sha256(str(self.cache.resolve()).encode()).hexdigest()[:16]
        with self.budget.session(timeout=120, checkpoint=self.checkpoint, suffix=lock):
            path, proof = self._ensure_market("sz")
            return {**proof, "cache_path": str(path)}
