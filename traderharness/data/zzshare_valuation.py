"""Date-specific public valuation snapshots, with explicit same-day status.

Field contract: zzquant/zzshare FUNDAMENTALS.md (finance_valuation). The service
labels this source jq; overwritten historical versions remain unavailable.
"""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

import httpx
import numpy as np
import pandas as pd

from traderharness.core.calendar import TradingCalendar
from traderharness.core.checkpoint import read_state_text
from traderharness.data.errors import CancelledError
from traderharness.data.governance import ProviderBudget, ProviderCooldownError, atomic_json
from traderharness.data.network import _retry_after
from traderharness.data.zzshare_source import ANONYMOUS_REQUEST_INTERVAL, ZzshareDailySource

ENDPOINT = "https://api.zizizaizai.com/v3/fundamentals/valuation"
CONTRACT = "https://github.com/zzquant/zzshare/blob/49888288f9bb0c6231d92e17142ec5df62d3b17a/FUNDAMENTALS.md"
MAPPING = {"turnover_ratio": "turn", "pe_ratio": "pe_ttm", "pb_ratio": "pb_mrq", "ps_ratio": "ps_ttm"}


def _digest(payload):
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()).hexdigest()


def normalize_zzshare_valuation(payload, day, quotes):
    if (not isinstance(payload, dict) or payload.get("code") != 200
            or not isinstance(payload.get("data"), list) or not payload["data"]
            or payload.get("count") != len(payload["data"]) or payload.get("has_more")
            or payload.get("next_offset") or payload.get("total", len(payload["data"])) != len(payload["data"])):
        raise ValueError("自在量化估值快照为空、分页不完整或数量不符")
    frame = pd.DataFrame(payload["data"])
    if {"code", "trade_date", *MAPPING} - set(frame):
        raise ValueError("自在量化估值缺少实际交易日或必要指标")
    if not frame.code.astype(str).str.fullmatch(r"(?:[03]\d{5}\.SZ|6\d{5}\.SH|[489]\d{5}\.BJ)").all():
        raise ValueError("自在量化估值证券编码未知")
    if frame.code.duplicated().any() or not frame.trade_date.eq(str(day)).all():
        raise ValueError("自在量化估值证券重复或交易日期不符")
    if ({"stock_code", "date", "is_st"} - set(quotes) or quotes.stock_code.duplicated().any()
            or not pd.to_datetime(quotes.date).dt.date.eq(day).all()
            or not quotes.is_st.isin([0, 1]).all()):
        raise ValueError("估值缺少同日明确ST状态和成员证据")
    frame["stock_code"] = frame.code.str[:6]
    hs = frame.code.str.endswith((".SH", ".SZ"))
    frame = frame.loc[hs].copy()
    members = set(quotes.stock_code)
    if not members or members - set(frame.stock_code):
        raise ValueError("估值快照缺少同日成员，不能标记完整")
    frame = frame[frame.stock_code.isin(members)].copy()
    result = frame[["stock_code"]].copy()
    result["date"] = pd.Timestamp(day)
    for original, canonical in MAPPING.items():
        numeric = pd.to_numeric(frame[original], errors="coerce")
        if ((frame[original].notna() & numeric.isna()).any()
                or (~np.isfinite(numeric) & numeric.notna()).any()
                or (original == "turnover_ratio" and numeric.lt(0).any())):
            raise ValueError(f"自在量化估值 {original} 含非数值或非法值")
        # Nulls remain null; loss-making companies may have negative ratios.
        result[canonical] = numeric
    result["is_st"] = result.stock_code.map(quotes.set_index("stock_code").is_st).astype(bool)
    result["source"] = "zzshare_jq_valuation"
    result["source_contract"] = "pe_ttm;pb_latest_public_report;ps_ttm;turn_percent"
    return result.sort_values("stock_code").reset_index(drop=True)


