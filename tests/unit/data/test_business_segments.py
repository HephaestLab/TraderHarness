from datetime import date

import pandas as pd
import pytest

from traderharness.data.business_segments import inspect_segments, normalize_segments


def source_rows():
    return pd.DataFrame(
        [
            {
                "报告日期": date(2025, 6, 30),
                "分类类型": "按产品分类",
                "主营构成": name,
                "主营收入": revenue,
                "收入比例": ratio,
                "主营成本": revenue / 2,
                "成本比例": ratio,
                "主营利润": revenue / 2,
                "利润比例": ratio,
                "毛利率": 0.5,
            }
            for name, revenue, ratio in [("产品甲", 600000000, 0.6), ("产品乙", 400000000, 0.4)]
        ]
    )


def test_provider_columns_keep_distinct_segments_and_ratio_units():
    rows = normalize_segments(source_rows(), "600001", observed_on=date(2026, 9, 7))
    assert [r["segment_name"] for r in rows] == ["产品甲", "产品乙"]
    assert [r["revenue_pct"] for r in rows] == [0.6, 0.4]
    assert rows[0]["revenue"] == 600000000
    assert rows[0]["gross_margin"] == 0.5
    # Unversioned current API responses cannot be backdated to a guessed deadline.
    assert rows[0]["pub_date"] == "2026-09-08"
    assert rows[0]["availability_basis"] == "observed_snapshot"


def test_schema_drift_is_a_failure_not_a_successful_empty_dataset():
    with pytest.raises(ValueError, match="主营构成"):
        normalize_segments(source_rows().drop(columns="主营构成"), "600001", observed_on=date(2026, 9, 7))


def test_missing_values_and_percentage_strings_are_explicit():
    frame = source_rows()
    frame["收入比例"] = ["60%", None]
    frame["主营收入"] = frame["主营收入"].astype(float)
    frame.loc[1, "主营收入"] = float("inf")
    rows = normalize_segments(frame, "600001", observed_on=date(2026, 9, 7))
    assert rows[0]["revenue_pct"] == 0.6
    assert rows[1]["revenue_pct"] is None
    assert rows[1]["revenue"] is None
    assert inspect_segments(pd.DataFrame(rows))["status"] == "partial"


def test_all_empty_business_rows_are_unavailable():
    quality = inspect_segments(
        pd.DataFrame(
            [
                {"stock_code": "600001", "segment_name": "", "revenue_pct": None},
                {"stock_code": "600002", "segment_name": None, "revenue_pct": None},
            ]
        )
    )
    assert quality["status"] == "unavailable"
    assert quality["named_rows"] == 0
    assert quality["usable_stocks"] == 0


def test_coverage_uses_latest_visible_revision_of_latest_report():
    rows = normalize_segments(source_rows(), "600001", observed_on=date(2026, 9, 7))
    earlier = {**rows[0], "pub_date": "2026-09-01", "segment_name": "", "revenue_pct": None}
    future = {**rows[0], "pub_date": "2026-10-01", "segment_name": "未来版本"}
    frame = pd.DataFrame([earlier, *rows, future])
    assert inspect_segments(frame, as_of="2026-09-07")["status"] == "unavailable"
    quality = inspect_segments(frame, as_of="2026-09-08")
    assert quality["status"] == "ready"
    assert quality["rows"] == 2


def test_partial_collection_preserves_other_stocks_and_previous_revisions(tmp_path, monkeypatch):
    import sys

    from traderharness.data import business_collector

    output = tmp_path / "business_segments_v2.parquet"
    previous = normalize_segments(source_rows(), "600002", observed_on=date(2026, 9, 1))
    pd.DataFrame(previous).to_parquet(output, index=False)
    monkeypatch.setattr(business_collector, "fetch_one_stock", lambda code: source_rows())
    monkeypatch.setattr(sys, "argv", ["collect", "--output", str(output), "--codes", "600001", "--delay", "0"])
    assert business_collector.main() == 0
    written = pd.read_parquet(output)
    assert set(written.stock_code) == {"600001", "600002"}
    retained = written[written.stock_code == "600002"].to_dict("records")
    assert retained == sorted(previous, key=lambda row: row["segment_name"])
