from datetime import date
from decimal import Decimal

import pandas as pd
import pytest

from traderharness.core.portfolio import Portfolio
from traderharness.tools.contracts import CURRENT_TOOL_CONTRACT_VERSION
from traderharness.tools.fundamentals import handle_get_fundamentals
from traderharness.tools.registry import ToolContext


@pytest.mark.asyncio
@pytest.mark.parametrize("version", [CURRENT_TOOL_CONTRACT_VERSION, "v4"])
async def test_ratio_label_matches_unchanged_fraction_values_and_legacy_stays_unlabelled(version):
    ctx = ToolContext(
        current_date=date(2026, 9, 24),
        current_phase="pre_market",
        portfolio=Portfolio(initial_cash=Decimal("1000000")),
        initial_cash=Decimal("1000000"),
        tool_contract_version=version,
        preloaded_daily={"000001": pd.DataFrame({"close": [10.0]})},
    )
    ctx.tool_call_cache["_fundamentals_data"] = pd.DataFrame(
        [
            dict(
                stock_code="000001",
                pub_date="2026-08-15",
                stat_date="2026-06-30",
                roe=0.046746,
                net_profit_margin=0.363878,
                gross_margin=None,
                net_profit=25696000000.0,
                revenue=70617000000.0,
                eps_ttm=2.2,
                yoy_net_profit=0.033213,
                yoy_eps=0.050847,
            )
        ]
    )
    result = await handle_get_fundamentals({"stock_code": "000001"}, ctx)
    assert result["roe"] == 0.046746
    assert result["net_profit_margin"] == 0.363878
    assert result["yoy_net_profit"] == 0.033213
    if version == "v4":
        assert "units" not in result
    else:
        for field in ["roe", "net_profit_margin", "gross_margin", "yoy_net_profit", "yoy_eps"]:
            assert result["units"][field] == "ratio"
        assert result["units"]["net_profit"] == "CNY"
