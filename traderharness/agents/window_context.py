"""Rebuild per-phase trading focus (watchlist ∪ positions) and safe valuations.

The day-start snapshot of window_minutes / execution_price must not freeze
across phases: pre-market research routinely mutates the watchlist, and
morning valuation must use previous close — never today's open-window fill.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Literal

from traderharness.tools.registry import ToolContext


def active_focus_codes(ctx: ToolContext) -> list[str]:
    """Sorted codes the agent is currently focused on (positions ∪ watchlist)."""
    watchlist = ctx.tool_call_cache.get("watchlist") or {}
    condition_codes: set[str] = set()
    bus = ctx._bus
    if bus is not None and hasattr(bus, "list_conditional_orders"):
        condition_codes = {order["stock_code"] for order in bus.list_conditional_orders(status="active")}
    return sorted(set(ctx.portfolio.positions.keys()) | set(watchlist.keys()) | condition_codes)


def previous_close_prices(ctx: ToolContext) -> dict[str, Decimal]:
    """Mark-to-market prices safe for pre-market: last close before current_date."""
    prices: dict[str, Decimal] = {}
    for code in ctx.portfolio.positions:
        daily = ctx.preloaded_daily.get(code)
        if daily is None or daily.empty:
            continue
        filtered = daily[daily["date"] < ctx.current_date]
        if filtered.empty:
            continue
        prices[code] = Decimal(str(float(filtered.iloc[-1]["close"])))
    return prices


def refresh_trading_window(
    ctx: ToolContext,
    *,
    window: Literal["open", "close", "open_1", "open_2", "close_1", "close_2"],
) -> None:
    """Rebuild window_minutes and execution_price for the given window.

    Called immediately before each open/close phase so same-day watchlist adds
    and intraday new positions appear in the agent-facing prompt.
    """
    bus = ctx._bus
    codes = active_focus_codes(ctx)
    phase_context = getattr(ctx, "phase_input_policy", "recorded_messages_v1") == "phase_visible_context_v2"
    if phase_context:
        from traderharness.agents.phase_market_context import (
            exact_phase_window,
            phase_execution_price,
            phase_market_scope_codes,
            record_revealed_phase,
            slice_revealed_phase_bars,
        )

        codes = phase_market_scope_codes(ctx)
        window = exact_phase_window(ctx, window)
    window_minutes: dict = {}
    prices: dict[str, Decimal] = {}
    if bus is not None:
        for code in codes:
            bars = bus.get_5min_bars(code, ctx.current_date)
            if bars is not None and not bars.empty:
                if phase_context:
                    bars = slice_revealed_phase_bars(ctx, bars, window)
                elif getattr(ctx, "tool_contract_version", None) in {
                    "v6", "v7", "v8", "v9", "v10", "v11", "v12", "v13"
                }:
                    cutoff = {"open_1": 590, "open_2": 600, "open": 600, "close_1": 890, "close_2": 900, "close": 900}[
                        window
                    ]
                    minutes = bars["datetime"].dt.hour * 60 + bars["datetime"].dt.minute
                    bars = bars[minutes <= cutoff]
                window_minutes[code] = bars
            if phase_context:
                price = phase_execution_price(bars, window)
            else:
                price = bus.get_execution_price(code, window)
            if price is not None:
                prices[code] = price
    ctx.window_minutes = window_minutes
    ctx.execution_price = prices
    if phase_context:
        record_revealed_phase(ctx, window, window_minutes)
    if window.startswith("close"):
        ctx.close_prices = dict(prices)


def code_in_universe(code: str, ctx: ToolContext) -> bool:
    """True when the code has daily bars in this run's preloaded universe."""
    if not code:
        return False
    df = ctx.preloaded_daily.get(code)
    if df is not None and not df.empty:
        return True
    bus = getattr(ctx, "_bus", None)
    if bus is not None and getattr(bus, "market", None) is not None:
        market_df = bus.market.get(code)
        return market_df is not None and not market_df.empty
    return False


def universe_error(code: str) -> dict[str, str]:
    return {"error": f"{code} 不在本次回测数据范围内，无法查询"}
