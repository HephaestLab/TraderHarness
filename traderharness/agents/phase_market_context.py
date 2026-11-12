"""Versioned, point-in-time market input pinned to each actual model request.

Only environment-selected, already preloaded frames are read here.  No provider,
dataset loader, order path, or model is called.  Legacy inputs remain untouched.
"""

from __future__ import annotations

import hashlib
import json
import math
from datetime import date, datetime
from decimal import Decimal
from typing import Any

import pandas as pd

LEGACY_PHASE_INPUT_POLICY = "recorded_messages_v1"
PHASE_VISIBLE_CONTEXT_POLICY = "phase_visible_context_v2"
PHASE_MARKET_CONTEXT_PREFIX = "PHASE_MARKET_CONTEXT\n"
PHASE_INPUT_POLICIES = frozenset({LEGACY_PHASE_INPUT_POLICY, PHASE_VISIBLE_CONTEXT_POLICY})
_WINDOW_END = {"open_1": 590, "open_2": 600, "close_1": 890, "close_2": 900}
_WINDOW_START = {"open_1": 575, "open_2": 595, "close_1": 875, "close_2": 895}
_PRICE_FIELDS = ("open", "high", "low", "close", "volume", "amount")


def validate_phase_input_policy(value: str) -> str:
    if value not in PHASE_INPUT_POLICIES:
        raise ValueError(f"Unknown phase input policy: {value!r}")
    return value


def phase_market_scope_codes(ctx: Any) -> list[str]:
    """Explicit environment fallback augments focus without changing watchlists."""
    from traderharness.agents.window_context import active_focus_codes

    focus = active_focus_codes(ctx)
    fallback = getattr(ctx, "phase_market_scope_codes", ()) or ()
    return sorted(set(focus) | {str(code) for code in fallback})


def exact_phase_window(ctx: Any, window: str) -> str:
    if window in _WINDOW_END:
        return window
    current = getattr(ctx, "_current_sub_window", None)
    if (window in {"open", "close"} and current in _WINDOW_END
            and current.startswith(window + "_") and ctx.current_phase == window + "_window"):
        return current
    raise ValueError(f"Window alias does not match the current phase: {window!r}")


def _local_timestamp(value: Any) -> pd.Timestamp | None:
    if value is None:
        return None
    try:
        result = pd.Timestamp(value)
        if pd.isna(result):
            return None
        if result.tzinfo is not None:
            result = result.tz_convert("Asia/Shanghai").tz_localize(None)
        return result
    except (TypeError, ValueError, OverflowError):
        return None


def _scalar(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, (datetime, date, pd.Timestamp)):
        return value.isoformat()
    if isinstance(value, Decimal):
        value = float(value)
    if hasattr(value, "item"):
        value = value.item()
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, (str, int, float, bool)):
        return value
    return None


def _bar(row: pd.Series, *, timestamp: str) -> dict[str, Any]:
    result = {timestamp: _scalar(row[timestamp])}
    result.update({field: _scalar(row.get(field)) for field in _PRICE_FIELDS})
    # Do not invent a vendor/quality assertion when a preloaded frame lacks it.
    result["source"] = _scalar(row.get("source", row.get("provider", row.get("_source"))))
    result["quality_version"] = _scalar(row.get("quality_version", row.get("_quality_version")))
    if (quality_contract := _scalar(row.get("quality_contract"))) is not None:
        result["quality_contract"] = quality_contract
    return result


def _daily_rows(ctx: Any, code: str) -> list[dict[str, Any]]:
    frame = getattr(ctx, "preloaded_daily", {}).get(code)
    if frame is None or frame.empty or "date" not in frame:
        return []
    days = pd.to_datetime(frame["date"], errors="coerce").dt.date
    visible = frame[days < ctx.current_date].sort_values("date").tail(20)
    return [_bar(row, timestamp="date") for _, row in visible.iterrows()]


def visible_phase_bars(frame: Any, *, session_date: date, sub_window: str, as_of: Any) -> pd.DataFrame:
    """Slice a preloaded frame at both the real arrival time and stage boundary."""
    arrived = _local_timestamp(as_of)
    if (frame is None or frame.empty or "datetime" not in frame or arrived is None
            or arrived.date() != session_date or sub_window not in _WINDOW_END):
        return pd.DataFrame()
    stage_end = pd.Timestamp(session_date) + pd.Timedelta(minutes=_WINDOW_END[sub_window])
    cutoff = min(arrived, stage_end)
    stamps = frame["datetime"].map(_local_timestamp)
    mask = stamps.map(lambda stamp: stamp is not None and stamp.date() == session_date and stamp <= cutoff)
    return frame[mask].sort_values("datetime")


