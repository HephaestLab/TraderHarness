"""Bounded anonymous ZZshare whole-day minute fallback, never a field repair.

SDK contract: zzquant/zzshare 49888288f9bb0c6231d92e17142ec5df62d3b17a
README stk_mins / client.py: shares, CNY, candle_mode=0 passed unchanged.
The right-end grid was additionally verified against actual same-source 240x1m
and 48x5m OHLCVA, exactly, on 2026-10-15. Upstream provenance is undisclosed;
ZZ daily and minute observations are not independent upstream confirmations.
"""

from __future__ import annotations

import base64
import hashlib
import json
import time
from datetime import datetime
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
import numpy as np
import pandas as pd

from traderharness.core.calendar import TradingCalendar
from traderharness.core.checkpoint import read_state_text
from traderharness.data.governance import ProviderBudget, ProviderCooldownError, atomic_json
from traderharness.data.minute_quality import FIELDS, validate_bar_economics
from traderharness.data.network import _retry_after
from traderharness.data.zzshare_source import CONTRACT_COMMIT

# Pinned SDK README permits anonymous minute calls at 30/min. Keep 20% headroom
# while retaining the same supplier-wide ledger, queued reservations and bans.
ANONYMOUS_MINUTE_REQUEST_INTERVAL = 2.5


