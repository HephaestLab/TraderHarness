"""Sandbox MarketAPI surface for quant research (overview/sector/screen/change_pct)."""

from datetime import date
from decimal import Decimal
from unittest.mock import patch

import pandas as pd
import pytest

from traderharness.agents.sandbox.api import MarketAPI, NewsAPI
from traderharness.core.entity_masking import EntityMasker
from traderharness.core.portfolio import Portfolio
from traderharness.tools.registry import ToolContext

CURRENT = date(2024, 3, 8)
A = "600519"
B = "600000"


def _bars(closes):
    # Bars end the day before CURRENT so date < CURRENT retains the full series.
    return pd.DataFrame(
        {
            "date": [date(2024, 3, d) for d in range(1, 1 + len(closes))],
            "open": closes,
            "high": closes,
            "low": closes,
            "close": closes,
            "volume": [10000] * len(closes),
        }
    )


def _ctx():
    return ToolContext(
        current_date=CURRENT,
        current_phase="pre_market",
        portfolio=Portfolio(Decimal("1000000")),
        initial_cash=Decimal("1000000"),
        preloaded_daily={
            A: _bars([100, 102, 104, 106, 108, 110]),
            B: _bars([10, 10, 10, 11, 12, 13]),
        },
        agent_id="sandbox_api",
        workspace_root="sandbox_api",
    )


def _industries(code):
    return {A: "白酒", B: "银行"}.get(code, "其他")


def test_get_all_daily_includes_change_pct():
    api = MarketAPI(_ctx())
    df = api.get_all_daily(days=5)
    assert "change_pct" in df.columns
    assert "stock_code" in df.columns
    a_latest = df[df["stock_code"] == A].sort_values("date").iloc[-1]
    assert a_latest["change_pct"] == pytest.approx((110 - 108) / 108 * 100, abs=0.01)


@pytest.mark.parametrize("contract", ["v7", "v13"])
@pytest.mark.parametrize("method", ["get_all_daily", "get_kline"])
def test_future_provider_columns_do_not_change_historical_sandbox_daily_view(contract, method):
    ctx = _ctx()
    ctx.tool_contract_version = contract
    for frame in ctx.preloaded_daily.values():
        frame["amount"] = frame["close"] * frame["volume"]

    def visible():
        api = MarketAPI(ctx)
        return api.get_all_daily(days=5) if method == "get_all_daily" else api.get_kline(A, days=5)

    expected = visible()
    for code, frame in ctx.preloaded_daily.items():
        future = frame.tail(1).copy()
        future["date"] = date(2026, 9, 24)
        future["tradestatus"] = "1"
        future["provider_observed_at"] = "2026-09-28"
        ctx.preloaded_daily[code] = pd.concat([frame, future], ignore_index=True)

    pd.testing.assert_frame_equal(visible(), expected)
    assert "tradestatus" in ctx.preloaded_daily[A]  # Retain internal quality/coverage evidence.


def test_get_behavioral_features_returns_unlabeled_point_in_time_table():
    current = date(2024, 5, 1)
    dates = list(pd.bdate_range("2024-01-02", periods=87).date)
    closes = [10.0 + index * 0.01 for index in range(86)]
    frame = pd.DataFrame(
        {
            "date": dates[:86],
            "open": closes,
            "high": [value + 0.2 for value in closes],
            "low": [value - 0.2 for value in closes],
            "close": closes,
            "volume": [10_000 + index for index in range(86)],
        }
    )
    # This row is on the decision date and must never affect the features.
    future = pd.DataFrame(
        {
            "date": [current],
            "open": [999.0],
            "high": [999.0],
            "low": [999.0],
            "close": [999.0],
            "volume": [999_999_999],
        }
    )
    ctx = _ctx()
    ctx.current_date = current
    ctx.preloaded_daily = {A: pd.concat([frame, future], ignore_index=True)}

    features = MarketAPI(ctx).get_behavioral_features()

    assert len(features) == 1
    assert features.iloc[0]["stock_code"] == A
    assert features.iloc[0]["last_close"] == pytest.approx(closes[-1])
    assert {
        "range_position_60",
        "drawdown_120_pct",
        "atr_5_to_20",
        "volume_5_to_20",
        "up_down_volume_ratio",
        "clv_5",
        "obv_flow_20",
        "breakout_20d_pct",
        "support_20",
        "resistance_20",
    }.issubset(features.columns)
    assert "stage" not in features.columns
    assert "score" not in features.columns


