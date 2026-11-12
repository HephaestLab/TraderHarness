"""Pre-run checks on local canonical files. Never fetch or repair data in a run."""

from __future__ import annotations

from bisect import bisect_left
from datetime import date, timedelta
from pathlib import Path

import duckdb
import pandas as pd
import pyarrow.parquet as pq

from traderharness.core.calendar import TradingCalendar
from traderharness.data.business_segments import inspect_segments, load_segments
from traderharness.data.coverage import DataCoverageError, DatasetCoverage

LABELS = {
    "daily": "日线及历史行情",
    "5min": "分钟行情",
    "benchmark": "基准行情",
    "business_segments": "主营构成",
    "valuation": "估值",
    "fundamentals": "财务资料",
    "news": "新闻",
    "announcements": "公告",
    "dividends": "分红送转",
}
FILES = {
    "daily": ("daily.parquet", "date"),
    "benchmark": ("index_300.parquet", "date"),
    "valuation": ("valuation.parquet", "date"),
    "fundamentals": ("fundamentals.parquet", "pub_date"),
    "news": ("news_cls.parquet", "ctime"),
    "announcements": ("announcements.parquet", "announcement_time"),
    "dividends": ("dividends.parquet", "ann_date"),
}
TOOL_DATA = {
    "get_business_segments": "business_segments",
    "get_valuation": "valuation",
    "get_fundamentals": "fundamentals",
    "get_announcements": "announcements",
    "get_announcement_evidence": "announcements",
    "get_news": "news",
    "get_narrative_news": "news",
}


def _check(dataset, ready, detail, **extra):
    return {"dataset": dataset, "label": LABELS[dataset], "ready": ready, "detail": detail, **extra}


def session_check(root: Path, dataset: str, sessions: list[date]) -> dict:
    """Check every expected session, including holes hidden by max-date watermarks."""
    if dataset == "5min":
        folder = root / "5min_clean"
        paths = list(folder.rglob("*.parquet")) if folder.is_dir() else []
        source, column = (folder / "**/*.parquet").as_posix(), "datetime"
    else:
        filename, column = FILES[dataset]
        paths, source = [root / filename], str(root / filename)
    try:
        if not paths or any(not path.is_file() for path in paths):
            return _check(dataset, False, "缺少本地数据文件，不能开始回测。")
        columns = set(pq.ParquetFile(paths[0]).schema.names)
        if column not in columns:
            return _check(dataset, False, "数据文件缺少时间字段。")
        required = {"open", "high", "low", "close"} if dataset != "valuation" else {"stock_code", "pe_ttm", "pb_mrq"}
        if dataset in {"daily", "5min"}:
            required.update({"stock_code", "volume"})
        if dataset == "daily":
            required.add("amount")
        if required - columns:
            return _check(dataset, False, "数据文件缺少必要字段：" + ", ".join(sorted(required - columns)))
        # Query only the selected interval; parquet row groups outside it are skipped.
        invalid = "0"
        prices = [key for key in ("open", "high", "low", "close") if key in columns]
        if prices:
            invalid = (
                "sum(CASE WHEN "
                + " OR ".join(
                    f"NOT coalesce(isfinite(try_cast({key} AS DOUBLE)) AND try_cast({key} AS DOUBLE)>0, false)"
                    for key in prices
                )
                + " THEN 1 ELSE 0 END)"
            )
        with duckdb.connect() as con:
            rows = con.execute(
                f"SELECT CAST({column} AS DATE), {invalid} FROM read_parquet(?, hive_partitioning=true) "
                f"WHERE CAST({column} AS DATE) BETWEEN ? AND ? GROUP BY 1",
                [source, sessions[0], sessions[-1]],
            ).fetchall()
        missing = sorted(set(sessions) - {row[0] for row in rows})
        bad_prices = sum(row[1] or 0 for row in rows)
        if dataset == "5min":
            from traderharness.data.minute_conflicts import known_minute_conflicts
            from traderharness.data.minute_gaps import known_minute_gaps

            gaps = known_minute_gaps(root, sessions[0], sessions[-1])
            if gaps["missing_stock_days"]:
                return _check(
                    dataset,
                    False,
                    f"分钟数据尚有 {gaps['missing_stock_days']} 个证券交易日未通过质量校验或未补齐。",
                    **gaps,
                )
            conflicts = known_minute_conflicts(root, sessions[0], sessions[-1])
            if conflicts:
                return _check(dataset, False, f"{len(conflicts)} 个证券交易日的分钟来源存在冲突，需先核验。")
        if dataset == "5min":
            from traderharness.data.minute_integrity import minute_integrity

            integrity = minute_integrity(root, sessions[0], sessions[-1])
            if integrity["invalid_minute_stock_days"]:
                return _check(dataset, False, "分钟价格、时间或日线量额对账失败，请先修复。", **integrity)
        if dataset == "daily":
            from traderharness.data.daily_coverage import daily_integrity
            from traderharness.data.daily_gaps import known_daily_gaps

            gaps = known_daily_gaps(root, sessions[0], sessions[-1])
            if gaps["missing_stock_days"]:
                return _check(dataset, False, f"日线补数尚有 {gaps['missing_stock_days']} 个证券交易日缺口。", **gaps)
            integrity = daily_integrity(root, sessions[0], sessions[-1])
            if integrity["invalid_daily_rows"] or integrity["missing_daily_stock_days"]:
                return _check(
                    dataset, False,
                    f"日线存在 {integrity['invalid_daily_rows']} 条无效价格或量额记录，"
                    f"另有 {integrity['missing_daily_stock_days']} 个有分钟成交证据的日线缺口。请先修复。",
                    **integrity,
                )
        ready = not missing and not bad_prices
        detail = (
            "已核对整个区间的交易日覆盖。"
            if ready
            else (f"缺少 {len(missing)} 个交易日；存在 {bad_prices} 条无效价格。请修复数据后重新检查。")
        )
        return _check(
            dataset,
            ready,
            detail,
            missing_dates=[str(day) for day in missing[:20]],
            missing_session_count=len(missing),
            invalid_price_rows=bad_prices,
        )
    except (OSError, ValueError, duckdb.Error) as exc:
        return _check(dataset, False, f"数据文件无法验证：{type(exc).__name__}。请检查文件格式及字段。")


