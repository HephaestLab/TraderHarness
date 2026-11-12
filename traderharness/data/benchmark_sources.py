"""Real CSI 300 daily prices with an independent, bounded HTTP primary."""

from __future__ import annotations

import hashlib
import json
import time
from datetime import date
from pathlib import Path

import httpx
import numpy as np
import pandas as pd

from traderharness.core.calendar import TradingCalendar
from traderharness.data.governance import atomic_json
from traderharness.data.minute_sources import SharedRequestGate
from traderharness.data.network import RequestPolicy, resilient_request

ENDPOINT = "https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get"
SYMBOL = "sh000300"
COLUMNS = ["date", "open", "high", "low", "close"]


def _validate_prices(frame, start, end):
    if set(COLUMNS) - set(frame):
        raise ValueError("沪深300基准缺少必要价格字段")
    frame = frame.copy()
    frame["date"] = pd.to_datetime(frame.date, errors="coerce").dt.normalize()
    if frame.date.isna().any() or frame.date.duplicated().any():
        raise ValueError("沪深300基准日期无效或重复")
    frame = frame[frame.date.dt.date.between(start, end)].copy()
    for field in COLUMNS[1:]:
        frame[field] = pd.to_numeric(frame[field], errors="coerce")
        if not np.isfinite(frame[field]).all() or frame[field].le(0).any():
            raise ValueError("沪深300基准价格无效")
    if (frame.high.lt(frame[["open", "close", "low"]].max(axis=1))
            | frame.low.gt(frame[["open", "close", "high"]].min(axis=1))).any():
        raise ValueError("沪深300基准OHLC顺序无效")
    sessions = set(TradingCalendar(strict=True).get_trading_days(start, end))
    found = set(frame.date.dt.date)
    if found != sessions:
        raise ValueError(f"沪深300基准交易日不完整：缺少 {len(sessions - found)} 天")
    return frame.sort_values("date").reset_index(drop=True)


def parse_tencent_csi300(payload, start, end):
    if not isinstance(payload, dict) or payload.get("code") not in (None, 0):
        raise ValueError("腾讯沪深300响应业务错误")
    item = payload.get("data", {}).get(SYMBOL, {})
    if not isinstance(item, dict) or not isinstance(item.get("day"), list):
        raise ValueError("腾讯未返回sh000300不复权指数日线")
    rows = []
    for raw in item["day"]:
        if not isinstance(raw, list) or len(raw) < 5:
            raise ValueError("腾讯沪深300日线结构无效")
        rows.append(dict(zip(COLUMNS, [raw[0], raw[1], raw[3], raw[4], raw[2]], strict=True)))
    # Index turnover uses a separate contract. The benchmark needs prices;
    # do not reuse the A-share lots/shares conversion for an index aggregate.
    return _validate_prices(pd.DataFrame(rows, columns=COLUMNS), start, end)


class Csi300Provider:
    manages_shared_requests = True
    supplier_label = "腾讯指数 / BaoStock"

    def __init__(self, root, *, fallback=None):
        from traderharness.data.update_providers import BaostockCsi300Provider

        self.root = Path(root)
        self.fallback = fallback if fallback is not None else BaostockCsi300Provider(max_attempts=1)
        self.gate = SharedRequestGate("tencent", 1)
        self.client = None
        self.last_source = None
        self.failures = []

    @property
    def metrics(self):
        return dict(source=self.last_source, requests=self.gate.stats, failures=self.failures)

    def _tencent(self, start, end):
        owned = self.client is None
        if owned:
            self.client = httpx.Client(timeout=httpx.Timeout(15, connect=10), headers={
                "User-Agent": "Mozilla/5.0", "Referer": "https://gu.qq.com/",
            })
        frames, receipts = [], []
        try:
            for year in range(start.year, end.year + 1):
                first, last = max(start, date(year, 1, 1)), min(end, date(year, 12, 31))
                response = resilient_request(
                    self.client, "GET", ENDPOINT, gate=self.gate,
                    policy=RequestPolicy(max_attempts=1),
                    params={"param": f"{SYMBOL},day,{first},{last},640,"},
                )
                payload = response.json()
                frame = parse_tencent_csi300(payload, first, last)
                digest = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
                target = self.root / ".benchmark_shards/tencent" / f"{first}_{last}_{digest[:16]}.json"
                receipt = dict(version=1, endpoint=ENDPOINT, symbol=SYMBOL, start_date=str(first),
                               end_date=str(last), adjustment="unadjusted", sha256=digest,
                               payload=payload, observed_at=time.time())
                atomic_json(target, receipt)
                receipts.append({key: value for key, value in receipt.items() if key != "payload"})
                frames.append(frame)
            result = pd.concat(frames, ignore_index=True)
            result.attrs.update(source="tencent_csi300", raw_response=receipts)
            return result
        finally:
            if owned:
                self.client.close()
                self.client = None

    def fetch(self, start, end):
        from traderharness.data.catalog import latest_session

        if start > end or end > latest_session():
            raise ValueError("沪深300请求包含无效或尚未收盘的区间")
        try:
            frame = self._tencent(start, end)
            self.last_source = "tencent_csi300"
            return frame
        except Exception as exc:
            self.failures.append(dict(source="tencent_csi300", error=f"{type(exc).__name__}: {exc}"))
        frame = _validate_prices(self.fallback.fetch(start, end), start, end)
        self.last_source = "baostock_csi300"
        frame.attrs["source"] = self.last_source
        return frame
