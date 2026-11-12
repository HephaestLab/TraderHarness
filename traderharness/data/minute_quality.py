"""Validate actual unadjusted bars before accepting a durable minute shard."""

from __future__ import annotations

import numpy as np
import pandas as pd

FIELDS = ["stock_code", "datetime", "open", "high", "low", "close", "volume", "amount"]
QUALITY_VERSION = 2


def source_id(source):
    if not isinstance(source, str) or not source:
        return "unknown"
    return {
        "通达信": "tdx",
        "BaoStock": "baostock",
        "新浪": "sina",
        "东方财富": "eastmoney",
        "eastmoney_legacy": "eastmoney",
        "canonical": "unknown",
    }.get(source, source or "unknown")


def validate_bar_economics(frame, *, source=None):
    """Reject impossible OHLC/volume/amount combinations without repairing bars.

    The TDX stock wire reports lot-quantized volume. Its conservative uncertainty
    interval is not an estimate of missing shares and must never rewrite volume.
    Other sources do not inherit that exception.
    """
    amount = frame["amount"].to_numpy(dtype=float)
    volume = frame["volume"].to_numpy(dtype=float)
    volume_error = 100 if source_id(source) == "tdx" else 0
    amount_error = np.maximum(1e-6, np.abs(amount) * 1e-12)
    if volume_error:
        with np.errstate(over="ignore", invalid="ignore"):
            encoded = amount.astype(np.float32)
            spacing = np.maximum(
                np.nextafter(encoded, np.float32(np.inf)).astype(float) - encoded,
                encoded.astype(float) - np.nextafter(encoded, np.float32(-np.inf)).astype(float),
            )
        if not np.isfinite(spacing).all():
            raise ValueError("通达信成交额超出 wire 数值范围")
        amount_error = spacing + 0.001
    minimum = np.maximum(0, frame["low"].to_numpy(dtype=float) - 0.011) * np.maximum(0, volume - volume_error)
    maximum = (frame["high"].to_numpy(dtype=float) + 0.011) * (volume + volume_error)
    impossible = (amount + amount_error < minimum) | (amount - amount_error > maximum)
    if impossible.any():
        row = frame.iloc[int(np.flatnonzero(impossible)[0])]
        raise ValueError(f"{row['datetime']} 分钟量额与高低价不相容（VWAP），拒绝猜测成交量或补造价格")


