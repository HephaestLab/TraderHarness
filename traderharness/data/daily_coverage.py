"""Read-only scalar checks for legacy daily rows used by planning and catalog."""

from datetime import date
from pathlib import Path

import duckdb
import pyarrow.parquet as pq

from traderharness.core.calendar import TradingCalendar


def daily_integrity(root, start=None, end=None, codes=None):
    """Equivalent SQL for validate_daily finite/OHLC/turnover rejection rules."""
    path = Path(root) / "daily.parquet"
    if not path.is_file():
        return {"invalid_daily_rows": 0, "first_invalid_date": None, "repair_windows": []}
    columns = set(pq.ParquetFile(path).schema.names)
    fields = ("open", "high", "low", "close", "volume", "amount")
    numeric = ", ".join(
        f'TRY_CAST("{field}" AS DOUBLE) AS "{field}"' if field in columns else f'NULL::DOUBLE AS "{field}"'
        for field in fields
    )
    status = ('CAST(tradestatus AS VARCHAR) AS tradestatus' if "tradestatus" in columns
              else 'NULL::VARCHAR AS tradestatus')
    where, args = [], [str(path)]
    if start is not None:
        where.append("CAST(date AS DATE)>=?")
        args.append(str(start))
    if end is not None:
        where.append("CAST(date AS DATE)<=?")
        args.append(str(end))
    if codes:
        where.append("CAST(stock_code AS VARCHAR) IN (SELECT unnest(?))")
        args.append(sorted(set(codes)))
    filter_sql = " WHERE " + " AND ".join(where) if where else ""
    prices = " AND ".join(f'isfinite("{field}") AND "{field}">=0.000001' for field in fields[:4])
    turnover = """isfinite(volume) AND volume>=0 AND isfinite(amount) AND amount>=0 AND
        ((volume=0 AND amount=0) OR (volume>0 AND amount>0
        AND amount>=greatest(0,low-0.011)*greatest(0,volume-100)-1
        AND amount<=(high+0.011)*(volume+100)+1))"""
    with duckdb.connect() as con:
        con.execute("SET threads=2")
        con.execute("SET memory_limit='512MB'")
        con.execute(
            f"""CREATE TEMP TABLE invalid AS WITH normalized AS (
            SELECT CAST(stock_code AS VARCHAR) AS stock_code,CAST(date AS DATE) AS trade_day,{numeric},{status}
            FROM read_parquet(?){filter_sql})
            SELECT * FROM normalized WHERE NOT coalesce(({prices}) AND ({turnover})
            AND (tradestatus IS NULL OR tradestatus='1' OR (tradestatus='0' AND volume=0 AND amount=0))
            AND high>=greatest(open,close,low) AND low<=least(open,close,high),false)""",
            args,
        )
        count, first, last = con.execute("SELECT count(*),min(trade_day),max(trade_day) FROM invalid").fetchone()
        windows = [
            dict(start_date=str(first), end_date=str(last), invalid_daily_rows=rows, affected_stock_count=stocks)
            for first, last, rows, stocks in con.execute("""SELECT min(trade_day),max(trade_day),count(*),
                        count(DISTINCT stock_code)
                        FROM invalid GROUP BY date_trunc('month',trade_day) ORDER BY min(trade_day)""").fetchall()
        ]
        observed = {
            row[0]
            for row in con.execute(
                f"SELECT DISTINCT CAST(date AS DATE) FROM read_parquet(?){filter_sql}", args
            ).fetchall()
            if row[0] is not None
        }
    lower = date.fromisoformat(str(start)) if start else min(observed, default=None)
    upper = date.fromisoformat(str(end)) if end else max(observed, default=None)
    missing = []
    if lower and upper:
        missing = sorted(set(TradingCalendar(strict=True).get_trading_days(lower, upper)) - observed)
        if codes:
            from traderharness.data.daily_status import confirmed_nontrading_days
            from traderharness.data.listing_coverage import listing_sessions

            nontrading = confirmed_nontrading_days(root, lower, upper, codes, include_retrospective=True)
            listed = listing_sessions(root, lower, upper, codes)
            missing = [day for day in missing if not all(
                day in nontrading.get(code, ()) or (code in listed and day not in listed[code]) for code in codes
            )]
    # Unknown lifetimes still require every exchange session. Only verified
    # listing/suspension evidence can exempt a selected security's missing day.
    monthly = {item["start_date"][:7]: item for item in windows}
    for day in missing:
        stamp = str(day)
        item = monthly.setdefault(stamp[:7], dict(start_date=stamp, end_date=stamp))
        item["start_date"] = min(item["start_date"], stamp)
        item["end_date"] = max(item["end_date"], stamp)
        item["missing_session_count"] = item.get("missing_session_count", 0) + 1
    absent = []
    if lower and upper:
        from traderharness.data.minute_coverage import daily_absent_with_minute

        absent = daily_absent_with_minute(root, lower, upper, codes)
        for day, stock_count in absent:
            stamp = str(day)
            item = monthly.setdefault(stamp[:7], dict(start_date=stamp, end_date=stamp))
            item["start_date"] = min(item["start_date"], stamp)
            item["end_date"] = max(item["end_date"], stamp)
            item["missing_stock_days"] = item.get("missing_stock_days", 0) + stock_count
    return dict(
        invalid_daily_rows=count,
        first_invalid_date=str(first) if first else None,
        last_invalid_date=str(last) if last else None,
        missing_session_count=len(missing),
        missing_dates=[str(day) for day in missing],
        first_missing_date=str(missing[0]) if missing else None,
        missing_daily_stock_days=sum(count for _, count in absent),
        first_missing_stock_date=str(absent[0][0]) if absent else None,
        repair_windows=[monthly[key] for key in sorted(monthly)],
    )
