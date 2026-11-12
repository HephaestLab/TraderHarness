"""Cached security-day presence, independent of provider quality-gap ledgers.

Only narrow minute columns are scanned. Each partition has a content-location
signature; daily anchors are always read afresh. The cache is outside canonical
data and never certifies bar economics or invents missing trade minutes.
"""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from datetime import date
from pathlib import Path

import duckdb

from traderharness.paths import get_home

INDEX_VERSION = 3
INDEX_COLUMNS = {"stock_code", "trade_day", "bars", "invalid_slot_rows", "slot_mask"}


def _files(root):
    folder = Path(root) / "5min_clean"
    return sorted(
        p for p in folder.rglob("*.parquet") if not any(x.startswith(".") for x in p.relative_to(folder).parts)
    )


def _signature(paths):
    return [(str(p.resolve()), p.stat().st_size, p.stat().st_mtime_ns) for p in paths]


def _indexes(root, con, start, end, cache_root):
    from traderharness.data.governance import atomic_json
    from traderharness.data.minute_integrity import _cache_valid, _partition_metadata

    files = _files(root)
    snapshot = _signature(files)
    metadata = [_partition_metadata(path) for path in files]
    folder = (
        Path(cache_root)
        if cache_root is not None
        else (
            get_home()
            / "cache"
            / "minute-coverage"
            / hashlib.sha256(str(Path(root).resolve()).encode()).hexdigest()[:20]
        )
    )
    result = []
    # Cache each physical segment independently. Appending one day no longer
    # rebuilds a year's presence index, and misleading folder years cannot
    # hide actual rows. Unknown statistics are always scanned.
    for item in metadata:
        if not item["unknown"] and not any(lo <= end and hi >= start for lo, hi in item["ranges"]):
            continue
        paths = [item["path"]]
        signature = _signature(paths)
        scope = [INDEX_VERSION, item["signature"]]
        digest = hashlib.sha256(json.dumps(scope).encode()).hexdigest()
        target = folder / f"part-{digest}.parquet"
        if not _cache_valid(target, scope, INDEX_COLUMNS):
            folder.mkdir(parents=True, exist_ok=True)
            temporary = folder / f".{digest}-{uuid.uuid4().hex}.parquet"
            sql = """WITH bars AS (
                SELECT CAST(stock_code AS VARCHAR) AS stock_code, CAST(datetime AS DATE) AS trade_day,
                    date_part('hour',datetime)*60+date_part('minute',datetime) AS minute,
                    date_part('second',datetime) AS second
                FROM read_parquet(?, union_by_name=true, hive_partitioning=true)),
                slots AS (SELECT *, second=0 AND minute%5=0
                    AND (minute BETWEEN 575 AND 690 OR minute BETWEEN 785 AND 900) AS valid,
                    CASE WHEN minute<=690 THEN (minute-575)/5 ELSE 24+(minute-785)/5 END::INTEGER AS slot
                    FROM bars)
                SELECT stock_code,trade_day,count(*) AS bars,
                    count(*) FILTER(WHERE NOT coalesce(valid,false)) AS invalid_slot_rows,
                    bit_or(CASE WHEN valid THEN 1::UBIGINT<<slot ELSE 0::UBIGINT END)::BIGINT AS slot_mask
                FROM slots GROUP BY 1,2"""
            escaped = temporary.as_posix().replace("'", "''")
            try:
                con.execute(
                    f"COPY ({sql}) TO '{escaped}' (FORMAT PARQUET, COMPRESSION ZSTD)", [[str(p) for p in paths]]
                )
                if signature != _signature(paths):
                    raise ValueError("分钟文件正在更新，请稍后重新检查覆盖")
                with temporary.open("rb") as stream:
                    content_digest = hashlib.file_digest(stream, "sha256").hexdigest()
                os.replace(temporary, target)
                atomic_json(target.with_suffix(".json"), dict(scope=scope, sha256=content_digest))
            finally:
                temporary.unlink(missing_ok=True)
        result.append(str(target))
    if snapshot != _signature(_files(root)):
        raise ValueError("分钟分区已发生变化，请重新检查覆盖")
    if ([item["signature"] for item in metadata]
            != [_partition_metadata(path)["signature"] for path in _files(root)]):
        raise ValueError("分钟内容在覆盖检查期间发生变化，请重试")
    return result