def minute_stock_check(root: Path, first: date, last: date) -> dict:
    """A stock that traded on the daily tape must have an intraday source too.

    This does not assume 48 bars: a suspension or halt may legitimately remove
    bars. A zero-volume daily row is not evidence of missing intraday collection.
    """
    try:
        from traderharness.data.minute_gaps import known_minute_gaps

        gaps = known_minute_gaps(root, first, last)
        if gaps["missing_stock_days"]:
            return _check(
                "5min", False, f"分钟数据尚有 {gaps['missing_stock_days']} 个证券交易日的质量或覆盖缺口。", **gaps
            )
        with duckdb.connect() as con:
            missing = con.execute(
                "WITH missing AS (SELECT CAST(date AS DATE) AS day, stock_code FROM read_parquet(?) "
                "WHERE CAST(date AS DATE) BETWEEN ? AND ? AND volume>0 "
                "EXCEPT SELECT CAST(datetime AS DATE), stock_code FROM read_parquet(?, hive_partitioning=true) "
                "WHERE CAST(datetime AS DATE) BETWEEN ? AND ?) "
                "SELECT day, stock_code, count(*) OVER() FROM missing ORDER BY day, stock_code LIMIT 20",
                [str(root / "daily.parquet"), first, last, (root / "5min_clean/**/*.parquet").as_posix(), first, last],
            ).fetchall()
        count = missing[0][2] if missing else 0
        if not count:
            from traderharness.data.minute_integrity import minute_integrity

            integrity = minute_integrity(root, first, last)
            if integrity["invalid_minute_stock_days"]:
                return _check("5min", False, "分钟价格、时间或日线量额对账失败，请先修复。", **integrity)
        return _check(
            "5min",
            not count,
            f"有 {count} 个股票交易日的日线有成交，却没有分钟行情。请先补齐。"
            if count
            else "逐交易日覆盖通过；日线有成交的股票均有对应分钟行情。",
            missing_stock_days=count,
            missing_examples=[{"date": str(row[0]), "stock_code": row[1]} for row in missing],
        )
    except (OSError, ValueError, duckdb.Error):
        return _check("5min", False, "日线与分钟行情的对应关系无法核实，请检查字段与文件。")


def business_period_check(frame: pd.DataFrame, sessions: list[date]) -> dict:
    """Check the first session and every publication boundary inside the interval."""
    if frame.empty or not {"stock_code", "report_date", "pub_date", "segment_name"} <= set(frame.columns):
        return _check(
            "business_segments", False, "缺少可识别的主营记录，已阻止启动。", missing_dates=[str(sessions[0])]
        )
    days = [str(day) for day in sessions]
    boundaries = {days[0]}
    for published in frame.pub_date.dropna().astype(str).unique():
        index = bisect_left(days, published)
        if index < len(days):
            boundaries.add(days[index])
    quality = [inspect_segments(frame, as_of=day) for day in sorted(boundaries)]
    missing = [day for day, item in zip(sorted(boundaries), quality) if not item["usable_stocks"]]
    partial = any(item["status"] == "partial" for item in quality)
    return _check(
        "business_segments",
        not missing,
        "区间内存在主营数据源整体不可用的日期，已阻止启动；需要当时公开的披露资料。"
        if missing
        else "已核对区间内各披露版本；个别公司未披露的项目仍按未知处理。",
        missing_dates=missing[:20],
        checked_boundaries=len(boundaries),
        partial_disclosure=partial,
    )


