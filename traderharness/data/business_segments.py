"""Business-segment ingestion and quality checks, outside the trading loop."""

from __future__ import annotations

import math
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

SOURCE_COLUMNS = {
    "REPORT_DATE": "报告日期",
    "MAINOP_TYPE": "分类类型",
    "ITEM_NAME": "主营构成",
    "MAIN_BUSINESS_INCOME": "主营收入",
    "MBI_RATIO": "收入比例",
    "MAIN_BUSINESS_COST": "主营成本",
    "MBC_RATIO": "成本比例",
    "MAIN_BUSINESS_RPOFIT": "主营利润",
    "MBR_RATIO": "利润比例",
    "GROSS_RPOFIT_RATIO": "毛利率",
}
VALUE_COLUMNS = {
    "revenue": "主营收入",
    "revenue_pct": "收入比例",
    "cost": "主营成本",
    "cost_pct": "成本比例",
    "profit": "主营利润",
    "profit_pct": "利润比例",
    "gross_margin": "毛利率",
}
SNAPSHOT_FILENAME = "business_segments_v2.parquet"


def finite_number(value):
    if value is None or value is pd.NA:
        return None
    text = str(value).strip().replace(",", "")
    try:
        number = float(text.rstrip("%")) / (100 if text.endswith("%") else 1)
    except (ValueError, TypeError):
        return None
    return number if math.isfinite(number) else None


def normalize_segments(frame: pd.DataFrame, code: str, *, observed_on: date) -> list[dict]:
    """Keep fractions as fractions; never backdate an unversioned web snapshot.

    The endpoint supplies reporting periods, not the first-public version of each
    fact. Availability starts the following day because the engine uses dates,
    not source capture times; same-day exposure could leak an afternoon update.
    Archived original disclosures can be ingested separately with their actual
    publication provenance; an estimated regulatory deadline is not provenance.
    """
    required = {"报告日期", "分类类型", "主营构成", "主营收入", "收入比例"}
    missing = required - set(frame.columns)
    if missing:
        raise ValueError("主营数据接口字段缺失: " + ", ".join(sorted(missing)))
    records = []
    for row in frame.to_dict("records"):
        report = pd.to_datetime(row["报告日期"], errors="coerce")
        name = row["主营构成"]
        if pd.isna(report) or pd.isna(name) or not str(name).strip():
            raise ValueError("主营数据存在空的报告日期或主营构成，未写入数据集")
        if report.date() > observed_on:
            raise ValueError("报告日期晚于采集日期，未写入数据集")
        segment_type = str(row["分类类型"])
        records.append(
            {
                "stock_code": str(code).zfill(6),
                "report_date": report.date().isoformat(),
                "pub_date": (observed_on + timedelta(days=1)).isoformat(),
                "observed_on": observed_on.isoformat(),
                "availability_basis": "observed_snapshot",
                "segment_type": {"1": "按行业分类", "2": "按产品分类", "3": "按地区分类"}.get(
                    segment_type, segment_type
                ),
                "segment_name": str(name).strip(),
                **{key: finite_number(row.get(column)) for key, column in VALUE_COLUMNS.items()},
            }
        )
    return records


def inspect_segments(frame: pd.DataFrame, *, as_of: str | None = None) -> dict:
    if frame.empty:
        return {"status": "unavailable", "rows": 0, "named_rows": 0, "ratio_rows": 0, "usable_stocks": 0}
    if as_of is not None:
        if "pub_date" not in frame:
            return {"status": "unavailable", "rows": len(frame), "named_rows": 0, "ratio_rows": 0, "usable_stocks": 0}
        frame = frame[frame["pub_date"].astype(str) <= as_of]
        if not frame.empty and {"stock_code", "report_date"} <= set(frame.columns):
            latest = frame.groupby("stock_code")["report_date"].transform("max")
            frame = frame[frame["report_date"] == latest]
            revision = frame.groupby("stock_code")["pub_date"].transform("max")
            frame = frame[frame["pub_date"] == revision]
    names = frame.get("segment_name", pd.Series("", index=frame.index)).fillna("").astype(str).str.strip().ne("")
    ratios = frame.get("revenue_pct", pd.Series(None, index=frame.index, dtype=object)).map(finite_number).notna()
    named_count, ratio_count = int(names.sum()), int((names & ratios).sum())
    return {
        "status": "unavailable" if not named_count else "ready" if ratio_count == len(frame) else "partial",
        "rows": len(frame),
        "named_rows": named_count,
        "ratio_rows": ratio_count,
        "usable_stocks": int(frame.loc[names, "stock_code"].nunique()) if "stock_code" in frame else 0,
    }


def load_segments(dataset_root: Path, *, include_snapshots: bool) -> pd.DataFrame:
    """Preload once; old contracts retain the exact original dataset."""
    paths = [dataset_root / "business_segments.parquet"]
    if include_snapshots:
        paths.append(dataset_root / SNAPSHOT_FILENAME)
    frames = [pd.read_parquet(path) for path in paths if path.is_file()]
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
