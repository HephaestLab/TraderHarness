"""Prepared historical market quotes: TDX archive plus independent lifetimes.

Membership and quotes are separate contracts. Absent archive rows are never
forward-filled or classified as suspensions; callers must fetch their evidence.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import time
import uuid
from datetime import date
from datetime import time as daytime
from email.utils import parsedate_to_datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from traderharness.core.calendar import TradingCalendar
from traderharness.core.checkpoint import read_state_text
from traderharness.data.daily_archive import FIELDS, TdxDailyArchiveSource, _sha256
from traderharness.data.governance import ProviderBudget, atomic_json
from traderharness.data.historical_universe import BaostockHistoricalUniverse
from traderharness.data.security_identity import AVIC_CODE_CHANGE_EFFECTIVE, canonical_daily_symbols

CACHE_VERSION = 1
SCHEMA = pa.schema(
    [
        ("stock_code", pa.string()),
        ("date", pa.timestamp("ns")),
        *[(field, pa.float64()) for field in ["open", "high", "low", "close"]],
        ("volume", pa.int64()),
        ("amount", pa.float64()),
    ]
)


def _file_stamp(path):
    stat = Path(path).stat()
    return stat.st_mtime_ns, stat.st_size


class ArchiveDailyMarketSource:
    day_batch_priority = 0
    bulk_only = True
    authoritative_day_universe = True
    universe_markets = ("SH", "SZ")

    def __init__(
        self, root, *, archive=None, universe=None, checkpoint=None, max_cache_bytes=1024**3, min_free_bytes=2 * 1024**3
    ):
        self.cache = Path(root) / ".daily_shards/archive_market"
        self.archive = archive if archive is not None else TdxDailyArchiveSource(root)
        self.universe = universe if universe is not None else BaostockHistoricalUniverse(root)
        self.checkpoint = checkpoint
        self.max_cache_bytes, self.min_free_bytes = max_cache_bytes, min_free_bytes
        self._prepared = None
        self._lifetimes = None
        self._source_stamps = {}
        self._file_stamps = {}
        self._verified_files = set()

    def _check(self):
        if self.checkpoint is not None:
            self.checkpoint()
        else:
            getattr(self.archive, "checkpoint", lambda: None)()

    @property
    def supports_day_batch(self):
        return self._prepared is not None

    @staticmethod
    def supports_code(code):
        return TdxDailyArchiveSource.supports_code(code)

    @property
    def metrics(self):
        return dict(
            prepared=self.supports_day_batch,
            rows=self._prepared["rows"] if self._prepared else 0,
            cache_files=len(self._prepared["files"]) if self._prepared else 0,
        )

    def _space(self, reserve=0):
        used = sum(path.stat().st_size for path in self.cache.rglob("*") if path.is_file())
        if used + reserve > self.max_cache_bytes:
            raise ValueError("历史日线派生缓存超过上限")
        if shutil.disk_usage(self.cache).free - reserve < self.min_free_bytes:
            raise ValueError("磁盘不足：历史日线派生缓存必须保留安全余量")

    @staticmethod
    def _snapshot_day(proof):
        try:
            observed = parsedate_to_datetime(proof["last_modified"]).astimezone(ZoneInfo("Asia/Shanghai"))
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("TDX 快照缺少可验证的最后修改时间") from exc
        calendar = TradingCalendar(strict=True)
        close = daytime(15, 30) if observed.date() >= date(2026, 7, 6) else daytime(15)
        if calendar.is_trading_day(observed.date()) and observed.time() >= close:
            return observed.date()
        return calendar.prev_trading_day(observed.date())

    def _activate(self, manifest, folder, lifetimes, source_paths):
        self._prepared = {**manifest, "folder": str(folder)}
        self._lifetimes = lifetimes.copy(deep=True)
        self._source_stamps = {str(path): _file_stamp(path) for path in source_paths if path}
        self._file_stamps = {name: _file_stamp(folder / name) for name in manifest["files"]}
        self._verified_files = set(manifest["files"])

    def prepare_interval(self, start, end, *, checkpoint=None, progress=lambda **_: None):
        from traderharness.data.catalog import latest_session

        if checkpoint is not None:
            self.checkpoint = checkpoint
        self._check()
        self._prepared = None
        start, end = date.fromisoformat(str(start)), date.fromisoformat(str(end))
        if start > end or end > latest_session():
            raise ValueError("历史日线准备范围无效或尚未收盘")
        if (end.year - start.year) * 12 + end.month - start.month > 120:
            raise ValueError("一次历史归档准备最多 120 个月，请分段处理")
        proof = self.archive.snapshot_proof()
        if end > self._snapshot_day(proof):
            raise ValueError("请求超出已闭市的 TDX 快照范围")
        lifetimes = self.universe.fetch_interval_lifetimes(start, end)
        universe_proof = lifetimes.attrs.get("universe_receipt", {})
        if universe_proof.get("complete") is not True or not universe_proof.get("raw_sha256"):
            raise ValueError("历史成员快照未完整验证")
        signature = dict(
            version=CACHE_VERSION,
            start=str(start),
            end=str(end),
            archive_sha256=proof["sha256"],
            universe_sha256=universe_proof["raw_sha256"],
            identity_policy="avic-300114-302132-v1",
        )
        key = hashlib.sha256(json.dumps(signature, sort_keys=True).encode()).hexdigest()
        source_paths = [proof.get("cache_path"), universe_proof.get("cache_path")]
        source_stamps = {str(path): _file_stamp(path) for path in source_paths if path}
        self.cache.mkdir(parents=True, exist_ok=True)
        pointer = self.cache / f"{key}.json"
        lock = "archive-market-" + hashlib.sha256(str(self.cache.resolve()).encode()).hexdigest()[:16]
        with ProviderBudget("tdx").session(suffix=lock, timeout=120, checkpoint=self._check):
            try:
                saved = json.loads(read_state_text(pointer))
                if saved["signature"] != signature or not saved.get("complete"):
                    raise ValueError("派生缓存签名不一致")
                folder = self.cache / saved["generation"]
                if folder.parent.resolve() != self.cache.resolve() or not folder.name.startswith(key + "-"):
                    raise ValueError("派生缓存路径越界")
                for name, info in saved["files"].items():
                    target = folder / name
                    if target.parent.resolve() != folder.resolve() or target.suffix != ".parquet":
                        raise ValueError("派生缓存文件路径越界")
                    if target.stat().st_size != info["bytes"] or _sha256(target) != info["sha256"]:
                        raise ValueError("派生缓存 SHA 校验失败")
                self._activate(saved, folder, lifetimes, source_paths)
                progress(
                    phase="preparing_history",
                    completed_units=len(lifetimes),
                    total_units=len(lifetimes),
                    detail="已验证并复用历史日线列式缓存",
                )
                return
            except (OSError, ValueError, KeyError, TypeError):
                pass
            generation = key + "-" + uuid.uuid4().hex
            folder = self.cache / generation
            folder.mkdir()
            writers, batch, failures, rejected, entry_proofs = {}, [], {}, {}, {}
            try:
                codes = sorted({"302132" if str(code) == "300114" else str(code) for code in lifetimes.stock_code})
                progress(phase="preparing_history", completed_units=0, total_units=len(codes))
                for completed, (code, frame, error) in enumerate(
                    self.archive.iter_frames(codes, start, end, allow_partial=True), 1
                ):
                    self._check()
                    if completed == 1 or completed % 50 == 0 or completed == len(codes):
                        progress(phase="preparing_history", completed_units=completed, total_units=len(codes))
                    if error:
                        failures[code] = str(error)
                        continue
                    raw_proof = frame.attrs.get("raw_response", {})
                    if raw_proof.get("zip_sha256") != proof["sha256"]:
                        raise ValueError("归档在派生缓存构建期间切换了快照")
                    entry_proofs[code] = raw_proof
                    bad = frame.attrs.get("rejected_days", frame.attrs.get("coverage", {}).get("rejected_days", {}))
                    if bad:
                        rejected[code] = bad
                    if frame.empty:
                        continue
                    frame = canonical_daily_symbols(frame)
                    if not frame.date.between(pd.Timestamp(start), pd.Timestamp(end)).all():
                        raise ValueError("归档返回范围外日线")
                    frame.attrs = {}
                    batch.append(frame[FIELDS])
                    if len(batch) >= 50:
                        self._append(batch, writers, folder)
                        batch = []
                if batch:
                    self._append(batch, writers, folder)
                for writer in writers.values():
                    writer.close()
                writers = {}
                files, rows = {}, 0
                # One month is bounded (~110k rows for current HS coverage),
                # sorted once so later daily predicates skip other row groups.
                for temporary in sorted(folder.glob("*.staging")):
                    self._check()
                    frame = pq.read_table(temporary).to_pandas()
                    if len(frame) > 400000:
                        raise ValueError("历史月分片超过行数上限")
                    frame = canonical_daily_symbols(frame)
                    if frame.duplicated(["stock_code", "date"]).any():
                        raise ValueError("历史月分片含重复证券日")
                    frame = frame.sort_values(["date", "stock_code"])
                    self._space(int(frame.memory_usage(deep=True).sum()))
                    target = temporary.with_suffix(".parquet")
                    pq.write_table(
                        pa.Table.from_pandas(frame, schema=SCHEMA, preserve_index=False),
                        target,
                        compression="zstd",
                        row_group_size=6000,
                    )
                    temporary.unlink()
                    files[target.name] = dict(bytes=target.stat().st_size, sha256=_sha256(target), rows=len(frame))
                    rows += len(frame)
                manifest = dict(
                    signature=signature,
                    complete=True,
                    generation=generation,
                    files=files,
                    rows=rows,
                    archive_proof=proof,
                    universe_proof=universe_proof,
                    source_failures=failures,
                    rejected_days=rejected,
                    entry_proofs=entry_proofs,
                    prepared_at=time.time(),
                )
                self._check()
                if any(_file_stamp(path) != stamp for path, stamp in source_stamps.items()):
                    raise ValueError("外部快照在历史缓存准备期间发生变化")
                self._space(2 * len(json.dumps(manifest, ensure_ascii=False).encode("utf-8")))
                atomic_json(pointer, manifest)
                self._activate(manifest, folder, lifetimes, source_paths)
            except BaseException:
                for writer in writers.values():
                    writer.close()
                # This call created the generation under its fixed cache root;
                # never clean arbitrary manifests, upstream raw, or canonical.
                if folder.parent.resolve() == self.cache.resolve() and folder.name == generation:
                    shutil.rmtree(folder)
                raise

    def _append(self, frames, writers, folder):
        self._check()
        frame = pd.concat(frames, ignore_index=True)
        self._space(int(frame.memory_usage(deep=True).sum()))
        for month, group in frame.groupby(frame.date.dt.strftime("%Y-%m")):
            if month not in writers:
                writers[month] = pq.ParquetWriter(folder / f"{month}.staging", SCHEMA, compression="zstd")
            writers[month].write_table(pa.Table.from_pandas(group, schema=SCHEMA, preserve_index=False))

    def _ready(self, day):
        self._check()
        if self._prepared is None:
            raise ValueError("历史归档尚未准备")
        day = date.fromisoformat(str(day))
        signature = self._prepared["signature"]
        if not date.fromisoformat(signature["start"]) <= day <= date.fromisoformat(signature["end"]):
            raise ValueError("日期超出已准备历史范围")
        for path, stamp in self._source_stamps.items():
            if _file_stamp(path) != stamp:
                raise ValueError("外部数据快照已变化，请重新准备历史范围")
        return day

    def expected_members(self, day):
        day = self._ready(day)
        stamp = pd.Timestamp(day)
        life = self._lifetimes
        active = life[life.ipoDate.le(stamp) & (life.outDate.isna() | life.outDate.ge(stamp))]
        codes = set(active.stock_code.astype(str))
        if stamp < AVIC_CODE_CHANGE_EFFECTIVE:
            if "300114" in codes:
                codes.remove("300114")
                codes.add("302132")
        else:
            # Explicit issuer announcement ends the old trading symbol at the
            # new-code open; ordinary inclusive delisting is a different event.
            codes.discard("300114")
        return codes

    def fetch_day(self, day):
        day = self._ready(day)
        expected = self.expected_members(day)
        name = f"{day:%Y-%m}.parquet"
        folder = Path(self._prepared["folder"])
        if name in self._prepared["files"]:
            path = folder / name
            if _file_stamp(path) != self._file_stamps[name]:
                raise ValueError("历史派生分片已变化，请重新校验 SHA")
            frame = pq.read_table(path, filters=[("date", "==", pd.Timestamp(day))]).to_pandas()
            frame = frame[frame.stock_code.isin(expected)].reset_index(drop=True)
        else:
            frame = pd.DataFrame(columns=FIELDS)
        frame.attrs.update(
            source="tdx_daily_archive",
            raw_response=dict(
                archive=self._prepared["archive_proof"],
                universe=self._prepared["universe_proof"],
                derived_cache_version=CACHE_VERSION,
                signature=self._prepared["signature"],
                files=self._prepared["files"].get(name),
            ),
            coverage=dict(
                expected_members=len(expected),
                missing_members=sorted(expected - set(frame.stock_code)),
                membership_basis="listing_lifetime",
                suspensions_inferred=False,
            ),
        )
        return frame

    def close(self):
        self.archive.close()