def test_get_behavioral_features_is_blocked_outside_research_day():
    ctx = _ctx()
    ctx.full_market_research_allowed = False

    with pytest.raises(RuntimeError, match="disabled today"):
        MarketAPI(ctx).get_behavioral_features()


def test_sandbox_cannot_bypass_agent_tool_allowlist():
    ctx = _ctx()
    ctx.allowed_tools = frozenset({"execute_code", "get_kline"})

    assert not MarketAPI(ctx).get_kline(A).empty
    with pytest.raises(PermissionError, match="screen_stocks"):
        MarketAPI(ctx).screen_stocks()
    with pytest.raises(PermissionError, match="get_news"):
        NewsAPI(ctx).get_policy_news()


def test_get_all_daily_rejects_offset_kwargs():
    api = MarketAPI(_ctx())
    with pytest.raises(TypeError, match="days"):
        api.get_all_daily(offset=0)
    with pytest.raises(TypeError, match="days"):
        api.get_all_daily(date_offset=-1)


def test_get_all_stocks_aliases_get_stock_list():
    api = MarketAPI(_ctx())
    assert api.get_all_stocks() == api.get_stock_list()
    assert set(api.get_stock_list()) == {A, B}


@patch("traderharness.tools.analysis.get_stock_industry", side_effect=_industries)
def test_get_market_overview(_mock):
    api = MarketAPI(_ctx())
    overview = api.get_market_overview()
    assert overview["up_count"] + overview["down_count"] >= 1
    assert "top_sectors" in overview


@patch("traderharness.tools.analysis.get_stock_industry", side_effect=_industries)
def test_get_sector_summary_and_stocks(_mock):
    api = MarketAPI(_ctx())
    summary = api.get_sector_summary("白酒")
    assert summary["sector"] == "白酒"
    assert summary["stock_count"] >= 1
    stocks = api.get_sector_stocks("白酒")
    assert not stocks.empty
    assert {"stock_code", "close", "change_pct"}.issubset(stocks.columns)


@patch("traderharness.tools.analysis.get_stock_industry", side_effect=_industries)
def test_screen_stocks(_mock):
    api = MarketAPI(_ctx())
    result = api.screen_stocks(max_results=5, sort_by="change_1d")
    assert "stocks" in result
    assert result["total_matched"] >= 1


def test_get_stock_price():
    api = MarketAPI(_ctx())
    quote = api.get_stock_price(A)
    assert quote["stock_code"] == A
    assert quote["close"] == 110.0
    assert "change_pct" in quote


@pytest.mark.parametrize("replay_mode", [False, True])
def test_suffix_policy_matches_bare_sandbox_view_without_revealing_future(replay_mode):
    ctx = _ctx()
    ctx.security_resolution_policy = "unmasked_exchange_suffix_v2"
    ctx.replay_mode = replay_mode
    ctx.preloaded_daily[A] = pd.concat([
        ctx.preloaded_daily[A],
        pd.DataFrame({"date": [CURRENT], "open": [9999], "high": [9999],
                      "low": [9999], "close": [9999], "volume": [1]}),
    ], ignore_index=True)
    api = MarketAPI(ctx)
    assert api.get_stock_price(A + ".SH") == api.get_stock_price(A)
    assert api.get_stock_price(A + ".SH")["close"] == 110.0
    pd.testing.assert_frame_equal(api.get_kline(A + ".SH"), api.get_kline(A))


def test_legacy_sandbox_suffix_remains_unavailable():
    api = MarketAPI(_ctx())
    assert "error" in api.get_stock_price(A + ".SH")
    assert api.get_kline(A + ".SH").empty


