"""Conditional-order tools expose audited state without bypassing masking."""

import json
from datetime import date
from decimal import Decimal

import pandas as pd
import pytest

from traderharness.agents.loop import _serialize_tool_result
from traderharness.core.engine import MarketData, TradingBus
from traderharness.core.entity_masking import EntityMasker
from traderharness.core.events import EventBus
from traderharness.core.market_profile import AShareProfile
from traderharness.core.portfolio import Portfolio
from traderharness.tools.conditional_orders import (
    LIST_CONDITIONAL_ORDERS,
    MANAGE_CONDITIONAL_ORDER,
)
from traderharness.tools.registry import ToolContext, ToolRegistry


def _context() -> ToolContext:
    market = MarketData()
    market._data["600519"] = pd.DataFrame(
        {"date": [date(2024, 3, 4)], "open": [10], "high": [10], "low": [10], "close": [10], "volume": [1]}
    )
    portfolio = Portfolio(Decimal("1000000"))
    portfolio.buy("600519", "贵州茅台", Decimal("10"), 100, date(2024, 3, 4))
    bus = TradingBus(market, AShareProfile(), portfolio, EventBus())
    bus._set_date(date(2024, 3, 5))
    ctx = ToolContext(
        current_date=date(2024, 3, 5),
        current_phase="pre_market",
        portfolio=portfolio,
        initial_cash=Decimal("1000000"),
        agent_id="agent",
        day_index=1,
        _bus=bus,
    )
    ctx.entity_masker = EntityMasker(
        ["600519", "600000"],
        names={"600519": "贵州茅台", "600000": "浦发银行"},
        seed=1,
    )
    return ctx


@pytest.mark.asyncio
async def test_create_list_and_raise_protective_stop_with_masking():
    ctx = _context()
    registry = ToolRegistry()
    registry.register(MANAGE_CONDITIONAL_ORDER)
    registry.register(LIST_CONDITIONAL_ORDERS)
    code = ctx.entity_masker.mask_code("600519")

    created = await registry.execute(
        "manage_conditional_order",
        {
            "operation": "create",
            "action": "sell",
            "stock_code": code,
            "quantity": 0,
            "comparator": "price_lte",
            "trigger_price": 9.4,
            "protective": True,
            "reasoning": "structural stop",
        },
        ctx,
    )
    updated = await registry.execute(
        "manage_conditional_order",
        {
            "operation": "update",
            "order_id": created["order"]["order_id"],
            "trigger_price": 9.8,
            "reasoning": "confirmed higher low",
        },
        ctx,
    )
    listed = await registry.execute("list_conditional_orders", {"status": "active"}, ctx)

    assert created["success"] is True
    assert updated["success"] is True
    assert listed["orders"][0]["stock_code"] == code
    assert listed["orders"][0]["trigger_price"] == 9.8


@pytest.mark.asyncio
async def test_v5_uses_relative_expiry_on_input_and_output():
    ctx = _context()
    ctx.tool_contract_version = "v5"
    registry = ToolRegistry(contract_version="v5")
    registry.register(MANAGE_CONDITIONAL_ORDER)
    registry.register(LIST_CONDITIONAL_ORDERS)
    code = ctx.entity_masker.mask_code("600519")

    created = await registry.execute(
        "manage_conditional_order",
        {
            "operation": "create",
            "action": "sell",
            "stock_code": code,
            "quantity": 0,
            "comparator": "price_lte",
            "trigger_price": 9.4,
            "protective": True,
            "expires_in_trading_days": 5,
            "reasoning": "structural stop",
        },
        ctx,
    )
    listed = await registry.execute(
        "list_conditional_orders",
        {"status": "active"},
        ctx,
    )

    assert created["success"] is True
    assert created["order"]["expires_in_trading_days"] == 5
    assert "expires_day_index" not in created["order"]
    assert listed["orders"][0]["expires_in_trading_days"] == 5
    assert "expires_day_index" not in listed["orders"][0]


@pytest.mark.asyncio
async def test_v9_can_read_every_condition_and_lookup_one_without_losing_displayed_rows():
    ctx = _context()
    ctx.tool_contract_version = "v9"
    registry = ToolRegistry(contract_version="v9")
    registry.register(LIST_CONDITIONAL_ORDERS)
    for _ in range(20):
        ctx._bus.create_conditional_order(
            agent_id="agent", stock_code="600519", side="sell", quantity=0,
            comparator="price_lt", trigger_price=Decimal("9.4"), reasoning="frozen reason " * 500,
            protective=True,
        )
    ids = []
    offset = 0
    while offset is not None:
        result = await registry.execute("list_conditional_orders", {"status": "active", "offset": offset}, ctx)
        assert result["success"], result
        displayed = json.loads(_serialize_tool_result(result, contract_version="v9"))
        assert displayed["total"] == 20
        assert displayed["count"] == len(displayed["orders"]) == 5
        assert all(order["trigger_price"] == 9.4 and order["comparator"] == "price_lt" for order in displayed["orders"])
        ids.extend(order["order_id"] for order in displayed["orders"])
        offset = displayed["next_offset"]
    assert len(ids) == len(set(ids)) == 20
    single = await registry.execute("list_conditional_orders", {"status": "all", "order_id": ids[-1]}, ctx)
    assert single["count"] == single["total"] == 1
    assert single["orders"][0]["order_id"] == ids[-1]
    missing = await registry.execute("list_conditional_orders", {"order_id": "cond-absent"}, ctx)
    assert missing["orders"] == [] and missing["next_offset"] is None
    ctx.tool_contract_version = "v8"
    old_schema = LIST_CONDITIONAL_ORDERS.to_openai_schema(contract_version="v8", ctx=ctx)
    assert "offset" not in old_schema["function"]["parameters"]["properties"]
