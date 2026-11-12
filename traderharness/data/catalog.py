"""Read-only inventory and explicit, date-bounded coverage for the data workbench."""

from __future__ import annotations

from datetime import date, datetime, time
from functools import lru_cache
from pathlib import Path

import duckdb
import pyarrow.parquet as pq

from traderharness.core.calendar import TradingCalendar

SOURCES = {
    "daily": ("日线行情", "daily.parquet", "date", "通达信历史整包 / BaoStock / 自在量化 / 腾讯", "range"),
    "5min": (
        "五分钟行情", "5min_clean/**/*.parquet", "datetime",
        "新浪 / 自在量化 / BaoStock / 东方财富 / 通达信 / 公开分钟归档", "range",
    ),
    "valuation": ("估值", "valuation.parquet", "date", "自在量化交易日快照 / BaoStock", "range"),
    "fundamentals": ("财务报表", "fundamentals.parquet", "pub_date", "BaoStock", "range"),
    "fundamentals_summary": ("财报摘要·批量", "fundamentals_summary.parquet", "pub_date", "东方财富财报批量", "range"),
    "dividends": ("分红送转", "dividends.parquet", "ann_date", "东方财富实施分红批量", "range"),
    "announcements": ("公司公告", "announcements.parquet", "announcement_time", "巨潮资讯", "range"),
    "news": ("财经新闻", "news_cls.parquet", "display_time", "财联社", "range"),
    "benchmark": ("沪深 300 基准", "index_300.parquet", "date", "腾讯指数 / BaoStock", "range"),
    "business_segments": ("历史主营构成", "business_segments.parquet", "pub_date", "历史披露资料", "archive"),
    "business_snapshot": ("主营最新快照", "business_segments_v2.parquet", "pub_date", "东方财富", "snapshot"),
    "1min": ("一分钟缓存", "1min_clean/**/*.parquet", "datetime", "模拟盘行情源", "live"),
}
PERIODIC = {"daily", "5min", "valuation", "benchmark"}
PRICE_SOURCES = {"daily", "5min", "benchmark"}
FIELD_QUALITY_SOURCES = {"fundamentals", "business_segments", "business_snapshot"}


def disclosure_field_quality(paths, kind, *, start=None, end=None, codes=None):
    """Report actual field presence separately from acquisition or history.

    Numeric metrics can legitimately be absent for a sector/report. Counting
    those absences does not fabricate values or declare a source complete.
    Business names and report/observation dates additionally have a structural
    contract: a future watermark cannot certify a usable historical archive.
    """
    columns = set().union(*(set(pq.ParquetFile(path).schema.names) for path in paths))
    fields = (["roe", "net_profit_margin", "gross_margin", "net_profit", "eps_ttm", "revenue",
               "yoy_equity", "yoy_asset", "yoy_net_profit", "yoy_eps", "yoy_pni"]
              if kind == "fundamentals" else ["segment_name", "revenue", "revenue_pct"])
    missing = {}
    for field in fields:
        if field not in columns:
            missing[field] = "true"
        elif field == "segment_name":
            missing[field] = "coalesce(lower(trim(CAST(segment_name AS VARCHAR))),'') IN ('','nan','none','null')"
        else:
            missing[field] = f"NOT coalesce(isfinite(TRY_CAST({field} AS DOUBLE)),false)"
    where, params = "true", [[str(path) for path in paths]]
    if start is not None:
        where += " AND TRY_CAST(pub_date AS DATE) BETWEEN ? AND ?"
        params.extend([start, end])
    if codes and "stock_code" in columns:
        where += " AND CAST(stock_code AS VARCHAR) IN (SELECT unnest(?))"
        params.append(sorted(set(codes)))
    projection = ["count(*)"] + [f"count(*) FILTER(WHERE {missing[field]})" for field in fields]
    if kind != "fundamentals":
        current = f"DATE '{today()}'"
        report = "TRY_CAST(report_date AS DATE)" if "report_date" in columns else "NULL::DATE"
        publication = "TRY_CAST(pub_date AS DATE)" if "pub_date" in columns else "NULL::DATE"
        observed = "TRY_CAST(observed_on AS DATE)" if "observed_on" in columns else "NULL::DATE"
        horizon = observed if kind == "business_snapshot" else current
        future = f"{report}>{horizon}"
        invalid_time = (f"{observed} IS NULL OR {observed}>{current} OR {publication}<>{observed}+1"
                        if kind == "business_snapshot" else f"{publication}>{current}")
        invalid = (f"{missing['segment_name']} OR {report} IS NULL OR {publication} IS NULL"
                   f" OR {future} OR {invalid_time} OR {publication}<{report}")
        projection.extend([f"count(*) FILTER(WHERE {invalid})", f"count(*) FILTER(WHERE {future})"])
    with duckdb.connect(config={"threads": 1, "memory_limit": "256MB"}) as con:
        values = con.execute(
            f"SELECT {','.join(projection)} FROM read_parquet(?,union_by_name=true) WHERE {where}", params,
        ).fetchone()
    absent = dict(zip(fields, values[1:1+len(fields)], strict=True))
    result = dict(field_quality=dict(rows=values[0], missing_by_field=absent,
                                     complete=bool(values[0]) and not any(absent.values()),
                                     meaning="字段非空统计；不代表源采集完整或历史版本齐全。"))
    result["fields_complete"] = result["field_quality"]["complete"]
    if kind != "fundamentals":
        result.update(invalid_disclosure_rows=values[-2], future_report_rows=values[-1],
                      unnamed_segment_rows=absent["segment_name"])
    return result


