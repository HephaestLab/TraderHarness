"""Durable security-day quality failures, separate from file existence."""

from __future__ import annotations

import json
import time
from collections import Counter
from datetime import date
from pathlib import Path

from traderharness.core.checkpoint import read_state_text
from traderharness.core.lease import FileLease
from traderharness.data.governance import atomic_json
from traderharness.data.minute_quality import QUALITY_VERSION

QUALITY_FAILURES = frozenset({"quality_failed", "source_conflict", "canonical_conflict"})


def _diagnostic(row):
    fields = ("status", "error", "source", "quality_version", "evidence", "updated_at")
    return {key: row[key] for key in fields if key in row}


def _read_minute_gaps(root):
    """Read-only and fail-closed; missing ledger differs from damaged ledger."""
    path = Path(root) / ".minute_shards/gaps.json"
    try:
        record = json.loads(read_state_text(path))
    except FileNotFoundError:
        return []
    if not isinstance(record, dict) or record.get("version") != 1 or not isinstance(record.get("items"), list):
        raise ValueError("分钟质量缺口记录损坏")
    result = {}
    for row in record["items"]:
        if (
            not isinstance(row, dict)
            or not isinstance(row.get("code"), str)
            or len(row["code"]) != 6
            or not row["code"].isdigit()
            or not isinstance(row.get("status"), str)
        ):
            raise ValueError("分钟质量缺口条目损坏")
        try:
            day = date.fromisoformat(row["date"]).isoformat()
        except (ValueError, TypeError, KeyError) as exc:
            raise ValueError("分钟质量缺口日期损坏") from exc
        result[(row["code"], day)] = row
    return [result[key] for key in sorted(result)]


def known_minute_gaps(root, start, end, codes=None):
    selected = set(codes or [])
    items = [
        row
        for row in _read_minute_gaps(root)
        if str(start) <= row["date"] <= str(end) and (not selected or row["code"] in selected)
    ]
    return dict(
        missing_stock_days=len(items),
        gap_status_counts=dict(Counter(row["status"] for row in items)),
        missing_examples=[
            dict(
                stock_code=row["code"],
                date=row["date"],
                status=row["status"],
                error=row.get("error", ""),
                source=row.get("source"),
                **{
                    key: row[key]
                    for key in ("evidence", "last_quality_failure", "last_attempt")
                    if key in row
                },
            )
            for row in items[:30]
        ],
    )


def earliest_minute_gap(root, codes=None):
    selected = set(codes or [])
    return min(
        (row["date"] for row in _read_minute_gaps(root) if not selected or row["code"] in selected), default=None
    )


def proven_quality_gap_keys(root):
    """Do not clear a proven rejection merely because a new candidate is staged."""
    return {
        (row["code"], row["date"])
        for row in _read_minute_gaps(root)
        if row["status"] in QUALITY_FAILURES or row.get("last_quality_failure")
    }


def update_minute_gaps(root, updates=(), *, cleared=()):
    """Merge only addressed days. Writers clear canonical failures after commit."""
    folder = Path(root) / ".minute_shards"
    folder.mkdir(parents=True, exist_ok=True)
    lease = FileLease(folder / "gaps.lock")
    deadline = time.monotonic() + 10
    while True:
        try:
            lease.acquire()
            break
        except RuntimeError:
            if time.monotonic() >= deadline:
                raise TimeoutError("分钟质量缺口记录正被另一个任务更新") from None
            time.sleep(0.02)
    try:
        path = folder / "gaps.json"
        try:
            record = json.loads(read_state_text(path))
        except FileNotFoundError:
            record = {"items": []}
        items = {(r["code"], r["date"]): r for r in record["items"]}
        for code, day in cleared:
            items.pop((str(code).zfill(6), str(day)), None)
        for row in updates:
            value = dict(row, code=str(row["code"]).zfill(6), date=str(row["date"]), updated_at=time.time())
            key = (value["code"], value["date"])
            previous = items.get(key, {})
            attempted = _diagnostic(value)
            proven = previous.get("last_quality_failure")
            if not proven and previous.get("status") in QUALITY_FAILURES:
                proven = _diagnostic(previous)
            if value["status"] in QUALITY_FAILURES:
                proven = _diagnostic(value)
            elif proven:
                # No new observation, a transport failure, or an older source's
                # retention limit cannot disprove an economic rejection. Keep
                # the stronger root cause visible; show the latest operational
                # attempt separately until canonical validation/commit clears it.
                value = {**previous, **proven, "updated_at": value["updated_at"]}
            if proven:
                value["last_quality_failure"] = proven
            value["last_attempt"] = attempted
            items[key] = value
        atomic_json(
            path,
            dict(
                version=1,
                quality_version=QUALITY_VERSION,
                items=[items[key] for key in sorted(items)],
                updated_at=time.time(),
            ),
        )
    finally:
        lease.release()


def clear_minute_gaps(root, days):
    update_minute_gaps(root, cleared=days)


def clear_committed_minute_gaps(root, paths):
    """Call only after the writer successfully commits these validated paths."""
    import pandas as pd

    days = set()
    for path in paths:
        frame = pd.read_parquet(path, columns=["stock_code", "datetime"])
        pairs = zip(frame["stock_code"], pd.to_datetime(frame["datetime"]).dt.date, strict=True)
        days.update((str(code).zfill(6), str(day)) for code, day in pairs)
    if days:
        clear_minute_gaps(root, days)
