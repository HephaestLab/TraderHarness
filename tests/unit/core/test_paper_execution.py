from datetime import date, datetime
from decimal import Decimal

import pandas as pd

from traderharness.core.engine import MarketData, TradingBus
from traderharness.core.events import EventBus
from traderharness.core.market_profile import AShareProfile
from traderharness.core.portfolio import Portfolio


def test_live_order_rejects_a_late_decision_and_records_actual_submission_time():
    from traderharness.core.paper_execution import MARKET_TIMEZONE, PaperExecutionPolicy

    now = [datetime(2026, 8, 21, 9, 36, 17, tzinfo=MARKET_TIMEZONE)]
    market = MarketData()
    market.load_5min(
        "600519",
        pd.DataFrame(
            {
                "date": [date(2026, 8, 21)],
                "datetime": pd.to_datetime(["2026-08-21 09:35"]),
                "close": [10.0],
                "volume": [10000],
            }
        ),
    )
    bus = TradingBus(market, AShareProfile(), Portfolio(Decimal("100000")), EventBus())
    bus._set_date(date(2026, 8, 21))
    bus._paper_execution = PaperExecutionPolicy(lambda: now[0])
    accepted = bus.place_order("paper", "600519", "buy", 100, window="open_1")
    assert accepted["success"]
    assert accepted["trade"]["execution_time"] == "09:36:17"
    assert accepted["trade"]["quote_as_of"].startswith("2026-08-21T09:35:00")

    fresh_bus = TradingBus(market, AShareProfile(), Portfolio(Decimal("100000")), EventBus())
    fresh_bus._set_date(date(2026, 8, 21))
    fresh_bus._paper_execution = bus._paper_execution
    now[0] = now[0].replace(minute=41)
    assert fresh_bus.place_order("paper", "600519", "buy", 100, window="open_1")["error_code"] == "stale_paper_quote"
    now[0] = now[0].replace(minute=51)
    assert fresh_bus.place_order("paper", "600519", "buy", 100, window="open_1")["error_code"] == "paper_window_expired"
    assert fresh_bus.trade_history == []


def test_live_conditions_activate_after_creation_and_evaluate_each_bar_once():
    from traderharness.core.paper_execution import MARKET_TIMEZONE, PaperExecutionPolicy

    now = [datetime(2026, 8, 21, 9, 36, tzinfo=MARKET_TIMEZONE)]
    market = MarketData()
    market.load_5min(
        "600519",
        pd.DataFrame(
            {
                "date": [date(2026, 8, 21)] * 2,
                "datetime": pd.to_datetime(["2026-08-21 09:35", "2026-08-21 09:40"]),
                "close": [10.0, 10.1],
                "volume": [10000, 10000],
            }
        ),
    )
    bus = TradingBus(market, AShareProfile(), Portfolio(Decimal("100000")), EventBus())
    bus._set_date(date(2026, 8, 21))
    bus._paper_execution = PaperExecutionPolicy(lambda: now[0])
    order = bus.create_conditional_order(
        agent_id="paper",
        stock_code="600519",
        side="buy",
        quantity=100,
        comparator="price_gte",
        trigger_price=Decimal("10"),
        created_phase="open_1",
        reasoning="breakout",
    )
    assert order["active_after_minute"] == 9 * 60 + 36
    now[0] = now[0].replace(minute=41)
    events = bus.process_conditional_orders("paper", "paper")
    assert len(events) == 1 and events[0]["success"]
    assert events[0]["trade"]["price"] == Decimal("10.10")
    assert bus.process_conditional_orders("paper", "paper") == []
