"""Reuse complete BaoStock daily snapshots for the same day's valuation fields."""

from __future__ import annotations

import json
import math
import os
from pathlib import Path

import pandas as pd

from traderharness.core.calendar import TradingCalendar
from traderharness.core.checkpoint import read_state_text
from traderharness.data.batch_checkpoints import BATCH_SIZE
from traderharness.data.daily_sources import BaostockDailySource, normalize_baostock_daily
from traderharness.data.update_providers import BaostockValuationProvider
from traderharness.data.valuation_parsing import parse_baostock_valuation_fields

BAOSTOCK_RANGE_CONTRACT = 'query_history_k_data_plus;frequency=d;adjustflag=3;turn_percent;peTTM;pbMRQ;psTTM;isST'
BAOSTOCK_DAY_CONTRACT = 'query_daily_history_k_AStock;turn_percent;peTTM;pbMRQ;psTTM;isST'


def _daily_valuation(frame):
    fields = ["stock_code", "date", "turn", "peTTM", "pbMRQ", "psTTM", "isST"]
    if not set(fields) <= set(frame):
        raise ValueError("完整日表缺少估值字段")
    value = parse_baostock_valuation_fields(frame[fields])
    value["date"] = pd.to_datetime(value.date)
    value = value.rename(columns={"peTTM": "pe_ttm", "pbMRQ": "pb_mrq", "psTTM": "ps_ttm", "isST": "is_st"})
    value['source'], value['source_contract'] = 'baostock', BAOSTOCK_DAY_CONTRACT
    return value


class BaostockRangeValuationSource(BaostockValuationProvider):
    """Keep the SDK's existing isolated worker, socket lease, budget and errors."""

    supplier_label = 'BaoStock 按证券区间'

    def fetch(self, codes, start, end, **kwargs):
        frame = super().fetch(codes, start, end, **kwargs)
        frame['source'], frame['source_contract'] = 'baostock', BAOSTOCK_RANGE_CONTRACT
        return frame


class CachedDailyValuationProvider:
    def __init__(self, root, *, daily=None, fallback=None):
        self.root = Path(root)
        self.daily = daily or BaostockDailySource(root)
        self.fallback = fallback or BaostockValuationProvider(max_attempts=1, request_interval=0, stall_timeout=90)
        self.days = {}
        self.cache_days = set()

    def fetch(self, codes, start, end):
        from traderharness.data.catalog import latest_session

        sessions = TradingCalendar(strict=True).get_trading_days(start, end)
        if any(day > latest_session() for day in sessions):
            raise ValueError("估值请求包含尚未收盘的交易日")
        frames = []
        for day in sessions:
            cached = self.root / ".daily_shards/baostock_days" / f"{day}.json"
            if day not in self.days and (cached.exists() or day in self.cache_days or len(codes) >= 16):
                try:
                    frame = self.daily.fetch_day(day)
                    self.days[day] = _daily_valuation(frame)
                finally:
                    self.daily.close()
            if day in self.days:
                frames.append(self.days[day][self.days[day].stock_code.isin(codes)])
            else:
                # Small selected universes can use one range query instead of
                # downloading a complete market day merely to read one stock.
                return self.fallback.fetch(codes, start, end)
        return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


