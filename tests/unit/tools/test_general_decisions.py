"""General strategies cite observed tool evidence without inventing a narrative."""

from datetime import date

import pytest

from tests.unit.tools.test_trading_plan import _buy_args, _ctx
from traderharness.agents.agent_card import AgentCard, validate_card_data
from traderharness.tools.registry import ToolDefinition, ToolRegistry
from traderharness.tools.trading import PLACE_ORDER


def _registry(ctx):
    ctx.require_decision_card = True
    ctx.decision_card_profile = "general"
    ctx.strategy_rule_ids = frozenset({"entry", "exit", "sizing"})
    registry = ToolRegistry(contract_version="v5")

    async def quote(params, context):
        return {"stock_code": params["stock_code"], "close": 10.0}

    registry.register(
        ToolDefinition(
            name="get_stock_price",
            description="Visible price",
            parameters={"type": "object", "properties": {"stock_code": {"type": "string"}}, "required": ["stock_code"]},
            handler=quote,
        )
    )
    registry.register(PLACE_ORDER)
    return registry


def _card(evidence_id):
    return {
        "decision": "trade",
        "rule_ids": ["entry", "sizing"],
        "evidence_ids": [evidence_id],
        "thesis": "Price crossed the frozen threshold.",
        "why_now": "Visible close is 10.00.",
        "sizing_rationale": "Within the position limit.",
        "invalidation": "Exit below 9.40.",
        "counter_evidence": "Breakout may fail.",
        "abstention_case": "Stay in cash if volume confirmation is absent.",
    }


def test_missing_numeric_evidence_is_explicit_null_in_v8_and_does_not_corrupt_original():
    import json
    import math

    from traderharness.tools.decision_evidence import attach_evidence

    ctx, _ = _ctx(minimum_holding_days=0)
    _registry(ctx)
    ctx.tool_contract_version = "v8"
    original = {"result": {"rows": [{"price": 10.0, "change_pct": float("nan")}], "infinity": float("inf")}}
    output = attach_evidence("execute_code", {}, original, ctx)
    assert output["result"]["rows"][0]["change_pct"] is None
    assert output["result"]["infinity"] is None
    assert output["non_finite_values_as_null"] is True
    assert math.isnan(original["result"]["rows"][0]["change_pct"])
    json.dumps(output, allow_nan=False)
    assert attach_evidence("execute_code", {}, original, ctx)["evidence_id"] == output["evidence_id"]
    ctx.tool_contract_version = "v7"
    with pytest.raises(ValueError):
        attach_evidence("execute_code", {}, original, ctx)


@pytest.mark.asyncio
async def test_price_strategy_buys_and_sells_with_observed_evidence_only():
    ctx, bus = _ctx(minimum_holding_days=0)
    registry = _registry(ctx)
    result = await registry.execute("get_stock_price", {"stock_code": "600519"}, ctx)
    assert result.get("evidence_id"), result
    repeated = await registry.execute("get_stock_price", {"stock_code": "600519"}, ctx)
    assert repeated["evidence_id"] == result["evidence_id"]
    order = _buy_args() | {"decision_card": _card(result["evidence_id"])}
    bought = await registry.execute("place_order", order, ctx)
    assert bought["success"], bought
    assert ctx.trade_results[-1]["decision_evidence_snapshot"][0]["tool"] == "get_stock_price"
    assert ctx.trade_results[-1]["decision_card"]["rule_ids"] == ["entry", "sizing"]

    bus.current_date = date(2024, 3, 4)
    sell = {"action": "sell", "stock_code": "600519", "quantity": 0, "reasoning": "Exit rule"}
    refused = await registry.execute("place_order", sell, ctx)
    assert not refused["success"]
    sold = await registry.execute("place_order", sell | {"decision_card": _card(result["evidence_id"])}, ctx)
    assert sold["success"], sold


@pytest.mark.asyncio
async def test_unseen_evidence_and_unknown_strategy_rule_cannot_reach_matching():
    ctx, bus = _ctx()
    registry = _registry(ctx)
    args = _buy_args() | {"decision_card": _card("ev-fabricated")}
    result = await registry.execute("place_order", args, ctx)
    assert result["error_code"] == "decision_card_unseen_evidence", result
    quote = await registry.execute("get_stock_price", {"stock_code": "600519"}, ctx)
    args["decision_card"] = _card(quote["evidence_id"]) | {"rule_ids": ["invented-rule"]}
    result = await registry.execute("place_order", args, ctx)
    assert result["error_code"] == "decision_card_unknown_rule", result
    assert bus.calls == 0


def test_card_profile_is_explicit_and_legacy_serialization_unchanged():
    raw = {"id": "price-only", "name": "Price only", "persona": "Trade visible prices."}
    legacy = AgentCard.from_dict(raw).to_dict()
    assert "decision_card_profile" not in legacy
    general = validate_card_data(raw | {"decision_card_profile": "general"}).to_dict()
    assert general.get("decision_card_profile") == "general"
    with pytest.raises(ValueError, match="decision_card_profile"):
        validate_card_data(raw | {"decision_card_profile": "anything"})


def test_general_agent_receives_frozen_rules_without_narrative_execution_contract(monkeypatch):
    from unittest.mock import MagicMock

    from traderharness.agents.tool_agent import ToolAgent

    card = AgentCard(
        id="price-only",
        name="Price only",
        require_decision_card=True,
        decision_card_profile="general",
        sandbox_pre_market_only=True,
        strategy_spec={"entry": {"threshold": 10}, "exit": "stop"},
    )
    monkeypatch.setattr("traderharness.agents.agent_card.load_card", lambda _: card)
    agent = ToolAgent.from_card(card.id, MagicMock())
    assert agent.decision_card_profile == "general"
    assert "entry.threshold" in agent.strategy_rule_ids
    assert "General strategy decision evidence" in agent._system_prompt
    assert "candidate_role=" not in agent._system_prompt