def slice_revealed_phase_bars(ctx: Any, frame: Any, sub_window: str) -> pd.DataFrame:
    """Called only by the environment's exact-stage refresh, never by an agent.

    Historical stages reveal their already preloaded slice on entry.  Their
    eventual as-of is the last actual bar in that slice, not the stage boundary.
    Live paper must instead supply its actual arrival time explicitly.
    """
    as_of = getattr(ctx, "phase_market_as_of", None)
    if as_of is None and getattr(getattr(ctx, "_bus", None), "_paper_execution", None) is None:
        if sub_window in _WINDOW_END:
            as_of = pd.Timestamp(ctx.current_date) + pd.Timedelta(minutes=_WINDOW_END[sub_window])
    return visible_phase_bars(frame, session_date=ctx.current_date, sub_window=sub_window, as_of=as_of)


def record_revealed_phase(ctx: Any, sub_window: str, frames: dict[str, pd.DataFrame]) -> None:
    """Bind historical arrival evidence to this exact completed reveal step."""
    if (getattr(ctx, "phase_market_as_of", None) is not None
            or getattr(getattr(ctx, "_bus", None), "_paper_execution", None) is not None):
        return
    stamps = [stamp for frame in frames.values() for value in frame.get("datetime", [])
              if (stamp := _local_timestamp(value)) is not None]
    ctx._phase_market_revealed_context = {
        "session_date": ctx.current_date,
        "sub_window": sub_window,
        "as_of": max(stamps) if stamps else None,
    }


def _phase_as_of(ctx: Any) -> pd.Timestamp | None:
    explicit = getattr(ctx, "phase_market_as_of", None)
    if explicit is not None:
        return _local_timestamp(explicit)
    if getattr(getattr(ctx, "_bus", None), "_paper_execution", None) is not None:
        return None
    revealed = getattr(ctx, "_phase_market_revealed_context", {})
    if (revealed.get("session_date") == ctx.current_date
            and revealed.get("sub_window") == getattr(ctx, "_current_sub_window", None)):
        return _local_timestamp(revealed.get("as_of"))
    return None


def _intraday_rows(ctx: Any, code: str, cutoff: pd.Timestamp | None) -> list[dict[str, Any]]:
    if cutoff is None:
        return []
    frame = getattr(ctx, "window_minutes", {}).get(code)
    if frame is None or frame.empty:
        bus = getattr(ctx, "_bus", None)
        if bus is not None:
            frame = bus.get_5min_bars(code, ctx.current_date)
    if frame is None or frame.empty or "datetime" not in frame:
        return []
    visible = visible_phase_bars(
        frame, session_date=ctx.current_date, sub_window=ctx._current_sub_window, as_of=cutoff,
    )
    return [_bar(row, timestamp="datetime") for _, row in visible.iterrows()]


def phase_execution_price(frame: Any, sub_window: str) -> Decimal | None:
    """Keep the bus contract: only this exact subwindow can supply a fill quote."""
    if frame is None or frame.empty or sub_window not in _WINDOW_START:
        return None
    stamps = frame["datetime"].map(_local_timestamp)
    mask = stamps.map(lambda stamp: stamp is not None
                      and _WINDOW_START[sub_window] <= stamp.hour * 60 + stamp.minute <= _WINDOW_END[sub_window])
    within = frame[mask]
    if within.empty:
        return None
    value = _scalar(within.iloc[-1].get("close"))
    return Decimal(str(value)).quantize(Decimal("0.01")) if value is not None else None