def source_files(root, pattern):
    # Partition swaps leave hidden staging and backup directories briefly.
    return sorted(p for p in root.glob(pattern) if not any(x.startswith(".") for x in p.relative_to(root).parts))


def market_now():
    from traderharness.core.paper_execution import MARKET_TIMEZONE

    return datetime.now(MARKET_TIMEZONE)


def today():
    return market_now().date()


def latest_session():
    """Latest date whose daily turnover can be final, not a feed publication SLA.

    Continuous trading still ends at 15:00. Since 2026-07-06 the separate
    15:05-15:30 fixed-price session covers all SH/SZ A shares; its volume and
    amount join daily totals after it finishes (SSE 3.7.10 / SZSE 3.6.10).
    This data-publication boundary does not extend the simulated order window.
    """
    now = market_now()
    calendar = TradingCalendar(strict=True)
    close = time(15, 30) if now.date() >= date(2026, 7, 6) else time(15)
    if calendar.is_trading_day(now.date()) and now.time() >= close:
        return now.date()
    return calendar.prev_trading_day(now.date())


@lru_cache(maxsize=256)
def file_info(path, column, modified, size):
    parquet = pq.ParquetFile(path)
    names = parquet.schema.names
    if column not in names:
        raise ValueError(f"缺少时间字段 {column}")
    index = names.index(column)
    lows, highs = [], []
    for i in range(parquet.metadata.num_row_groups):
        stats = parquet.metadata.row_group(i).column(index).statistics
        if stats and stats.has_min_max:
            lows.append(str(stats.min)[:10])
            highs.append(str(stats.max)[:10])
        elif parquet.metadata.row_group(i).num_rows:
            import pyarrow.compute as pc

            values = parquet.read(columns=[column])[column]
            bounds = pc.min_max(values).as_py()
            if bounds["min"] is None or bounds["max"] is None:
                raise ValueError("时间字段全部为空")
            return parquet.metadata.num_rows, str(bounds["min"])[:10], str(bounds["max"])[:10]
    return parquet.metadata.num_rows, min(lows) if lows else None, max(highs) if highs else None


