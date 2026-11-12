"""Account continuity uses the real bus and agent state, with fixture prices only."""

from datetime import date
from decimal import Decimal
from types import SimpleNamespace

from traderharness.agents.tool_agent import ToolAgent
from traderharness.core.calendar import TradingCalendar
from traderharness.core.engine import MarketData, TradingBus
from traderharness.core.events import EventBus
from traderharness.core.market_profile import AShareProfile
from traderharness.core.paper_account import PaperAccountStore
from traderharness.core.portfolio import Portfolio


def _environment():
    agent = ToolAgent("strategy-v001", "Frozen", SimpleNamespace(), persistent_memory=True)
    bus = TradingBus(MarketData(), AShareProfile(), Portfolio(Decimal("10000")), EventBus())
    return agent, bus


def test_day_recovery_preserves_t1_orders_memory_and_global_day_index(tmp_path):
    from traderharness.core.paper_account import PaperAccountDay

    store = PaperAccountStore(tmp_path)
    account_id = store.create(name="test", card={"id": "strategy-v001"}, initial_cash=10000)["id"]
    owner = store.claim(account_id)
    agent, bus = _environment()
    day = PaperAccountDay(owner)
    day.attach(agent, bus)
    dividends = SimpleNamespace(process_day=lambda *_: [])
    calendar = TradingCalendar(strict=True)
    day.begin_day(agent, bus, date(2024, 3, 1), calendar, dividends)
    bus._portfolio.buy("600519", "fixture", Decimal("10"), 100, date(2024, 3, 1))
    bus._traded_today.add("600519")
    agent._memory.remember(date(2024, 3, 1), "Keep the frozen stop")
    agent._position_plans["600519"] = {"entry_day_index": 0, "original_structural_stop": 9}
    day.save(operation={"test_fixture": True})
    owner.release()

    owner = store.claim(account_id)
    recovered_agent, recovered_bus = _environment()
    recovered = PaperAccountDay(owner)
    recovered.attach(recovered_agent, recovered_bus)
    recovered.begin_day(recovered_agent, recovered_bus, date(2024, 3, 1), calendar, dividends)
    assert recovered_bus._traded_today == {"600519"}
    assert recovered_bus.portfolio.positions["600519"].sellable_quantity(date(2024, 3, 1)) == 0
    assert "Keep the frozen stop" in str(recovered_agent._memory.audit_events())
    assert recovered_agent._position_plans["600519"]["entry_day_index"] == 0

    calls = []
    dividends.process_day = lambda day, _: calls.append(day) or []
    recovered.begin_day(recovered_agent, recovered_bus, date(2024, 3, 5), calendar, dividends)
    assert recovered_bus._day_index == 2
    assert recovered_bus._traded_today == set()
    assert recovered_bus.portfolio.positions["600519"].sellable_quantity(date(2024, 3, 5)) == 100
    assert calls == [date(2024, 3, 4), date(2024, 3, 5)]
    owner.release()


def test_corporate_action_updates_protection_once_across_restart(tmp_path):
    import pandas as pd

    from traderharness.core.paper_account import PaperAccountDay
    from traderharness.data.dividend_manager import DividendManager

    store = PaperAccountStore(tmp_path)
    account_id = store.create(name="test", card={"id": "strategy-v001"}, initial_cash=10000)["id"]
    owner = store.claim(account_id)
    agent, bus = _environment()
    day = PaperAccountDay(owner)
    day.attach(agent, bus)
    dividends = DividendManager(tmp_path)
    dividends._dividends = pd.DataFrame(
        [
            {
                "stock_code": "600519",
                "ex_date": date(2024, 3, 4),
                "bonus_shares": 10,
                "transfer_shares": 0,
                "cash_dividend": 2,
            }
        ]
    )
    calendar = TradingCalendar(strict=True)
    day.begin_day(agent, bus, date(2024, 3, 1), calendar, dividends)
    # Fixture-only setup. Market acceptance uses the matching bus separately.
    bus._portfolio.buy("600519", "fixture", Decimal("10"), 100, date(2024, 3, 1))
    agent._position_plans["600519"] = {
        "original_structural_stop": 9,
        "current_protective_stop": 9,
        "confirmation_level": 10,
        "entry_price": 10,
    }
    order = bus.create_conditional_order(
        agent_id=agent.agent_id,
        stock_code="600519",
        side="sell",
        quantity=0,
        comparator="price_lte",
        trigger_price=Decimal("9"),
        reasoning="protection",
        protective=True,
    )
    target = bus.create_conditional_order(
        agent_id=agent.agent_id,
        stock_code="600519",
        side="sell",
        quantity=100,
        comparator="price_gte",
        trigger_price=Decimal("15"),
        reasoning="partial exit",
    )
    day.save(operation={"fixture": True})
    day.begin_day(agent, bus, date(2024, 3, 4), calendar, dividends)
    assert bus._conditional_orders[order["order_id"]]["trigger_price"] == 4.4
    assert bus._conditional_orders[order["order_id"]]["quantity"] == 0
    assert bus._conditional_orders[target["order_id"]]["quantity"] == 200
    assert agent._position_plans["600519"]["current_protective_stop"] == 4.4
    cash = bus._portfolio.cash
    owner.release()
    owner = store.claim(account_id)
    agent, bus = _environment()
    day = PaperAccountDay(owner)
    day.attach(agent, bus)
    day.begin_day(agent, bus, date(2024, 3, 4), calendar, dividends)
    assert bus._conditional_orders[order["order_id"]]["trigger_price"] == 4.4
    assert bus._portfolio.cash == cash
    assert bus._portfolio.positions["600519"].quantity == 200
    owner.release()