class ZzshareValuationSource:
    manages_shared_requests = True
    supplier_label = "自在量化交易日快照 / BaoStock"

    def __init__(self, root, *, daily=None, client=None, fallback=None, checkpoint=lambda: None):
        self.cache = Path(root) / ".valuation_shards/zzshare"
        self.daily = daily if daily is not None else ZzshareDailySource(root)
        self.client, self.fallback = client, fallback
        self.budget = ProviderBudget("zzshare", interval=ANONYMOUS_REQUEST_INTERVAL)
        self.days = {}
        self.requests, self.cached_days = 0, 0
        self.checkpoint = checkpoint

    def cached_for_routing(self, day):
        """Validate existing raw files offline; never fetch merely to estimate cost."""
        from traderharness.data.zzshare_source import ENDPOINT as DAILY_ENDPOINT
        from traderharness.data.zzshare_source import normalize_zzshare_days

        self.checkpoint()
        if day in self.days:
            return self.days[day]
        daily_cache = getattr(self.daily, 'cache', None)
        if daily_cache is None:
            return None
        quote_path, value_path = daily_cache / f'{day}.json', self.cache / f'{day}.json'
        if not quote_path.is_file() or not value_path.is_file():
            return None
        try:
            raw_quote = json.loads(read_state_text(quote_path))
            if (raw_quote.get('version') != 1 or raw_quote.get('date') != str(day)
                    or raw_quote.get('endpoint') != DAILY_ENDPOINT
                    or raw_quote.get('sha256') != _digest(raw_quote['payload'])):
                return None
            quote = normalize_zzshare_days(raw_quote['payload'], day, raw_quote['page_size'])
            quote = quote[quote.stock_code.str.startswith(('0', '3', '6'))]
            record = json.loads(read_state_text(value_path))
            if (record.get('version') != 1 or record.get('date') != str(day)
                    or record.get('endpoint') != ENDPOINT or record.get('sha256') != _digest(record['payload'])):
                return None
            frame = normalize_zzshare_valuation(record['payload'], day, quote)
        except (OSError, KeyError, TypeError, ValueError, ConnectionError):
            return None
        frame.attrs.update(source='zzshare_jq_valuation', raw_response={
            key: value for key, value in record.items() if key != 'payload'},
            limitation='来源提供按交易日估值快照，不保证恢复被覆盖的历史修订版本。')
        self.days[day] = frame
        self.cached_days += 1
        return frame

    @property
    def metrics(self):
        return dict(self.budget.snapshot(), requests=self.requests, cached_days=self.cached_days,
                    source="zzshare_jq_valuation")

    def fetch_day(self, day):
        self.checkpoint()
        if day in self.days:
            return self.days[day]
        quote = self.daily.fetch_day(day)
        path = self.cache / f"{day}.json"
        with self.budget.session(timeout=120, checkpoint=self.checkpoint):
            try:
                record = json.loads(read_state_text(path))
                if (record.get("version") != 1 or record.get("date") != str(day)
                        or record.get("endpoint") != ENDPOINT or record.get("sha256") != _digest(record["payload"])):
                    raise ValueError("估值缓存摘要或请求日期不符")
                result = normalize_zzshare_valuation(record["payload"], day, quote)
                self.cached_days += 1
            except (OSError, KeyError, TypeError, ValueError):
                deadline = time.monotonic() + 30
                self.budget.reserve(deadline=deadline, scope="valuation")
                self.checkpoint()
                owned = self.client is None
                client = self.client or httpx.Client(timeout=httpx.Timeout(20, connect=10), follow_redirects=False)
                try:
                    self.requests += 1
                    with client.stream("GET", f"{ENDPOINT}/{day}", params={"source": "jq", "limit": 10000},
                                       headers={"sdk-key": "anonymous"}) as response:
                        if response.status_code in {401, 403, 429}:
                            delay = max(300, _retry_after(response) or 0)
                            self.budget.defer(delay, scope=None if response.status_code == 429 else "valuation")
                            raise ProviderCooldownError("zzshare", delay)
                        response.raise_for_status()
                        content = bytearray()
                        for chunk in response.iter_bytes():
                            self.checkpoint()
                            content.extend(chunk)
                            if len(content) > 8 * 1024**2 or time.monotonic() > deadline:
                                raise ValueError("估值响应超过大小或时间上限")
                    payload = json.loads(content)
                finally:
                    if owned:
                        client.close()
                result = normalize_zzshare_valuation(payload, day, quote)
                record = dict(version=1, date=str(day), endpoint=ENDPOINT, payload=payload,
                              sha256=_digest(payload), contract=CONTRACT, observed_at=time.time())
                atomic_json(path, record)
            result.attrs.update(source="zzshare_jq_valuation", raw_response={
                key: value for key, value in record.items() if key != "payload"},
                limitation="来源提供按交易日估值快照，不保证恢复被覆盖的历史修订版本。")
            self.days[day] = result
            return result

    def fetch(self, codes, start, end):
        from traderharness.data.catalog import latest_session

        if start > end or end > latest_session():
            raise ValueError("估值请求包含尚未闭市或无效区间")
        try:
            frames = [self.fetch_day(day) for day in TradingCalendar(strict=True).get_trading_days(start, end)]
            result = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
            return result[result.stock_code.isin(codes)].copy() if not result.empty else result
        except CancelledError:
            raise
        except Exception:
            if self.fallback is None:
                raise
            return self.fallback.fetch(codes, start, end)
        finally:
            self.daily.close()
