"""Bounded canonical minute validation shared by catalog and backtest gates.

Cached stock-day aggregates bind every input file, scope and quality rule.
Daily anchors are deliberately read again on every call. No canonical data or
gap ledger is changed, and sparse days pass only when their actual bars reconcile.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import uuid
from datetime import date, timedelta
from pathlib import Path

import duckdb
import pyarrow.parquet as pq

from traderharness.data.minute_quality import FIELDS, QUALITY_VERSION
from traderharness.paths import get_home

INTEGRITY_VERSION = 3
SUMMARY_COLUMNS = {"stock_code", "trade_day", "bars", "bad_rows", "sources", "open", "high", "low",
                   "close", "volume", "amount"}


def _change_token(stream, stat):
    if os.name != "nt":
        return stat.st_ctime_ns
    # Python's Windows st_ctime is creation time, not metadata change time.
    # NTFS ChangeTime catches a same-size rewrite followed by restoring mtime,
    # including reordered bar values with byte-identical Parquet statistics.
    # If a filesystem cannot supply it, hash the bytes instead of trusting time.
    import ctypes
    import msvcrt

    class FileBasicInfo(ctypes.Structure):
        _fields_ = [(name, ctypes.c_int64) for name in
                    ("CreationTime", "LastAccessTime", "LastWriteTime", "ChangeTime")] + [
                        ("FileAttributes", ctypes.c_uint32)]

    info = FileBasicInfo()
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    ok = kernel.GetFileInformationByHandleEx(
        ctypes.c_void_p(msvcrt.get_osfhandle(stream.fileno())), 0, ctypes.byref(info), ctypes.sizeof(info),
    )
    if ok and info.ChangeTime:
        return info.ChangeTime
    stream.seek(0)
    return hashlib.file_digest(stream, "sha256").hexdigest()


def _partition_metadata(path):
    """Use actual timestamp statistics, never the directory's advertised year.

    A missing bound is conservatively eligible for every requested month. Null
    timestamps participate in the first batch even if all dated rows are far
    outside the request. The footer digest also catches ordinary rewrites with
    a restored modification time; raw file identity is checked before/after.
    """
    stat = path.stat()
    with path.open("rb") as stream:
        changed = _change_token(stream, stat)
        stream.seek(-8, 2)
        trailer = stream.read(8)
        size = int.from_bytes(trailer[:4], "little")
        if trailer[4:] != b"PAR1" or size > stat.st_size - 8:
            raise ValueError("Invalid minute Parquet footer")
        stream.seek(-8-size, 2)
        footer = hashlib.sha256(stream.read(size)).hexdigest()
    parquet = pq.ParquetFile(path)
    names = parquet.schema.names
    ranges, unknown, nulls = [], False, False
    if "datetime" not in names:
        unknown = True
    else:
        column = names.index("datetime")
        for index in range(parquet.metadata.num_row_groups):
            stats = parquet.metadata.row_group(index).column(column).statistics
            if stats is None:
                unknown = nulls = True
                continue
            nulls |= not stats.has_null_count or stats.null_count > 0
            if not stats.has_min_max:
                unknown = True
                continue
            try:
                ranges.append((stats.min.date(), stats.max.date()))
            except (AttributeError, TypeError, ValueError):
                unknown = True
    signature = [str(path.resolve()), stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns,
                 stat.st_dev, stat.st_ino, changed, footer]
    return dict(path=path, signature=signature, ranges=ranges, unknown=unknown, nulls=nulls,
                columns=set(names))


def _cache_valid(target, scope, required_columns=SUMMARY_COLUMNS):
    try:
        proof = json.loads(target.with_suffix(".json").read_text(encoding="utf-8"))
        with target.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        return (proof == dict(scope=scope, sha256=digest)
                and required_columns.issubset(pq.ParquetFile(target).schema.names))
    except (OSError, ValueError):
        return False


def _month_windows(start, end):
    """Disjoint actual timestamp windows keep a security-day in one batch."""
    while start <= end:
        following = date(start.year + (start.month == 12), start.month % 12 + 1, 1)
        last = min(end, following - timedelta(days=1))
        yield start, last
        start = following


def minute_integrity(root, start, end, codes=None):
    """Check actual bars and daily reconciliation without a whole-market frame."""
    from traderharness.data.minute_coverage import _files, _signature

    root = Path(root)
    start, end = date.fromisoformat(str(start)), date.fromisoformat(str(end))
    paths = _files(root)
    signature = _signature(paths)
    selected = sorted(set(codes or []))
    folder = get_home() / "cache/minute-integrity"
    if not (root / "daily.parquet").is_file() or not paths:
        return dict(invalid_minute_stock_days=0, minute_integrity_examples=[],
                    observed_minute_stock_days=0, minute_integrity_reason_counts={},
                    first_invalid_date=None, last_invalid_date=None, repair_windows=[])
    daily_signature = _partition_metadata(root / "daily.parquet")["signature"]
    windows = list(_month_windows(start, end))
    folder.mkdir(parents=True, exist_ok=True)
    metadata = [_partition_metadata(path) for path in paths]
    cache_hits = cache_rebuilt = 0
    # Bound both raw aggregation and anchor joins to one calendar month. Every
    # batch includes every partition whose actual timestamp bounds overlap.
    # Cross-file duplicates/source mixing still share one stock-day group even
    # when a folder has a misleading year.
    with tempfile.TemporaryDirectory(prefix=".minute-integrity-", dir=folder) as spill:
        with duckdb.connect(config={"threads": 1, "memory_limit": "512MB", "temp_directory": spill,
                                   "preserve_insertion_order": False}) as con:
            con.execute("SET enable_progress_bar=false")
            available = set().union(*(item["columns"] for item in metadata))
            missing = set(FIELDS) - available
            if missing:
                raise ValueError("分钟数据缺少必要字段：" + ", ".join(sorted(missing)))
            origin = "__MINUTE_SOURCE__"
            code_filter = " AND stock_code IN (SELECT unnest(?))" if selected else ""
            query = f"""WITH raw AS (
                SELECT CAST(stock_code AS VARCHAR) AS stock_code, CAST(datetime AS TIMESTAMP_NS) AS datetime,
                    TRY_CAST(open AS DOUBLE) AS open, TRY_CAST(high AS DOUBLE) AS high,
                    TRY_CAST(low AS DOUBLE) AS low, TRY_CAST(close AS DOUBLE) AS close,
                    TRY_CAST(volume AS DOUBLE) AS volume, TRY_CAST(amount AS DOUBLE) AS amount,
                    CASE {origin} WHEN '通达信' THEN 'tdx' WHEN 'BaoStock' THEN 'baostock'
                        WHEN '新浪' THEN 'sina' WHEN '东方财富' THEN 'eastmoney'
                        WHEN 'eastmoney_legacy' THEN 'eastmoney' WHEN 'canonical' THEN 'unknown'
                        ELSE coalesce(nullif({origin},''),'unknown') END AS source
                FROM read_parquet(?, union_by_name=true, hive_partitioning=true)
                WHERE (CAST(datetime AS DATE) BETWEEN ? AND ? OR (? AND datetime IS NULL)) {code_filter}),
            precision AS (SELECT *,
                CASE WHEN source='tdx' THEN 100 ELSE 0 END AS volume_error,
                CASE WHEN source='tdx' THEN greatest(
                    CAST(nextafter(TRY_CAST(amount AS FLOAT),'inf'::FLOAT) AS DOUBLE)-CAST(amount AS FLOAT),
                    CAST(amount AS FLOAT)-CAST(nextafter(TRY_CAST(amount AS FLOAT),'-inf'::FLOAT) AS DOUBLE)
                )+0.001 ELSE greatest(1e-6,abs(amount)*1e-12) END AS amount_error,
                date_part('hour',datetime)*60+date_part('minute',datetime) AS minute
                FROM raw),
            checked AS (SELECT *, coalesce(
                isfinite(open) AND isfinite(high) AND isfinite(low) AND isfinite(close)
                AND isfinite(volume) AND isfinite(amount) AND isfinite(amount_error)
                AND open>0 AND high>0 AND low>0 AND close>0 AND volume>=0 AND amount>=0
                AND high>=greatest(open,close,low) AND low<=least(open,close,high)
                AND datetime=date_trunc('minute',datetime) AND minute%5=0
                AND (minute BETWEEN 575 AND 690 OR minute BETWEEN 785 AND 900)
                AND amount+amount_error >= greatest(0,low-0.011)*greatest(0,volume-volume_error)
                AND amount-amount_error <= (high+0.011)*(volume+volume_error),false) AS valid
                FROM precision)
            SELECT stock_code,CAST(datetime AS DATE) AS trade_day,count(*) AS bars,
                count(*) FILTER(WHERE NOT valid)+count(*)-bit_count(bit_or(
                    CASE WHEN datetime=date_trunc('minute',datetime) AND minute%5=0
                        AND (minute BETWEEN 575 AND 690 OR minute BETWEEN 785 AND 900)
                    THEN 1::UBIGINT << CASE WHEN minute<=690 THEN ((minute-575)/5)::INTEGER
                        ELSE 24+((minute-785)/5)::INTEGER END ELSE 0::UBIGINT END)) AS bad_rows,
                CASE WHEN min(source)=max(source) THEN 1 ELSE 2 END AS sources,
                arg_min(open,datetime) AS open,max(high) AS high,
                min(low) AS low,arg_max(close,datetime) AS close,sum(volume) AS volume,sum(amount) AS amount
            FROM checked GROUP BY 1,2"""

            targets = []
            for index, (first, last) in enumerate(windows):
                relevant = [item for item in metadata if item["unknown"]
                            or (index == 0 and item["nulls"])
                            or any(lo <= last and hi >= first for lo, hi in item["ranges"])]
                scope = [INTEGRITY_VERSION, QUALITY_VERSION,
                         [item["signature"] for item in relevant], str(first), str(last), selected, index == 0]
                digest = hashlib.sha256(json.dumps(scope).encode()).hexdigest()
                target = folder / f"{digest}.parquet"
                targets.append(target)
                if _cache_valid(target, scope):
                    cache_hits += 1
                    continue
                cache_rebuilt += 1
                temporary = folder / f".{digest}-{uuid.uuid4().hex}.parquet"
                try:
                    # For a proven empty window retain a schema-bearing input;
                    # predicates still exclude all its rows. Unknown/null
                    # statistics are never classified as an empty window.
                    inputs = [str(item["path"]) for item in relevant] or [str(paths[0])]
                    input_columns = set().union(*(item["columns"] for item in relevant or metadata[:1]))
                    source = "CAST(data_source AS VARCHAR)" if "data_source" in input_columns else "'unknown'"
                    reader = con.execute(query.replace(origin, source), [inputs, first, last, index == 0]
                                         + ([selected] if selected else [])).to_arrow_reader(65536)
                    with pq.ParquetWriter(temporary, reader.schema, compression="zstd") as writer:
                        for batch in reader:
                            writer.write_batch(batch)
                    if signature != _signature(_files(root)):
                        raise ValueError("Minute partitions changed during integrity validation")
                    with temporary.open("rb") as stream:
                        content_digest = hashlib.file_digest(stream, "sha256").hexdigest()
                    os.replace(temporary, target)
                    from traderharness.data.governance import atomic_json
                    atomic_json(target.with_suffix(".json"), dict(scope=scope, sha256=content_digest))
                finally:
                    temporary.unlink(missing_ok=True)
            daily_columns = set(pq.ParquetFile(root / "daily.parquet").schema.names)
            amount_check = " OR NOT coalesce(abs(m.amount-d.amount)<=1+abs(d.amount)*0.005,false)" \
                if "amount" in daily_columns else ""
            price_check = " OR ".join(
                f"NOT coalesce(abs(m.{field}-d.{field})<=0.011,false)" for field in ("open", "high", "low", "close")
            )
            code_filter = " AND CAST(stock_code AS VARCHAR) IN (SELECT unnest(?))" if selected else ""
            query = f"""CREATE OR REPLACE TEMP TABLE invalid AS WITH expected AS (
                SELECT *,CAST(date AS DATE) AS trade_day FROM read_parquet(?)
                WHERE CAST(date AS DATE) BETWEEN ? AND ? AND volume>0 {code_filter})
                SELECT DISTINCT m.stock_code,m.trade_day,
                    CASE WHEN m.bad_rows>0 THEN 'invalid_bar_or_timestamp'
                        WHEN m.sources<>1 THEN 'mixed_sources'
                        WHEN d.stock_code IS NULL THEN 'missing_trading_daily_anchor'
                        ELSE 'daily_reconciliation_failed' END AS reason
                FROM read_parquet(?) m LEFT JOIN expected d
                    ON m.stock_code=CAST(d.stock_code AS VARCHAR) AND m.trade_day=d.trade_day
                WHERE (m.trade_day BETWEEN ? AND ? OR (? AND m.trade_day IS NULL)) AND (
                    m.bad_rows>0 OR m.sources<>1 OR d.stock_code IS NULL OR {price_check}
                    OR NOT coalesce(abs(m.volume-d.volume)<=100+abs(d.volume)*0.001,false) {amount_check})"""
            count, examples, repairs, reason_counts = 0, [], [], {}
            observed_days = sum(pq.ParquetFile(target).metadata.num_rows for target in targets)
            for index, ((first, last), target) in enumerate(zip(windows, targets, strict=True)):
                con.execute(query, [str(root / "daily.parquet"), first, last]
                            + ([selected] if selected else []) + [str(target), first, last, index == 0])
                count += con.execute("SELECT count(DISTINCT (stock_code,trade_day)) FROM invalid").fetchone()[0]
                for reason, total in con.execute("SELECT reason,count(*) FROM invalid GROUP BY reason").fetchall():
                    reason_counts[reason] = reason_counts.get(reason, 0) + total
                if len(examples) < 20:
                    examples.extend(dict(stock_code=code, date=str(day), reason=reason)
                                    for code, day, reason in con.execute(
                        "SELECT * FROM invalid ORDER BY trade_day,stock_code,reason LIMIT ?", [20-len(examples)]
                    ).fetchall())
                lower, upper, days, stocks = con.execute("""SELECT min(trade_day),max(trade_day),
                    count(DISTINCT (stock_code,trade_day)),count(DISTINCT stock_code)
                    FROM invalid WHERE trade_day IS NOT NULL""").fetchone()
                if lower is not None:
                    repairs.append(dict(start_date=str(lower), end_date=str(upper),
                                        invalid_minute_stock_days=days, invalid_minute_stock_count=stocks))
            if signature != _signature(_files(root)):
                raise ValueError("分钟文件正在更新，请重新检查完整性")
            if ([item["signature"] for item in metadata]
                    != [_partition_metadata(path)["signature"] for path in _files(root)]):
                raise ValueError("分钟内容在完整性检查期间发生变化，请重试")
            if daily_signature != _partition_metadata(root / "daily.parquet")["signature"]:
                raise ValueError("日线锚点正在更新，请重新检查分钟完整性")
    return dict(integrity_cache=dict(reused_months=cache_hits, rebuilt_months=cache_rebuilt),
                observed_minute_stock_days=observed_days, minute_integrity_reason_counts=reason_counts,
                invalid_minute_stock_days=count, minute_integrity_examples=examples,
                first_invalid_date=repairs[0]["start_date"] if repairs else None,
                last_invalid_date=repairs[-1]["end_date"] if repairs else None, repair_windows=repairs)
