"""Actual request market snapshots: explicit policy, scope, cutoff and replay."""

import copy
import json
from datetime import date, datetime
from decimal import Decimal
from types import SimpleNamespace

import pandas as pd
import pytest

from traderharness.agents.loop import AgentLoop
from traderharness.core.entity_masking import EntityMasker
from traderharness.core.masking import DateMasker
from traderharness.core.portfolio import Portfolio
from traderharness.tools.registry import ToolDefinition, ToolRegistry
from traderharness.trajectory.replay import request_fingerprint

DAY = date(2024, 3, 5)
CODE = "600519"
POLICY = "phase_visible_context_v2"


def context(*, as_of=datetime(2024, 3, 5, 9, 50)):
    bars = pd.DataFrame([
        {"datetime": datetime(2024, 3, 5, hour, minute), "date": DAY,
         "open": price, "high": price, "low": price, "close": price,
         "volume": 600519, "amount": price * 600519, "source": "fixture", "quality_version": 2}
        for hour, minute, price in [(9, 50, 10), (10, 0, 20), (15, 0, 30)]
    ])
    daily = pd.DataFrame([
        {"date": day, "open": price, "high": price, "low": price, "close": price,
         "volume": 100, "amount": 100 * price}
        for day, price in [(date(2024, 3, 4), 9), (DAY, 999)]
    ])

    class Bus:
        def get_5min_bars(self, code, target_date=None):
            return bars if code == CODE else pd.DataFrame()

        def get_execution_price(self, code, window):
            return Decimal("10")

    return SimpleNamespace(
        current_date=DAY, current_phase="open_window", _current_sub_window="open_1",
        portfolio=Portfolio(Decimal("1000")), tool_call_cache={"watchlist": {}},
        preloaded_daily={CODE: daily}, window_minutes={}, execution_price={}, close_prices={},
        _bus=Bus(), tool_contract_version="v13", date_masker=None, entity_masker=None,
        phase_input_policy=POLICY, phase_market_scope_codes=[CODE],
        phase_market_scope_reason="environment_fallback", phase_market_as_of=as_of,
    )


def decode_snapshot(messages):
    from traderharness.agents.phase_market_context import PHASE_MARKET_CONTEXT_PREFIX

    contents = [item["content"] for item in messages
                if isinstance(item.get("content"), str)
                and item["content"].startswith(PHASE_MARKET_CONTEXT_PREFIX)]
    assert len(contents) == 1
    return json.loads(contents[0][len(PHASE_MARKET_CONTEXT_PREFIX):])


class Client:
    def __init__(self):
        self.calls = []

    async def chat(self, messages, tools=None, temperature=None):
        self.calls.append(copy.deepcopy(messages))
        if len(self.calls) == 1:
            return {"content": "", "tool_calls": [{"id": "noop", "type": "function",
                    "function": {"name": "noop", "arguments": "{}"}}]}
        return {"content": "wait"}


@pytest.mark.asyncio
async def test_every_actual_request_retains_current_snapshot_after_compaction():
    ctx = context()
    client = Client()
    registry = ToolRegistry()

    async def noop(params, current):
        return {"ok": True}

    registry.register(ToolDefinition("noop", "local fixture", {"type": "object"}, noop))
    loop = AgentLoop(client, registry, "system", phase_input_policy=POLICY)
    loop._context.max_context_tokens = 1
    for _ in range(12):
        loop._context.add_message({"role": "user", "content": "old " * 100})
    await loop._run_phase(ctx, max_iter=2, exclude_tools=set())
    assert len(client.calls) == 2
    for messages in client.calls:
        snapshot = decode_snapshot(messages)
        assert snapshot["securities"][0]["intraday_bars"][0]["close"] == 10
        assert len(snapshot["securities"][0]["intraday_bars"]) == 1
        assert snapshot["policy"] == POLICY
    assert all("PHASE_MARKET_CONTEXT" not in item.get("content", "") for item in loop._context.messages)
    assert ctx.tool_call_cache["watchlist"] == {}


def test_explicit_fallback_refresh_does_not_mutate_watchlist_or_legacy_scope():
    from traderharness.agents.window_context import refresh_trading_window

    ctx = context()
    refresh_trading_window(ctx, window="open_1")
    assert len(ctx.window_minutes[CODE]) == 1
    assert ctx.tool_call_cache["watchlist"] == {}
    ctx.phase_input_policy = "recorded_messages_v1"
    refresh_trading_window(ctx, window="open_1")
    assert ctx.window_minutes == {}


