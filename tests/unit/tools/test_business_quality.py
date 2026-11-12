from datetime import date
from types import SimpleNamespace

import pandas as pd
import pytest

from traderharness.tools.business import handle_get_business_segments


def context(rows, version="v13"):
    return SimpleNamespace(
        current_date=date(2025, 9, 18),
        tool_contract_version=version,
        tool_call_cache={"_business_segments_data": pd.DataFrame(rows)},
        preloaded_daily={"600001": pd.DataFrame({"close": [10]})},
    )


def row(**kwargs):
    return {
        "stock_code": "600001",
        "report_date": "2025-06-30",
        "pub_date": "2025-08-31",
        "segment_type": "产品",
        "segment_name": "",
        "revenue_pct": None,
        **kwargs,
    }


@pytest.mark.asyncio
async def test_unusable_business_is_explicit_and_cannot_count_as_direct_evidence():
    result = await handle_get_business_segments({"stock_code": "600001"}, context([row()]))
    assert result["data_quality"]["status"] == "unavailable"
    assert result["usable_for_direct_business_fit"] is False
    assert result["segments"] == []
    assert "get_announcement_evidence" in result["data_quality"]["next_tools"]


@pytest.mark.asyncio
async def test_partial_named_business_retains_usable_text_without_fabricating_ratio():
    result = await handle_get_business_segments({"stock_code": "600001"}, context([row(segment_name="产品甲")]))
    assert result["data_quality"]["status"] == "partial"
    assert result["usable_for_direct_business_fit"] is True
    assert result["segments"][0]["name"] == "产品甲"
    assert result["segments"][0]["revenue_pct"] is None


@pytest.mark.asyncio
async def test_newly_collected_historical_report_is_not_visible_in_the_past():
    ctx = context([row(), row(segment_name="未来补齐信息", pub_date="2026-09-07")])
    result = await handle_get_business_segments({"stock_code": "600001"}, ctx)
    assert result["data_quality"]["status"] == "unavailable"
    assert "未来补齐信息" not in str(result)


@pytest.mark.asyncio
async def test_v12_replay_keeps_original_business_payload():
    result = await handle_get_business_segments({"stock_code": "600001"}, context([row()], "v12"))
    assert "data_quality" not in result
    assert result["segments"] == [{"type": "产品", "name": "", "revenue_pct": None, "gross_margin": None}]


@pytest.mark.asyncio
async def test_latest_visible_revision_replaces_earlier_rows_without_future_leak():
    ctx = context([
        row(segment_name="旧名称", pub_date="2025-08-01"),
        row(segment_name="现名称", revenue_pct=0.8),
        row(segment_name="未来名称", pub_date="2025-09-19"),
    ])
    result = await handle_get_business_segments({"stock_code": "600001"}, ctx)
    assert [segment["name"] for segment in result["segments"]] == ["现名称"]
    assert result["data_quality"]["status"] == "ready"
