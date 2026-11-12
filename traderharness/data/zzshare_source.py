"""Anonymous, bounded whole-market daily backup via zzshare's public service.

Protocol evidence: zzquant/zzshare commit 49888288f9bb0c6231d92e17142ec5df62d3b17a,
zzshare/core.py (anonymous header) and client.py (unadjusted candle_mode=0).
That SDK is MIT licensed; this does not imply a redistribution license for the
service's market data. Upstream exchange/provider provenance is undisclosed.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path

import httpx
import numpy as np
import pandas as pd

from traderharness.core.calendar import TradingCalendar
from traderharness.core.checkpoint import read_state_text
from traderharness.data.governance import ProviderBudget, ProviderCooldownError, atomic_json
from traderharness.data.network import _retry_after

ENDPOINT = "https://api.zizizaizai.com/v3/market/kline/day"
CONTRACT_COMMIT = "49888288f9bb0c6231d92e17142ec5df62d3b17a"
# Application pacing after an observed anonymous 429 during a long repair.
# This is not a published provider allowance; every endpoint shares the budget.
ANONYMOUS_REQUEST_INTERVAL = 6.5


def _digest(payload):
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()).hexdigest()


def normalize_zzshare_days(pages, day, page_size):
    records, declared_total = [], None
    expected = day.strftime("%Y%m%d")
    if not pages:
        raise ValueError("自在量化日线响应为空")
    for position, payload in enumerate(pages):
        if not isinstance(payload, dict) or payload.get("code") != 200:
            raise ConnectionError("自在量化返回业务错误，不能标记日线补齐")
        data = payload.get("data")
        if not isinstance(data, dict) or not isinstance(data.get("list"), list):
            raise ValueError("自在量化日线响应结构无效")
        rows = data["list"]
        if data.get("trade_date") != expected or data.get("count") != len(rows) or len(rows) > page_size:
            raise ValueError("自在量化日线日期或分页计数不符")
        if data.get("candle_mode", 0) != 0:
            raise ValueError("自在量化返回复权价格")
        if position < len(pages) - 1 and len(rows) != page_size:
            raise ValueError("自在量化分页在末页后仍有数据")
        if data.get("total") is not None:
            if declared_total is not None and declared_total != data["total"]:
                raise ValueError("自在量化分页总数发生变化")
            declared_total = data["total"]
        records.extend(rows)
    if len(pages[-1]["data"]["list"]) == page_size:
        raise ValueError("自在量化分页尚未结束，不能缓存不完整全市场快照")
    if declared_total is not None and declared_total != len(records):
        raise ValueError("自在量化分页总数与实际返回不符")
    if not records:
        raise ValueError("自在量化当日日线为空，可能尚未发布")
    frame = pd.DataFrame(records)
    required = {"ts_code", "trade_date", "open", "high", "low", "close", "volume", "turnover", "is_paused"}
    if required - set(frame):
        raise ValueError("自在量化日线缺少必要字段")
    if not frame.ts_code.astype(str).str.fullmatch(r"(?:[03]\d{5}\.SZ|6\d{5}\.SH|[489]\d{5}\.BJ)").all():
        raise ValueError("自在量化返回未知证券或市场")
    if frame.ts_code.duplicated().any() or not frame.trade_date.eq(expected).all():
        raise ValueError("自在量化日线有重复证券或混入其他日期")
    for field in ["open", "high", "low", "close", "volume", "turnover"]:
        frame[field] = pd.to_numeric(frame[field], errors="coerce")
        if not np.isfinite(frame[field]).all() or frame[field].lt(0).any():
            raise ValueError(f"自在量化 {field} 含无效数值")
    if not frame.is_paused.isin([0, 1]).all():
        raise ValueError("自在量化停牌状态无效")
    paused = frame.is_paused.eq(1)
    if (paused & (frame.volume.ne(0) | frame.turnover.ne(0))).any():
        raise ValueError("自在量化停牌证券仍有成交")
    frame["stock_code"] = frame.ts_code.str.split(".").str[0]
    frame["date"] = pd.Timestamp(day)
    frame["amount"] = frame.turnover
    frame["tradestatus"] = (~paused).astype(int).astype(str)
    frame["adjustflag"] = "3"
    return frame.drop(columns=["ts_code", "trade_date"])


class ZzshareDailySource:
    """Fallback day source; complete pages cached raw and never canonical writes.

    Default is one process-wide serialized anonymous stream at <=9.3 requests
    per minute. HTTP 429 persists supplier-wide cooldown and is never retried
    immediately. Daily prices use explicit unadjusted mode, shares and CNY.
    """

    supports_day_batch = True
    day_batch_priority = 10
    batch_size = 5
    authoritative_day_universe = True
    universe_markets = ("SH", "SZ")
    available_markets = ("SH", "SZ", "BJ")
    unverified_markets = {"BJ": "历史旧新编码映射及本地证券/撮合合同尚未验收，仅保留原始响应"}
    capability_warning = None

    def __init__(self, root, *, client=None, page_size=6000, max_pages=4, checkpoint=lambda: None):
        if not 1 <= page_size <= 10000 or not 1 <= max_pages <= 10:
            raise ValueError("自在量化分页参数超出限制")
        self.cache = Path(root) / ".daily_shards/zzshare_days"
        self.client, self.page_size, self.max_pages = client, page_size, max_pages
        self.checkpoint = checkpoint
        self.budget = ProviderBudget("zzshare", interval=ANONYMOUS_REQUEST_INTERVAL)
        self.cached_days, self.requests = 0, 0
        self.root = Path(root)
        self._day_quotes = {}
        self.membership_receipts = {}

    def expected_members(self, day):
        from traderharness.data.daily_membership import known_daily_members

        members, proof = known_daily_members(self.root, day, self._day_quotes.get(day, ()))
        self.membership_receipts[str(day)] = proof
        return members

    @staticmethod
    def supports_code(code):
        return bool(re.fullmatch(r"[036]\d{5}", str(code)))

    @property
    def metrics(self):
        return dict(self.budget.snapshot(), cached_days=self.cached_days, requests=self.requests)

    def _decorate(self, frame, pages):
        # Raw responses keep every exchange. Canonical routing remains limited
        # to audited HS identity and execution contracts: BJ historical pages
        # can expose both old and new symbols for the same economic security.
        frame = frame[frame.stock_code.str.startswith(("0", "3", "6"))].copy()
        if frame.empty:
            raise ValueError("自在量化未返回已验证沪深 A 股范围，不能标记全市场补齐")
        self._day_quotes.clear()
        self._day_quotes[frame.date.iloc[0].date()] = set(frame.stock_code)
        frame.attrs.update(
            source="zzshare",
            raw_response=dict(
                endpoint=ENDPOINT,
                contract_commit=CONTRACT_COMMIT,
                sha256=_digest(pages),
                page_count=len(pages),
                adjustment="unadjusted",
                volume_unit="shares",
                amount_unit="CNY",
                upstream_providers="undisclosed",
                universe_markets=list(self.universe_markets),
                available_markets=list(self.available_markets),
                unverified_markets=self.unverified_markets,
            ),
        )
        return frame

    def fetch_day(self, day):
        path = self.cache / f"{day}.json"
        with self.budget.session(timeout=120, checkpoint=self.checkpoint):
            try:
                record = json.loads(read_state_text(path))
                if (
                    record["version"] != 1
                    or record["date"] != str(day)
                    or record["sha256"] != _digest(record["payload"])
                ):
                    raise ValueError("自在量化缓存摘要不符")
                frame = normalize_zzshare_days(record["payload"], day, record["page_size"])
                self.cached_days += 1
                return self._decorate(frame, record["payload"])
            except (OSError, KeyError, TypeError, ValueError, ConnectionError):
                pass
            if self.client is None:
                self.client = httpx.Client(timeout=httpx.Timeout(30, connect=10), follow_redirects=False)
            pages = []
            deadline = time.monotonic() + 90
            for position in range(self.max_pages):
                self.checkpoint()
                self.budget.reserve(deadline=deadline, scope="daily")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("自在量化全市场日线超过总请求时间上限")
                self.requests += 1
                params = dict(
                    trade_date=day.strftime("%Y%m%d"),
                    offset=position * self.page_size,
                    limit=self.page_size,
                    candle_mode=0,
                )
                with self.client.stream(
                    "GET", ENDPOINT, params=params, headers={"sdk-key": "anonymous"}, timeout=min(30, remaining)
                ) as response:
                    if response.status_code in {401, 403, 429}:
                        delay = max(300, _retry_after(response) or 0)
                        self.budget.defer(delay, scope=None if response.status_code == 429 else "daily")
                        raise ProviderCooldownError("zzshare", delay)
                    response.raise_for_status()
                    content = bytearray()
                    for chunk in response.iter_bytes():
                        self.checkpoint()
                        if time.monotonic() >= deadline:
                            raise TimeoutError("自在量化日线流式读取超时")
                        content.extend(chunk)
                        if len(content) > 8 * 1024 * 1024:
                            raise ValueError("自在量化单页响应超过大小上限")
                payload = json.loads(content)
                pages.append(payload)
                if not isinstance(payload, dict) or payload.get("code") != 200:
                    raise ConnectionError("自在量化返回业务错误")
                data = payload.get("data")
                if not isinstance(data, dict) or not isinstance(data.get("list"), list):
                    raise ValueError("自在量化日线分页格式无效")
                if len(data["list"]) < self.page_size:
                    break
            frame = normalize_zzshare_days(pages, day, self.page_size)
            atomic_json(
                path,
                dict(
                    version=1,
                    date=str(day),
                    page_size=self.page_size,
                    payload=pages,
                    sha256=_digest(pages),
                    endpoint=ENDPOINT,
                    contract_commit=CONTRACT_COMMIT,
                    adjustment="unadjusted",
                    canonical_universe_markets=list(self.universe_markets),
                    response_available_markets=list(self.available_markets),
                    unverified_markets=self.unverified_markets,
                    saved_at=time.time(),
                ),
            )
            return self._decorate(frame, pages)

    def fetch(self, codes, start, end):
        """Small selected-universe fallback, sharing the same durable day cache."""
        if start > end or (end - start).days >= 31:
            raise ValueError("自在量化选择性日线备用每次最多 31 个自然日，请按月分块")
        if not codes or len(codes) > self.batch_size or any(not self.supports_code(code) for code in codes):
            raise ValueError("自在量化选择性日线备用每次需要 1–5 个沪深 A 股代码")
        frames, proofs = [], []
        for day in TradingCalendar(strict=True).get_trading_days(start, end):
            self.checkpoint()
            frame = self.fetch_day(day)
            proofs.append(frame.attrs["raw_response"])
            selected = frame[frame.stock_code.isin(codes)].copy()
            selected.attrs = {}
            frames.append(selected)
        result = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=["stock_code", "date"])
        result.attrs.update(source="zzshare", raw_response=proofs, universe_markets=self.universe_markets)
        return result

    def close(self):
        if self.client is not None:
            self.client.close()
            self.client = None
