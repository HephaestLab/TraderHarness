"""Date planning for catch-up pulls; downloaded data is still verified normally."""

from datetime import date, timedelta

import duckdb

from traderharness.data import catalog


def selected_last(root, name, codes):
    """Use the least-current selected security, not another security's watermark."""
    _, pattern, column, _, _ = catalog.SOURCES[name]
    files = catalog.source_files(root, pattern)
    if not files:
        return None
    with duckdb.connect() as con:
        rows = con.execute(
            f'SELECT stock_code, max(CAST("{column}" AS DATE)) '
            "FROM read_parquet(?, hive_partitioning=true, union_by_name=true) "
            "WHERE stock_code IN (SELECT unnest(?)) GROUP BY 1",
            [[str(p) for p in files], codes],
        ).fetchall()
    if len(rows) != len(codes) or any(day is None for _, day in rows):
        return None
    return str(min(day for _, day in rows))


def plan_latest(manager, datasets=None, codes=None):
    inventory = manager.inventory()
    selected = (
        datasets if datasets is not None else [key for key, source in catalog.SOURCES.items() if source[4] == "range"]
    )
    today = catalog.today()
    selected, _, _, codes = catalog.validate_request(selected, str(today), str(today), codes, pull=True)
    sources = {item["id"]: item for item in inventory["datasets"]}
    ranges, checks, repair_windows = {}, [], {}
    warnings = [
        "行情更新到最近已收盘交易日；新闻、公告等拉取至今天。上游尚未发布的数据会显示缺口，可稍后重试。",
        "分钟更新会核对日线成交证券日，按真实缺口回溯并分月修复；文件末日不代表全市场完整。",
        "模拟盘开盘前会检查日线和基准至上一交易日；估值、披露和历史分钟仍由补数任务管理。",
    ]
    for name in selected:
        target = catalog.latest_session() if name in catalog.PERIODIC else today
        last = sources[name]["last_date"]
        if codes and name in {"daily", "5min", "valuation", "fundamentals", "fundamentals_summary", "dividends"}:
            last = selected_last(manager.root, name, codes)
        if name == "business_snapshot":
            start = target
            warnings.append("主营最新快照按今日观测采集，不补写过去已公开的主营资料。")
        elif last:
            start = min(date.fromisoformat(last), target)
        else:
            start = target - timedelta(days=365)
            warnings.append(
                f"{sources[name]['label']} 或所选证券尚无可读记录，本次先建立近一年资料；更早历史可自选区间。"
            )
        if name == "fundamentals_summary":
            warnings.append("财报摘要批量拉取当前公告和修订索引，不恢复被覆盖的历史版本，也不替代原有财务报表字段。")
        if name == "daily":
            from traderharness.data.daily_coverage import daily_integrity
            from traderharness.data.daily_gaps import earliest_daily_gap

            integrity = daily_integrity(manager.root, end=target, codes=codes)
            repair_windows[name] = integrity["repair_windows"]
            invalid = integrity["first_invalid_date"]
            if invalid and date.fromisoformat(invalid) < start:
                start = date.fromisoformat(invalid)
                warnings.append(f"{integrity['invalid_daily_rows']} 条已有日线价格或量额无效，将按月份重新验证和修复。")
            absent = integrity.get("first_missing_date")
            if absent and date.fromisoformat(absent) < start:
                start = date.fromisoformat(absent)
                warnings.append(
                    f"{integrity['missing_session_count']} 个官方交易日没有日线记录，将连同无效历史行按月份修复。"
                )
            stock_gap = integrity.get("first_missing_stock_date")
            if stock_gap:
                start = min(start, date.fromisoformat(stock_gap))
                warnings.append(
                    f"{integrity['missing_daily_stock_days']} 个已有分钟记录的证券日没有对应日线，"
                    "将重新向日线来源核验。"
                )
            gap = earliest_daily_gap(manager.root, codes)
            if gap and date.fromisoformat(gap) < start:
                start = date.fromisoformat(gap)
                warnings.append("日线包含此前未完成的缺口；会复用成功数据，只下载缺失部分。")
        if name == "5min":
            from traderharness.data.minute_coverage import minute_coverage
            from traderharness.data.minute_gaps import earliest_minute_gap
            from traderharness.data.minute_integrity import minute_integrity

            actual = minute_coverage(manager.root, end=target, codes=codes)
            repair_windows[name] = actual["repair_windows"]
            actual_gap = actual.get("first_missing_date")
            if actual_gap and (not last or date.fromisoformat(actual_gap) < start):
                start = date.fromisoformat(actual_gap)
                warnings.append(
                    f"发现 {actual['missing_stock_days']} 个日线有成交但分钟整日缺失的证券日，将按所列月份分块修复。"
                )
            gap = earliest_minute_gap(manager.root, codes)
            if gap and date.fromisoformat(gap) < start:
                start = date.fromisoformat(gap)
                warnings.append("分钟数据包含此前未通过质量校验或未补齐的日期；会从缺口继续，文件末日不代表完整。")
            known_starts = [sources[key]["first_date"] for key in ("daily", "5min") if sources[key]["first_date"]]
            if known_starts:
                integrity = minute_integrity(manager.root, min(known_starts), target, codes)
                invalid = integrity.get("first_invalid_date")
                if invalid:
                    start = min(start, date.fromisoformat(invalid))
                    repair_windows[name].extend(integrity["repair_windows"])
                    repair_windows[name].sort(key=lambda window: (window["start_date"], window["end_date"]))
                    warnings.append(
                        f"发现 {integrity['invalid_minute_stock_days']} 个已有分钟记录的证券日未通过完整性或日线对账；"
                        "已纳入修复月份，原始记录与冲突证据保留。"
                    )
        bounds = {"start_date": str(start), "end_date": str(target)}
        ranges[name] = bounds
        check = manager.check([name], **bounds, codes=codes)["checks"][0]
        checks.append({**check, **bounds})
    if not codes and any(name in selected for name in {"daily", "5min", "valuation", "fundamentals", "dividends"}):
        warnings.append(
            "日线按每日沪深全市场响应发现新上市证券；其他数据仍需核实证券范围。较长区间的分钟采集可能耗时较久。"
        )
    start, end = min(x["start_date"] for x in ranges.values()), max(x["end_date"] for x in ranges.values())
    return {
        "datasets": selected,
        "start_date": start,
        "end_date": end,
        "codes": codes,
        "ranges": ranges,
        "repair_windows": repair_windows,
        "scope": f"更新所选 {len(selected)} 类；各类区间如下" + (f" · {len(codes)} 只指定证券" if codes else ""),
        "warnings": warnings,
        "check": {
            "start_date": start,
            "end_date": end,
            "codes": codes,
            "checks": checks,
            "trading_days": len(
                catalog.TradingCalendar(strict=True).get_trading_days(
                    date.fromisoformat(start), date.fromisoformat(end)
                )
            ),
            "scope": "各数据类型按各自标注的区间核对；完成后仍须执行策略预检。",
        },
    }
