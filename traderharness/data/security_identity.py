"""Small, evidence-backed daily security identity corrections.

Internal stable entities are not historical display names. Do not infer further
renames from price similarity, ticker prefixes, or today's security registry.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

AVIC_CODE_CHANGE_SOURCE = (
    "https://disc.static.szse.cn/disc/disk03/finalpage/2025-02-15/cedb693a-f5ee-4463-9682-ea33d406b569.PDF"
)
AVIC_CODE_CHANGE_EFFECTIVE = pd.Timestamp("2025-02-17")
OHLCVA = ("open", "high", "low", "close", "volume", "amount")


def canonical_daily_symbols(frame: pd.DataFrame) -> pd.DataFrame:
    """Map verified historical 300114 rows to stable internal entity 302132.

    Issuer implementation announcement 2025-028, pp. 1-2: new symbol is effective
    at the 2025-02-17 open; the legal listed entity survives and held share counts
    do not change. The source is AVIC_CODE_CHANGE_SOURCE above. Pre-effective
    provider aliases may be reconciled only when every OHLCVA value agrees.
    A post-effective old-code observation is retained for ordinary source/quality
    handling, never silently relabelled as the new symbol. Raw input is unchanged.
    """
    result = frame.copy(deep=True)
    if frame.empty or "stock_code" not in frame:
        return result
    codes = frame.stock_code.astype(str)
    affected = codes.isin(("300114", "302132"))
    if not affected.any():
        return result
    if "date" not in frame:
        raise ValueError("证券身份归一化缺少日期")
    positions = np.flatnonzero(affected.to_numpy())
    try:
        dates = pd.to_datetime(frame.iloc[positions].date, errors="raise")
        if dates.isna().any() or dates.dt.tz is not None or dates.ne(dates.dt.normalize()).any():
            raise ValueError("daily dates must be valid timezone-naive calendar dates")
        before = (dates < AVIC_CODE_CHANGE_EFFECTIVE).to_numpy()
    except (ValueError, TypeError) as exc:
        raise ValueError("证券身份归一化日期无效") from exc
    historical = positions[before]
    if not len(historical):
        return result
    # Positional assignment preserves unrelated duplicate indexes and row order.
    result["stock_code"] = codes
    column = result.columns.get_loc("stock_code")
    result.iloc[historical, column] = "302132"
    keep = np.ones(len(frame), dtype=bool)
    historical_dates = dates.iloc[np.flatnonzero(before)].to_numpy()
    for day in np.unique(historical_dates):
        group = historical[historical_dates == day]
        if len(group) < 2:
            continue
        if not set(OHLCVA).issubset(frame.columns):
            raise ValueError("证券身份去重缺少 OHLCVA，无法证明双记录一致")
        numeric = frame.iloc[group][list(OHLCVA)].apply(pd.to_numeric, errors="coerce").to_numpy(dtype=float)
        if not np.isfinite(numeric).all() or not (numeric == numeric[0]).all():
            raise ValueError(f"证券身份 300114/302132 在 {pd.Timestamp(day).date()} 的 OHLCVA 冲突或缺失")
        # Prefer the already-canonical record's ancillary fields; prices/units
        # are never averaged, scaled or reconstructed during identity handling.
        canonical = group[codes.iloc[group].eq("302132").to_numpy()]
        winner = canonical[0] if len(canonical) else group[0]
        keep[group] = False
        keep[winner] = True
    return result.iloc[np.flatnonzero(keep)].copy()
