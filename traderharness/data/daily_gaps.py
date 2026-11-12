"""Known daily download gaps; partial files must never imply complete coverage."""

import json
import time
from contextlib import contextmanager
from pathlib import Path

from traderharness.core.checkpoint import read_state_text
from traderharness.core.lease import FileLease
from traderharness.data.governance import atomic_json


@contextmanager
def _gap_lease(root):
    folder = Path(root) / ".daily_shards"
    folder.mkdir(parents=True, exist_ok=True)
    lease = FileLease(folder / "gaps.lock")
    deadline = time.monotonic() + 10
    while True:
        try:
            lease.acquire()
            break
        except RuntimeError:
            if time.monotonic() >= deadline:
                raise TimeoutError("日线缺口记录正被另一个任务更新") from None
            time.sleep(0.02)
    try:
        yield
    finally:
        lease.release()


def _read(root):
    try:
        value = json.loads(read_state_text(Path(root) / ".daily_shards/gaps.json"))
        if not isinstance(value, dict) or any(not isinstance(days, list) for days in value.values()):
            raise ValueError("日线缺口记录损坏")
        return {code: set(days) for code, days in value.items()}
    except FileNotFoundError:
        return {}


def record_missing(root, missing, existing):
    """Serialize ledger updates; clear only verified committed canonical days."""
    with _gap_lease(root):
        gaps = _read(root)
        for code, days in existing.items():
            if code in gaps:
                gaps[code] -= {str(day) for day in days}
        for code, days in missing.items():
            gaps.setdefault(code, set()).update(str(day) for day in days)
        atomic_json(Path(root) / ".daily_shards/gaps.json", {code: sorted(days) for code, days in gaps.items() if days})


def _unlisted_keys(root, start, end, keys):
    """Retain original demands while exempting independently proven lifetimes."""
    from traderharness.data.listing_coverage import listing_sessions

    listed = listing_sessions(root, start, end, {code for code, _ in keys})
    listed = {code: {str(day) for day in days} for code, days in listed.items()}
    return {(code, day) for code, day in keys if code in listed and day not in listed[code]}


def known_daily_gaps(root, start, end, codes=None):
    from traderharness.data.daily_status import confirmed_nontrading_days

    selected = set(codes or [])
    nontrading = confirmed_nontrading_days(root, start, end, codes, include_retrospective=True)
    gaps = [
        (code, day)
        for code, days in _read(root).items()
        if not selected or code in selected
        for day in days
        if str(start) <= day <= str(end)
    ]
    status_keys = {(code, str(day)) for code, days in nontrading.items() for day in days}
    excused = [(code, day) for code, day in gaps if (code, day) in status_keys]
    unlisted = _unlisted_keys(root, start, end, gaps)
    gaps = sorted(set(gaps) - set(excused) - unlisted)
    return dict(
        missing_stock_days=len(gaps),
        missing_examples=[dict(stock_code=code, date=day) for code, day in sorted(gaps)[:30]],
        confirmed_nontrading_stock_days=len(status_keys),
        excused_known_gap_stock_days=len(excused),
        excused_unlisted_stock_days=len(unlisted),
        nontrading_examples=[dict(stock_code=code, date=day) for code, day in sorted(status_keys)[:30]],
    )


def earliest_daily_gap(root, codes=None):
    selected = set(codes or [])
    keys = [(code, day) for code, days in _read(root).items() if not selected or code in selected for day in days]
    if not keys:
        return None
    from traderharness.data.daily_status import confirmed_nontrading_days

    nontrading = confirmed_nontrading_days(
        root, min(day for _, day in keys), max(day for _, day in keys), codes, include_retrospective=True,
    )
    excused = {(code, str(day)) for code, days in nontrading.items() for day in days}
    excused.update(_unlisted_keys(root, min(day for _, day in keys), max(day for _, day in keys), keys))
    return min((day for code, day in keys if (code, day) not in excused), default=None)


def record_daily_scope(root, day, present_codes, excluded_codes, *, source):
    """Withdraw static-list expectations only after a complete market snapshot.

    This does not manufacture canonical coverage or assert a listing date. The
    caller must reject snapshots that omit locally known active securities.
    """
    present, excluded = set(present_codes), set(excluded_codes)
    if present & excluded or not present:
        raise ValueError("日线证券范围证据无效")
    folder = Path(root) / ".daily_shards"
    with _gap_lease(root):
        atomic_json(
            folder / "universes" / f"{day}.json",
            dict(
                version=1,
                date=str(day),
                source=source,
                members=sorted(present),
                outside_snapshot=sorted(excluded),
                recorded_at=time.time(),
            ),
        )
        gaps = _read(root)
        for code in excluded:
            if code in gaps:
                gaps[code].discard(str(day))
        atomic_json(folder / "gaps.json", {code: sorted(days) for code, days in gaps.items() if days})


def summary_daily_gaps(root):
    """Summarize known demands over their actual extent, retaining status proofs."""
    days = [day for values in _read(root).values() for day in values]
    if not days:
        return dict(missing_stock_days=0, excused_known_gap_stock_days=0)
    return known_daily_gaps(root, min(days), max(days))