def build_phase_market_snapshot(ctx: Any) -> dict[str, Any]:
    """Return raw current-stage evidence, or explicit missing-data reasons.

    Intraday input requires a real environment-supplied as-of value.  The stage
    end alone cannot prove a live bar has arrived.  Historical daily context is
    the explicitly stated last twenty completed sessions in the selected scope.
    """
    phase = ctx.current_phase
    sub_window = getattr(ctx, "_current_sub_window", None)
    as_of = _phase_as_of(ctx)
    reasons: list[str] = []
    cutoff = None
    if phase != "pre_market":
        if as_of is None:
            reasons.append("as_of_unavailable")
        elif as_of.date() != ctx.current_date:
            reasons.append("as_of_session_mismatch")
        elif sub_window not in _WINDOW_END:
            reasons.append("sub_window_unavailable")
        else:
            phase_end = pd.Timestamp(ctx.current_date) + pd.Timedelta(minutes=_WINDOW_END[sub_window])
            cutoff = min(as_of, phase_end)
    codes = phase_market_scope_codes(ctx)
    if not codes:
        reasons.append("scope_empty")
    securities = []
    for code in codes:
        daily = _daily_rows(ctx, code)
        intraday = [] if phase == "pre_market" else _intraday_rows(ctx, code, cutoff)
        missing = []
        if not daily:
            missing.append("previous_daily_unavailable")
        if phase != "pre_market" and not intraday:
            missing.append("visible_intraday_unavailable")
        latest_bar = None
        expected_bar = None
        missing_stage_times = []
        if phase != "pre_market" and cutoff is not None:
            stamps = [_local_timestamp(row["datetime"]) for row in intraday]
            stamps = [stamp for stamp in stamps if stamp is not None]
            latest_bar = max(stamps) if stamps else None
            expected_bar = cutoff.floor("5min")
            first_stage = pd.Timestamp(ctx.current_date) + pd.Timedelta(minutes=_WINDOW_START[sub_window])
            current_stage = [stamp for stamp in stamps if first_stage <= stamp <= cutoff]
            if not current_stage:
                missing.append("current_stage_intraday_unavailable")
            if latest_bar is None or latest_bar < expected_bar:
                missing.append("latest_bar_before_expected_cutoff")
            expected = pd.date_range(first_stage, expected_bar, freq="5min")
            missing_stage_times = [stamp.isoformat() for stamp in expected if stamp not in stamps]
            if missing_stage_times:
                missing.append("current_stage_intraday_incomplete")
        required_rows = daily if phase == "pre_market" else intraday
        if any(any(row.get(field) is None for field in _PRICE_FIELDS) for row in required_rows):
            missing.append("incomplete_ohlcva")
        securities.append({"stock_code": code, "daily_bars": daily, "intraday_bars": intraday,
                           "latest_bar_at": latest_bar.isoformat() if latest_bar is not None else None,
                           "expected_bar_at": expected_bar.isoformat() if expected_bar is not None else None,
                           "missing_stage_bar_times": missing_stage_times,
                           "unavailable_reasons": missing})
    required_present = [bool(item["daily_bars"] if phase == "pre_market" else item["intraday_bars"])
                        for item in securities]
    complete = all(not item["unavailable_reasons"] for item in securities)
    status = "available" if required_present and all(required_present) and complete and not reasons else "unavailable"
    if any(required_present) and status != "available":
        status = "partial"
    return {
        "policy": PHASE_VISIBLE_CONTEXT_POLICY,
        "session_date": ctx.current_date.isoformat(),
        "phase": phase,
        "sub_window": sub_window,
        "as_of": as_of.isoformat() if as_of is not None else None,
        "visible_cutoff": cutoff.isoformat() if cutoff is not None else None,
        "timezone": "Asia/Shanghai",
        "scope_reason": str(getattr(ctx, "phase_market_scope_reason", "") or "active_focus"),
        "daily_lookback_sessions": 20,
        "data_status": status,
        "unavailable_reasons": reasons,
        "securities": securities,
    }


def append_phase_market_snapshot(
    messages: list[dict], ctx: Any, *, phase_input_policy: str = LEGACY_PHASE_INPUT_POLICY,
) -> list[dict]:
    """Append complete masked JSON after compaction and before request hashing."""
    validate_phase_input_policy(phase_input_policy)
    if phase_input_policy == LEGACY_PHASE_INPUT_POLICY:
        return messages
    payload = build_phase_market_snapshot(ctx)
    date_masker = getattr(ctx, "date_masker", None)
    entity_masker = getattr(ctx, "entity_masker", None)
    if date_masker is not None:
        payload = date_masker.mask_obj(payload)
    if entity_masker is not None:
        payload = entity_masker.mask_obj(payload)
    canonical = json.dumps(payload, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))
    payload["snapshot_sha256"] = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    content = PHASE_MARKET_CONTEXT_PREFIX + json.dumps(
        payload, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"),
    )
    # This is a request overlay, never an entry in the lossy conversation store.
    return [*messages, {"role": "user", "content": content}]
