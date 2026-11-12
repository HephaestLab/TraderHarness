"""Point-in-time live minute contracts, independent of historical collectors."""

from __future__ import annotations

import inspect
from datetime import date, datetime, time
from zoneinfo import ZoneInfo

import pandas as pd

MARKET_TIMEZONE = ZoneInfo("Asia/Shanghai")
LIVE_COLUMNS = ["stock_code", "date", "datetime", "open", "high", "low", "close", "volume", "amount"]


def market_timestamp(value) -> pd.Timestamp:
    """Naive provider clocks mean Shanghai local time, never machine-local UTC."""
    try:
        stamp = pd.Timestamp(value)
        if stamp.tzinfo is not None:
            stamp = stamp.tz_convert(MARKET_TIMEZONE).tz_localize(None)
        return stamp
    except (TypeError, ValueError, OverflowError):
        return pd.NaT


def completed_five_minute_cutoff(value: datetime) -> pd.Timestamp:
    cutoff = market_timestamp(value).floor("5min")
    if time(11, 30) < cutoff.time() < time(13, 5):
        cutoff = cutoff.replace(hour=11, minute=30)
    elif cutoff.time() > time(15):
        cutoff = cutoff.replace(hour=15, minute=0)
    return cutoff


def visible_live_minutes(frame: pd.DataFrame, cutoff: datetime, *, codes=None, source=None) -> pd.DataFrame:
    """Preserve supplied fields, limiting only identity, date and visibility."""
    if frame.empty or not {"stock_code", "datetime"}.issubset(frame.columns):
        return pd.DataFrame(columns=[*LIVE_COLUMNS, "source"])
    cutoff = market_timestamp(cutoff)
    work = frame.copy()
    work["datetime"] = pd.to_datetime(work["datetime"].map(market_timestamp))
    work["stock_code"] = work["stock_code"].astype(str).str.zfill(6)
    valid = work["datetime"].notna() & work["stock_code"].str.fullmatch(r"\d{6}")
    valid &= (work["datetime"].dt.date == cutoff.date()) & (work["datetime"] <= cutoff)
    if "date" in work:
        supplied_dates = work["date"].map(market_timestamp).map(lambda item: item.date() if pd.notna(item) else None)
        valid &= supplied_dates == work["datetime"].dt.date
    if codes is not None:
        valid &= work["stock_code"].isin({str(code).zfill(6) for code in codes})
    work = work.loc[valid].copy()
    if source is not None:
        work["source"] = source
    elif "source" not in work:
        work["source"] = "unknown_1m"
    work["source"] = work["source"].fillna("unknown_1m").astype(str)
    work["date"] = work["datetime"].dt.date
    return work