@pytest.mark.parametrize("style", ["opaque", "permutation"])
def test_suffix_policy_preserves_native_masked_sandbox_boundary(style):
    ctx = _ctx()
    ctx.entity_masker = EntityMasker([A, B], style=style, seed=7)
    api = MarketAPI(ctx)
    for code in (A + ".SH", ctx.entity_masker.mask_code(A)):
        ctx.security_resolution_policy = "exact_v1"
        legacy_quote, legacy_bars = api.get_stock_price(code), api.get_kline(code)
        ctx.security_resolution_policy = "unmasked_exchange_suffix_v2"
        assert api.get_stock_price(code) == legacy_quote
        pd.testing.assert_frame_equal(api.get_kline(code), legacy_bars)


def test_suffix_policy_does_not_reveal_future_only_loaded_security():
    ctx = _ctx()
    ctx.security_resolution_policy = "unmasked_exchange_suffix_v2"
    ctx.preloaded_daily[A]["date"] = CURRENT
    api = MarketAPI(ctx)
    assert "error" in api.get_stock_price(A + ".SH")
    assert api.get_kline(A + ".SH").empty


def test_portfolio_api_marks_positions_to_latest_visible_price():
    from traderharness.agents.sandbox.api import PortfolioAPI

    ctx = _ctx()
    ctx.portfolio.buy(A, A, Decimal("100"), 100, date(2024, 3, 1))
    ctx.execution_price = {}

    positions = PortfolioAPI(ctx).get_positions()

    assert positions[0]["current_price"] == 110.0
    assert positions[0]["market_value"] == 11_000.0
    assert PortfolioAPI(ctx).get_total_value() == pytest.approx(float(ctx.portfolio.cash) + 11_000)


def _bars_with_volumes(closes, volumes):
    return pd.DataFrame(
        {
            "date": [date(2024, 3, d) for d in range(1, 1 + len(closes))],
            "open": closes,
            "high": closes,
            "low": closes,
            "close": closes,
            "volume": volumes,
        }
    )


def test_get_stock_price_tolerates_nan_volume():
    ctx = _ctx()
    ctx.preloaded_daily[A] = _bars_with_volumes(
        [100, 102, 104, 106, 108, 110],
        [10000, 10000, 10000, 10000, 10000, float("nan")],
    )
    quote = MarketAPI(ctx).get_stock_price(A)
    assert quote["volume"] == 0


@patch("traderharness.tools.analysis.get_stock_industry", side_effect=_industries)
def test_screen_stocks_tolerates_nan_volume(_mock):
    ctx = _ctx()
    ctx.preloaded_daily[A] = _bars_with_volumes(
        [100, 102, 104, 106, 108, 110],
        [10000, 10000, 10000, 10000, 10000, float("nan")],
    )
    result = MarketAPI(ctx).screen_stocks(max_results=5, sort_by="change_1d")
    a_rows = [s for s in result["stocks"] if s["code"] == A]
    assert a_rows and a_rows[0]["volume"] == 0


def test_entity_mask_on_sector_summary():
    ctx = _ctx()
    ctx.entity_masker = EntityMasker(
        [A, B],
        names={A: "贵州茅台", B: "浦发银行"},
        seed=1,
    )
    with patch("traderharness.tools.analysis.get_stock_industry", side_effect=_industries):
        summary = MarketAPI(ctx).get_sector_summary("白酒")
    pseudo = ctx.entity_masker.mask_code(A)
    assert summary["top_gainers"][0]["code"] == pseudo
    assert A not in str(summary)


@patch("traderharness.tools.analysis.get_stock_industry", side_effect=_industries)
def test_narrative_allowlist_authorizes_equivalent_sandbox_market_methods(_mock):
    ctx = _ctx()
    ctx.allowed_tools = frozenset(
        {"get_narrative_market_overview", "get_narrative_sector_summary"}
    )
    api = MarketAPI(ctx)

    overview = api.get_market_overview()
    stocks = api.get_sector_stocks("白酒")

    assert "up_count" in overview
    assert not stocks.empty
    assert {"change_1d_pct", "change_5d_pct", "change_20d_pct"} <= set(stocks.columns)