def inventory(root: Path):
    target = latest_session()
    items = []
    for key, (label, pattern, column, provider, mode) in SOURCES.items():
        files = source_files(root, pattern)
        count = size = 0
        lows, highs, errors = [], [], []
        for path in files:
            try:
                stat = path.stat()
                size += stat.st_size
                rows, low, high = file_info(str(path), column, stat.st_mtime_ns, stat.st_size)
                count += rows
                if low:
                    lows.append(low)
                if high:
                    highs.append(high)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                errors.append(f"{path.name}：{exc}")
        last = max(highs) if highs else None
        status = (
            "unreadable"
            if errors or (count and not last)
            else "missing"
            if not count
            else "stale"
            if key in PERIODIC | {"news", "announcements"} and last < str(target)
            else "available"
        )
        if mode == "live" and status == "missing":
            status = "on_demand"
        notes = {
            "range": "可按所选日期重新拉取并去重合并；日期范围不代表每只证券完整。",
            "archive": "历史披露档案。当前快照不能回填为过去已公开的资料；使用“主营最新快照”更新当前研究资料。",
            "snapshot": "当前采集快照从观测后的下一日可见，不回写历史发布日期。",
            "live": (
                "可选的一分钟归档；实时模拟行情保存在账户运行记录中，此处为空不代表模拟盘没有报价。"
                "不能替代全市场历史分钟数据。"
            ),
        }
        gap_detail = None
        inventory_fields = {}
        if key == "daily":
            from traderharness.data.daily_gaps import summary_daily_gaps

            try:
                gaps = summary_daily_gaps(root)
                missing = gaps["missing_stock_days"]
                documented = gaps["excused_known_gap_stock_days"]
                inventory_fields.update(
                    known_missing_stock_days=missing, documented_nontrading_stock_days=documented,
                )
                if missing:
                    status = "unreadable"
                    gap_detail = f"仍有 {missing} 个证券交易日的已知日线缺口；请检查具体区间。"
                if documented:
                    status_detail = f"{documented} 个已记录证券日有官方全日停牌证据，无需补造行情。"
                    gap_detail = f"{gap_detail} {status_detail}" if gap_detail else status_detail
            except (OSError, ValueError, TypeError) as exc:
                status, gap_detail = "unreadable", f"日线缺口记录无法读取：{exc}"
        if key == "fundamentals_summary":
            gap_detail = "批量采集当前财报摘要，按公告与修订时间保守披露；不含被覆盖的历史版本，不替代原财务指标。"
        if key in FIELD_QUALITY_SOURCES and files:
            try:
                quality = disclosure_field_quality(files, key)
                inventory_fields.update(quality)
                if quality.get("invalid_disclosure_rows"):
                    status = "unreadable"
                    gap_detail = (f"{quality['invalid_disclosure_rows']} 条主营记录名称或披露时间无效；"
                                  "日期水位不能证明历史资料完整，当前快照不能替代历史版本。")
                elif not quality["fields_complete"]:
                    gap_detail = "存在来源未提供的字段；字段缺失统计与采集完成、历史覆盖分别核验。"
            except (OSError, ValueError, duckdb.Error) as exc:
                status, gap_detail = "unreadable", f"披露字段无法核验：{exc}"
        if key == "5min":
            from traderharness.data.minute_gaps import known_minute_gaps

            try:
                gaps = known_minute_gaps(root, date.min, date.max)
                if gaps["missing_stock_days"]:
                    status = "unreadable"  # Existing UI label: needs repair.
                    gap_detail = (
                        f"仍有 {gaps['missing_stock_days']} 个证券交易日未通过分钟质量校验或未补齐；请检查具体区间。"
                    )
            except (OSError, ValueError) as exc:
                status, gap_detail = "unreadable", f"分钟质量记录无法读取：{exc}"
        items.append(
            {
                "id": key,
                "label": label,
                "provider": provider,
                "mode": mode,
                "can_pull": mode in {"range", "snapshot"},
                "status": status,
                "first_date": min(lows) if lows else None,
                "last_date": last,
                "rows": count,
                "bytes": size,
                "file_count": len(files),
                "path": str(root / pattern),
                "detail": "；".join(errors[:3]) or gap_detail or notes[mode],
                **inventory_fields,
            }
        )
    return {
        "root": str(root),
        "as_of": str(today()),
        "target_session": str(target),
        "datasets": items,
        "scope": "文件统计与日期范围；完整性需要检查具体区间。稀疏披露不要求每天有记录。",
    }