def aggregate_one_minute_to_five(frame: pd.DataFrame, cutoff: datetime) -> pd.DataFrame:
    """Require complete same-source windows, respecting each auction contract."""
    columns = [*LIVE_COLUMNS, "source"] if "source" in frame else LIVE_COLUMNS
    work = visible_live_minutes(frame, cutoff)
    cutoff = market_timestamp(cutoff)
    if work.empty:
        return pd.DataFrame(columns=columns)
    work = work.drop_duplicates(["stock_code", "source", "datetime"], keep="last")
    padding = work[(work["datetime"].dt.hour == 14) & work["datetime"].dt.minute.isin([58, 59])]
    auction_padding = set(zip(padding["stock_code"], padding["source"], strict=False))
    for column in ("open", "high", "low", "close", "volume", "amount"):
        work[column] = pd.to_numeric(
            work.get(column, pd.Series(float("nan"), index=work.index)), errors="coerce"
        ).replace([float("inf"), float("-inf")], float("nan"))
    work = work.dropna(subset=["datetime", "open", "high", "low", "close", "volume", "amount"])
    valid = (
        (work["datetime"] == work["datetime"].dt.floor("min"))
        & (work[["open", "high", "low", "close"]].min(axis=1) > 0)
        & (work["high"] >= work[["open", "close", "low"]].max(axis=1))
        & (work["low"] <= work[["open", "close", "high"]].min(axis=1))
        & (work[["volume", "amount"]].min(axis=1) >= 0)
    )
    work = work[valid].copy()
    minute = work["datetime"].dt.hour * 60 + work["datetime"].dt.minute
    opening = minute.eq(570) & work["source"].eq("eastmoney_1m")
    work = work[opening | minute.between(571, 690) | minute.between(781, 900)].copy()
    if work.empty:
        return pd.DataFrame(columns=columns)
    minute = work["datetime"].dt.hour * 60 + work["datetime"].dt.minute
    session_start = pd.Series(570, index=work.index)
    session_start.loc[minute >= 720] = 780
    bucket_end = session_start + ((minute - session_start + 4) // 5) * 5
    bucket_end.loc[minute.eq(570)] = 575
    work["bucket_end"] = work["datetime"].dt.normalize() + pd.to_timedelta(bucket_end, unit="m")
    work = work[work["bucket_end"] <= cutoff]

    def complete_bucket(bars):
        first = bars.iloc[0]
        times = set(bars["datetime"].dt.hour * 60 + bars["datetime"].dt.minute)
        end = first["bucket_end"].hour * 60 + first["bucket_end"].minute
        expected = set(range(end - 4, end + 1))
        if end == 575 and first["source"] == "eastmoney_1m":
            expected.add(570)
        if times == expected:
            return True
        # Both exchanges use a final single auction; trade-only feeds may
        # legitimately omit 14:58/14:59, never arbitrary continuous minutes.
        code = first["stock_code"]
        ashare = {"000", "001", "002", "003", "300", "301", "302", "600", "601", "603", "605", "688", "689"}
        if (
            end != 900
            or first["source"] == "eastmoney_1m"
            or times != {896, 897, 900}
            or code[:3] not in ashare
            or cutoff.date() < date(2018, 8, 20)
            or (code, first["source"]) in auction_padding
        ):
            return False
        auction = bars[bars["datetime"].dt.hour.eq(15)].iloc[0]
        return bool(
            auction["volume"] > 0
            and auction["amount"] > 0
            and auction[["open", "high", "low", "close"]].eq(auction["close"]).all()
        )

    complete = work.groupby(["stock_code", "source", "bucket_end"]).filter(complete_bucket)
    if complete.empty:
        return pd.DataFrame(columns=columns)
    grouped = (
        complete.sort_values("datetime")
        .groupby(["stock_code", "source", "bucket_end"], as_index=False)
        .agg(
            open=("open", "first"),
            high=("high", "max"),
            low=("low", "min"),
            close=("close", "last"),
            volume=("volume", "sum"),
            amount=("amount", "sum"),
        )
        .rename(columns={"bucket_end": "datetime"})
    )
    # Both sources may have a completed cached bucket. Select one entire bar
    # using the explicit live priority; never use one source to fill fields.
    grouped["_rank"] = grouped["source"].map({"eastmoney_1m": 0, "sina_1m": 1}).fillna(2)
    grouped = grouped.sort_values(["_rank", "source"]).drop_duplicates(["stock_code", "datetime"], keep="first")
    grouped["date"] = grouped["datetime"].dt.date
    return grouped[columns].sort_values(["stock_code", "datetime"]).reset_index(drop=True)


def current_live_codes(frame: pd.DataFrame, cutoff: datetime) -> set[str]:
    bars = aggregate_one_minute_to_five(frame, cutoff)
    required = completed_five_minute_cutoff(cutoff)
    return set(bars.loc[bars["datetime"].eq(required), "stock_code"].astype(str))


def fetch_live_snapshot(provider, codes, target_date, *, cutoff, deadline):
    """Pass timing to native providers while retaining small injected test feeds."""
    method = provider.fetch_latest
    parameters = inspect.signature(method).parameters
    accepts_keywords = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in parameters.values())
    options = {
        key: value
        for key, value in {"cutoff": cutoff, "deadline": deadline}.items()
        if accepts_keywords or key in parameters
    }
    return method(codes, target_date, **options)
