from datetime import date, datetime
from types import SimpleNamespace

import pandas as pd
import pytest

from traderharness.core.events import EventBus
from traderharness.core.paper_runner import (
    PaperRunConfig,
    PaperTradingRunner,
    _AgentEventBus,
    aggregate_one_minute_to_five,
    build_market_pulse,
    select_news_broadcasts,
)


def test_aggregate_one_minute_to_five_only_publishes_completed_buckets():
    minutes = pd.date_range("2026-08-21 09:31:00", periods=7, freq="min")
    frame = pd.DataFrame(
        {
            "stock_code": ["600519"] * len(minutes),
            "date": minutes.normalize(),
            "datetime": minutes,
            "open": [10, 11, 12, 13, 14, 15, 16],
            "high": [11, 12, 13, 14, 15, 16, 17],
            "low": [9, 10, 11, 12, 13, 14, 15],
            "close": [10.5, 11.5, 12.5, 13.5, 14.5, 15.5, 16.5],
            "volume": [100] * len(minutes),
            "amount": [1000] * len(minutes),
        }
    )

    result = aggregate_one_minute_to_five(frame, datetime(2026, 8, 21, 9, 37))

    assert result["datetime"].tolist() == [pd.Timestamp("2026-08-21 09:35:00")]
    bar = result.iloc[0]
    assert bar["open"] == 10
    assert bar["high"] == 15
    assert bar["low"] == 9
    assert bar["close"] == 14.5
    assert bar["volume"] == 500


def test_aggregate_one_minute_to_five_keeps_lunch_sessions_separate():
    times = pd.date_range("2026-08-21 11:26", periods=5, freq="min").append(
        pd.date_range("2026-08-21 13:01", periods=5, freq="min")
    )
    frame = pd.DataFrame(
        {
            "stock_code": ["600519"] * 10,
            "date": times.normalize(),
            "datetime": times,
            "open": [10] * 5 + [20] * 5,
            "high": [11] * 5 + [21] * 5,
            "low": [9] * 5 + [19] * 5,
            "close": [10.5] * 5 + [20.5] * 5,
            "volume": [100] * 10,
            "amount": [1000] * 10,
        }
    )

    result = aggregate_one_minute_to_five(frame, datetime(2026, 8, 21, 13, 5))

    assert result["datetime"].tolist() == [
        pd.Timestamp("2026-08-21 11:30:00"),
        pd.Timestamp("2026-08-21 13:05:00"),
    ]


def test_five_minute_quotes_require_all_five_distinct_valid_minutes():
    times = pd.to_datetime(
        ["2026-08-21 09:31", "2026-08-21 09:32", "2026-08-21 09:32", "2026-08-21 09:34", "2026-08-21 09:35"]
    )
    frame = pd.DataFrame(
        dict(
            stock_code=["600519"] * 5,
            datetime=times,
            open=10.0,
            high=11.0,
            low=9.0,
            close=10.0,
            volume=100.0,
            amount=1000.0,
        )
    )
    assert aggregate_one_minute_to_five(frame, datetime(2026, 8, 21, 9, 35)).empty
    frame.loc[2, "datetime"] = pd.Timestamp("2026-08-21 09:33")
    assert len(aggregate_one_minute_to_five(frame, datetime(2026, 8, 21, 9, 35))) == 1
    frame.loc[2, "close"] = float("nan")
    assert aggregate_one_minute_to_five(frame, datetime(2026, 8, 21, 9, 35)).empty


def _closing_auction_minutes(code="600519", day="2026-09-21"):
    return pd.DataFrame(
        {
            "stock_code": [code] * 3,
            "datetime": pd.to_datetime([f"{day} 14:56", f"{day} 14:57", f"{day} 15:00"]),
            "open": [10.0, 10.2, 10.3],
            "high": [10.2, 10.4, 10.3],
            "low": [9.9, 10.1, 10.3],
            "close": [10.1, 10.2, 10.3],
            "volume": [100.0, 200.0, 300.0],
            "amount": [1010.0, 2040.0, 3090.0],
        }
    )


