"""Pinned public minute snapshots: auditable raw cache, never canonical writes.

The archive publisher declares Apache-2.0 data, unadjusted CNY prices, shares,
CNY turnover and UTC+8 timestamps. Underlying providers are not disclosed; this
adapter identifies the dataset revision rather than claiming an exchange feed.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import time
from datetime import timedelta
from pathlib import Path

import httpx
import numpy as np
import pandas as pd
import pyarrow.parquet as pq

from traderharness.core.checkpoint import read_state_text
from traderharness.data.governance import ProviderBudget, atomic_json
from traderharness.data.minute_quality import validate_bar_economics

ARCHIVE_REPO = "neigezhu/china-a-share-1min-ohlcv"
ARCHIVE_REVISION = "ba589a11534825044fe5a6b84838f50ba8d8d188"
SOURCE = "hf_ashare_1m"
RAW_FIELDS = ["symbol", "exchange", "timestamp", "open", "high", "low", "close", "volume", "turnover"]
FIELDS = ["stock_code", "datetime", "open", "high", "low", "close", "volume", "amount"]
SESSION_MINUTES = {570, *range(571, 691), *range(781, 901)}


def normalize_archive_days(raw, code, exchange, start, end):
    """Keep entire complete, internally consistent days, reject bad days whole.

    This snapshot carries a separate 09:30 opening observation plus all 240
    regular minute-end labels. Never drop duplicates, pad missing minutes,
    infer unknown quantity units, or hide an invalid 1m observation in a 5m sum.
    Daily reconciliation remains the consuming pipeline's independent check.
    """
    if set(RAW_FIELDS) - set(raw):
        raise ValueError("公开分钟归档缺少必要字段")
    work = (
        raw[RAW_FIELDS].rename(columns={"symbol": "stock_code", "timestamp": "datetime", "turnover": "amount"}).copy()
    )
    work["datetime"] = pd.to_datetime(work.datetime, errors="coerce")
    if work.datetime.isna().any() or work.datetime.dt.tz is not None:
        raise ValueError("归档时间不符合无时区 UTC+8 合同")
    work = work[work.datetime.dt.date.between(start, end)]
    accepted, rejected = [], {}
    for day, frame in work.groupby(work.datetime.dt.date, sort=True):
        try:
            if not frame.stock_code.astype(str).eq(code).all() or not frame.exchange.eq(exchange).all():
                raise ValueError("证券或交易所不匹配")
            if frame.datetime.duplicated().any():
                raise ValueError("分钟时间重复，不能静默去重")
            minute = frame.datetime.dt.hour * 60 + frame.datetime.dt.minute
            if (
                set(minute) != SESSION_MINUTES
                or len(frame) != 241
                or not frame.datetime.eq(frame.datetime.dt.floor("min")).all()
            ):
                raise ValueError("交易日分钟不完整或时段异常；要求独立 09:30 竞价及 240 个分钟窗口")
            for column in FIELDS[2:]:
                frame[column] = pd.to_numeric(frame[column], errors="coerce")
                if not np.isfinite(frame[column]).all() or (frame[column] < 0).any():
                    raise ValueError(f"分钟 {column} 非有限数或负值")
            if (frame[["open", "high", "low", "close"]] <= 0).any().any():
                raise ValueError("分钟价格必须为正")
            if (frame.high < frame[["open", "low", "close"]].max(axis=1)).any() or (
                frame.low > frame[["open", "high", "close"]].min(axis=1)
            ).any():
                raise ValueError("分钟 OHLC 顺序不合法")
            if not frame.volume.eq(frame.volume.round()).all():
                raise ValueError("归档成交量不是整数股")
            validate_bar_economics(frame, source=SOURCE)
            frame = frame[FIELDS].sort_values("datetime").reset_index(drop=True)
            frame["volume"] = frame.volume.astype("int64")
            accepted.append(frame)
        except ValueError as exc:
            rejected[str(day)] = str(exc)
    return (pd.concat(accepted, ignore_index=True) if accepted else pd.DataFrame(columns=FIELDS)), rejected


def aggregate_archive_minutes(minutes):
    """Aggregate accepted minute days, including 09:30 in the opening bucket."""
    if minutes.empty:
        return pd.DataFrame(columns=FIELDS)
    frame = minutes.sort_values(["stock_code", "datetime"]).copy()
    minute = frame.datetime.dt.hour * 60 + frame.datetime.dt.minute
    end = ((minute + 4) // 5 * 5).mask(minute.eq(570), 575)
    frame["bucket"] = frame.datetime.dt.normalize() + pd.to_timedelta(end, unit="m")
    return (
        frame.groupby(["stock_code", "bucket"], as_index=False)
        .agg(
            open=("open", "first"),
            high=("high", "max"),
            low=("low", "min"),
            close=("close", "last"),
            volume=("volume", "sum"),
            amount=("amount", "sum"),
        )
        .rename(columns={"bucket": "datetime"})[FIELDS]
    )


class ArchiveMinuteSource:
    """Optional historical lane with one cached immutable Parquet per security.

    ``fetch`` returns five-minute observations for the ordinary quality gate;
    ``fetch_minutes`` returns full, validated one-minute days for an explicit
    archival caller. Neither method writes a canonical dataset or clears gaps.
    """

    quality_source = SOURCE

    def __init__(
        self,
        root,
        *,
        revision=ARCHIVE_REVISION,
        client=None,
        max_file_bytes=64_000_000,
        max_cache_bytes=2 * 1024**3,
        min_free_bytes=2 * 1024**3,
        checkpoint=lambda: None,
    ):
        if not re.fullmatch(r"[0-9a-f]{40}", revision):
            raise ValueError("公开归档必须固定不可变 commit SHA，不能使用 main/latest")
        self.revision = revision
        self.cache = Path(root) / ".public_minute_archive" / revision
        self.client = client
        self.max_file_bytes = max_file_bytes
        self.max_cache_bytes = max_cache_bytes
        self.min_free_bytes = min_free_bytes
        self.checkpoint = checkpoint
        self.budget = ProviderBudget("huggingface", interval=1)
        self._catalog = None
        self.requests, self.downloaded_bytes = 0, 0

    @property
    def metrics(self):
        return {"requests": self.requests, "downloaded_bytes": self.downloaded_bytes, "revision": self.revision}

    def _receipt(self, path):
        """Only files inside this fixed revision with matching receipts are owned."""
        try:
            if path.is_symlink() or not path.resolve().is_relative_to(self.cache.resolve()):
                return None
            manifest = path.with_suffix(path.suffix + ".json")
            if manifest.is_symlink():
                return None
            info = json.loads(read_state_text(manifest))
            if (
                info.get("revision") == self.revision
                and info.get("file") == path.relative_to(self.cache).as_posix()
                and path.stat().st_size == info["bytes"]
                and hashlib.sha256(path.read_bytes()).hexdigest() == info["sha256"]
            ):
                return info
        except (OSError, ValueError, KeyError, TypeError):
            pass
        return None

    def _ensure_capacity(self, required, protected):
        """Bound raw Parquet cache; never evict unverified or canonical files.

        Caller holds the cache lease throughout eviction, download and reading.
        Disk accounting reserves the new temporary download while an old target
        (if any) still exists. Unknown files count against the cap but are kept.
        """
        self.cache.mkdir(parents=True, exist_ok=True)
        if required > self.max_cache_bytes:
            raise ValueError("公开分钟归档文件超出缓存容量上限")
        files = list(self.cache.glob("data/stock_1m/*/*.parquet"))
        total = sum(p.stat().st_size for p in files)
        existing = protected.stat().st_size if protected.exists() else 0
        # Receipt mtimes move on every successful read. Do not hash the entire
        # multi-GB cache just to discover that there is already enough space.
        candidates = sorted(
            (p for p in files if p != protected and p.with_suffix(p.suffix + ".json").exists()),
            key=lambda p: p.with_suffix(p.suffix + ".json").stat().st_mtime,
        )
        while (
            total - existing + required > self.max_cache_bytes
            or shutil.disk_usage(self.cache).free - required < self.min_free_bytes
        ):
            if not candidates:
                if shutil.disk_usage(self.cache).free - required < self.min_free_bytes:
                    raise ValueError("磁盘剩余空间不足：公开分钟归档下载须保留至少 2 GiB（默认）可用空间")
                raise ValueError("公开分钟归档缓存容量不足，未验证文件不能自动清理")
            path = candidates.pop(0)
            info = self._receipt(path)
            if info is None:
                continue
            # _receipt validated resolved ownership and bytes while this lease is held.
            path.unlink()
            path.with_suffix(path.suffix + ".json").unlink()
            total -= info["bytes"]

    def _file(self, relative, max_bytes, *, reader=None):
        path = self.cache / relative
        if not path.resolve().is_relative_to(self.cache.resolve()):
            raise ValueError("公开分钟归档路径超出缓存目录")
        manifest = path.with_suffix(path.suffix + ".json")
        with self.budget.session(
            timeout=120,
            checkpoint=self.checkpoint,
            suffix="archive-" + hashlib.sha256(str(self.cache.resolve()).encode()).hexdigest()[:16],
        ):
            self.checkpoint()
            info = self._receipt(path)
            if info is not None:
                info["last_access"] = time.time()
                atomic_json(manifest, info)
                return (reader(path) if reader else path), info
            self.cache.mkdir(parents=True, exist_ok=True)
            if shutil.disk_usage(self.cache).free < self.min_free_bytes:
                raise ValueError("磁盘剩余空间不足，暂不下载公开分钟归档")
            if self.client is None:
                self.client = httpx.Client(timeout=httpx.Timeout(60, connect=15), follow_redirects=True)
            self.budget.reserve()
            self.requests += 1
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_suffix(path.suffix + ".download")
            url = f"https://huggingface.co/datasets/{ARCHIVE_REPO}/resolve/{self.revision}/{relative}"
            digest, size = hashlib.sha256(), 0
            try:
                with self.client.stream("GET", url, follow_redirects=True) as response:
                    if response.status_code in {403, 429}:
                        self.budget.defer(300)
                    response.raise_for_status()
                    declared = response.headers.get("content-length")
                    if declared and int(declared) > max_bytes:
                        raise ValueError("公开分钟归档文件超过配置大小上限")
                    self._ensure_capacity(int(declared) if declared else max_bytes, path)
                    with temporary.open("wb") as output:
                        for chunk in response.iter_bytes():
                            self.checkpoint()
                            size += len(chunk)
                            if size > max_bytes:
                                raise ValueError("公开分钟归档文件超过配置大小上限")
                            output.write(chunk)
                            digest.update(chunk)
                    if declared and size != int(declared):
                        raise ValueError("公开分钟归档下载长度不完整")
                info = dict(
                    dataset=ARCHIVE_REPO,
                    revision=self.revision,
                    file=relative,
                    bytes=size,
                    sha256=digest.hexdigest(),
                    data_license="Apache-2.0 (publisher declaration)",
                    upstream_providers="undisclosed",
                    adjustment="unadjusted",
                    volume_unit="shares",
                    amount_unit="CNY",
                    timezone="UTC+8",
                    last_access=time.time(),
                )
                temporary.replace(path)
                atomic_json(manifest, info)
                self.downloaded_bytes += size
                return (reader(path) if reader else path), info
            finally:
                temporary.unlink(missing_ok=True)

    def catalog(self):
        if self._catalog is None:
            table, _ = self._file(
                "metadata/coverage_by_instrument.csv",
                5_000_000,
                reader=lambda path: pd.read_csv(path, dtype={"symbol": "str"}),
            )
            required = {"symbol", "exchange", "file", "records", "first_timestamp", "last_timestamp"}
            if required - set(table) or table.symbol.duplicated().any():
                raise ValueError("公开分钟归档范围清单无效")
            self._catalog = {str(row.symbol): row for row in table.itertuples()}
        return self._catalog

    def fetch_minutes(self, codes, start, end):
        if len(codes) != 1 or not re.fullmatch(r"\d{6}", str(codes[0])):
            raise ValueError("公开分钟归档每次需要一个六位证券代码")
        if start > end:
            raise ValueError("请求开始日期晚于结束日期")
        code = str(codes[0])
        entry = self.catalog().get(code)
        coverage = dict(
            kind="pinned_public_archive", status="range_unavailable", oldest_available=None, newest_available=None
        )
        proof = dict(dataset=ARCHIVE_REPO, revision=self.revision, upstream_providers="undisclosed")
        frame = pd.DataFrame(columns=FIELDS)
        if entry is not None:
            first, last = pd.Timestamp(entry.first_timestamp), pd.Timestamp(entry.last_timestamp)
            coverage.update(
                oldest_available=str(first.date()),
                newest_available=str(last.date()),
                rows_in_archive=int(entry.records),
            )
            if first.date() <= end and last.date() >= start:
                if entry.exchange not in {"SH", "SZ", "BJ"}:
                    raise ValueError("公开分钟归档交易所无效")
                relative = f"data/stock_1m/{entry.exchange}/{code}.parquet"
                if entry.file != relative:
                    raise ValueError("公开分钟归档清单文件路径与证券不符")

                def read_window(path):
                    schema = pq.read_schema(path)
                    if (schema.metadata or {}).get(b"dataset_schema_version", b"1") != b"1":
                        raise ValueError("未知公开分钟归档 schema 版本")
                    return pd.read_parquet(
                        path,
                        filters=[
                            ("timestamp", ">=", pd.Timestamp(start)),
                            ("timestamp", "<", pd.Timestamp(end + timedelta(days=1))),
                        ],
                    )

                raw, proof = self._file(relative, self.max_file_bytes, reader=read_window)
                frame, rejected = normalize_archive_days(raw, code, entry.exchange, start, end)
                coverage.update(
                    status="available" if not frame.empty else "quality_failed" if rejected else "range_unavailable",
                    rejected_days=rejected,
                )
        frame.attrs.update(source=SOURCE, coverage=coverage, raw_response=proof)
        return frame

    def fetch(self, codes, start, end):
        minutes = self.fetch_minutes(codes, start, end)
        frame = aggregate_archive_minutes(minutes)
        frame.attrs.update(minutes.attrs)
        return frame

    def close(self):
        if self.client is not None:
            self.client.close()
            self.client = None
