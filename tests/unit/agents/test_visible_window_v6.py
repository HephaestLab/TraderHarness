from datetime import date, datetime
from decimal import Decimal
from types import SimpleNamespace

import pandas as pd

from traderharness.core.masking import DateMasker


def test_v6_window_refresh_never_exposes_later_window_prices():
    from traderharness.agents.window_context import refresh_trading_window
    from traderharness.core.engine import MarketData, TradingBus
    from traderharness.core.events import EventBus
    from traderharness.core.market_profile import AShareProfile
    from traderharness.core.portfolio import Portfolio

    market = MarketData()
    market._5min_data["600519"] = pd.DataFrame(
        {
            "date": [date(2024, 3, 5)] * 3,
            "datetime": [datetime(2024, 3, 5, 9, 50), datetime(2024, 3, 5, 10), datetime(2024, 3, 5, 15)],
            "close": [10, 20, 30],
        }
    )
    bus = TradingBus(market, AShareProfile(), Portfolio(Decimal("1000")), EventBus())
    bus._set_date(date(2024, 3, 5))
    ctx = SimpleNamespace(
        _bus=bus,
        current_date=date(2024, 3, 5),
        portfolio=bus.portfolio,
        tool_call_cache={"watchlist": {"600519": "test"}},
        tool_contract_version="v6",
    )
    refresh_trading_window(ctx, window="open_1")
    assert ctx.execution_price["600519"] == Decimal("10")
    assert len(ctx.window_minutes["600519"]) == 1
    refresh_trading_window(ctx, window="open_2")
    assert ctx.execution_price["600519"] == Decimal("20")
    assert len(ctx.window_minutes["600519"]) == 2


def test_codex_phase_metadata_obeys_date_mask():
    from traderharness.codex.client import ExternalDecisionClient

    client = ExternalDecisionClient(agent_id="test", gateway=SimpleNamespace())
    client.prepare_turn(
        SimpleNamespace(
            current_date=date(2024, 3, 5),
            current_phase="open_window",
            _current_sub_window="open_1",
            date_masker=DateMasker(date(2024, 3, 5)),
            tool_contract_version="v6",
        )
    )
    assert client._phase["date"] == "D+0"


def test_portfolio_keeps_all_positions_despite_verbose_decision_plans():
    import json

    from traderharness.agents.loop import _serialize_tool_result

    result = {
        "cash": 100,
        "position_count": 5,
        "positions": [
            {
                "stock_code": f"SHM-00000{i}",
                "quantity": 100,
                "current_price": 10,
                "position_plan": {"decision_card": {"thesis": "long evidence " * 300}},
            }
            for i in range(5)
        ],
    }
    displayed = json.loads(_serialize_tool_result(result, contract_version="v6"))
    assert len(displayed["positions"]) == 5
    assert all(item["quantity"] == 100 for item in displayed["positions"])


def test_opaque_evidence_can_cross_masking_boundary_twice_without_identity_damage():
    from traderharness.core.entity_masking import EntityMasker

    # A real code intentionally collides with an opaque suffix.
    masker = EntityMasker(["000001", "300001", "600519"], style="opaque", safe_egress=True)
    visible = masker.mask_text("300001 and 公司-600225")
    assert "600225" not in visible
    assert masker.mask_text(visible) == visible


def test_strict_break_does_not_trigger_on_equal_price():
    from traderharness.core.engine import TradingBus

    order = {"trigger_price": 8.33, "comparator": "price_lt"}
    assert not TradingBus._condition_matches(order, Decimal("8.33"))
    assert TradingBus._condition_matches(order, Decimal("8.32"))