@pytest.mark.parametrize("code", ["600519", "000001", "300750", "688981"])
def test_completed_closing_auction_does_not_require_fictitious_1458_1459_trades(code):
    frame = _closing_auction_minutes(code)

    result = aggregate_one_minute_to_five(frame, datetime(2026, 9, 21, 15, 0))

    assert result["datetime"].tolist() == [pd.Timestamp("2026-09-21 15:00")]
    assert result.iloc[0][["open", "high", "low", "close"]].tolist() == [10.0, 10.4, 9.9, 10.3]
    assert result.iloc[0]["volume"] == frame["volume"].sum()
    assert result.iloc[0]["amount"] == frame["amount"].sum()


@pytest.mark.parametrize("missing_row", [0, 1, 2])
def test_closing_auction_still_requires_both_continuous_minutes_and_final_auction(missing_row):
    frame = _closing_auction_minutes().drop(index=missing_row)

    assert aggregate_one_minute_to_five(frame, datetime(2026, 9, 21, 15, 5)).empty


def test_closing_auction_is_never_published_before_its_timestamp():
    assert aggregate_one_minute_to_five(_closing_auction_minutes(), datetime(2026, 9, 21, 14, 59)).empty


def test_eastmoney_sparse_closing_rows_are_not_mistaken_for_sina_trade_only_auction():
    frame = _closing_auction_minutes().assign(source="eastmoney_1m")
    assert aggregate_one_minute_to_five(frame, datetime(2026, 9, 21, 15)).empty


@pytest.mark.parametrize(
    "case",
    ["nonflat", "no_trade", "one_auction_minute_missing", "invalid_auction_padding", "other_security", "before_rule"],
)
def test_sparse_closing_bucket_requires_confirmed_ashare_auction_semantics(case):
    frame = _closing_auction_minutes()
    cutoff = datetime(2026, 9, 21, 15, 5)
    if case == "nonflat":
        frame.loc[2, "high"] = 10.4
    elif case == "no_trade":
        frame.loc[2, ["volume", "amount"]] = 0.0
    elif case == "one_auction_minute_missing":
        extra = frame.iloc[[2]].copy()
        extra["datetime"] = pd.Timestamp("2026-09-21 14:58")
        frame = pd.concat([frame, extra], ignore_index=True)
    elif case == "invalid_auction_padding":
        extra = frame.iloc[[2, 2]].copy()
        extra["datetime"] = pd.to_datetime(["2026-09-21 14:58", "2026-09-21 14:59"])
        extra["close"] = float("nan")
        frame = pd.concat([frame, extra], ignore_index=True)
    elif case == "other_security":
        frame["stock_code"] = "510300"
    else:
        frame = _closing_auction_minutes(day="2018-08-17")
        cutoff = datetime(2018, 8, 17, 15, 5)

    assert aggregate_one_minute_to_five(frame, cutoff).empty


def test_closing_auction_exception_does_not_join_lunch_or_after_hours():
    frame = _closing_auction_minutes()
    excluded = frame.iloc[[2, 2, 2]].copy()
    excluded["datetime"] = pd.to_datetime(["2026-09-21 12:00", "2026-09-21 15:05", "2026-09-21 15:10"])
    combined = pd.concat([frame, excluded], ignore_index=True)

    result = aggregate_one_minute_to_five(combined, datetime(2026, 9, 21, 15, 30))

    assert result["datetime"].tolist() == [pd.Timestamp("2026-09-21 15:00")]
    assert result.iloc[0]["volume"] == frame["volume"].sum()
    assert result.iloc[0]["amount"] == frame["amount"].sum()