class ZzshareMinuteSource:
    quality_source = "zzshare"
    canonical_primary = False
    interval_contract = "zzshare_native_5m_right_end_v1"

    def __init__(self, root, *, client=None, checkpoint=lambda: None):
        self.cache = Path(root) / ".minute_shards/zzshare"
        self.cache.mkdir(parents=True, exist_ok=True)
        self.client = client
        self.checkpoint = checkpoint
        self.budget = ProviderBudget("zzshare", interval=ANONYMOUS_MINUTE_REQUEST_INTERVAL)
        self._metrics = dict(
            requests=0, cached_requests=0, network_errors=0, retries=0, rate_limited=0, blocked=0, server_errors=0
        )

    def set_checkpoint(self, checkpoint):
        self.checkpoint = checkpoint

    @property
    def metrics(self):
        shared = self.budget.snapshot()
        return {**self._metrics, **{key: shared.get(key) for key in ("day", "used", "limit", "blocked_until")}}

    def _parse(self, raw, code, start, end):
        payload = json.loads(raw)
        if isinstance(payload, dict) and payload.get("code") in {401, 403, 429}:
            limited = payload["code"] == 429
            self.budget.defer(300, scope=None if limited else "minute")
            self._metrics["rate_limited" if limited else "blocked"] += 1
            raise ProviderCooldownError("zzshare", 300)
        if not isinstance(payload, dict) or payload.get("code") != 200:
            raise ConnectionError("自在量化分钟返回业务错误，不能证明该日无交易")
        data = payload.get("data")
        if isinstance(data, dict):
            if data.get("candle_mode", 0) != 0:
                raise ValueError("自在量化分钟返回复权数据")
            records = data.get("list")
            if not isinstance(records, list):
                raise ValueError("自在量化分钟记录不是列表")
            if data.get("count") is not None and data["count"] != len(records):
                raise ValueError("自在量化分钟计数与原始记录不符")
        else:
            records = data
        if not isinstance(records, list) or len(records) > 500:
            raise ValueError("自在量化分钟响应结构或数量无效")
        if not records:
            return pd.DataFrame(columns=FIELDS)
        frame = pd.DataFrame(records)
        identity = "code" if "code" in frame else "ts_code"
        required = {identity, "trade_time", "open", "high", "low", "close", "vol", "amount"}
        if required - set(frame):
            raise ValueError("自在量化分钟缺少实际证券、时间、价格或量额")
        market = ".SH" if code.startswith("6") else ".SZ"
        if not frame[identity].astype(str).isin([code, code + market]).all():
            raise ValueError("自在量化分钟证券身份不符")
        clock = frame.trade_time.astype(str)
        if not clock.str.fullmatch(r"\d{12}").all():
            raise ValueError("自在量化分钟时间格式不符")
        frame["datetime"] = pd.to_datetime(clock, format="%Y%m%d%H%M", errors="raise")
        minute = frame.datetime.dt.hour * 60 + frame.datetime.dt.minute
        if not (((minute.between(575, 690)) | (minute.between(785, 900))) & (minute % 5 == 0)).all():
            raise ValueError("自在量化分钟不是已验证的竞价五分钟结束时刻")
        if not frame.datetime.dt.date.between(start, end).all() or frame.datetime.duplicated().any():
            raise ValueError("自在量化分钟日期越界或时间重复")
        frame = frame.rename(columns={"vol": "volume"})
        for field in FIELDS[2:]:
            frame[field] = pd.to_numeric(frame[field], errors="coerce")
            if not np.isfinite(frame[field]).all() or frame[field].lt(0).any():
                raise ValueError(f"自在量化分钟 {field} 含无效数值")
        if not frame.volume.eq(frame.volume.round()).all():
            raise ValueError("自在量化分钟成交量不是实际股数")
        prices = frame[["open", "high", "low", "close"]]
        if prices.le(0).any().any():
            raise ValueError("自在量化分钟价格必须为正")
        if frame.high.lt(prices.max(axis=1)).any() or frame.low.gt(prices.min(axis=1)).any():
            raise ValueError("自在量化分钟 OHLC 顺序不合法")
        # Source-local observations must pass the same per-bar gate before an
        # immutable closed-day raw response becomes reusable. Rechecking here
        # also declines old bad indexes so _cached performs one normal refresh.
        # Daily reconciliation remains the consuming pipeline's responsibility.
        validate_bar_economics(frame, source=self.quality_source)
        frame["stock_code"] = code
        return frame[FIELDS].sort_values("datetime").reset_index(drop=True)

    def _cached(self, index, request, code, start, end):
        try:
            entry = json.loads(read_state_text(index))
            record = Path(entry["record"])
            if (
                entry.get("version") != 1
                or entry.get("request") != request
                or not entry.get("cacheable")
                or not record.resolve().is_relative_to((self.cache / "raw").resolve())
            ):
                return None
            proof = json.loads(read_state_text(record))
            raw = base64.b64decode(proof["raw_base64"], validate=True)
            if (
                proof["request"] != request
                or hashlib.sha256(raw).hexdigest() != entry["raw_sha256"]
                or proof["raw_sha256"] != entry["raw_sha256"]
            ):
                return None
            frame = self._parse(raw, code, start, end)
            self._metrics["cached_requests"] += 1
            return frame, self._proof(record, proof)
        except (OSError, ValueError, KeyError, TypeError, ConnectionError):
            return None

    @staticmethod
    def _proof(path, receipt):
        return dict(
            record=str(path),
            raw_sha256=receipt["raw_sha256"],
            endpoint=receipt["request"]["url"],
            request=receipt["request"],
            contract_commit=CONTRACT_COMMIT,
            adjustment="unadjusted",
            volume_unit="shares",
            amount_unit="CNY",
            upstream_providers="undisclosed",
            interval_contract=ZzshareMinuteSource.interval_contract,
        )

    def _fetch_window(self, code, start, end, deadline):
        url = "https://api.zizizaizai.com/v3/market/kline/minute/" + code + (".SH" if code.startswith("6") else ".SZ")
        params = dict(
            freq="5min",
            start_time=start.strftime("%Y%m%d") + " 09:30:00",
            end_time=end.strftime("%Y%m%d") + " 15:00:00",
            count=500,
            candle_mode=0,
        )
        request = dict(url=url, params=params)
        key = hashlib.sha256(json.dumps(request, sort_keys=True).encode()).hexdigest()
        index = self.cache / f"{key}.json"
        with self.budget.session(timeout=15, checkpoint=self.checkpoint):
            self.checkpoint()
            cached = self._cached(index, request, code, start, end)
            if cached is not None:
                return cached
            self.budget.reserve(deadline=deadline, scope="minute")
            self.checkpoint()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("自在量化分钟请求超过总时间上限")
            if self.client is None:
                self.client = httpx.Client(timeout=8, follow_redirects=False)
            self._metrics["requests"] += 1
            try:
                with self.client.stream(
                    "GET", url, params=params, headers={"sdk-key": "anonymous"}, timeout=min(8, remaining)
                ) as response:
                    content = bytearray()
                    denied = response.status_code in {401, 403, 429}
                    if denied:
                        delay = max(300, _retry_after(response) or 0)
                        self.budget.defer(delay, scope=None if response.status_code == 429 else "minute")
                        self._metrics["rate_limited" if response.status_code == 429 else "blocked"] += 1
                    for chunk in response.iter_bytes():
                        self.checkpoint()
                        if time.monotonic() >= deadline:
                            raise TimeoutError("自在量化分钟流式读取超时")
                        content.extend(chunk)
                        if len(content) > 2 * 1024 * 1024:
                            raise ValueError("自在量化分钟响应超过大小上限")
                    raw = bytes(content)
                    digest = hashlib.sha256(raw).hexdigest()
                    path = self.cache / "raw" / f"{key}-{digest}.json"
                    receipt = dict(
                        version=1,
                        request=request,
                        status=response.status_code,
                        headers=dict(response.headers),
                        raw_sha256=digest,
                        raw_base64=base64.b64encode(raw).decode("ascii"),
                        acquired_at=time.time(),
                    )
                    if path.exists():
                        try:
                            previous = json.loads(read_state_text(path))
                            original = base64.b64decode(previous["raw_base64"], validate=True)
                            valid = hashlib.sha256(original).hexdigest() == digest
                        except (OSError, ValueError, KeyError, TypeError):
                            valid = False
                        if not valid:
                            path.rename(path.with_name(path.stem + ".invalid-" + uuid4().hex + ".json"))
                    if not path.exists():
                        atomic_json(path, receipt)
                    if denied:
                        exc = ProviderCooldownError("zzshare", delay)
                        exc.raw_response = self._proof(path, receipt)
                        raise exc
                    if response.status_code >= 500:
                        self._metrics["server_errors"] += 1
                    response.raise_for_status()
            except httpx.TransportError:
                self._metrics["network_errors"] += 1
                raise
            try:
                frame = self._parse(raw, code, start, end)
            except (ValueError, ConnectionError, ProviderCooldownError) as exc:
                exc.raw_response = self._proof(path, receipt)
                raise
            # Today's raw observations remain archived but are never treated as
            # an immutable closed-day response by a subsequent request.
            cacheable = end < datetime.now(ZoneInfo("Asia/Shanghai")).date()
            atomic_json(
                index, dict(version=1, request=request, record=str(path), raw_sha256=digest, cacheable=cacheable)
            )
            return frame, self._proof(path, receipt)

    def fetch(self, codes, start, end):
        if (
            len(codes) != 1
            or len(str(codes[0])) != 6
            or not str(codes[0]).isdigit()
            or not str(codes[0]).startswith(("0", "3", "6"))
        ):
            raise ValueError("自在量化分钟备用每次需要一个沪深 A 股代码")
        if start > end or (end - start).days > 30:
            raise ValueError("自在量化分钟备用每次最多31个自然日")
        sessions = TradingCalendar(strict=True).get_trading_days(start, end)
        frames, proofs = [], []
        deadline = time.monotonic() + 90
        # Ten actual sessions have at most 480 five-minute bars. Unlike an
        # oversized range, this cannot silently discard days at count=500.
        for offset in range(0, len(sessions), 10):
            self.checkpoint()
            window = sessions[offset : offset + 10]
            frame, proof = self._fetch_window(str(codes[0]), window[0], window[-1], deadline)
            frames.append(frame)
            proofs.append(proof)
        result = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=FIELDS)
        times = pd.to_datetime(result.datetime)
        returned = set(times.dt.date)
        missing = sorted(set(sessions) - returned)
        counts = times.dt.date.value_counts()
        result.attrs.update(
            source="zzshare",
            interval_contract=self.interval_contract,
            raw_response=proofs,
            coverage=dict(
                kind="bounded_requested_window",
                status="available" if len(result) else "empty_response",
                rows_returned=len(result),
                missing_dates=list(map(str, missing)),
                collection_complete=not missing and bool(len(result)) and bool(counts.eq(48).all()),
                quality_verified=False,
                limit_reached=False,
            ),
        )
        return result

    def close(self):
        if self.client is not None:
            self.client.close()
            self.client = None
