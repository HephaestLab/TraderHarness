"""BaoStock listing lifetimes, kept separate from prices and daily trade status.

The source's empty-code endpoint includes delisted securities. Its outDate is
inclusive: this matches the retained daily/all-stock evidence, including the
last-day 600896 observation on 2022-07-25. Current names/status are not historical
agent features; callers receive only source membership codes and evidence.
"""

from __future__ import annotations

import hashlib
import json
import math
import socket
import time
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeoutError
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

from traderharness.core.checkpoint import read_state_text
from traderharness.data.daily_sources import _read_baostock_result
from traderharness.data.governance import ProviderBudget, atomic_json, baostock_session

FIELDS = ["code", "code_name", "ipoDate", "outDate", "type", "status"]
HS_STOCK = r"(?:sh\.6\d{5}|sz\.(?:00|30)\d{4})"


@baostock_session
def _query_stock_basic():
    import baostock as bs

    socket.setdefaulttimeout(20)
    login = bs.login()
    if str(login.error_code) != "0":
        raise ConnectionError(f"BaoStock 基本信息登录失败: {login.error_code}: {login.error_msg}")
    try:
        result = bs.query_stock_basic()
        payload = _read_baostock_result(result)
        if getattr(result, "method", None) != "query_stock_basic":
            raise ValueError("BaoStock 基本信息响应方法不符")
        return dict(payload=payload, complete=True, last_page=int(result.cur_page_num),
                    per_page_count=int(result.per_page_count), last_page_rows=len(result.data))
    finally:
        bs.logout()


def _digest(payload):
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def _normalize(response):
    payload = response["payload"]
    if (response.get("complete") is not True or payload.get("fields") != FIELDS
            or not payload.get("rows")):
        raise ValueError("BaoStock 全证券基本信息响应未完整返回")
    page, size, tail = (int(response[key]) for key in ("last_page", "per_page_count", "last_page_rows"))
    if page < 1 or size < 1 or not 0 <= tail < size or len(payload["rows"]) != (page - 1) * size + tail:
        raise ValueError("BaoStock 基本信息分页数量不完整")
    frame = pd.DataFrame(payload["rows"], columns=FIELDS)
    if frame.code.duplicated().any():
        raise ValueError("BaoStock 基本信息证券重复")
    frame = frame.loc[frame.code.astype(str).str.fullmatch(HS_STOCK)].copy()
    if frame.empty or not frame.type.eq("1").all() or not frame.status.isin(["0", "1"]).all():
        raise ValueError("BaoStock 沪深股票基本信息类型或状态不完整")
    ipo = pd.to_datetime(frame.ipoDate, format="%Y-%m-%d", errors="coerce")
    out = pd.to_datetime(frame.outDate.replace("", None), format="%Y-%m-%d", errors="coerce")
    if (ipo.isna().any() or (frame.outDate.ne("") & out.isna()).any()
            or (frame.status.eq("0") & out.isna()).any()
            or (frame.status.eq("1") & out.notna()).any()
            or (out.notna() & out.lt(ipo)).any()):
        raise ValueError("BaoStock 上市/退市日期不能证明历史成员范围")
    frame["ipoDate"], frame["outDate"] = ipo, out
    return frame