def _opening_minutes(source="eastmoney_1m"):
    return pd.DataFrame(
        dict(
            stock_code="000001",
            source=source,
            datetime=pd.date_range("2026-09-28 09:30", periods=6, freq="min"),
            open=[11.28, 11.29, 11.30, 11.29, 11.30, 11.31],
            high=[11.28, 11.31, 11.31, 11.31, 11.32, 11.32],
            low=[11.28, 11.28, 11.29, 11.28, 11.29, 11.30],
            close=[11.28, 11.30, 11.29, 11.30, 11.31, 11.32],
            volume=[496100.0, 1000, 2000, 1000, 2000, 1000],
            amount=[5596008.0, 11300, 22580, 11300, 22620, 11320],
        )
    )


def test_eastmoney_first_closed_bucket_includes_separate_opening_auction_once():
    frame = _opening_minutes()
    result = aggregate_one_minute_to_five(frame, datetime(2026, 9, 28, 9, 35))
    assert result.iloc[0]["open"] == 11.28
    assert result.iloc[0]["volume"] == frame["volume"].sum()
    assert result.iloc[0]["amount"] == frame["amount"].sum()
    assert aggregate_one_minute_to_five(frame, datetime(2026, 9, 28, 9, 34, 59)).empty
    assert aggregate_one_minute_to_five(frame.iloc[1:], datetime(2026, 9, 28, 9, 35)).empty


def test_sina_auction_is_already_in_0931_and_sources_never_complete_each_other():
    sina = _opening_minutes("sina_1m").iloc[1:].copy()
    sina.loc[sina.index[0], "volume"] += 496100
    sina.loc[sina.index[0], "amount"] += 5596008
    result = aggregate_one_minute_to_five(sina, datetime(2026, 9, 28, 9, 35))
    assert result.iloc[0]["volume"] == sina["volume"].sum()
    mixed = pd.concat([_opening_minutes().iloc[:4], sina.iloc[-2:]], ignore_index=True)
    assert aggregate_one_minute_to_five(mixed, datetime(2026, 9, 28, 9, 35)).empty


def test_same_bar_from_two_providers_is_selected_whole_not_field_merged():
    eastmoney = _opening_minutes()
    sina = _opening_minutes("sina_1m").iloc[1:].copy()
    sina["open"] = sina["high"] = sina["low"] = sina["close"] = 20.0
    sina["volume"] = 100
    sina["amount"] = 2000
    both = pd.concat([eastmoney, sina], ignore_index=True)
    result = aggregate_one_minute_to_five(both, datetime(2026, 9, 28, 9, 35))
    assert len(result) == 1
    assert result.iloc[0]["close"] == 11.32
    assert result.iloc[0]["volume"] == eastmoney["volume"].sum()


def test_live_bucket_normalizes_utc_to_shanghai_and_rejects_inconsistent_date():
    frame = _opening_minutes("sina_1m").iloc[1:].copy()
    frame["datetime"] = frame["datetime"].dt.tz_localize("Asia/Shanghai").dt.tz_convert("UTC")
    frame["date"] = date(2026, 9, 27)
    cutoff = pd.Timestamp("2026-09-28 01:35:00+00:00").to_pydatetime()
    assert aggregate_one_minute_to_five(frame, cutoff).empty
    frame["date"] = date(2026, 9, 28)
    result = aggregate_one_minute_to_five(frame, cutoff)
    assert result["datetime"].tolist() == [pd.Timestamp("2026-09-28 09:35")]


def test_live_bucket_rejects_missing_amount_and_invalid_stock_identity():
    frame = _opening_minutes()
    assert aggregate_one_minute_to_five(frame.drop(columns="amount"), datetime(2026, 9, 28, 9, 35)).empty
    frame["stock_code"] = "bad-id"
    assert aggregate_one_minute_to_five(frame, datetime(2026, 9, 28, 9, 35)).empty


