from types import SimpleNamespace

import pytest

from traderharness.tools.control import handle_complete_phase
from traderharness.tools.research_gaps import record_research_check


def context():
    return SimpleNamespace(
        tool_contract_version="v13", current_phase="open_window", _current_sub_window="open_1", tool_call_cache={}
    )


def completion(status="needs_query"):
    return {
        "decision": "monitor",
        "summary": "主营信息需要核验",
        "research_gaps": [
            {
                "condition": "主营与主题关联",
                "tool_name": "get_business_segments",
                "stock_code": "600001",
                "status": status,
            }
        ],
    }


@pytest.mark.asyncio
async def test_queryable_gap_cannot_be_carried_forward_without_checking():
    ctx = context()
    rejected = await handle_complete_phase(completion(), ctx)
    assert rejected["success"] is False
    assert rejected["error_code"] == "research_gap_unchecked"
    record_research_check("get_business_segments", {"stock_code": "600002"}, {"segments": []}, ctx)
    assert (await handle_complete_phase(completion(), ctx))["success"] is False
    record_research_check(
        "get_business_segments", {"stock_code": "600001"}, {"data_quality": {"status": "unavailable"}}, ctx
    )
    accepted = await handle_complete_phase(completion("data_unavailable"), ctx)
    assert accepted["success"] is True
    assert accepted["research_gaps"][0]["status"] == "data_unavailable"


@pytest.mark.asyncio
async def test_fabricated_unavailability_is_not_accepted():
    result = await handle_complete_phase(completion("data_unavailable"), context())
    assert result["success"] is False


@pytest.mark.asyncio
async def test_waiting_for_market_does_not_force_redundant_calls_or_orders():
    params = {
        "decision": "no_trade",
        "summary": "价格未满足策略条件",
        "research_gaps": [{"condition": "价格确认", "status": "waiting_market"}],
    }
    assert (await handle_complete_phase(params, context()))["success"] is True


@pytest.mark.asyncio
async def test_legacy_completion_payload_does_not_change():
    ctx = context()
    ctx.tool_contract_version = "v12"
    assert "research_gaps" not in await handle_complete_phase(completion(), ctx)
