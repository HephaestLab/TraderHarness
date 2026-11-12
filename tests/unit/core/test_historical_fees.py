from datetime import date
from decimal import Decimal

import pytest

from traderharness.core.engine import MarketData, TradingBus
from traderharness.core.events import EventBus
from traderharness.core.market_profile import AShareProfile
from traderharness.core.portfolio import Portfolio


@pytest.mark.parametrize(
    "day,legacy,expected",
    [
        (date(2023, 8, 25), False, "100.00"),
        (date(2023, 8, 28), False, "50.00"),
        (date(2024, 3, 15), False, "50.00"),
        (date(2024, 3, 15), True, "100.00"),
    ],
)
def test_trading_bus_applies_historical_stamp_tax_and_preserves_legacy_replay(day, legacy, expected, monkeypatch):
    portfolio = Portfolio(Decimal("1000000"))
    portfolio.buy("600000", "fixture", Decimal("10"), 10000, date(2023, 8, 24))
    bus = TradingBus(MarketData(), AShareProfile(), portfolio, EventBus())
    bus._set_date(day)
    bus._preserve_legacy_fees = legacy
    monkeypatch.setattr(bus, "get_execution_price", lambda *args: Decimal("10"))
    result = bus.place_order("test", "600000", "sell", 10000)
    assert result["success"]
    assert result["trade"]["stamp_tax"] == Decimal(expected)
    assert result["trade"]["commission"] == Decimal("25.00")