def test_older_same_source_snapshot_cannot_revise_a_newer_cached_window():
    current = _opening_minutes()
    stale = current.iloc[:4].copy()
    stale["open"] = stale["high"] = stale["low"] = stale["close"] = 20.0
    merged = PaperTradingRunner._merge_minutes(current, stale)
    result = aggregate_one_minute_to_five(merged, datetime(2026, 9, 28, 9, 35))
    assert result.iloc[0]["open"] == 11.28
    assert result.iloc[0]["high"] == 11.32


def test_cancelled_runner_finishes_without_misclassifying_as_failure(tmp_path):
    runner = PaperTradingRunner(
        PaperRunConfig(
            session_id="cancel-test",
            agents=[{}],
            session_date=date(2026, 8, 21),
            dataset_root=tmp_path,
        )
    )

    async def interrupted():
        raise RuntimeError("cooperative stop")

    runner._async_run = interrupted
    runner.stop()
    runner._run()

    events = runner.feed.drain(max_events=10)
    assert runner.error is None
    assert [event.type for event in events] == ["paper_clock", "run_end"]
    assert events[-1].data["cancelled"] is True


def test_market_pulse_surfaces_price_move_and_volume_acceleration():
    times = pd.date_range("2026-08-21 09:31:00", periods=6, freq="min")
    frame = pd.DataFrame(
        {
            "stock_code": ["600519"] * 6,
            "datetime": times,
            "open": [10, 10.1, 10.2, 10.3, 10.4, 10.5],
            "high": [10.2, 10.3, 10.4, 10.5, 10.6, 11.2],
            "low": [9.9, 10, 10.1, 10.2, 10.3, 10.4],
            "close": [10.1, 10.2, 10.3, 10.4, 10.5, 11.1],
            "volume": [100, 100, 100, 100, 100, 500],
            "amount": [1000, 1000, 1000, 1000, 1000, 5500],
        }
    )

    pulse = build_market_pulse(
        frame,
        cutoff=datetime(2026, 8, 21, 9, 36),
        codes=["600519"],
        names={"600519": "贵州茅台"},
    )

    assert pulse["advancers"] == 1
    assert pulse["decliners"] == 0
    assert pulse["items"][0]["stock_name"] == "贵州茅台"
    assert pulse["items"][0]["change_pct"] == 11.0
    assert pulse["items"][0]["volume_ratio"] == 5.0
    assert pulse["items"][0]["importance"] == "high"


def test_news_broadcasts_prioritize_related_announcements_and_high_level_flash():
    announcements = pd.DataFrame(
        {
            "stock_code": ["600519", "000001"],
            "title": ["签署重大合同", "普通公告"],
            "announcement_time": pd.to_datetime(["2026-08-21 09:42:00", "2026-08-21 09:43:00"]),
        }
    )
    news = pd.DataFrame(
        {
            "id": ["flash-1", "flash-2"],
            "display_time": pd.to_datetime(["2026-08-21 09:45:00", "2026-08-21 09:46:00"]),
            "content": ["央行宣布重要政策安排", "市场普通快讯"],
            "level": ["A", ""],
            "tags": ["宏观", "其他"],
        }
    )

    items = select_news_broadcasts(
        news,
        announcements,
        target_codes={"600519"},
        window_start=datetime(2026, 8, 21, 9, 40),
        window_end=datetime(2026, 8, 21, 9, 50),
    )

    assert [item["kind"] for item in items[:2]] == ["announcement", "flash"]
    assert items[0]["stock_code"] == "600519"
    assert items[0]["importance"] == "high"
    assert items[1]["source_id"] == "flash-1"


def test_agent_event_bus_injects_identity_without_overwriting_explicit_fields():
    target = EventBus()
    captured = []
    target.on("tool_call", lambda **payload: captured.append(payload))
    scoped = _AgentEventBus(target, agent_id="agent-b", agent_name="Agent B")

    scoped.emit("tool_call", tool="execute_code")
    scoped.emit("tool_call", tool="place_order", agent_id="executor")

    assert captured[0]["agent_id"] == "agent-b"
    assert captured[0]["agent_name"] == "Agent B"
    assert captured[1]["agent_id"] == "executor"