def test_snapshot_filters_asof_session_and_later_window_without_fetching():
    from traderharness.agents.phase_market_context import build_phase_market_snapshot

    ctx = context(as_of=datetime(2024, 3, 5, 9, 55))
    ctx._current_sub_window = "open_2"
    snapshot = build_phase_market_snapshot(ctx)
    assert [row["close"] for row in snapshot["securities"][0]["intraday_bars"]] == [10]
    assert snapshot["securities"][0]["daily_bars"][-1]["close"] == 9
    assert snapshot["data_status"] == "partial"


def test_missing_asof_is_explicit_unavailable_not_future_window_end():
    from traderharness.agents.phase_market_context import build_phase_market_snapshot

    snapshot = build_phase_market_snapshot(context(as_of=None))
    assert snapshot["data_status"] == "unavailable"
    assert snapshot["securities"][0]["intraday_bars"] == []
    assert "as_of_unavailable" in snapshot["unavailable_reasons"]


def test_masked_snapshot_preserves_numeric_volume_and_deterministic_hash():
    from traderharness.agents.phase_market_context import append_phase_market_snapshot

    ctx = context()
    ctx.date_masker = DateMasker(DAY)
    ctx.entity_masker = EntityMasker([CODE], style="opaque", safe_egress=True)
    first = append_phase_market_snapshot([], ctx, phase_input_policy=POLICY)
    assert first == append_phase_market_snapshot([], ctx, phase_input_policy=POLICY)
    snapshot = decode_snapshot(first)
    assert snapshot["session_date"] == "D+0"
    assert snapshot["securities"][0]["stock_code"] != CODE
    assert snapshot["securities"][0]["intraday_bars"][0]["volume"] == 600519
    assert "2024-03-05" not in first[0]["content"]


def test_legacy_message_fingerprint_is_exact_and_new_policy_works_in_replay():
    from traderharness.agents.phase_market_context import append_phase_market_snapshot

    ctx = context()
    ctx.replay_mode = True
    original = [{"role": "system", "content": "original"}, {"role": "user", "content": "bar"}]
    before = copy.deepcopy(original)
    legacy = append_phase_market_snapshot(original, ctx, phase_input_policy="recorded_messages_v1")
    assert request_fingerprint(legacy, []) == request_fingerprint(before, [])
    assert original == before
    newer = append_phase_market_snapshot(original, ctx, phase_input_policy=POLICY)
    assert decode_snapshot(newer)["policy"] == POLICY
    assert request_fingerprint(newer, []) != request_fingerprint(before, [])


def test_unknown_policy_fails_closed():
    from traderharness.agents.phase_market_context import append_phase_market_snapshot

    with pytest.raises(ValueError, match="phase input policy"):
        append_phase_market_snapshot([], context(), phase_input_policy="typo")


def test_pre_market_snapshot_excludes_current_daily_and_all_intraday():
    from traderharness.agents.phase_market_context import build_phase_market_snapshot

    ctx = context()
    ctx.current_phase = "pre_market"
    ctx._current_sub_window = None
    snapshot = build_phase_market_snapshot(ctx)
    assert snapshot["securities"][0]["intraday_bars"] == []
    assert [row["close"] for row in snapshot["securities"][0]["daily_bars"]] == [9]


def test_incomplete_prices_cannot_be_reported_as_available():
    from traderharness.agents.phase_market_context import build_phase_market_snapshot

    ctx = context()
    frame = ctx._bus.get_5min_bars(CODE).copy()
    frame.loc[0, "amount"] = float("nan")
    ctx.window_minutes[CODE] = frame
    snapshot = build_phase_market_snapshot(ctx)
    assert snapshot["data_status"] == "partial"
    assert "incomplete_ohlcva" in snapshot["securities"][0]["unavailable_reasons"]
    assert snapshot["securities"][0]["intraday_bars"][0]["amount"] is None


def test_refresh_uses_actual_arrival_price_and_never_future_phase_price():
    from traderharness.agents.window_context import refresh_trading_window

    ctx = context(as_of=datetime(2024, 3, 5, 9, 55))
    refresh_trading_window(ctx, window="open_2")
    assert ctx.execution_price == {}
    assert len(ctx.window_minutes[CODE]) == 1
    ctx.phase_market_as_of = None
    ctx._bus._paper_execution = object()
    refresh_trading_window(ctx, window="open_2")
    assert ctx.execution_price == {}


