"""Unresolved candle conflicts are evidence to review, not silent overwrites."""

import json
from pathlib import Path

from traderharness.core.checkpoint import read_state_text
from traderharness.data.governance import atomic_json


def read_conflicts(root):
    try:
        value = json.loads(read_state_text(Path(root) / ".minute_shards/conflicts.json"))
        if not isinstance(value, dict):
            raise ValueError("分钟冲突记录损坏")
        return value
    except FileNotFoundError:
        return {}


def record_conflicts(root, conflicts):
    known = read_conflicts(root)
    for row in conflicts:
        known[f"{row['code']}_{row['date']}"] = row
    atomic_json(Path(root) / ".minute_shards/conflicts.json", known)


def known_minute_conflicts(root, start, end, codes=None):
    selected = set(codes or [])
    return [
        row
        for row in read_conflicts(root).values()
        if str(start) <= row["date"] <= str(end) and (not selected or row["code"] in selected)
    ]