def validate_minute_shard(frame, daily, code, start, end, *, source=None):
    if frame is None or frame.empty:
        raise ValueError("分钟源返回空数据，不能标记补齐")
    if set(FIELDS) - set(frame.columns):
        raise ValueError("分钟数据缺少必要价格、量额或时间字段")
    if source is None and "data_source" in frame:
        origins = {source_id(value) for value in frame["data_source"].fillna("unknown").unique()}
        if len(origins) != 1:
            raise ValueError("同一交易日含多个分钟来源，必须整日验证和替换，不能逐字段拼接")
        source = next(iter(origins))
    source = source_id(source)
    frame = frame[FIELDS].copy()
    frame.attrs = {}
    frame["stock_code"] = frame["stock_code"].astype(str).str.zfill(6)
    frame["datetime"] = pd.to_datetime(frame["datetime"], errors="coerce")
    if frame["datetime"].dt.tz is not None:
        frame["datetime"] = frame["datetime"].dt.tz_convert("Asia/Shanghai").dt.tz_localize(None)
    if frame["datetime"].isna().any() or not frame["stock_code"].eq(code).all():
        raise ValueError("分钟证券或时间无效")
    if not frame["datetime"].dt.date.between(start, end).all():
        raise ValueError("分钟数据超出请求区间")
    if frame.duplicated(["stock_code", "datetime"]).any():
        raise ValueError("分钟数据包含重复时间，不静默覆盖")
    for field in FIELDS[2:]:
        frame[field] = pd.to_numeric(frame[field], errors="coerce")
        if not np.isfinite(frame[field]).all() or (frame[field] < 0).any():
            raise ValueError(f"分钟 {field} 包含无效数值")
    if (frame[["open", "high", "low", "close"]] <= 0).any().any():
        raise ValueError("分钟价格必须为正")
    if (
        (frame["high"] < frame[["open", "close", "low"]].max(axis=1))
        | (frame["low"] > frame[["open", "close", "high"]].min(axis=1))
    ).any():
        raise ValueError("分钟高低价关系异常")
    validate_bar_economics(frame, source=source)
    minute = frame["datetime"].dt.hour * 60 + frame["datetime"].dt.minute
    slots = ((minute.between(575, 690)) | (minute.between(785, 900))) & (minute % 5 == 0)
    if not slots.all() or (frame["datetime"].dt.second != 0).any():
        raise ValueError("分钟结束时间不在连续竞价五分钟窗口")
    anchor = daily.copy()
    anchor["date"] = pd.to_datetime(anchor["date"]).dt.date
    anchor = anchor[anchor["stock_code"].eq(code) & anchor["date"].between(start, end) & (anchor["volume"] > 0)]
    frame = frame.sort_values("datetime").reset_index(drop=True)
    grouped = dict(iter(frame.groupby(frame["datetime"].dt.date)))
    if set(anchor["date"]) - set(grouped):
        raise ValueError("分钟数据缺少有日线成交的交易日")
    if set(grouped) - set(anchor["date"]):
        raise ValueError("分钟记录与日线交易日不一致")
    sparse_days = []
    for row in anchor.itertuples():
        bars = grouped[row.date]
        actual = {
            "open": bars.iloc[0]["open"],
            "high": bars["high"].max(),
            "low": bars["low"].min(),
            "close": bars.iloc[-1]["close"],
        }
        for field, value in actual.items():
            if not np.isclose(value, float(getattr(row, field)), atol=0.011, rtol=0):
                raise ValueError(
                    f"{row.date} 分钟聚合 {field}={value:g} 与不复权日线 {float(getattr(row, field)):g} 不一致"
                )
        # Small rounding differences are permitted, not lots/shares confusion or
        # missing active bars. Auction/after-hours differences remain visible as
        # failed shards instead of synthesizing prices or guessing corrections.
        if not np.isclose(bars["volume"].sum(), float(row.volume), atol=100, rtol=0.001):
            raise ValueError(f"{row.date} 分钟成交量与日线不一致，可能缺棒或单位错误")
        if hasattr(row, "amount") and not np.isclose(bars["amount"].sum(), float(row.amount), atol=1, rtol=0.005):
            raise ValueError(f"{row.date} 分钟成交额与日线不一致")
        if len(bars) < 48:
            sparse_days.append(str(row.date))
    frame["volume"] = frame["volume"].round().astype("int64")
    frame["date"] = frame["datetime"].dt.date
    frame["year"] = frame["datetime"].dt.year.astype("int32")
    frame["data_source"] = source
    frame["quality_version"] = QUALITY_VERSION
    return frame, {
        "version": QUALITY_VERSION,
        "source": source,
        "bar_price_volume_checked": True,
        "daily_reconciled": True,
        "days": len(anchor),
        "sparse_days": sparse_days,
    }


def compare_minute_shards(first, second):
    left, right = first.set_index("datetime"), second.set_index("datetime")
    if set(left.index) != set(right.index):
        raise ValueError("交叉核验：两个供应商的分钟时间范围不一致")
    right = right.reindex(left.index)
    for field in ["open", "high", "low", "close"]:
        if not np.isclose(left[field], right[field], atol=0.011, rtol=0).all():
            raise ValueError(f"交叉核验：两个供应商的 {field} 不一致")
    if not np.isclose(left["volume"], right["volume"], atol=100, rtol=0.001).all():
        raise ValueError("交叉核验：两个供应商的成交量不一致")
    if not np.isclose(left["amount"], right["amount"], atol=1, rtol=0.005).all():
        raise ValueError("交叉核验：两个供应商的成交额不一致")
