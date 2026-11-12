"""Conservative vectorized fast path for already-canonical whole stock days.

Only proven-valid days are returned. All declined days still pass through the
existing per-day validator to produce its authoritative failure and evidence.
This never rewrites local bars or supplies a source-specific quality exception.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from traderharness.data.minute_quality import FIELDS, QUALITY_VERSION, source_id


def validated_canonical_days(frame, daily, code, start, end):
    """Return {date: row_count} for days equivalent to validate_minute_shard.

    Computation runs once per security's bounded local frame. Nonstandard schema
    and timezone representations decline this optimization rather than changing
    historical grouping semantics. The ordinary validator remains the fallback.
    """
    # A future authoritative gate revision must explicitly update/revalidate this
    # optimization; otherwise use the ordinary validator for every day.
    if QUALITY_VERSION != 2 or frame.empty or set(FIELDS) - set(frame):
        return {}
    try:
        work = frame[FIELDS].copy()
        work["datetime"] = pd.to_datetime(work.datetime, errors="coerce")
        if work.datetime.dt.tz is not None:
            return {}
        work["_day"] = work.datetime.dt.date
        work = work[work._day.between(start, end)].copy()
        if work.empty:
            return {}
        work["stock_code"] = work.stock_code.astype(str).str.zfill(6)
        work["_source"] = (
            frame.loc[work.index, "data_source"].fillna("unknown").map(source_id)
            if "data_source" in frame
            else "unknown"
        )
        bad = ~work.stock_code.eq(code) | work.duplicated(["stock_code", "datetime"])
        for field in FIELDS[2:]:
            work[field] = pd.to_numeric(work[field], errors="coerce")
            bad |= ~np.isfinite(work[field]) | work[field].lt(0)
        prices = work[["open", "high", "low", "close"]]
        bad |= prices.le(0).any(axis=1)
        bad |= work.high.lt(prices.max(axis=1)) | work.low.gt(prices.min(axis=1))
        minute = work.datetime.dt.hour * 60 + work.datetime.dt.minute
        bad |= ~((minute.between(575, 690) | minute.between(785, 900)) & minute.mod(5).eq(0))
        bad |= work.datetime.dt.second.ne(0)
        # Match validate_bar_economics exactly, including only TDX's documented
        # lot quantization and float32 wire uncertainty; no generic tolerance.
        amount, volume = work.amount.to_numpy(dtype=float), work.volume.to_numpy(dtype=float)
        tdx = work._source.eq("tdx").to_numpy()
        volume_error = np.where(tdx, 100, 0)
        amount_error = np.maximum(1e-6, np.abs(amount) * 1e-12)
        with np.errstate(over="ignore", invalid="ignore"):
            encoded = amount[tdx].astype(np.float32)
            spacing = np.maximum(
                np.nextafter(encoded, np.float32(np.inf)).astype(float) - encoded,
                encoded.astype(float) - np.nextafter(encoded, np.float32(-np.inf)).astype(float),
            )
            amount_error[tdx] = spacing + 0.001
            minimum = np.maximum(0, work.low.to_numpy(dtype=float) - 0.011) * np.maximum(0, volume - volume_error)
            maximum = (work.high.to_numpy(dtype=float) + 0.011) * (volume + volume_error)
        bad |= ~np.isfinite(amount_error) | (amount + amount_error < minimum) | (amount - amount_error > maximum)
        # The slow path owns unusual integer-cast edge cases.
        bad |= volume >= np.iinfo(np.int64).max
        work["_bad"] = bad
        work = work.sort_values("datetime")
        groups = work.groupby("_day", sort=False)
        actual = groups.agg(
            _open=("open", "first"),
            _high=("high", "max"),
            _low=("low", "min"),
            _close=("close", "last"),
            _volume=("volume", "sum"),
            _amount=("amount", "sum"),
            _bad=("_bad", "any"),
            _sources=("_source", "nunique"),
            _rows=("datetime", "size"),
        )
        anchor = daily.copy()
        anchor["date"] = pd.to_datetime(anchor.date).dt.date
        anchor = anchor[anchor.stock_code.eq(code) & anchor.date.between(start, end) & anchor.volume.gt(0)]
        compared = anchor.set_index("date").join(actual, how="inner")
        valid = ~compared._bad & compared._sources.eq(1)
        for field in ["open", "high", "low", "close"]:
            valid &= np.isclose(compared["_" + field], compared[field].astype(float), atol=0.011, rtol=0)
        for field, absolute, relative in [("volume", 100, 0.001), ("amount", 1, 0.005)]:
            if field not in anchor:
                continue
            actual_sum, expected = compared["_" + field], compared[field].astype(float)
            valid &= np.isclose(actual_sum, expected, atol=absolute, rtol=relative)
            # GroupBy sum and a Series sum may differ in floating-point summation
            # order. At the tolerance boundary, decline the fast path instead of
            # accepting a day whose ordinary validation could round outside it.
            dtype = work[field].dtype
            epsilon = np.finfo(dtype).eps if np.issubdtype(dtype, np.floating) else 0
            margin = epsilon * compared._rows * np.maximum(actual_sum.abs(), expected.abs()) * 4
            valid &= (actual_sum - expected).abs() < absolute + relative * expected.abs() - margin
        by_day = valid.groupby(level=0).all()
        return {day: int(actual.at[day, "_rows"]) for day in by_day[by_day].index}
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
        return {}