def test_attention_preserves_positions_and_conditions_before_optional_watchlist():
    runner = PaperTradingRunner(
        PaperRunConfig(session_id="attention", agents=[], session_date=date(2026, 8, 21), max_attention_codes=2)
    )
    ctx = SimpleNamespace(
        tool_call_cache={"watchlist": {"000001": "", "000002": ""}},
        portfolio=SimpleNamespace(positions={"600519": object()}),
        _bus=SimpleNamespace(list_conditional_orders=lambda **kwargs: [{"stock_code": "601318"}]),
    )
    assert runner._attention_codes(ctx) == ["600519", "601318"]
    runner.config = PaperRunConfig(
        session_id="attention", agents=[], session_date=date(2026, 8, 21), max_attention_codes=1
    )
    with pytest.raises(RuntimeError, match="关注池"):
        runner._attention_codes(ctx)


@pytest.mark.asyncio
async def test_stale_held_quote_is_reported_and_cannot_be_published():
    class StaleQuotes:
        def fetch_latest(self, codes, target_date):
            return pd.DataFrame(
                {
                    "stock_code": ["600519"] * 5,
                    "datetime": pd.date_range("2026-08-21 09:41", periods=5, freq="min"),
                    "open": [10] * 5,
                    "high": [10] * 5,
                    "low": [10] * 5,
                    "close": [10] * 5,
                    "volume": [100] * 5,
                    "amount": [1000] * 5,
                }
            )

    runner = PaperTradingRunner(
        PaperRunConfig(session_id="freshness", agents=[], session_date=date(2026, 8, 21)), quote_provider=StaleQuotes()
    )
    ctx = SimpleNamespace(
        tool_call_cache={"watchlist": {}}, portfolio=SimpleNamespace(positions={"600519": object()}), _bus=None
    )
    with pytest.raises(RuntimeError, match="行情"):
        await runner._refresh_quotes("agent-a", ctx, datetime(2026, 8, 21, 9, 50))
    event = runner.feed.drain()[-1]
    assert event.data["stale_codes"] == ["600519"]
    assert event.data["latest_bar_at"]["600519"].startswith("2026-08-21T09:45")


@pytest.mark.asyncio
async def test_future_rows_do_not_satisfy_a_current_quote_requirement():
    class FutureQuotes:
        def fetch_latest(self, codes, target_date):
            return pd.DataFrame(
                {
                    "stock_code": ["600519"],
                    "datetime": [datetime(2026, 8, 21, 15)],
                    "open": [10],
                    "high": [10],
                    "low": [10],
                    "close": [10],
                    "volume": [100],
                    "amount": [1000],
                }
            )

    runner = PaperTradingRunner(
        PaperRunConfig(session_id="future", agents=[], session_date=date(2026, 8, 21)), quote_provider=FutureQuotes()
    )
    ctx = SimpleNamespace(
        tool_call_cache={"watchlist": {}}, portfolio=SimpleNamespace(positions={"600519": object()}), _bus=None
    )
    with pytest.raises(RuntimeError, match="行情"):
        await runner._refresh_quotes("agent-a", ctx, datetime(2026, 8, 21, 9, 50))


@pytest.mark.asyncio
async def test_last_minute_alone_does_not_make_a_held_quote_executable():
    class IncompleteQuotes:
        def fetch_latest(self, codes, target_date):
            return pd.DataFrame(
                dict(
                    stock_code=["600519"],
                    datetime=[datetime(2026, 8, 21, 9, 35)],
                    open=[10],
                    high=[11],
                    low=[9],
                    close=[10],
                    volume=[100],
                    amount=[1000],
                )
            )

    runner = PaperTradingRunner(
        PaperRunConfig(session_id="partial", agents=[], session_date=date(2026, 8, 21)),
        quote_provider=IncompleteQuotes(),
    )
    ctx = SimpleNamespace(
        tool_call_cache={"watchlist": {}}, portfolio=SimpleNamespace(positions={"600519": object()}), _bus=None
    )
    with pytest.raises(RuntimeError, match="行情"):
        await runner._refresh_quotes("held", ctx, datetime(2026, 8, 21, 9, 36))
    assert runner.feed.drain()[-1].data["incomplete_codes"] == ["600519"]


