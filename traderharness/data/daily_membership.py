"""A verified listing registry is a lower bound, never a quote-derived delisting.

The raw snapshot can continue to prove already-known entities after capture;
missing quotes cannot end their listing lifetime. Newly observed real candles
can add an entity for that observation date. This is explicitly not a fresh
complete registry when the requested date follows the snapshot observation.
"""

from __future__ import annotations

import json
import math
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

from traderharness.core.checkpoint import read_state_text
from traderharness.data.historical_universe import _digest, _normalize
from traderharness.data.security_identity import AVIC_CODE_CHANGE_EFFECTIVE


def known_daily_members(root, day, observed_quotes=()):
    path = Path(root) / ".daily_shards/baostock_stock_basic.json"
    try:
        record = json.loads(read_state_text(path))
        if (record.get("version") != 1 or record.get("endpoint") != "query_stock_basic"
                or record.get("sha256") != _digest(record["payload"])
                or not math.isfinite(record["saved_at"])):
            raise ValueError("独立证券注册表摘要或观测时间不符")
        life = _normalize(record)
        observed = datetime.fromtimestamp(record["saved_at"], ZoneInfo("Asia/Shanghai")).date()
    except (OSError, KeyError, TypeError, ValueError, OverflowError) as exc:
        raise ValueError("缺少可验证的独立证券注册表，不能把报价列表视为完整上市范围") from exc
    stamp = pd.Timestamp(day)
    if stamp < life.ipoDate.min():
        raise ValueError("请求日期早于独立注册表可证明的上市边界")
    active = life[life.ipoDate.le(stamp) & (life.outDate.isna() | life.outDate.ge(stamp))]
    members = set(active.code.str[3:])
    if stamp < AVIC_CODE_CHANGE_EFFECTIVE and "300114" in members:
        members.remove("300114")
        members.add("302132")
    elif stamp >= AVIC_CODE_CHANGE_EFFECTIVE:
        members.discard("300114")
    members.update(observed_quotes)
    from traderharness.data.delisting_coverage import confirmed_delistings

    exclusions = {code: str(effective) for code, effective in confirmed_delistings(root).items()
                  if stamp.date() >= effective}
    members.difference_update(exclusions)
    return members, dict(
        source="baostock_query_stock_basic", raw_sha256=record["sha256"], cache_path=str(path),
        snapshot_observed_date=str(observed), date=str(day),
        completeness="historical_registry" if day <= observed else "prior_registry_lower_bound_and_observed_quotes",
        fresh_registry=day <= observed, missing_quote_does_not_prove_delisting=True,
        official_delisting_exclusions=exclusions,
    )
