"""Versioned conservative availability for exact and date-only announcements."""

import pandas as pd

VISIBILITY_POLICY = "announcement_available_at_v1"


def normalize_announcement_visibility(frame):
    if frame.empty or "announcement_time" not in frame:
        return frame
    if frame.attrs.get("visibility_policy") == VISIBILITY_POLICY:
        return frame
    result = frame.copy()
    raw = pd.to_datetime(result.get("raw_announcement_time", result["announcement_time"]), errors="coerce")
    raw = raw.fillna(pd.to_datetime(result["announcement_time"], errors="coerce"))
    precision = result.get("time_precision", pd.Series(None, index=result.index, dtype=object)).fillna("")
    legacy = precision.eq("") & raw.eq(raw.dt.normalize())
    date_only = precision.eq("date") | legacy
    inferred = raw.where(~date_only, raw.dt.normalize() + pd.Timedelta(days=1))
    if "available_at" in result:
        provided = pd.to_datetime(result["available_at"], errors="coerce")
        inferred = inferred.where(provided.isna() | (inferred >= provided), provided)
    result["raw_announcement_time"] = raw
    result["available_at"] = inferred
    result["announcement_time"] = inferred
    result["time_precision"] = precision.where(precision.ne(""), "timestamp").where(~date_only, "date")
    result["legacy_date_precision"] = legacy
    result.attrs["visibility_policy"] = VISIBILITY_POLICY
    result.attrs["legacy_date_precision_rows"] = int(legacy.sum())
    return result


def announcement_visible_mask(frame, ctx):
    # Historical research has no exact intraday cutoff, so only evidence
    # available by the start of that date is admitted. Live has an exact clock.
    cutoff = pd.Timestamp(ctx.tool_call_cache.get("_market_as_of", ctx.current_date))
    return frame["announcement_time"] <= cutoff