@pytest.mark.asyncio
async def test_provider_switch_cannot_join_partial_minutes_into_an_executable_quote():
    from traderharness.core.paper_runner import PaperQuoteUnavailable

    class Switching:
        last_provider = "sina_1m"

        def fetch_latest(self, codes, target_date):
            return _opening_minutes("sina_1m").iloc[-2:].copy()

    runner = PaperTradingRunner(
        PaperRunConfig(session_id="switch", agents=[], session_date=date(2026, 9, 28)), quote_provider=Switching()
    )
    runner._raw_minutes = _opening_minutes().iloc[:4].copy()
    ctx = SimpleNamespace(
        tool_call_cache={"watchlist": {}}, portfolio=SimpleNamespace(positions={"000001": object()}), _bus=None
    )
    with pytest.raises(PaperQuoteUnavailable):
        await runner._refresh_quotes("held", ctx, datetime(2026, 9, 28, 9, 35))


@pytest.mark.asyncio
async def test_stale_fallback_does_not_replace_a_valid_current_cached_source():
    class StaleFallback:
        last_provider = "sina_1m"

        def fetch_latest(self, codes, target_date):
            return _opening_minutes("sina_1m").iloc[1:4].copy()

    runner = PaperTradingRunner(
        PaperRunConfig(session_id="cached", agents=[], session_date=date(2026, 9, 28)), quote_provider=StaleFallback()
    )
    runner._raw_minutes = _opening_minutes()
    ctx = SimpleNamespace(
        tool_call_cache={"watchlist": {}}, portfolio=SimpleNamespace(positions={"000001": object()}), _bus=None
    )
    await runner._refresh_quotes("held", ctx, datetime(2026, 9, 28, 9, 35))
    assert runner._last_missing == []
    bar = aggregate_one_minute_to_five(runner._raw_minutes, datetime(2026, 9, 28, 9, 35)).iloc[0]
    assert bar["source"] == "eastmoney_1m" and bar["volume"] == _opening_minutes()["volume"].sum()


@pytest.mark.asyncio
async def test_live_request_deadline_keeps_one_inflight_call_and_reports_unavailable():
    import asyncio
    import threading

    from traderharness.core.paper_runner import PaperQuoteUnavailable

    released = threading.Event()

    class SlowProvider:
        calls = 0

        def fetch_latest(self, codes, target_date):
            self.calls += 1
            released.wait(timeout=2)
            return _opening_minutes()

    provider = SlowProvider()
    runner = PaperTradingRunner(
        PaperRunConfig(session_id="deadline", agents=[], session_date=date(2026, 9, 28), quote_timeout_seconds=0.02),
        quote_provider=provider,
    )
    ctx = SimpleNamespace(
        tool_call_cache={"watchlist": {}}, portfolio=SimpleNamespace(positions={"000001": object()}), _bus=None
    )
    try:
        for _ in range(2):
            with pytest.raises(PaperQuoteUnavailable):
                await asyncio.wait_for(runner._refresh_quotes("held", ctx, datetime(2026, 9, 28, 9, 35)), timeout=0.2)
        assert provider.calls == 1
        assert "超时" in runner.feed.drain()[-1].data["fetch_error"]
    finally:
        released.set()
        await asyncio.sleep(0.02)