def minute_coverage(root, start=None, end=None, codes=None, *, cache_root=None):
    """Count actual absent trading stock-days, not Cartesian calendar gaps.

    Sparse rows remain a diagnostic: legitimate no-trade bars must not be
    synthesized merely to reach 48. Economic validation belongs to the pipeline.
    """
    root = Path(root)
    daily = root / "daily.parquet"
    if not daily.is_file():
        return {"anchor_available": False, "missing_stock_days": 0, "repair_windows": []}
    with duckdb.connect() as con:
        con.execute("SET threads=2")
        con.execute("SET memory_limit='768MB'")
        bounds = con.execute(
            "SELECT min(CAST(date AS DATE)),max(CAST(date AS DATE)) FROM read_parquet(?)", [str(daily)]
        ).fetchone()
        if bounds[0] is None:
            return {"anchor_available": False, "missing_stock_days": 0, "repair_windows": []}
        start = date.fromisoformat(str(start)) if start is not None else bounds[0]
        end = date.fromisoformat(str(end)) if end is not None else bounds[1]
        paths = _indexes(root, con, start, end, cache_root)
        if paths:
            con.execute(
                """CREATE TEMP TABLE presence AS SELECT stock_code,trade_day,sum(bars) AS bars,
                sum(invalid_slot_rows) AS invalid_slot_rows,bit_or(slot_mask) AS slot_mask
                FROM read_parquet(?, union_by_name=true) WHERE trade_day BETWEEN ? AND ? GROUP BY 1,2""",
                [paths, start, end],
            )
        else:
            con.execute(
                "CREATE TEMP TABLE presence(stock_code VARCHAR,trade_day DATE,bars BIGINT,"
                "invalid_slot_rows BIGINT,slot_mask UBIGINT)"
            )
        code_filter = " AND CAST(stock_code AS VARCHAR) IN (SELECT unnest(?))" if codes else ""
        con.execute(
            "CREATE TEMP TABLE expected AS SELECT DISTINCT CAST(stock_code AS VARCHAR) AS stock_code,"
            "CAST(date AS DATE) AS trade_day "
            "FROM read_parquet(?) WHERE CAST(date AS DATE) BETWEEN ? AND ? "
            "AND isfinite(TRY_CAST(volume AS DOUBLE)) AND volume>0" + code_filter,
            [str(daily), start, end] + ([sorted(set(codes))] if codes else []),
        )
        con.execute("""CREATE TEMP TABLE checked AS SELECT e.*,coalesce(p.bars,0) AS bars,
            coalesce(p.invalid_slot_rows,0) AS invalid_slot_rows,coalesce(bit_count(p.slot_mask),0) AS distinct_slots
            FROM expected e LEFT JOIN presence p USING(stock_code,trade_day)""")
        values = con.execute("""SELECT count(*),count(*) FILTER(WHERE bars=0),
            count(*) FILTER(WHERE bars=48 AND distinct_slots=48 AND invalid_slot_rows=0),
            count(*) FILTER(WHERE bars>0 AND bars<48),
            count(*) FILTER(WHERE invalid_slot_rows>0 OR bars-invalid_slot_rows>distinct_slots OR bars>48),
            min(trade_day) FILTER(WHERE bars=0),max(trade_day) FILTER(WHERE bars=0)
            FROM checked""").fetchone()
        result = dict(
            zip(
                [
                    "expected_stock_days",
                    "missing_stock_days",
                    "exact_48_grid_stock_days",
                    "sparse_present_stock_days",
                    "invalid_grid_stock_days",
                    "first_missing_date",
                    "last_missing_date",
                ],
                values,
            )
        )
        for field in ("first_missing_date", "last_missing_date"):
            result[field] = str(result[field]) if result[field] else None
        result["anchor_available"] = True
        result["present_stock_days"] = result["expected_stock_days"] - result["missing_stock_days"]
        result["missing_examples"] = [
            dict(date=str(day), stock_code=code)
            for day, code in con.execute(
                "SELECT trade_day,stock_code FROM checked WHERE bars=0 ORDER BY trade_day,stock_code LIMIT 30"
            ).fetchall()
        ]
        result["repair_windows"] = [
            dict(
                start_date=str(first),
                end_date=str(last),
                missing_stock_days=count,
                missing_stock_count=stocks,
                missing_trading_dates=days,
            )
            for first, last, count, stocks, days in con.execute("""SELECT min(trade_day),max(trade_day),count(*),
                count(DISTINCT stock_code),count(DISTINCT trade_day) FROM checked WHERE bars=0
                GROUP BY date_trunc('month',trade_day) ORDER BY min(trade_day)""").fetchall()
        ]
        return result


def daily_absent_with_minute(root, start, end, codes=None, *, cache_root=None):
    """Diagnose actual minute securities without a daily row; do not synthesize it."""
    from traderharness.core.calendar import TradingCalendar

    root = Path(root)
    with duckdb.connect() as con:
        con.execute("SET threads=2")
        con.execute("SET memory_limit='512MB'")
        paths = _indexes(root, con, start, end, cache_root)
        if not paths:
            return []
        scope = " AND stock_code IN (SELECT unnest(?))" if codes else ""
        dates = con.execute(
            """SELECT p.trade_day,count(DISTINCT p.stock_code) FROM (
                SELECT DISTINCT stock_code,trade_day FROM read_parquet(?, union_by_name=true)
                WHERE trade_day BETWEEN ? AND ? AND bars>0"""
            + scope
            + """
                ) p ANTI JOIN (SELECT CAST(stock_code AS VARCHAR) stock_code,CAST(date AS DATE) AS trade_day
                FROM read_parquet(?)) d USING(stock_code,trade_day)
                GROUP BY p.trade_day ORDER BY p.trade_day""",
            [paths, start, end] + ([sorted(set(codes))] if codes else []) + [str(root / "daily.parquet")],
        ).fetchall()
    calendar = TradingCalendar(strict=True)
    return [(day, count) for day, count in dates if calendar.is_trading_day(day)]