class CostAwareValuationProvider:
    """Select one governed provider for the complete request before batching.

    Costs are request floors, not promises of elapsed time. Disk cache probing
    is deliberately bounded; unverified files never earn a cost discount.
    """

    manages_shared_requests = True
    supplier_label = '估值成本选路 / BaoStock / 自在量化'
    cache_probe_limit = 32

    def __init__(self, root, *, range_provider=None, snapshots=None):
        from traderharness.data.zzshare_valuation import ZzshareValuationSource

        self.root = Path(root)
        self.range_provider = range_provider if range_provider is not None else BaostockRangeValuationSource(
            max_attempts=1, request_interval=0, stall_timeout=90)
        # A route failure remains a failure. An implicit fallback could write a
        # different source into this route's durable checkpoint namespace.
        self.snapshots = snapshots if snapshots is not None else ZzshareValuationSource(root)
        self.selection_receipt = {}

    def _cached_baostock_days(self, sessions, checkpoint):
        if len(sessions) > self.cache_probe_limit:
            return None
        paths = [self.root / '.daily_shards/baostock_days' / f'{day}.json' for day in sessions]
        if not paths or not all(path.is_file() for path in paths):
            return None
        days = {}
        for day, path in zip(sessions, paths, strict=True):
            checkpoint()
            try:
                record = json.loads(read_state_text(path))
                if (record.get('version') != 1 or record.get('date') != str(day)
                        or record.get('endpoint') != 'query_daily_history_k_AStock'
                        or record.get('sha256') != BaostockDailySource._digest(record['payload'])):
                    return None
                raw = normalize_baostock_daily(record['payload'])
                if raw.empty or not raw.date.dt.date.eq(day).all():
                    return None
                days[day] = _daily_valuation(raw)
            except (OSError, ValueError, KeyError, TypeError):
                return None
        provider = CachedDailyValuationProvider(self.root, fallback=self.range_provider)
        provider.days = days
        return provider

    def select_for_request(self, codes, start, end, *, checkpoint=lambda: None):
        from traderharness.data.catalog import latest_session
        from traderharness.data.zzshare_source import ANONYMOUS_REQUEST_INTERVAL

        checkpoint()
        if start > end or end > latest_session():
            raise ValueError('估值请求包含尚未闭市或无效区间')
        sessions = TradingCalendar(strict=True).get_trading_days(start, end)
        count = len(set(codes))
        inner_batch = max(1, int(getattr(self.range_provider, 'batch_size', 20)))
        transactions = sum(math.ceil(min(BATCH_SIZE, count - offset) / inner_batch)
                           for offset in range(0, count, BATCH_SIZE))
        bao_units = count + 2 * transactions  # Per-security query plus login/logout per socket batch.
        bao_interval = max(0.25, 1 / max(0.1, float(os.environ.get('TRADERHARNESS_BAOSTOCK_RPS', '2'))))
        self.snapshots.checkpoint = checkpoint
        if hasattr(self.snapshots, 'daily'):
            self.snapshots.daily.checkpoint = checkpoint
        cached_snapshot_days = 0
        if len(sessions) <= self.cache_probe_limit:
            for day in sessions:
                checkpoint()
                if self.snapshots.cached_for_routing(day) is not None:
                    cached_snapshot_days += 1
        zz_units = 2 * (len(sessions) - cached_snapshot_days)  # Same-day quote/ST proof plus valuation snapshot.
        bao_seconds, zz_seconds = bao_units * bao_interval, zz_units * ANONYMOUS_REQUEST_INTERVAL
        cached_bao = self._cached_baostock_days(sessions, checkpoint)
        if cached_bao is not None:
            selected, provider = 'baostock_cached_days', cached_bao
        elif bao_seconds < zz_seconds:
            selected, provider = 'baostock_range', self.range_provider
        else:
            selected, provider = 'zzshare_daily', self.snapshots
        self.selection_receipt = dict(
            version=1, selected=selected, securities=count, sessions=len(sessions),
            start_date=str(start), end_date=str(end), baostock_request_floor=bao_units,
            baostock_socket_batches=transactions, zzshare_request_floor=zz_units,
            baostock_budget_seconds_floor=bao_seconds, zzshare_budget_seconds_floor=zz_seconds,
            cached_zzshare_days=cached_snapshot_days,
            cached_baostock_days=len(sessions) if cached_bao is not None else 0,
            cache_probe_limit=self.cache_probe_limit,
            cache_policy='validated_complete_snapshots_only; longer_ranges_assume_cold',
            estimate_kind='request_floor_not_duration_guarantee',
            excludes='pagination, retries, socket lease waits, worker startup, parsing and canonical validation',
            reason='verified cache needs no network' if cached_bao is not None else
                   'lowest governed request floor for the whole requested security/date scope',
            provider_type=f'{type(provider).__module__}.{type(provider).__qualname__}',
        )
        checkpoint()
        return provider

    def fetch(self, codes, start, end):
        provider = self.select_for_request(codes, start, end)
        result = provider.fetch(codes, start, end)
        result.attrs['valuation_route'] = dict(self.selection_receipt)
        return result