@pytest.mark.asyncio
async def test_live_news_reaches_agent_tools_without_future_items():
    from decimal import Decimal

    from traderharness.core.portfolio import Portfolio
    from traderharness.data.news_data_manager import NewsDataManager
    from traderharness.tools.news import handle_get_news
    from traderharness.tools.registry import ToolContext

    class News:
        def fetch_latest(self, start, end):
            return pd.DataFrame(
                {
                    "id": ["visible", "future"],
                    "content": ["央行当前政策", "央行未来政策"],
                    "display_time": pd.to_datetime(["2026-08-21 09:35", "2026-08-21 09:55"]),
                }
            )

    manager = NewsDataManager()
    runner = PaperTradingRunner(PaperRunConfig(session_id="news", agents=[], session_date=date(2026, 8, 21)))
    runner._news_provider = News()
    ctx = ToolContext(
        current_date=date(2026, 8, 21),
        current_phase="open_window",
        portfolio=Portfolio(Decimal("10000")),
        initial_cash=Decimal("10000"),
        _bus=SimpleNamespace(_news_manager=manager),
        tool_call_cache={"watchlist": {"600519": ""}},
    )
    await runner._emit_news("paper", "Paper", ctx, "open_1", datetime(2026, 8, 21, 9, 40))
    result = await handle_get_news({}, ctx)
    assert "当前政策" in str(result)
    assert "未来政策" not in str(result)
    assert len(ctx._bus._news_manager.news) == 1
    assert manager.news.empty


@pytest.mark.asyncio
async def test_delayed_news_does_not_hold_the_market_operation_lock_or_duplicate_fetches():
    import asyncio
    import threading

    from traderharness.data.news_data_manager import NewsDataManager

    released = threading.Event()

    class SlowNews:
        calls = 0

        def fetch_latest(self, start, end):
            self.calls += 1
            released.wait(timeout=2)
            return pd.DataFrame()

    provider = SlowNews()
    runner = PaperTradingRunner(
        PaperRunConfig(
            session_id="news-deadline", agents=[], session_date=date(2026, 9, 28), quote_timeout_seconds=0.02
        )
    )
    runner._news_provider = provider
    ctx = SimpleNamespace(
        _bus=SimpleNamespace(_news_manager=NewsDataManager()),
        tool_call_cache={"watchlist": {"000001": ""}},
        portfolio=SimpleNamespace(positions={}),
    )
    try:
        for _ in range(2):
            runner._last_news_poll = None
            await asyncio.wait_for(
                runner._emit_news("paper", "Paper", ctx, "open_1", datetime(2026, 9, 28, 9, 40)), timeout=0.2
            )
        assert provider.calls == 1
    finally:
        released.set()
        await asyncio.sleep(0.02)


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", ["recorded_messages_v1", "phase_visible_context_v2"])
async def test_environment_fallback_scope_is_delivered_without_watchlist_edits(policy):
    from copy import deepcopy

    class Quotes:
        received_codes = None

        def fetch_latest(self, codes, target_date):
            self.received_codes = list(codes)
            return _opening_minutes()

    provider = Quotes()
    runner = PaperTradingRunner(
        PaperRunConfig(session_id="scope", agents=[], session_date=date(2026, 9, 28)), quote_provider=provider
    )
    ctx = SimpleNamespace(
        current_date=date(2026, 9, 28), phase_input_policy=policy,
        tool_call_cache={"watchlist": {}, "_watchlist_meta": {}},
        portfolio=SimpleNamespace(positions={}), _bus=None,
        preloaded_daily={"000001": pd.DataFrame({
            "date": [date(2026, 9, 25), date(2026, 9, 28)],
            "amount": [1000, 1e20], "volume": [100, 1e10],
        })},
    )
    before = deepcopy(ctx.tool_call_cache)
    await runner._refresh_quotes("strategy", ctx, datetime(2026, 9, 28, 9, 35, 2))
    assert provider.received_codes == ["000001"]
    assert ctx.tool_call_cache == before
    if policy == "phase_visible_context_v2":
        assert ctx.phase_market_scope_codes == ["000001"]
        assert ctx.phase_market_scope_reason == "environment_liquidity_fallback"
        assert ctx.phase_market_as_of.isoformat() == "2026-09-28T09:35:02+08:00"
    else:
        assert not hasattr(ctx, "phase_market_scope_codes")
        assert not hasattr(ctx, "phase_market_as_of")


