"""One bounded quality contract for incoming and canonical valuation rows.

Negative earnings/book-value ratios are valid. Missing individual indicators
remain missing. Only actual positive-volume daily anchors require at least one
usable numeric indicator; suspended and unanchored rows do not create gaps.
"""

from pathlib import Path

import duckdb

NUMERIC_FIELDS = ("turn", "pe_ttm", "pb_mrq", "ps_ttm")


def _literal(value):
    return "'" + str(value).replace("'", "''") + "'"


def _inspect(con, root, *, start=None, end=None, codes=None):
    types = {row[0]: row[1] for row in con.execute("DESCRIBE valuation_raw").fetchall()}
    columns = set(types)
    if {"stock_code", "date"} - columns:
        raise ValueError("估值缺少证券代码或日期字段")
    where = []
    if start is not None:
        where.append(f"(TRY_CAST(date AS DATE) BETWEEN {_literal(start)} AND {_literal(end)} "
                     "OR TRY_CAST(date AS DATE) IS NULL)")
    if codes:
        where.append("CAST(stock_code AS VARCHAR) IN (" + ",".join(_literal(code) for code in codes) + ")")
    projection = ["CAST(stock_code AS VARCHAR) AS stock_code", "TRY_CAST(date AS DATE) AS trade_day",
                  "TRY_CAST(date AS TIMESTAMP) AS observed_time"]
    bad_numbers = []
    for field in NUMERIC_FIELDS:
        if field in columns:
            value = f"TRY_CAST({field} AS DOUBLE)"
            projection.append(f"{value} AS {field}")
            bad_numbers.append(f"({field} IS NOT NULL AND ({value} IS NULL OR NOT isfinite({value})))")
        else:
            projection.append(f"NULL::DOUBLE AS {field}")
    projection.append(("is_st IS NULL" if "is_st" in columns else "true") + " AS missing_st")
    # The writer's bool conversion treats every nonempty string as true. Do not
    # permit textual ST flags to acquire a different meaning during storage.
    st_type = types.get("is_st", "")
    st_numeric = st_type in {"TINYINT", "SMALLINT", "INTEGER", "BIGINT", "HUGEINT",
                            "UTINYINT", "USMALLINT", "UINTEGER", "UBIGINT", "UHUGEINT",
                            "FLOAT", "DOUBLE"} or st_type.startswith("DECIMAL(")
    if st_type == "BOOLEAN" or st_numeric:
        bad_st = "is_st IS NOT NULL AND (TRY_CAST(is_st AS DOUBLE) NOT IN (0,1))"
    elif "is_st" in columns:
        bad_st = "is_st IS NOT NULL"
    else:
        bad_st = "false"
    projection.append(bad_st + " AS bad_st")
    projection.append((" OR ".join(bad_numbers) or "false") + " AS bad_numeric")
    con.execute("CREATE TEMP VIEW valuation_scope AS SELECT " + ",".join(projection)
                + " FROM valuation_raw" + (" WHERE " + " AND ".join(where) if where else ""))
    traded = "false"
    daily_join = ""
    daily = Path(root) / "daily.parquet" if root is not None else None
    if daily is not None and daily.is_file():
        con.read_parquet(str(daily)).create_view("valuation_daily")
        bounds = con.execute("SELECT min(trade_day),max(trade_day) FROM valuation_scope").fetchone()
        if all(value is not None for value in bounds):
            # Materialize the normalized join keys in a relation rather than a
            # correlated EXISTS: DuckDB can otherwise join only on stock_code
            # and evaluate the date cast after a years-by-years cross product.
            con.execute(
                "CREATE TEMP VIEW valuation_traded_keys AS SELECT DISTINCT "
                "CAST(stock_code AS VARCHAR) AS stock_code, TRY_CAST(date AS DATE) AS trade_day "
                "FROM valuation_daily WHERE volume>0 AND isfinite(volume) "
                f"AND TRY_CAST(date AS DATE) BETWEEN {_literal(bounds[0])} AND {_literal(bounds[1])}"
            )
            daily_join = (" LEFT JOIN valuation_traded_keys d "
                          "ON d.stock_code=v.stock_code AND d.trade_day=v.trade_day")
            traded = "d.trade_day IS NOT NULL"
    con.execute("CREATE TEMP VIEW valuation_observed AS SELECT v.*, " + traded + " AS traded, "
                "count(*) OVER(PARTITION BY v.stock_code,v.trade_day) AS key_count "
                "FROM valuation_scope v" + daily_join)
    key_invalid = ("NOT coalesce(regexp_full_match(stock_code,'[036][0-9]{5}'),false) "
                   "OR trade_day IS NULL OR observed_time IS NULL "
                   "OR observed_time<>CAST(trade_day AS TIMESTAMP)")
    all_missing = " AND ".join(f"NOT coalesce(isfinite({field}),false)" for field in NUMERIC_FIELDS)
    invalid = f"({key_invalid}) OR bad_numeric OR bad_st OR turn<0 OR key_count>1 OR (traded AND ({all_missing}))"
    expressions = [
        "count(*) AS valuation_rows",
        "count(*) FILTER(WHERE traded) AS trading_valuation_rows",
        "count(*) FILTER(WHERE NOT traded) AS unanchored_or_nontrading_valuation_rows",
        f"count(*) FILTER(WHERE {invalid}) AS invalid_valuation_rows",
        f"count(*) FILTER(WHERE {key_invalid}) AS invalid_valuation_key_rows",
        "count(*) FILTER(WHERE bad_numeric OR turn<0) AS invalid_valuation_numeric_rows",
        "count(*) FILTER(WHERE bad_st) AS invalid_valuation_st_rows",
        "count(*) FILTER(WHERE key_count>1) AS duplicate_valuation_rows",
        "count(DISTINCT(stock_code,trade_day)) FILTER(WHERE key_count>1) AS duplicate_valuation_keys",
        f"count(*) FILTER(WHERE traded AND ({all_missing})) AS all_missing_traded_valuation_rows",
    ]
    expressions.extend(f"count(*) FILTER(WHERE traded AND NOT coalesce(isfinite({field}),false)) AS missing_{field}"
                       for field in NUMERIC_FIELDS)
    expressions.append("count(*) FILTER(WHERE traded AND missing_st) AS missing_is_st")
    cursor = con.execute("SELECT " + ",".join(expressions) + " FROM valuation_observed")
    result = dict(zip((column[0] for column in cursor.description), cursor.fetchone(), strict=True))
    missing = {field: result.pop("missing_" + field) for field in (*NUMERIC_FIELDS, "is_st")}
    result["field_quality"] = dict(
        rows=result["trading_valuation_rows"], missing_by_field=missing,
        complete=bool(result["trading_valuation_rows"]) and not any(missing.values()),
        meaning="仅统计有实际成交日线的估值记录；单项指标可为空，负估值合法，不代表历史修订版本齐全。",
    )
    result["fields_complete"] = result["field_quality"]["complete"]
    return result


