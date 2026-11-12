"""Corporate-action identity shared by ingestion and pre-execution validation."""

from __future__ import annotations

import math

import pandas as pd


def action_date(value):
    stamp = pd.to_datetime(value, errors="coerce")
    return None if pd.isna(stamp) else pd.Timestamp(stamp).date().isoformat()


def action_terms(row):
    values = []
    for name in ("bonus_shares", "transfer_shares", "cash_dividend"):
        try:
            value = float(row.get(name, float("nan")))
        except (TypeError, ValueError):
            raise ValueError(f"分红行动 {name} 无效") from None
        if not math.isfinite(value) or value < 0:
            raise ValueError(f"分红行动 {name} 无效")
        values.append(value)
    return (*values, action_date(row.get("record_date")))


def same_action_terms(left, right):
    a, b = action_terms(left), action_terms(right)
    return a[-1] == b[-1] and all(abs(x - y) <= 0.000001 for x, y in zip(a[:-1], b[:-1], strict=True))


def validated_day_actions(frame):
    """Validate every event before mutation and collapse only known aliases.

    Equal amounts are not an identity: different report periods can pay the
    same amount on one ex-date. Legacy multi-row groups without a report period
    need source evidence before either dropping or executing a row.
    """
    accepted = []
    for (code, day), group in frame.groupby(["stock_code", "ex_date"], sort=False, dropna=False):
        records = group.to_dict("records")
        if len(records) > 1 and any(not action_date(row.get("report_date")) for row in records):
            raise ValueError(f"分红行动身份不明确：{code} {day}；多条旧记录缺少报告期，需核验")
        identities = {}
        for row in records:
            action_terms(row)
            period = action_date(row.get("report_date"))
            prior = identities.get(period)
            if prior is not None:
                if not same_action_terms(prior, row):
                    raise ValueError(f"分红行动冲突：{code} {day} {period}；同一报告期的经济条款不同")
                continue
            identities[period] = row
            accepted.append(row)
    return accepted