def test_no_epoch_preserves_legacy_agent_checkpoint_identity_and_common_prompt():
    runner = PaperTradingRunner(
        PaperRunConfig(session_id="legacy", agents=[{"id": "strategy"}], session_date=date(2026, 9, 28)),
        client_factory=lambda _: SimpleNamespace(),
    )
    agent = runner._build_agents()[0]
    assert agent.phase_input_policy == "recorded_messages_v1"
    assert agent.security_resolution_policy == "exact_v1"
    assert "execution_policies" not in agent.checkpoint_identity()
    assert "Paper execution policy epoch" not in agent._system_prompt
    assert agent._system_prompt == agent._loop.system_prompt
    assert runner._account_for_engine() is None


@pytest.mark.parametrize("case", ["validated_live", "legacy", "incomplete", "unknown_source", "canonical"])
def test_only_actual_validated_live_buckets_receive_the_live_quality_contract(case):
    from traderharness.agents.phase_market_context import build_phase_market_snapshot

    runner = PaperTradingRunner(
        PaperRunConfig(session_id="quality-contract", agents=[], session_date=date(2026, 9, 28)))
    raw = _opening_minutes("unknown_1m" if case == "unknown_source" else "eastmoney_1m")
    if case == "incomplete":
        raw = raw.iloc[:-1]
    runner._raw_minutes = raw.copy(deep=True)
    runner._last_source = "canonical_5m" if case == "canonical" else "eastmoney_1m"
    if case == "canonical":
        runner._historical_five = aggregate_one_minute_to_five(raw, datetime(2026, 9, 28, 9, 35))
        runner._historical_five["quality_version"] = 2
        runner._historical_five["source"] = "baostock"
    loaded = {}
    ctx = SimpleNamespace(
        current_date=date(2026, 9, 28), current_phase="open_window", _current_sub_window="open_1",
        phase_input_policy="recorded_messages_v1" if case == "legacy" else "phase_visible_context_v2",
        phase_market_scope_codes=["000001"], phase_market_scope_reason="environment_liquidity_fallback",
        phase_market_as_of=datetime.fromisoformat("2026-09-28T09:35:00+08:00"),
        portfolio=SimpleNamespace(positions={}), tool_call_cache={"watchlist": {}}, window_minutes={},
        preloaded_daily={"000001": pd.DataFrame({
            "date": [date(2026, 9, 25)], "open": [11.0], "high": [11.1], "low": [10.9],
            "close": [11.0], "volume": [100.0], "amount": [1100.0]})},
        _bus=SimpleNamespace(market=SimpleNamespace(load_5min=lambda code, frame: loaded.update({code: frame})),
            get_5min_bars=lambda code, day: loaded.get(code, pd.DataFrame())),
    )
    runner._publish_market(ctx, datetime(2026, 9, 28, 9, 35))
    pd.testing.assert_frame_equal(runner._raw_minutes, raw)
    if case == "incomplete":
        assert loaded == {}
        assert build_phase_market_snapshot(ctx)["data_status"] == "unavailable"
    elif case == "validated_live":
        assert loaded["000001"]["quality_contract"].tolist() == ["paper_live_complete_1m_v1"]
        bar = build_phase_market_snapshot(ctx)["securities"][0]["intraday_bars"][0]
        assert bar["quality_contract"] == "paper_live_complete_1m_v1"
        assert bar["source"] == "eastmoney_1m" and bar["quality_version"] is None
    else:
        assert "quality_contract" not in loaded["000001"]
        if case == "canonical":
            assert loaded["000001"]["quality_version"].tolist() == [2]