class BaostockHistoricalUniverse:
    """One complete, at-most-one-day-old snapshot for many historical dates.

    This opt-in helper does not publish coverage, suspend securities, supply
    prices, or replace source-code identity resolution. Invalid/expired cache
    never silently falls back to a survivor-only or stale universe.
    """

    def __init__(self, root, *, cache_ttl=86400, clock=time.time):
        if not math.isfinite(cache_ttl) or not 0 < cache_ttl <= 86400:
            raise ValueError("证券基本信息缓存期限必须大于零且不超过一天")
        self.cache = Path(root) / ".daily_shards" / "baostock_stock_basic.json"
        self.cache_ttl, self.clock = cache_ttl, clock

    def _request(self):
        pool = ProcessPoolExecutor(max_workers=1)
        try:
            return pool.submit(_query_stock_basic).result(timeout=165)
        except FutureTimeoutError:
            for process in getattr(pool, "_processes", {}).values():
                process.terminate()
            raise TimeoutError("BaoStock 全证券基本信息查询超时，未接受部分名录") from None
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

    def _cached(self, day):
        try:
            record = json.loads(read_state_text(self.cache))
            age = self.clock() - record["saved_at"]
            observed_day = datetime.fromtimestamp(record["saved_at"], ZoneInfo("Asia/Shanghai")).date()
            if (record["version"] != 1 or record["endpoint"] != "query_stock_basic"
                    or record["sha256"] != _digest(record["payload"])
                    or not math.isfinite(age) or not 0 <= age < self.cache_ttl or day > observed_day):
                return None
            return record, _normalize(record)
        except (OSError, ValueError, KeyError, TypeError, OverflowError):
            return None

    def _snapshot(self, day):
        existing = self._cached(day)
        if existing is not None:
            return existing
        # Independent cache instances/processes must not both refresh after
        # waiting on the shared Bao socket lease. Recheck under a cache lease.
        suffix = "stock-basic-" + hashlib.sha256(str(self.cache.resolve()).encode()).hexdigest()[:16]
        with ProviderBudget("baostock").session(suffix=suffix, timeout=180):
            existing = self._cached(day)
            if existing is not None:
                return existing
            response = self._request()
            frame = _normalize(response)
            record = dict(response, version=1, endpoint="query_stock_basic",
                          sha256=_digest(response["payload"]), saved_at=self.clock())
            atomic_json(self.cache, record)
            return record, frame

    def fetch_members(self, day):
        """Return source membership codes for one closed historical date."""
        day = date.fromisoformat(str(day))
        lifetimes = self.fetch_interval_lifetimes(day, day)
        result = lifetimes[["stock_code"]].assign(date=pd.Timestamp(day))
        result.attrs["universe_receipt"] = dict(lifetimes.attrs["universe_receipt"], date=str(day))
        return result

    def fetch_interval_lifetimes(self, start, end):
        """Load one verified snapshot for interval preparation, without names.

        A prepared archive can filter these immutable date values in memory for
        each day. This union is not itself a daily trading/suspension calendar.
        """
        from traderharness.data.catalog import latest_session

        start, end = date.fromisoformat(str(start)), date.fromisoformat(str(end))
        if start > end:
            raise ValueError("成员区间开始日期晚于结束日期")
        if end > latest_session():
            raise ValueError("不能用当前基本信息证明未来或尚未收盘日期的成员")
        record, frame = self._snapshot(end)
        first = frame.ipoDate.min().date()
        if start < first:
            raise ValueError(f"请求早于基础信息最早上市边界 {first}，历史成员范围未证实")
        members = frame.loc[frame.ipoDate.le(pd.Timestamp(end))
                            & (frame.outDate.isna() | frame.outDate.ge(pd.Timestamp(start)))]
        if members.empty:
            raise ValueError("当前证券基础信息不能证明该区间存在完整成员")
        result = pd.DataFrame(dict(stock_code=members.code.str[3:], ipoDate=members.ipoDate, outDate=members.outDate))
        result = result.sort_values("stock_code").reset_index(drop=True)
        result.attrs["universe_receipt"] = dict(
            complete=True, start_date=str(start), end_date=str(end), endpoint="query_stock_basic", markets=["SH", "SZ"],
            membership_basis="listing_lifetime", out_date_inclusive=True,
            includes_delisted=True, historical_names_verified=False, daily_trade_status_verified=False,
            source_codes_require_identity_resolution=True, earliest_ipo_date=str(first),
            raw_sha256=record["sha256"], snapshot_observed_at=record["saved_at"], cache_path=str(self.cache),
        )
        return result