def validate_request(datasets, start_date, end_date, codes=None, *, pull=False):
    if (
        not isinstance(datasets, list)
        or not datasets
        or any(not isinstance(x, str) or x not in SOURCES for x in datasets)
    ):
        raise ValueError("请选择有效的数据类型")
    selected = list(dict.fromkeys(datasets))
    start, end = date.fromisoformat(start_date), date.fromisoformat(end_date)
    if start > end or end > today() or (end - start).days > 3660:
        raise ValueError("日期应先后有序、不晚于今天，单次范围最多十年")
    if pull and any(SOURCES[x][4] not in {"range", "snapshot"} for x in selected):
        raise ValueError("历史主营档案和实时分钟缓存不能通过此入口回填")
    codes = codes or []
    if (
        not isinstance(codes, list)
        or len(codes) > 6000
        or any(not isinstance(x, str) or len(x) != 6 or not x.isascii() or not x.isdigit() for x in codes)
    ):
        raise ValueError("证券代码应为六位数字，最多 6000 个")
    return selected, start, end, sorted(set(codes))


def check(root: Path, datasets, start_date, end_date, codes=None):
    selected, start, end, codes = validate_request(datasets, start_date, end_date, codes)
    sessions = TradingCalendar(strict=True).get_trading_days(start, end)
    from traderharness.data.daily_status import confirmed_nontrading_days

    checks = []
    for key in selected:
        label, pattern, column, _, _ = SOURCES[key]
        row = {"dataset": key, "label": label, "coverage": "unknown", "ready": False, "missing_dates": []}
        if key in {"news", "announcements"}:
            from traderharness.data.disclosure_checkpoints import read_disclosure_coverage

            row.update(read_disclosure_coverage(root, key, start, end))
        paths = source_files(root, pattern)
        if not paths:
            row.update(coverage="missing", detail="本地没有此类数据。")
            if row.get("collection_complete"):
                row.update(
                    coverage="disclosure",
                    ready=None,
                    rows_in_range=0,
                    detail="所选区间已完成数据源分页查询，未返回适用记录；披露不要求每天出现。",
                )
            checks.append(row)
            continue
        try:
            source = [str(p) for p in paths]
            cols = pq.ParquetFile(paths[0]).schema.names
            with duckdb.connect() as con:
                con.execute("SET threads=2")
                expected_sessions = {}
                if key == "daily" and codes:
                    from traderharness.data.listing_coverage import listing_sessions

                    lifetimes = listing_sessions(root, start, end, codes)
                    expected_sessions = {
                        code: lifetimes.get(code, set(sessions)) for code in codes
                    }
                where = f'CAST("{column}" AS DATE) BETWEEN ? AND ?'
                params = [source, start, end]
                if key == "dividends" and "ex_date" in cols:
                    where = f"({where} OR TRY_CAST(ex_date AS DATE) BETWEEN ? AND ?)"
                    params.extend([start, end])
                if codes and "stock_code" in cols:
                    where += " AND stock_code IN (SELECT unnest(?))"
                    params.append(codes)
                found = con.execute(
                    f'SELECT CAST("{column}" AS DATE), count(*) '
                    f"FROM read_parquet(?, hive_partitioning=true) WHERE {where} GROUP BY 1",
                    params,
                ).fetchall()
                row["rows_in_range"] = sum(n for _, n in found)
                if key in PERIODIC:
                    missing = sorted(set(sessions) - {day for day, _ in found})
                    nontrading = (
                        confirmed_nontrading_days(
                            root, start, end, codes, include_retrospective=True
                        )
                        if key == 'daily'
                        else {}
                    )
                    if key == 'daily' and codes:
                        missing = [
                            day for day in missing
                            if any(
                                day in expected_sessions[c] and day not in nontrading.get(c, ())
                                for c in codes
                            )
                        ]
                    row.update(
                        coverage="gaps" if missing else "covered",
                        ready=not missing,
                        missing_dates=[str(x) for x in missing[:60]],
                        missing_session_count=len(missing),
                        detail=f"缺少 {len(missing)} 个交易日。"
                        if missing
                        else "所选交易日均有记录；继续核对证券覆盖。",
                    )
                    if key in {"5min", "valuation"} and sessions and not missing:
                        daily = root / "daily.parquet"
                        if daily.is_file():
                            anchor_days = con.execute(
                                "SELECT DISTINCT CAST(date AS DATE) FROM read_parquet(?) "
                                "WHERE CAST(date AS DATE) BETWEEN ? AND ?",
                                [str(daily), start, end],
                            ).fetchall()
                            if set(sessions) - {d[0] for d in anchor_days}:
                                row.update(
                                    coverage="unknown", ready=False, detail="日线参考区间本身不完整，请先补齐日线。"
                                )
                            code_filter = " AND stock_code IN (SELECT unnest(?))" if codes else ""
                            args = [str(daily), start, end] + ([codes] if codes else []) + [source, start, end]
                            absent = con.execute(
                                "WITH missing AS (SELECT CAST(date AS DATE) AS trade_day, stock_code "
                                "FROM read_parquet(?) "
                                f"WHERE CAST(date AS DATE) BETWEEN ? AND ? AND volume>0 {code_filter} "
                                f'EXCEPT SELECT CAST("{column}" AS DATE), stock_code '
                                "FROM read_parquet(?, hive_partitioning=true) "
                                f'WHERE CAST("{column}" AS DATE) BETWEEN ? AND ?) '
                                "SELECT trade_day, stock_code, count(*) OVER() FROM missing "
                                "ORDER BY trade_day, stock_code LIMIT 30",
                                args,
                            ).fetchall()
                            if absent:
                                row.update(
                                    coverage="gaps",
                                    ready=False,
                                    missing_stock_days=absent[0][2],
                                    missing_examples=[{"date": str(d), "stock_code": c} for d, c, _ in absent],
                                    detail=f"{absent[0][2]} 个有日线成交的证券交易日缺少对应数据。",
                                )
                        else:
                            row.update(
                                coverage="unknown", ready=False, detail="尚无日线，无法核实逐证券覆盖；请先补日线。"
                            )
                    if key == "daily" and codes and sessions:
                        present = con.execute(
                            "SELECT stock_code, list(DISTINCT CAST(date AS DATE)) FROM read_parquet(?) "
                            "WHERE CAST(date AS DATE) BETWEEN ? AND ? "
                            "AND stock_code IN (SELECT unnest(?)) GROUP BY 1",
                            [source, start, end, codes],
                        ).fetchall()
                        present_by_code = dict(present)
                        incomplete = [
                            c for c in codes
                            if expected_sessions[c] - set(present_by_code.get(c, ()))
                            - nontrading.get(c, set())
                        ]
                        if incomplete:
                            row.update(
                                coverage="gaps",
                                ready=False,
                                missing_codes=incomplete[:30],
                                detail="部分所选证券的交易日记录不齐；需结合上市、退市或停牌状态核验。",
                            )
                    if key in PRICE_SOURCES:
                        required = {"open", "high", "low", "close"}
                        if key != "benchmark":
                            required.update({"stock_code", "volume"})
                        if required - set(cols):
                            raise ValueError("缺少必要行情字段：" + ", ".join(sorted(required - set(cols))))
                        invalid = " OR ".join(
                            f'NOT coalesce(isfinite(TRY_CAST("{c}" AS DOUBLE)) AND TRY_CAST("{c}" AS DOUBLE)>0, false)'
                            for c in ["open", "high", "low", "close"]
                        )
                        bad = con.execute(
                            "SELECT count(*) FROM read_parquet(?, hive_partitioning=true) "
                            f"WHERE ({where}) AND ({invalid})",
                            params,
                        ).fetchone()[0]
                        if bad:
                            row.update(
                                coverage="invalid",
                                ready=False,
                                invalid_price_rows=bad,
                                detail=f"区间内有 {bad} 条无效价格，需要修复。",
                            )
                else:
                    # Financial/event disclosures are sparse. Absence is not a daily gap.
                    bounds = con.execute(
                        f'SELECT min(CAST("{column}" AS DATE)), max(CAST("{column}" AS DATE)) '
                        "FROM read_parquet(?, hive_partitioning=true)",
                        [source],
                    ).fetchone()
                    row.update(
                        coverage="disclosure",
                        ready=None,
                        first_date=str(bounds[0]) if bounds[0] else None,
                        last_date=str(bounds[1]) if bounds[1] else None,
                        detail=(
                            f"区间内 {row['rows_in_range']} 条记录。"
                            "披露类数据不要求每日出现；返回零条不能证明采集完整。"
                        ),
                    )
                    if key in {"news", "announcements"} and (not bounds[1] or bounds[1] < start):
                        row.update(coverage="stale", ready=False, detail="本地最新记录早于所选区间，需要拉取并核验。")
                    if key == "fundamentals_summary":
                        row["detail"] += " 当前财报摘要不包含被覆盖的历史版本，未将归母利润或基本EPS冒充其他指标。"
        except (OSError, ValueError, duckdb.Error) as exc:
            row.update(coverage="unreadable", ready=False, detail=f"文件无法检查：{exc}")
        if key == "announcements":
            from traderharness.data.announcement_writer import announcement_conflict_report

            try:
                conflicts = announcement_conflict_report(root, start, end, codes)
                row.update(conflicts)
                if conflicts["unresolved_identity_conflicts"]:
                    row.update(ready=False, collection_complete=False, coverage="conflicts",
                               detail="公告身份存在未解决的内容或公开时间冲突；旧记录保留，冲突观察已隔离。")
            except ValueError as exc:
                row.update(ready=False, collection_complete=False, coverage="unreadable", detail=str(exc))
        if key == "daily":
            from traderharness.data.daily_coverage import daily_integrity
            from traderharness.data.daily_gaps import known_daily_gaps

            try:
                integrity = daily_integrity(root, start, end, codes)
                row.update({k: v for k, v in integrity.items() if k != "repair_windows"})
                if integrity["invalid_daily_rows"]:
                    row.update(
                        ready=False,
                        coverage="invalid",
                        detail=(
                            f"{integrity['invalid_daily_rows']} 条日线价格或量额无效；"
                            "缺失成交额、非有限数值或量额与价格不符均须修复。"
                        ),
                    )
                if integrity.get("missing_daily_stock_days"):
                    row.update(
                        ready=False,
                        coverage="gaps",
                        detail=(
                            f"{integrity['missing_daily_stock_days']} 个已有分钟记录的证券日缺少日线；"
                            f"另有 {integrity['invalid_daily_rows']} 条日线量额或价格需修复。"
                        ),
                    )
                gaps = known_daily_gaps(root, start, end, codes)
                row.update({k: v for k, v in gaps.items() if k.startswith('confirmed_nontrading')
                            or k in {'nontrading_examples', 'excused_known_gap_stock_days'}})
                if row.get('ready') and gaps['confirmed_nontrading_stock_days']:
                    row['detail'] = ('所选交易日的行情及已核验全日停牌状态可用；'
                                     f"{gaps['confirmed_nontrading_stock_days']} 个证券日有官方停牌原文，未生成行情。")
                if gaps["missing_stock_days"]:
                    row.update(
                        gaps,
                        ready=False,
                        coverage="gaps",
                        detail=f"补数记录中仍有 {gaps['missing_stock_days']} 个证券交易日缺口，不能视为完整。",
                    )
            except (OSError, ValueError, duckdb.Error) as exc:
                row.update(ready=False, coverage="unreadable", detail=f"日线缺口记录无法检查：{exc}")
        if key == "5min":
            from traderharness.data.minute_conflicts import known_minute_conflicts
            from traderharness.data.minute_coverage import minute_coverage
            from traderharness.data.minute_gaps import known_minute_gaps

            try:
                actual = minute_coverage(root, start, end, codes)
                row.update({k: v for k, v in actual.items() if k != "repair_windows"})
                if actual["missing_stock_days"]:
                    row.update(
                        ready=False,
                        coverage="gaps",
                        detail=f"{actual['missing_stock_days']} 个日线有成交的证券交易日缺少整日分钟数据。",
                    )
                elif actual.get("invalid_grid_stock_days"):
                    row.update(
                        ready=False,
                        coverage="invalid",
                        detail=f"{actual['invalid_grid_stock_days']} 个证券交易日有重复或不合法分钟时间。",
                    )
                from traderharness.data.minute_integrity import minute_integrity

                integrity = minute_integrity(root, start, end, codes)
                row.update(integrity)
                if integrity["invalid_minute_stock_days"]:
                    row.update(ready=False, coverage="invalid", detail="分钟价格、时间或日线量额对账失败，请先修复。")
                gaps = known_minute_gaps(root, start, end, codes)
                row.update(quality_gap_stock_days=gaps["missing_stock_days"],
                           quality_gap_examples=gaps["missing_examples"],
                           gap_status_counts=gaps["gap_status_counts"])
                if gaps["missing_stock_days"]:
                    row.update(ready=False, coverage="gaps")
                conflicts = known_minute_conflicts(root, start, end, codes)
                if conflicts:
                    row.update(ready=False, coverage="conflict")
                if (actual["missing_stock_days"] or actual.get("invalid_grid_stock_days")
                        or integrity["invalid_minute_stock_days"] or gaps["missing_stock_days"] or conflicts):
                    row["detail"] = (
                        f"整日分钟缺失 {actual['missing_stock_days']} 个证券交易日；"
                        f"已有分钟完整性校验失败 {integrity['invalid_minute_stock_days']} 个证券交易日；"
                        f"重复或非法时间网格 {actual.get('invalid_grid_stock_days', 0)} 个证券交易日；"
                        f"补数账本仍记录 {gaps['missing_stock_days']} 个证券交易日缺口；"
                        f"新旧分钟冲突 {len(conflicts)} 个证券交易日。"
                        "各项可能重叠，不相加；需修复后重新核验。"
                    )
            except (OSError, ValueError, KeyError, duckdb.Error) as exc:
                row.update(ready=False, coverage="unreadable", detail=f"分钟冲突记录无法检查：{exc}")
        if key == "valuation":
            try:
                from traderharness.data.valuation_quality import inspect_valuation

                quality = inspect_valuation(root, paths, start=start, end=end, codes=codes)
                row.update(quality)
                if quality["invalid_valuation_rows"]:
                    # Keep an existing coverage gap visible alongside quality failures.
                    if row.get("ready"):
                        row["coverage"] = "invalid"
                    row["ready"] = False
                    row["detail"] += f" {quality['invalid_valuation_rows']} 条估值数值、主键或成交日全空记录无效。"
                elif not quality["fields_complete"]:
                    row["detail"] += " 部分估值指标为空，已保留缺失值；记录覆盖不代表所有指标齐全。"
                row["data_complete"] = bool(row.get("ready") and quality["fields_complete"])
            except (OSError, ValueError, duckdb.Error) as exc:
                row.update(ready=False, data_complete=False, coverage="unreadable", detail=f"估值质量无法核验：{exc}")
        if key in FIELD_QUALITY_SOURCES:
            try:
                quality = disclosure_field_quality(paths, key, start=start, end=end, codes=codes)
                row.update(quality)
                if quality.get("invalid_disclosure_rows"):
                    row.update(ready=False, coverage="invalid",
                               detail=f"{quality['invalid_disclosure_rows']} 条主营记录名称或披露时间无效。")
                elif not quality["fields_complete"]:
                    row["detail"] += " 部分字段为空；当前采集成功不代表字段或历史版本齐全。"
            except (OSError, ValueError, duckdb.Error) as exc:
                row.update(ready=False, coverage="unreadable", detail=f"披露字段无法核验：{exc}")
        checks.append(row)
    return {
        "start_date": str(start),
        "end_date": str(end),
        "codes": codes,
        "trading_days": len(sessions),
        "checks": checks,
        "scope": "核对所选区间，未自动加上策略回看期；启动回测请再执行策略预检。",
    }
