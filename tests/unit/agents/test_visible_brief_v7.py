from datetime import date
from decimal import Decimal
from types import SimpleNamespace

from traderharness.agents.loop import AgentLoop
from traderharness.core.entity_masking import EntityMasker
from traderharness.core.portfolio import Portfolio, PortfolioView


def context(version):
    return SimpleNamespace(
        portfolio=PortfolioView(Portfolio(Decimal("1000"))),
        initial_cash=1000,
        current_date=date(2024, 3, 14),
        preloaded_daily={},
        tool_call_cache={},
        tool_contract_version=version,
        _bus=None,
    )


def test_strict_protection_is_not_described_as_greater_than():
    ctx = context("v7")
    ctx._bus = SimpleNamespace(
        list_conditional_orders=lambda **kwargs: [
            {
                "order_id": "cond-1",
                "side": "sell",
                "stock_code": "600519",
                "comparator": "price_lt",
                "trigger_price": 10.0,
                "quantity": 100,
                "status": "active",
            }
        ]
    )
    assert "价格<10.00" in AgentLoop._build_morning_brief(ctx)
    ctx.tool_contract_version = "v6"
    assert "价格≥10.00" in AgentLoop._build_morning_brief(ctx)  # Original recorded v6 text.


def test_mask_complete_company_name_before_shortening_news():
    ctx = context("v7")
    ctx.entity_masker = EntityMasker(["600519"], names={"600519": "贵州茅台"}, style="opaque", safe_egress=True)
    ctx.tool_call_cache["_p1_policy"] = [{"content": "讯" * 98 + "贵州茅台发布公告"}]
    text = AgentLoop._build_morning_brief(ctx)
    assert "贵州" not in text


def test_execution_and_settlement_use_latest_timestamp_in_unsorted_input():
    from datetime import datetime

    import pandas as pd

    from traderharness.core.engine import MarketData, TradingBus
    from traderharness.core.events import EventBus
    from traderharness.core.market_profile import AShareProfile

    market = MarketData()
    day = date(2024, 3, 14)
    market._5min_data["600519"] = pd.DataFrame(
        {
            "date": [day] * 3,
            "datetime": [datetime(2024, 3, 14, 15), datetime(2024, 3, 14, 14, 55), datetime(2024, 3, 14, 14, 40)],
            "close": [59.30, 59.87, 60.88],
        }
    )
    bus = TradingBus(market, AShareProfile(), Portfolio(Decimal("1000")), EventBus())
    bus._set_date(day)
    assert bus.get_execution_price("600519", "close_2") == Decimal("59.30")
    assert bus.get_execution_price("600519", "close") == Decimal("59.30")
    assert bus.get_5min_bars("600519")["datetime"].is_monotonic_increasing
    assert not market._5min_data["600519"]["datetime"].is_monotonic_increasing
    bus._preserve_legacy_bar_order = True
    assert bus.get_execution_price("600519", "close_2") == Decimal("59.87")
    assert bus.get_execution_price("600519", "close") == Decimal("60.88")