def inspect_valuation(root, paths, *, start=None, end=None, codes=None):
    """Read canonical Parquet with bounded SQL, never a full pandas load."""
    with duckdb.connect(config={"memory_limit": "512MB", "threads": 1,
                                "preserve_insertion_order": False}) as con:
        con.read_parquet([str(path) for path in paths], union_by_name=True).create_view("valuation_raw")
        return _inspect(con, root, start=start, end=end, codes=codes)


def validate_valuation_delta(frame, *, root=None):
    """Reject invalid observations before batch checkpoint or canonical commit."""
    with duckdb.connect(config={"memory_limit": "512MB", "threads": 1,
                                "preserve_insertion_order": False}) as con:
        con.register("valuation_raw", frame)
        quality = _inspect(con, root)
    if quality["invalid_valuation_rows"]:
        raise ValueError(
            "估值质量校验失败："
            f"非法数值 {quality['invalid_valuation_numeric_rows']} 行，"
            f"非法 ST 标记 {quality['invalid_valuation_st_rows']} 行，"
            f"重复证券日 {quality['duplicate_valuation_keys']} 个，"
            f"成交日四项指标全空 {quality['all_missing_traded_valuation_rows']} 行，"
            f"非法主键 {quality['invalid_valuation_key_rows']} 行。"
        )
    return quality