def _disclosure_check(root, dataset, first, last):
    filename, column = FILES[dataset]
    path = root / filename
    try:
        collection = {}
        tracked = None
        if dataset in {"news", "announcements"}:
            from traderharness.data.disclosure_checkpoints import disclosure_tracking_start, read_disclosure_coverage

            tracked = disclosure_tracking_start(root, dataset, last)
            if tracked is not None:
                collection = read_disclosure_coverage(root, dataset, max(first, tracked), last)
                if not collection["collection_complete"]:
                    return _check(
                        dataset, False,
                        f"仍有 {len(collection['missing_collection_dates'])} 个日历日未完成披露采集，请先补齐。",
                        **collection,
                    )
        empty_proven = tracked is not None and tracked <= first and bool(collection.get("empty_collection_complete"))
        if not path.is_file():
            if empty_proven:
                return _check(dataset, True, "已核验完整采集凭据，该区间没有披露记录。", **collection)
            return _check(dataset, False, "缺少已采集的本地资料，不能开始回测。")
        parquet = pq.ParquetFile(path)
        if column not in parquet.schema.names:
            return _check(dataset, False, "资料文件缺少必要时间字段。")
        if parquet.metadata.num_rows == 0:
            return _check(dataset, empty_proven, "资料文件为空；仅完整的零记录采集凭据可证明区间可用。", **collection)
        with duckdb.connect() as con:
            expression = f"CAST({column} AS TIMESTAMP)"
            if dataset == "news":
                expression = "epoch_ms(CAST(ctime AS BIGINT)*1000) + INTERVAL 8 HOUR"
            row = con.execute(
                f"SELECT min(CAST({expression} AS DATE)), max(CAST({expression} AS DATE)) FROM read_parquet(?)",
                [str(path)],
            ).fetchone()
        if row[0] is None:
            return _check(dataset, False, "资料文件没有有效时间记录。", **collection)
        if collection and tracked <= first:
            return _check(
                dataset, True, "已核验本地资料及完整采集凭据；无披露的日期无需补造记录。", **collection,
            )
        ready = row[0] is not None and row[0] <= first
        # Financial statements and corporate actions are sparse facts. A last
        # disclosure before the last trading day is not evidence of failed collection.
        if ready and dataset in {"news", "announcements"}:
            collected_through = DatasetCoverage(root).watermark(dataset)
            ready = bool(collection.get("collection_complete")) or max(row[1], collected_through or row[1]) >= last
        return _check(
            dataset,
            bool(ready),
            "资料文件及时间范围可用；未披露、无新闻不等同于采集故障。"
            if ready
            else "本地资料的时间范围不能支撑所选区间，请先补齐历史资料。",
            **collection,
        )
    except (OSError, ValueError, TypeError, KeyError, duckdb.Error):
        return _check(dataset, False, "资料文件无法读取或缺少必要字段。")


def inspect_backtest_data(root: Path, start: date, end: date, cards: list[dict]) -> dict:
    """Validate source availability, not the existence of every possible disclosure."""
    root = Path(root)
    calendar = TradingCalendar(strict=True)
    if start > end:
        raise ValueError("开始日期不能晚于结束日期")
    sessions = calendar.get_trading_days(start, end)
    if not sessions:
        raise ValueError("所选区间没有交易日")
    # Match the engine's actual preloaded history, rather than promising a
    # longer history than the model will receive.
    history = calendar.get_trading_days(start - timedelta(days=180), sessions[0] - timedelta(days=1))
    tools = {tool for card in cards for tool in card.get("allowed_tools", [])}
    needed = {"daily", "5min", "benchmark", "dividends"} | {TOOL_DATA[tool] for tool in tools if tool in TOOL_DATA}
    checks = [
        session_check(root, "daily", history + sessions),
        session_check(root, "5min", sessions),
        session_check(root, "benchmark", history[-1:] + sessions),
    ]
    if checks[0]["ready"] and checks[1]["ready"]:
        checks[1].update(minute_stock_check(root, sessions[0], sessions[-1]))
    for dataset in sorted(needed - {"daily", "5min", "benchmark"}):
        if dataset == "business_segments":
            try:
                check = business_period_check(load_segments(root, include_snapshots=True), sessions)
            except (OSError, ValueError, KeyError):
                check = _check(dataset, False, "主营数据文件无法读取，请先修复。")
        elif dataset == "valuation":
            check = session_check(root, dataset, history[-1:] + sessions)
        else:
            check = _disclosure_check(root, dataset, sessions[0], sessions[-1])
        checks.append(check)
    return {
        "ready": all(check["ready"] for check in checks),
        "start_date": str(start),
        "end_date": str(end),
        "trading_days": len(sessions),
        "history_sessions": len(history),
        "checks": checks,
        "scope": "交易日与关键数据源检查；不保证每家公司均有所有披露项目。",
    }


def require_backtest_data(root, start, end, cards):
    report = inspect_backtest_data(root, start, end, cards)
    if not report["ready"]:
        detail = "；".join(f"{item['label']}：{item['detail']}" for item in report["checks"] if not item["ready"])
        raise DataCoverageError("回测未启动，数据准备未通过。" + detail)
    return report