def test_utc_asof_is_shanghai_and_other_session_is_unavailable():
    from traderharness.agents.phase_market_context import build_phase_market_snapshot

    ctx = context(as_of=pd.Timestamp("2024-03-05T01:50:00Z"))
    assert build_phase_market_snapshot(ctx)["securities"][0]["intraday_bars"][0]["close"] == 10
    ctx.phase_market_as_of = datetime(2024, 3, 6, 9, 50)
    snapshot = build_phase_market_snapshot(ctx)
    assert snapshot["data_status"] == "unavailable"
    assert "as_of_session_mismatch" in snapshot["unavailable_reasons"]


def test_scope_is_explicit_and_never_expands_to_the_whole_preload():
    from traderharness.agents.phase_market_context import build_phase_market_snapshot

    ctx = context()
    ctx.preloaded_daily["000001"] = ctx.preloaded_daily[CODE]
    assert [item["stock_code"] for item in build_phase_market_snapshot(ctx)["securities"]] == [CODE]
    ctx.phase_market_scope_codes = []
    snapshot = build_phase_market_snapshot(ctx)
    assert snapshot["securities"] == []
    assert snapshot["data_status"] == "unavailable"


@pytest.mark.asyncio
async def test_default_loop_policy_preserves_legacy_actual_request_messages():
    original = [{"role": "user", "content": "exact legacy input"}]
    calls = []
    for policy in [None, "recorded_messages_v1"]:
        client = Client()
        options = {} if policy is None else {"phase_input_policy": policy}
        loop = AgentLoop(client, ToolRegistry(), "system", **options)
        loop._context.messages.extend(copy.deepcopy(original))
        await loop._run_phase(context(), max_iter=1, exclude_tools=set())
        calls.append(client.calls[0])
    assert calls[0] == calls[1] == original


def test_historical_revealed_bars_define_asof_and_new_policy_record_replays(tmp_path):
    from traderharness.agents.phase_market_context import append_phase_market_snapshot
    from traderharness.agents.window_context import refresh_trading_window
    from traderharness.trajectory.replay import ReplayPlayer, ReplayRecorder

    requests = []
    for replay in [False, True]:
        ctx = context(as_of=None)
        ctx.replay_mode = replay
        ctx.phase_market_scope_codes = []
        ctx.tool_call_cache["watchlist"] = {CODE: "existing focus"}
        refresh_trading_window(ctx, window="open_1")
        first = append_phase_market_snapshot([], ctx, phase_input_policy=POLICY)
        first_snapshot = decode_snapshot(first)
        assert first_snapshot["as_of"] == "2024-03-05T09:50:00"
        assert [row["close"] for row in first_snapshot["securities"][0]["intraday_bars"]] == [10]
        ctx._current_sub_window = "open_2"
        refresh_trading_window(ctx, window="open_2")
        second = append_phase_market_snapshot([], ctx, phase_input_policy=POLICY)
        assert [row["close"] for row in decode_snapshot(second)["securities"][0]["intraday_bars"]] == [10, 20]
        requests.append([first, second])
    assert requests[0] == requests[1]
    recorder = ReplayRecorder()
    for messages in requests[0]:
        recorder.record_llm_call(messages=messages, tools=[], output={"content": "wait"})
    path = tmp_path / "new-policy-recording.jsonl"
    recorder.save(path)
    player = ReplayPlayer(path)
    for messages in requests[1]:
        assert player.require_response(messages=messages, tools=[])["content"] == "wait"
    player.assert_consumed()


def test_historical_asof_is_last_revealed_bar_not_the_stage_end():
    from traderharness.agents.phase_market_context import build_phase_market_snapshot
    from traderharness.agents.window_context import refresh_trading_window

    ctx = context(as_of=None)
    ctx._current_sub_window = "open_2"
    ctx._bus.get_5min_bars = lambda code, target_date=None: pd.DataFrame([
        {"datetime": datetime(2024, 3, 5, 9, 45), "date": DAY,
         "open": 10, "high": 10, "low": 10, "close": 10, "volume": 1, "amount": 10},
    ])
    refresh_trading_window(ctx, window="open_2")
    assert build_phase_market_snapshot(ctx)["as_of"] == "2024-03-05T09:45:00"
    ctx._current_sub_window = "close_1"
    snapshot = build_phase_market_snapshot(ctx)
    assert snapshot["data_status"] == "unavailable"
    assert "as_of_unavailable" in snapshot["unavailable_reasons"]


def test_live_refresh_alias_uses_matching_current_subwindow_without_erasing_prices():
    from traderharness.agents.window_context import refresh_trading_window

    ctx = context()
    ctx._bus._paper_execution = object()
    refresh_trading_window(ctx, window="open")
    assert ctx.execution_price[CODE] == Decimal("10.00")
    assert len(ctx.window_minutes[CODE]) == 1
    with pytest.raises(ValueError, match="phase"):
        refresh_trading_window(ctx, window="close")


def test_close_window_cannot_use_morning_only_bar_as_an_execution_price():
    from traderharness.agents.window_context import refresh_trading_window

    ctx = context(as_of=datetime(2024, 3, 5, 14, 50))
    ctx.current_phase = "close_window"
    ctx._current_sub_window = "close_1"
    refresh_trading_window(ctx, window="close_1")
    assert ctx.execution_price == {}


def test_stale_bar_and_other_code_fresh_bar_do_not_prove_this_security_current():
    from traderharness.agents.phase_market_context import build_phase_market_snapshot

    ctx = context(as_of=datetime(2024, 3, 5, 10))
    ctx._current_sub_window = "open_2"
    old = ctx._bus.get_5min_bars(CODE).iloc[:1].copy()
    old.loc[:, "datetime"] = datetime(2024, 3, 5, 9, 35)
    ctx.window_minutes[CODE] = old
    ctx.phase_market_scope_codes += ["000001"]
    ctx.window_minutes["000001"] = ctx._bus.get_5min_bars(CODE)
    snapshot = build_phase_market_snapshot(ctx)
    assert snapshot["data_status"] != "available"
    by_code = {item["stock_code"]: item for item in snapshot["securities"]}
    assert "current_stage_intraday_unavailable" in by_code[CODE]["unavailable_reasons"]
    assert "latest_bar_before_expected_cutoff" in by_code[CODE]["unavailable_reasons"]
    assert by_code[CODE]["expected_bar_at"] == "2024-03-05T10:00:00"


def test_no_historical_bar_cannot_manufacture_a_stage_end_asof():
    from traderharness.agents.phase_market_context import build_phase_market_snapshot
    from traderharness.agents.window_context import refresh_trading_window

    ctx = context(as_of=None)
    ctx._bus.get_5min_bars = lambda code, target_date=None: pd.DataFrame()
    refresh_trading_window(ctx, window="open_1")
    snapshot = build_phase_market_snapshot(ctx)
    assert snapshot["as_of"] is None
    assert snapshot["data_status"] == "unavailable"
    assert ctx.execution_price == {}


def test_legacy_refresh_creates_no_new_phase_evidence_fields():
    from traderharness.agents.window_context import refresh_trading_window

    ctx = context(as_of=None)
    ctx.phase_input_policy = "recorded_messages_v1"
    ctx.tool_call_cache["watchlist"] = {CODE: "legacy"}
    refresh_trading_window(ctx, window="open_1")
    assert not hasattr(ctx, "_phase_market_revealed_context")
    assert ctx.execution_price[CODE] == Decimal("10")


def test_explicit_live_quality_contract_is_preserved_per_code_without_fabrication():
    from traderharness.agents.phase_market_context import build_phase_market_snapshot

    ctx = context()
    live = ctx._bus.get_5min_bars(CODE).copy()
    live["source"] = "sina_1m"
    live["quality_version"] = None
    live["quality_contract"] = "paper_live_complete_1m_v1"
    ctx.window_minutes[CODE] = live
    ctx.phase_market_scope_codes += ["000001"]
    unknown = live.copy()
    unknown["quality_contract"] = None
    ctx.window_minutes["000001"] = unknown
    rows = {item["stock_code"]: item for item in build_phase_market_snapshot(ctx)["securities"]}
    assert rows[CODE]["intraday_bars"][0]["quality_contract"] == "paper_live_complete_1m_v1"
    assert rows[CODE]["intraday_bars"][0]["quality_version"] is None
    assert "quality_contract" not in rows["000001"]["intraday_bars"][0]
    live["quality_contract"] = "unknown_contract"
    ctx.window_minutes[CODE] = live
    row = build_phase_market_snapshot(ctx)["securities"][1]["intraday_bars"][0]
    assert row["quality_contract"] == "unknown_contract"
