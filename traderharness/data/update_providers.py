"""Production network providers for incremental canonical-data updates."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import socket
import tempfile
import time
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, ThreadPoolExecutor, as_completed, wait
from datetime import date, datetime
from datetime import time as datetime_time
from pathlib import Path
from typing import Any

import httpx
import pandas as pd
import pyarrow.parquet as pq

from traderharness.data.live_minutes import (
    MARKET_TIMEZONE,
    current_live_codes,
    fetch_live_snapshot,
    market_timestamp,
    visible_live_minutes,
)
from traderharness.data.network import (
    AdaptiveRequestGate,
    ProviderBlockedError,
    ProviderCircuitOpenError,
    RequestPolicy,
    SharedRequestGate,
    resilient_request,
)
from traderharness.data.stock_registry_loader import is_a_share_stock_code

logger = logging.getLogger(__name__)


def baostock_code(code: str) -> str:
    code = str(code).zfill(6)
    return f"sh.{code}" if code.startswith(("6", "9")) else f"sz.{code}"


EASTMONEY_5MIN_COLUMNS = [
    "stock_code",
    "date",
    "datetime",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "amount",
]


def parse_eastmoney_5min_klines(code: str, klines: list[str]) -> pd.DataFrame:
    """Normalize unadjusted Eastmoney 5-minute rows to canonical units."""
    rows = [item.split(",")[:7] for item in klines if len(item.split(",")) >= 7]
    if not rows:
        return pd.DataFrame(columns=EASTMONEY_5MIN_COLUMNS)
    frame = pd.DataFrame(
        rows,
        columns=["datetime", "open", "close", "high", "low", "volume", "amount"],
    )
    frame["datetime"] = pd.to_datetime(frame["datetime"], errors="coerce")
    frame = frame[frame["datetime"].notna()].copy()
    frame["date"] = frame["datetime"].dt.normalize()
    frame["stock_code"] = str(code).zfill(6)
    for column in ("open", "high", "low", "close", "volume", "amount"):
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    # Eastmoney documents minute volume in lots; the canonical dataset uses shares.
    frame["volume"] *= 100
    return frame[EASTMONEY_5MIN_COLUMNS]


class Eastmoney5MinProvider:
    """Resumable Eastmoney 5-minute updater with per-code durable staging."""

    _URL = "https://push2his.eastmoney.com/api/qt/stock/kline/get"
    _FIELDS1 = "f1,f2,f3,f4,f5,f6"
    _FIELDS2 = "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61"

    def __init__(
        self,
        *,
        cache_dir: str | Path,
        workers: int = 4,
        timeout: float = 20,
        max_attempts: int = 4,
        retry_delay: float = 1,
        request_delay: float | None = None,
        max_passes: int = 6,
        pass_delay: float = 30,
        interval_minutes: int = 5,
    ) -> None:
        if interval_minutes not in {1, 5}:
            raise ValueError("Eastmoney minute interval must be 1 or 5")
        self.cache_dir = Path(cache_dir)
        self.workers = workers
        self.timeout = timeout
        self.max_attempts = max_attempts
        self.retry_delay = retry_delay
        if request_delay is None:
            max_rps = max(0.1, float(os.environ.get("TRADERHARNESS_EASTMONEY_RPS", "2.5")))
            request_delay = 1.0 / max_rps
        self.request_delay = request_delay
        self.max_passes = max_passes
        self.pass_delay = pass_delay
        self.interval_minutes = interval_minutes
        self.last_failed: list[str] = []
        self.progress_path: Path | None = None
        self.request_gate = AdaptiveRequestGate(min_interval=request_delay)
        self._request_policy = RequestPolicy(
            max_attempts=max_attempts,
            base_backoff=retry_delay,
            max_backoff=max(30.0, retry_delay * 8),
        )

    @staticmethod
    def _market(code: str) -> int:
        return 1 if str(code).zfill(6).startswith("6") else 0

    def _fetch_one(
        self,
        client: httpx.Client,
        code: str,
        start: date,
        end: date,
    ) -> pd.DataFrame:
        params = {
            "secid": f"{self._market(code)}.{str(code).zfill(6)}",
            "klt": str(self.interval_minutes),
            "fqt": "0",
            "beg": start.strftime("%Y%m%d"),
            "end": end.strftime("%Y%m%d"),
            "lmt": "1000000",
            "fields1": self._FIELDS1,
            "fields2": self._FIELDS2,
            "ut": "7eea3edcaed734bea9cbfc24409ed989",
        }
        response = resilient_request(
            client,
            "GET",
            self._URL,
            params=params,
            gate=self.request_gate,
            policy=self._request_policy,
        )
        try:
            payload = response.json()
        except ValueError as exc:
            raise RuntimeError(f"Eastmoney 5min returned malformed JSON for {code}") from exc
        if payload.get("rc") not in (None, 0):
            raise RuntimeError(f"Eastmoney rc={payload.get('rc')} for {code}")
        data = payload.get("data")
        if data is None:
            frame = pd.DataFrame(columns=EASTMONEY_5MIN_COLUMNS)
        else:
            frame = parse_eastmoney_5min_klines(code, data.get("klines") or [])
        if not frame.empty:
            dates = frame["datetime"].dt.date
            frame = frame[(dates >= start) & (dates <= end)].reset_index(drop=True)
        # Staging keeps the supplier's body separately from converted prices and
        # lot-to-share volume. Never include request headers or environment state.
        frame.attrs["raw_response"] = response.text
        return frame

    @staticmethod
    def _cache_file(window: Path, code: str) -> Path:
        return window / f"{str(code).zfill(6)}.parquet"

    @staticmethod
    def _valid_cache(path: Path) -> bool:
        if not path.exists():
            return False
        try:
            columns = set(pq.ParquetFile(path).schema.names)
            return set(EASTMONEY_5MIN_COLUMNS).issubset(columns)
        except Exception:
            return False

    @staticmethod
    def _write_cache(path: Path, frame: pd.DataFrame) -> None:
        temporary = path.with_suffix(".parquet.tmp")
        frame.reindex(columns=EASTMONEY_5MIN_COLUMNS).to_parquet(
            temporary,
            index=False,
            compression="zstd",
        )
        temporary.replace(path)

    def _write_progress(
        self,
        *,
        total: int,
        completed: int,
        rows: int,
        failed: list[str],
        pass_number: int,
    ) -> None:
        assert self.progress_path is not None
        payload = {
            "provider": "eastmoney",
            "total_codes": total,
            "completed_codes": completed,
            "rows_downloaded_this_run": rows,
            "failed_codes": len(failed),
            "failed_preview": failed[:20],
            "pass": pass_number,
            "request_metrics": dict(self.request_gate.stats),
            "circuit_blocked_until_monotonic": self.request_gate.blocked_until,
            "updated_at": datetime.now().isoformat(timespec="seconds"),
        }
        temporary = self.progress_path.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(self.progress_path)

    def fetch(self, codes: list[str], start: date, end: date) -> pd.DataFrame:
        normalized_codes = [str(code).zfill(6) for code in codes]
        window = self.cache_dir / f"{start.isoformat()}_{end.isoformat()}"
        window.mkdir(parents=True, exist_ok=True)
        self.progress_path = window / "progress.json"
        cached = {code for code in normalized_codes if self._valid_cache(self._cache_file(window, code))}
        pending = [code for code in normalized_codes if code not in cached]
        completed = len(cached)
        rows_downloaded = 0
        failed: list[str] = []
        self._write_progress(
            total=len(normalized_codes),
            completed=completed,
            rows=rows_downloaded,
            failed=failed,
            pass_number=0,
        )

        headers = {
            "User-Agent": "Mozilla/5.0",
            "Referer": "https://quote.eastmoney.com/",
        }
        limits = httpx.Limits(max_connections=self.workers, max_keepalive_connections=self.workers)
        pass_number = 0
        while pending and pass_number < self.max_passes:
            pass_number += 1
            failed = []
            blocked_error: BaseException | None = None
            with httpx.Client(timeout=self.timeout, headers=headers, limits=limits) as client:
                with ThreadPoolExecutor(max_workers=self.workers) as executor:
                    futures = {executor.submit(self._fetch_one, client, code, start, end): code for code in pending}
                    processed_in_pass = 0
                    for future in as_completed(futures):
                        code = futures[future]
                        try:
                            frame = future.result()
                            self._write_cache(self._cache_file(window, code), frame)
                            completed += 1
                            rows_downloaded += len(frame)
                        except (ProviderBlockedError, ProviderCircuitOpenError) as exc:
                            blocked_error = exc
                            logger.error("Eastmoney request circuit opened: %s", exc)
                            failed.append(code)
                        except Exception:
                            logger.exception("Eastmoney 5min failed for %s", code)
                            failed.append(code)
                        processed_in_pass += 1
                        if processed_in_pass % 25 == 0:
                            self._write_progress(
                                total=len(normalized_codes),
                                completed=completed,
                                rows=rows_downloaded,
                                failed=failed,
                                pass_number=pass_number,
                            )
            pending = sorted(failed)
            self._write_progress(
                total=len(normalized_codes),
                completed=completed,
                rows=rows_downloaded,
                failed=pending,
                pass_number=pass_number,
            )
            if blocked_error is not None:
                self.last_failed = sorted(
                    code for code in normalized_codes if not self._valid_cache(self._cache_file(window, code))
                )
                self._write_progress(
                    total=len(normalized_codes),
                    completed=completed,
                    rows=rows_downloaded,
                    failed=self.last_failed,
                    pass_number=pass_number,
                )
                raise RuntimeError(
                    "Eastmoney 5min provider circuit opened; no further requests were sent. "
                    f"Resume from {window} after the cooldown. Root cause: {blocked_error}"
                ) from blocked_error
            if pending and pass_number < self.max_passes:
                time.sleep(self.pass_delay * pass_number)

        self.last_failed = pending
        self._write_progress(
            total=len(normalized_codes),
            completed=completed,
            rows=rows_downloaded,
            failed=self.last_failed,
            pass_number=pass_number,
        )
        if self.last_failed:
            preview = ", ".join(self.last_failed[:10])
            raise RuntimeError(
                f"Eastmoney 5min update failed for {len(self.last_failed)} codes ({preview}). "
                f"Completed code caches are preserved at {window}."
            )

        frames = [pd.read_parquet(self._cache_file(window, code)) for code in normalized_codes]
        nonempty = [frame for frame in frames if not frame.empty]
        return pd.concat(nonempty, ignore_index=True) if nonempty else pd.DataFrame(columns=EASTMONEY_5MIN_COLUMNS)

    def cached(self, codes: list[str], start: date, end: date) -> pd.DataFrame:
        """Load only validated per-code checkpoints for fallback composition."""
        window = self.cache_dir / f"{start.isoformat()}_{end.isoformat()}"
        frames = [pd.read_parquet(path) for code in codes if self._valid_cache(path := self._cache_file(window, code))]
        nonempty = [frame for frame in frames if not frame.empty]
        return pd.concat(nonempty, ignore_index=True) if nonempty else pd.DataFrame(columns=EASTMONEY_5MIN_COLUMNS)


class Eastmoney1MinProvider(Eastmoney5MinProvider):
    """Rate-limited recent one-minute trends for a small paper watch universe."""

    _TRENDS_URL = "https://push2his.eastmoney.com/api/qt/stock/trends2/get"

    def __init__(self, *, cache_dir: str | Path | None = None, **kwargs) -> None:
        # ``fetch_latest`` is intentionally cache-free, but the parent keeps a
        # cache path for its resumable historical API. Give live callers a
        # harmless process-temporary default so constructor hardening on the
        # historical provider cannot break the paper quote path.
        if cache_dir is None:
            cache_dir = Path(tempfile.gettempdir()) / "traderharness-eastmoney-1m"
        super().__init__(cache_dir=cache_dir, interval_minutes=1, **kwargs)
        from traderharness.data.network import SharedRequestGate

        self.request_gate = SharedRequestGate("eastmoney", self.request_delay, scope="live")

    def _fetch_one(
        self,
        client: httpx.Client,
        code: str,
        start: date,
        end: date,
        deadline: float | None = None,
    ) -> pd.DataFrame:
        params = {
            "secid": f"{self._market(code)}.{str(code).zfill(6)}",
            "fields1": "f1,f2,f3,f4,f5,f6,f7,f8,f9,f10,f11,f12,f13",
            "fields2": "f51,f52,f53,f54,f55,f56,f57,f58",
            "ut": "7eea3edcaed734bea9cbfc24409ed989",
            "ndays": "5",
            "iscr": "0",
        }
        response = resilient_request(
            client,
            "GET",
            self._TRENDS_URL,
            params=params,
            gate=self.request_gate,
            policy=self._request_policy,
            deadline=deadline,
        )
        try:
            payload = response.json()
        except ValueError as exc:
            raise RuntimeError(f"Eastmoney 1min returned malformed JSON for {code}") from exc
        if payload.get("rc") not in (None, 0):
            raise RuntimeError(f"Eastmoney 1min rc={payload.get('rc')} for {code}")
        data = payload.get("data") or {}
        if data.get("code") is not None and str(data["code"]).zfill(6) != str(code).zfill(6):
            raise ValueError(f"Eastmoney 1min response identity does not match {code}")
        trends = data.get("trends") or []
        return parse_eastmoney_1min_trends(code, trends, start=start, end=end)

    def fetch_latest(self, codes: list[str], target_date: date, *, cutoff=None, deadline=None) -> pd.DataFrame:
        """Fetch a fresh intraday snapshot without using the update cache.

        Paper sessions call this at most once per configured polling interval
        for a small attention set. Requests still share the provider gate,
        Retry-After handling, and circuit breaker.
        """
        deadline = deadline if deadline is not None else time.monotonic() + self.timeout
        normalized = sorted({str(code).zfill(6) for code in codes if code})
        if not normalized:
            return pd.DataFrame(columns=EASTMONEY_5MIN_COLUMNS)
        headers = {
            "User-Agent": "Mozilla/5.0",
            "Referer": "https://quote.eastmoney.com/",
        }
        frames: list[pd.DataFrame] = []
        failures: list[str] = []
        limits = httpx.Limits(
            max_connections=min(self.workers, len(normalized)),
            max_keepalive_connections=min(self.workers, len(normalized)),
        )
        with httpx.Client(timeout=self.timeout, headers=headers, limits=limits) as client:
            with ThreadPoolExecutor(max_workers=min(self.workers, len(normalized))) as executor:
                futures = {
                    executor.submit(
                        self._fetch_one,
                        client,
                        code,
                        target_date,
                        target_date,
                        deadline,
                    ): code
                    for code in normalized
                }
                for future in as_completed(futures):
                    code = futures[future]
                    try:
                        frame = future.result()
                    except (ProviderBlockedError, ProviderCircuitOpenError):
                        raise
                    except Exception as exc:  # noqa: BLE001 - report all missing symbols together
                        logger.warning("Eastmoney 1min snapshot failed for %s: %s", code, exc)
                        failures.append(code)
                        continue
                    if not frame.empty:
                        frames.append(frame)
                    else:
                        failures.append(code)
        self.last_failed = failures
        if failures and not frames:
            raise RuntimeError("Eastmoney 1min live snapshot returned no usable symbols: " + ", ".join(failures[:10]))
        return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=EASTMONEY_5MIN_COLUMNS)


class Sina1MinProvider:
    """Recent one-minute bars used only as a cooperative live fallback."""

    _URL = "https://quotes.sina.cn/cn/api/json_v2.php/CN_MarketData.getKLineData"

    def __init__(
        self,
        *,
        workers: int = 2,
        timeout: float = 20,
        max_attempts: int = 3,
        request_delay: float | None = None,
    ) -> None:
        self.workers = workers
        self.timeout = timeout
        self.last_failed: list[str] = []
        self.transport_status: dict[str, Any] = {}
        if request_delay is None:
            max_rps = max(0.1, float(os.environ.get("TRADERHARNESS_SINA_RPS", "2")))
            request_delay = 1.0 / max_rps
        from traderharness.data.network import SharedRequestGate

        self.request_gate = SharedRequestGate("sina", request_delay, scope="live")
        self._request_policy = RequestPolicy(
            max_attempts=max_attempts,
            base_backoff=1,
            max_backoff=30,
        )

    @staticmethod
    def _symbol(code: str) -> str:
        normalized = str(code).zfill(6)
        return ("sh" if normalized.startswith("6") else "sz") + normalized

    def _fetch_one(
        self,
        client: httpx.Client,
        code: str,
        target_date: date,
        deadline: float | None = None,
    ) -> pd.DataFrame:
        response = resilient_request(
            client,
            "GET",
            self._URL,
            params={
                "symbol": self._symbol(code),
                "scale": "1",
                "ma": "no",
                # One A-share session has about 240 observations. A small
                # cushion retains the complete latest session without turning
                # the fallback into a historical bulk downloader.
                "datalen": "300",
            },
            gate=self.request_gate,
            policy=self._request_policy,
            deadline=deadline,
        )
        try:
            payload = response.json()
        except ValueError as exc:
            raise RuntimeError(f"Sina 1min returned malformed JSON for {code}") from exc
        if not isinstance(payload, list):
            raise RuntimeError(f"Sina 1min returned an unexpected payload for {code}")
        return parse_sina_1min_rows(code, payload, target_date=target_date)

    def fetch_latest(self, codes: list[str], target_date: date, *, cutoff=None, deadline=None) -> pd.DataFrame:
        deadline = deadline if deadline is not None else time.monotonic() + self.timeout
        normalized = sorted({str(code).zfill(6) for code in codes if code})
        if not normalized:
            return pd.DataFrame(columns=EASTMONEY_5MIN_COLUMNS)
        headers = {
            "User-Agent": "Mozilla/5.0",
            "Referer": "https://finance.sina.com.cn/",
        }
        frames: list[pd.DataFrame] = []
        failures: list[str] = []
        limits = httpx.Limits(
            max_connections=min(self.workers, len(normalized)),
            max_keepalive_connections=min(self.workers, len(normalized)),
        )
        from traderharness.data.browser_transport import HistoryHttpClient

        with HistoryHttpClient(native=httpx.Client(timeout=self.timeout, headers=headers, limits=limits),
                               headers=headers, timeout=self.timeout) as client:
            with ThreadPoolExecutor(max_workers=min(self.workers, len(normalized))) as executor:
                futures = {
                    executor.submit(self._fetch_one, client, code, target_date, deadline): code for code in normalized
                }
                for future in as_completed(futures):
                    code = futures[future]
                    try:
                        frame = future.result()
                    except (ProviderBlockedError, ProviderCircuitOpenError):
                        raise
                    except Exception as exc:  # noqa: BLE001 - fallback reports missing codes together
                        logger.warning("Sina 1min snapshot failed for %s: %s", code, exc)
                        failures.append(code)
                        continue
                    if frame.empty:
                        failures.append(code)
                    else:
                        frames.append(frame)
            self.transport_status = client.transport_status
        self.last_failed = sorted(failures)
        if failures and not frames:
            raise RuntimeError(
                "Sina 1min live snapshot returned no usable symbols: " + ", ".join(self.last_failed[:10])
            )
        return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=EASTMONEY_5MIN_COLUMNS)


def parse_sina_1min_rows(
    code: str,
    rows: list[dict[str, Any]],
    *,
    target_date: date,
) -> pd.DataFrame:
    frame = pd.DataFrame(rows)
    if frame.empty or "day" not in frame.columns:
        return pd.DataFrame(columns=EASTMONEY_5MIN_COLUMNS)
    frame["datetime"] = pd.to_datetime(frame["day"].map(market_timestamp))
    frame = frame[frame["datetime"].dt.date == target_date].copy()
    if frame.empty:
        return pd.DataFrame(columns=EASTMONEY_5MIN_COLUMNS)
    frame["stock_code"] = str(code).zfill(6)
    frame["date"] = frame["datetime"].dt.normalize()
    for column in ("open", "high", "low", "close", "volume", "amount"):
        frame[column] = pd.to_numeric(frame.get(column), errors="coerce")
    # Keep malformed price rows until window validation: dropping 14:58/14:59
    # here would make bad data look like the legitimate closing-auction gap.
    frame = frame.dropna(subset=["datetime"])
    frame["source"] = "sina_1m"
    return frame[[*EASTMONEY_5MIN_COLUMNS, "source"]].sort_values("datetime").reset_index(drop=True)


class CascadingLiveMinuteProvider:
    """Fallback by complete current security windows, never by individual fields."""

    def __init__(
        self,
        primary: Any,
        fallback: Any,
        *,
        primary_cooldown: float = 300,
    ) -> None:
        self.primary = primary
        self.fallback = fallback
        self.primary_cooldown = primary_cooldown
        self.primary_blocked_until = 0.0
        self.last_provider = "pending"
        self.last_error: str | None = None
        self.last_failed: list[str] = []

    def fetch_latest(self, codes: list[str], target_date: date, *, cutoff=None, deadline=None) -> pd.DataFrame:
        normalized = sorted({str(code).zfill(6) for code in codes if code})
        if cutoff is None:
            now_local = datetime.now(MARKET_TIMEZONE)
            cutoff = now_local if now_local.date() == target_date else datetime.combine(target_date, datetime_time(15))
        cutoff = market_timestamp(cutoff)
        if cutoff.date() != target_date:
            raise ValueError("Live quote cutoff must belong to the requested market session")
        deadline = deadline if deadline is not None else time.monotonic() + 20
        frames: list[pd.DataFrame] = []
        primary_codes: set[str] = set()
        now = time.monotonic()
        self.last_error = None

        def usable(frame, requested, source):
            frame = visible_live_minutes(frame, cutoff, codes=requested, source=source)
            # Before the first closed 5m window, partial observations may be
            # shown as pending. The runner still cannot match against them.
            valid_codes = (set(frame["stock_code"]) if cutoff.time() < datetime_time(9, 35)
                           else current_live_codes(frame, cutoff))
            return frame[frame["stock_code"].isin(valid_codes)].copy(), valid_codes

        if now >= self.primary_blocked_until:
            try:
                # Leave part of the same total budget for a different upstream.
                primary_deadline = now + max(0, deadline - now) * 0.55
                primary_frame = fetch_live_snapshot(
                    self.primary, normalized, target_date, cutoff=cutoff, deadline=primary_deadline
                )
            except Exception as exc:  # noqa: BLE001 - fallback is the recovery boundary
                self.last_error = f"{type(exc).__name__}: {exc}"
                self.primary_blocked_until = now + self.primary_cooldown
                logger.warning(
                    "Primary live minute provider failed; cooling down and using fallback: %s",
                    exc,
                )
            else:
                primary_frame, primary_codes = usable(primary_frame, normalized, "eastmoney_1m")
                if not primary_frame.empty:
                    frames.append(primary_frame)
        missing = [code for code in normalized if code not in primary_codes]
        if missing:
            try:
                if time.monotonic() >= deadline:
                    raise TimeoutError("Live quote request deadline exceeded before fallback")
                fallback_frame = fetch_live_snapshot(
                    self.fallback, missing, target_date, cutoff=cutoff, deadline=deadline
                )
            except Exception as exc:  # noqa: BLE001 - preserve a usable partial primary snapshot
                detail = f"{type(exc).__name__}: {exc}"
                self.last_error = f"{self.last_error}; fallback={detail}" if self.last_error else f"fallback={detail}"
                if not primary_codes:
                    raise RuntimeError("All live minute providers failed; " + self.last_error) from exc
                logger.warning(
                    "Fallback live minute provider failed for missing symbols; "
                    "retaining the primary partial snapshot: %s",
                    exc,
                )
                fallback_codes = set()
            else:
                fallback_frame, fallback_codes = usable(fallback_frame, missing, "sina_1m")
                if not fallback_frame.empty:
                    frames.append(fallback_frame)
        else:
            fallback_codes = set()
        self.last_failed = sorted(set(normalized) - primary_codes - fallback_codes)
        if primary_codes and fallback_codes:
            self.last_provider = "eastmoney_1m+sina_1m"
        elif primary_codes:
            self.last_provider = "eastmoney_1m"
        else:
            self.last_provider = "sina_1m"
        nonempty = [frame for frame in frames if not frame.empty]
        return (
            pd.concat(nonempty, ignore_index=True)
            .drop_duplicates(["stock_code", "datetime"], keep="first")
            .sort_values(["stock_code", "datetime"])
            .reset_index(drop=True)
            if nonempty
            else pd.DataFrame(columns=EASTMONEY_5MIN_COLUMNS)
        )

    @property
    def metrics(self) -> dict[str, Any]:
        return {
            "selected": self.last_provider,
            "primary_error": self.last_error,
            "primary": dict(self.primary.request_gate.stats),
            "fallback": dict(self.fallback.request_gate.stats),
            "rate_limited": (
                int(self.primary.request_gate.stats.get("rate_limited", 0))
                + int(self.fallback.request_gate.stats.get("rate_limited", 0))
            ),
        }


def parse_eastmoney_1min_trends(
    code: str,
    trends: list[str],
    *,
    start: date,
    end: date,
) -> pd.DataFrame:
    rows: list[dict[str, Any]] = []
    for item in trends:
        values = item.split(",")
        if len(values) < 7:
            continue
        timestamp = market_timestamp(values[0])
        if pd.isna(timestamp) or not (start <= timestamp.date() <= end):
            continue
        # f52/f53 are native open/close; f58 (not f53) is the average.
        # Never reconstruct OHLC from the preceding minute or replace missing
        # quantity/amount with a fabricated zero-trade observation.
        open_price, close, high, low = [pd.to_numeric(value, errors="coerce") for value in values[1:5]]
        volume = pd.to_numeric(values[5], errors="coerce")
        amount = pd.to_numeric(values[6], errors="coerce")
        rows.append(
            {
                "stock_code": str(code).zfill(6),
                "date": timestamp.normalize(),
                "datetime": timestamp,
                "open": open_price,
                "high": high,
                "low": low,
                "close": close,
                # Real A-share responses encode volume in board lots; the
                # canonical minute schema uses shares, matching 5-minute data.
                "volume": float(volume) * 100,
                "amount": float(amount),
                "source": "eastmoney_1m",
            }
        )
    return pd.DataFrame(rows, columns=[*EASTMONEY_5MIN_COLUMNS, "source"])


class CascadingMinuteProvider:
    """Use a resumable primary source and only backfill missing codes elsewhere."""

    def __init__(self, primary: Eastmoney5MinProvider, fallback: Any) -> None:
        self.primary = primary
        self.fallback = fallback
        self.last_provider = "primary"
        self.last_error: str | None = None

    def fetch(self, codes: list[str], start: date, end: date) -> pd.DataFrame:
        try:
            frame = self.primary.fetch(codes, start, end)
            self.last_provider = "primary"
            return frame
        except Exception as exc:  # noqa: BLE001 - fallback is the recovery boundary
            self.last_error = f"{type(exc).__name__}: {exc}"
            logger.warning("Primary minute provider failed; using BaoStock fallback: %s", exc)
        cached = self.primary.cached(codes, start, end)
        cached_codes = set(cached["stock_code"].astype(str).str.zfill(6)) if not cached.empty else set()
        missing = [str(code).zfill(6) for code in codes if str(code).zfill(6) not in cached_codes]
        fallback = self.fallback.fetch(missing, start, end) if missing else pd.DataFrame()
        frames = [frame for frame in (cached, fallback) if not frame.empty]
        self.last_provider = "fallback" if missing else "primary_cache"
        return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=EASTMONEY_5MIN_COLUMNS)

    @property
    def metrics(self) -> dict[str, Any]:
        return {
            "selected": self.last_provider,
            "primary_error": self.last_error,
            "primary_requests": dict(self.primary.request_gate.stats),
        }


def parse_baostock_rows(code: str, rows: list[list[str]], *, frequency: str) -> pd.DataFrame:
    if frequency == "d":
        columns = ["date", "code", "open", "high", "low", "close", "volume", "amount"]
        frame = pd.DataFrame(rows, columns=columns)
        frame["date"] = pd.to_datetime(frame["date"])
    else:
        columns = ["time", "code", "open", "high", "low", "close", "volume", "amount"]
        frame = pd.DataFrame(rows, columns=columns)
        frame["datetime"] = pd.to_datetime(
            frame["time"].astype(str).str[:14],
            format="%Y%m%d%H%M%S",
            errors="coerce",
        )
        frame["date"] = frame["datetime"].dt.normalize()
    frame["stock_code"] = str(code).zfill(6)
    for column in ("open", "high", "low", "close", "volume", "amount"):
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    selected = [
        "stock_code",
        "date",
        *(["datetime"] if frequency != "d" else []),
        "open",
        "high",
        "low",
        "close",
        "volume",
        "amount",
    ]
    return frame[selected]


def parse_baostock_valuation_rows(
    code: str,
    rows: list[list[str]],
) -> pd.DataFrame:
    from traderharness.data.valuation_parsing import parse_baostock_valuation_fields

    columns = ["date", "code", "turn", "peTTM", "pbMRQ", "psTTM", "isST"]
    frame = pd.DataFrame(rows, columns=columns)
    if not frame['code'].eq(baostock_code(code)).all():
        raise ValueError('BaoStock valuation response security differs from the request')
    frame["stock_code"] = str(code).zfill(6)
    frame["date"] = pd.to_datetime(frame["date"])
    frame = parse_baostock_valuation_fields(frame)
    return frame.rename(
        columns={
            "peTTM": "pe_ttm",
            "pbMRQ": "pb_mrq",
            "psTTM": "ps_ttm",
            "isST": "is_st",
        }
    )[
        [
            "stock_code",
            "date",
            "turn",
            "pe_ttm",
            "pb_mrq",
            "ps_ttm",
            "is_st",
        ]
    ]


FUNDAMENTAL_COLUMNS = [
    "stock_code",
    "pub_date",
    "stat_date",
    "roe",
    "net_profit_margin",
    "gross_margin",
    "net_profit",
    "eps_ttm",
    "revenue",
    "yoy_equity",
    "yoy_asset",
    "yoy_net_profit",
    "yoy_eps",
    "yoy_pni",
]

DIVIDEND_COLUMNS = [
    "stock_code",
    "ann_date",
    "bonus_shares",
    "transfer_shares",
    "cash_dividend",
    "ex_date",
    "record_date",
    "progress",
]


def _result_records(result) -> list[dict[str, str]]:
    fields = list(getattr(result, "fields", []) or [])
    rows: list[dict[str, str]] = []
    while result.next():
        values = result.get_row_data()
        rows.append(dict(zip(fields, values, strict=False)))
    if str(getattr(result, "error_code", "0")) != "0":
        raise RuntimeError(f"BaoStock 分页读取失败：{getattr(result, 'error_msg', '')}")
    return rows


def parse_baostock_fundamentals(
    code: str,
    profit_records: list[dict[str, str]],
    growth_records: list[dict[str, str]],
) -> pd.DataFrame:
    """Merge BaoStock profit/growth records into the canonical PIT schema."""

    growth = {(row.get("pubDate", ""), row.get("statDate", "")): row for row in growth_records}
    records: list[dict[str, Any]] = []
    for row in profit_records:
        key = (row.get("pubDate", ""), row.get("statDate", ""))
        growth_row = growth.get(key, {})

        def number(source: dict[str, str], name: str, *, scale: float = 1.0):
            value = pd.to_numeric(source.get(name), errors="coerce")
            if pd.notna(value) and not float("-inf") < float(value) < float("inf"):
                raise ValueError(f"BaoStock financial field {name} must be finite")
            return float(value) * scale if pd.notna(value) else None

        records.append(
            {
                "stock_code": str(code).zfill(6),
                "pub_date": row.get("pubDate", ""),
                "stat_date": row.get("statDate", ""),
                "roe": number(row, "roeAvg"),
                "net_profit_margin": number(row, "npMargin"),
                "gross_margin": number(row, "gpMargin"),
                # The current BaoStock Python client emits these as CNY even
                # though older third-party tables describe ten-thousand CNY.
                # Real-response acceptance tests anchor the canonical unit.
                "net_profit": number(row, "netProfit"),
                "eps_ttm": number(row, "epsTTM"),
                "revenue": number(row, "MBRevenue"),
                "yoy_equity": number(growth_row, "YOYEquity"),
                "yoy_asset": number(growth_row, "YOYAsset"),
                "yoy_net_profit": number(growth_row, "YOYNI"),
                "yoy_eps": number(growth_row, "YOYEPSBasic"),
                "yoy_pni": number(growth_row, "YOYPNI"),
            }
        )
    return pd.DataFrame(records, columns=FUNDAMENTAL_COLUMNS)


def parse_baostock_dividends(code: str, records: list[dict[str, str]]) -> pd.DataFrame:
    """Use the implementation notice, never the earlier proposal for final terms."""

    rows: list[dict[str, Any]] = []
    for record in records:
        ex_date = record.get("dividOperateDate", "")
        proposal_date = (
            record.get("dividPlanAnnounceDate")
            or record.get("dividPreNoticeDate")
            or record.get("dividAgmPumDate")
        )
        if not proposal_date and not ex_date:
            continue
        notice = pd.to_datetime(record.get("dividPlanDate") if ex_date else proposal_date, errors="coerce")
        if pd.isna(notice):
            raise ValueError("BaoStock 分红缺少有效实施公告日期，拒绝用预案或除权日替代")
        # The documented field has day precision. Only the following day is a
        # conservative known-at boundary for the current implementation terms.
        available = pd.Timestamp(notice).normalize() + pd.Timedelta(days=1)
        if ex_date:
            operated = pd.to_datetime(ex_date, errors="coerce")
            if pd.isna(operated) or available > operated:
                raise ValueError("BaoStock 实施公告晚于除权日，不能回填当前修订方案")
        ann_date = available.date().isoformat()

        def per_ten(name: str) -> float:
            raw = record.get(name)
            if raw is None or str(raw).strip() == "":
                return 0.0
            value = pd.to_numeric(raw, errors="coerce")
            if pd.isna(value) or not 0 <= float(value) < float("inf"):
                raise ValueError(f"BaoStock 分红 {name} 数值无效")
            return float(value) * 10

        rows.append(
            {
                "stock_code": str(code).zfill(6),
                "ann_date": ann_date,
                "bonus_shares": per_ten("dividStocksPs"),
                "transfer_shares": per_ten("dividReserveToStockPs"),
                "cash_dividend": per_ten("dividCashPsBeforeTax"),
                "ex_date": ex_date,
                "record_date": record.get("dividRegistDate", ""),
                "progress": record.get("dividProgress") or ("实施" if ex_date else "预案"),
                "source": "baostock_dividends",
                "raw_plan_notice_date": proposal_date,
                "raw_implementation_notice_date": record.get("dividPlanDate"),
                "implemented_available_at": ann_date if ex_date else None,
            }
        )
    return pd.DataFrame(rows) if rows else pd.DataFrame(columns=DIVIDEND_COLUMNS)


def _fetch_baostock_fundamentals(
    bs, code: str, start: date, end: date, delay: float, *, query_cache=None
) -> pd.DataFrame:
    from calendar import monthrange

    from traderharness.data.financial_checkpoints import FinancialQueryCache, query_receipt

    cache = FinancialQueryCache(query_cache)
    profit_records: list[dict[str, str]] = []
    growth_records: list[dict[str, str]] = []
    for year in range(start.year - 1, end.year + 1):
        for quarter in range(1, 5):
            # Late filings and corrections are not constrained to customary
            # publication months. Query completed candidate reporting periods;
            # filter only by each response's real publication date below.
            month = quarter * 3
            if date(year, month, monthrange(year, month)[1]) > end:
                continue
            for kind, target in (("profit", profit_records), ("growth", growth_records)):
                def query():
                    if delay:
                        time.sleep(delay)
                    result = getattr(bs, f"query_{kind}_data")(baostock_code(code), year=year, quarter=quarter)
                    if result.error_code != "0":
                        raise RuntimeError(result.error_msg)
                    return _result_records(result)

                target.extend(cache.query([kind, code, year, quarter], query))
    frame = parse_baostock_fundamentals(code, profit_records, growth_records)
    if not frame.empty:
        visible = pd.to_datetime(frame["pub_date"], errors="coerce").dt.date
        frame = frame[(visible >= start) & (visible <= end)].reset_index(drop=True)
    frame.attrs["query_receipt"] = query_receipt(frame, start, end, [code], cache=cache.stats)
    return frame


def _fetch_baostock_dividends(
    bs, code: str, start: date, end: date, delay: float, *, query_cache=None
) -> pd.DataFrame:
    from traderharness.data.financial_checkpoints import FinancialQueryCache, query_receipt

    cache = FinancialQueryCache(query_cache)
    records: list[dict[str, str]] = []
    for year in range(start.year - 1, end.year + 1):
        def query():
            if delay:
                time.sleep(delay)
            result = bs.query_dividend_data(baostock_code(code), year=str(year), yearType="report")
            if result.error_code != "0":
                raise RuntimeError(result.error_msg)
            return _result_records(result)

        records.extend(cache.query(["dividends", code, year], query))
    frame = parse_baostock_dividends(code, records)
    if not frame.empty:
        announced = pd.to_datetime(frame["ann_date"], errors="coerce").dt.date
        operated = pd.to_datetime(frame["ex_date"], errors="coerce").dt.date
        relevant = ((announced >= start) & (announced <= end)) | ((operated >= start) & (operated <= end))
        frame = frame[relevant].reset_index(drop=True)
    frame.attrs["query_receipt"] = query_receipt(frame, start, end, [code], cache=cache.stats, dataset="dividends")
    return frame


def _fetch_baostock_batch(args) -> tuple[pd.DataFrame, list[str]]:
    from traderharness.data.governance import baostock_session

    return baostock_session(_fetch_baostock_batch_owned)(args)


def _fetch_baostock_batch_owned(args) -> tuple[pd.DataFrame, list[str]]:
    codes, start, end, frequency, socket_timeout, request_interval = args[:6]
    query_cache = args[6] if len(args) > 6 else None
    import baostock as bs

    socket.setdefaulttimeout(socket_timeout)
    failed: list[str] = []
    frames: list[pd.DataFrame] = []
    raw_responses: list[dict] = []
    try:
        login = bs.login()
        if login.error_code != "0":
            return pd.DataFrame(), list(codes)
        if frequency in {"fundamentals", "dividends"}:
            for code in codes:
                try:
                    if frequency == "fundamentals":
                        frame = _fetch_baostock_fundamentals(
                            bs, code, start, end, request_interval, query_cache=query_cache
                        )
                    else:
                        frame = _fetch_baostock_dividends(
                            bs, code, start, end, request_interval, query_cache=query_cache
                        )
                    frames.append(frame)
                except Exception:
                    failed.append(code)
            from traderharness.data.financial_checkpoints import combine_receipts

            merged = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
            return combine_receipts(merged, frames, start, end, codes, dataset=frequency), failed
        if frequency == "valuation":
            fields = "date,code,turn,peTTM,pbMRQ,psTTM,isST"
            query_frequency = "d"
        elif frequency == "d":
            fields = "date,code,open,high,low,close,volume,amount"
            query_frequency = "d"
        else:
            fields = "time,code,open,high,low,close,volume,amount"
            query_frequency = frequency
        for code in codes:
            try:
                if request_interval:
                    time.sleep(request_interval)
                result = bs.query_history_k_data_plus(
                    baostock_code(code),
                    fields,
                    start_date=start.isoformat(),
                    end_date=end.isoformat(),
                    frequency=query_frequency,
                    adjustflag="3",
                )
                if result.error_code != "0":
                    failed.append(code)
                    continue
                rows = []
                while result.next():
                    rows.append(result.get_row_data())
                if query_frequency != "d":
                    raw_responses.append(
                        {
                            "code": baostock_code(code),
                            "frequency": query_frequency,
                            "adjustflag": "3",
                            "start_date": start.isoformat(),
                            "end_date": end.isoformat(),
                            "fields": list(getattr(result, "fields", None) or fields.split(",")),
                            "rows": rows,
                            "error_code": result.error_code,
                        }
                    )
                if result.error_code != "0":
                    raise RuntimeError(f"BaoStock pagination failed: {result.error_msg}")
                if rows:
                    if frequency == "valuation":
                        frames.append(parse_baostock_valuation_rows(code, rows))
                    else:
                        frames.append(parse_baostock_rows(code, rows, frequency=frequency))
            except Exception:
                failed.append(code)
    except Exception:
        failed.extend(code for code in codes if code not in failed)
    finally:
        try:
            bs.logout()
        except Exception:
            pass
    frame = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    if raw_responses:
        # Attach after concatenation so different security responses are not
        # silently dropped by pandas' per-frame attrs reconciliation.
        frame.attrs["raw_response"] = {
            "endpoint": "query_history_k_data_plus",
            "responses": raw_responses,
        }
    return frame, failed


def retry_failed_batches(
    codes: list[str],
    fetch_once,
    *,
    max_attempts: int,
    retry_delay: float,
) -> tuple[list, list[str]]:
    """Accumulate successful frames while resubmitting only failed codes."""
    pending = list(codes)
    frames = []
    for attempt in range(1, max_attempts + 1):
        new_frames, failed = fetch_once(pending)
        frames.extend(new_frames)
        pending = sorted(set(failed))
        if not pending:
            break
        if attempt < max_attempts:
            logger.warning(
                "Retrying %d failed BaoStock codes (attempt %d/%d)",
                len(pending),
                attempt + 1,
                max_attempts,
            )
            time.sleep(retry_delay * attempt)
    return frames, pending


class BaostockProvider:
    """One isolated worker; all instances also share an exclusive socket lease."""

    def __init__(
        self,
        *,
        frequency: str,
        workers: int = 1,
        batch_size: int = 10,
        socket_timeout: int = 45,
        stall_timeout: float = 120,
        max_attempts: int = 3,
        retry_delay: float = 10,
        request_interval: float | None = None,
    ) -> None:
        self.frequency = frequency
        # Published service policy prohibits simultaneous connections, including
        # separate processes. Preserve the argument for older callers, but clamp.
        self.workers = 1
        self.batch_size = batch_size
        self.socket_timeout = socket_timeout
        self.stall_timeout = stall_timeout
        self.max_attempts = max_attempts
        self.retry_delay = retry_delay
        if request_interval is None:
            max_rps = max(0.1, float(os.environ.get("TRADERHARNESS_BAOSTOCK_RPS", "2")))
            request_interval = max(0.0, self.workers / max_rps)
        self.request_interval = request_interval
        self.last_failed: list[str] = []

    def fetch(self, codes: list[str], start: date, end: date, *, checkpoint_root=None, resume_key=None,
              force_refresh=False, cache_max_age_seconds=86400) -> pd.DataFrame:
        self._query_cache = None
        if self.frequency in {"fundamentals", "dividends"} and checkpoint_root is not None and resume_key is not None:
            if not 0 <= cache_max_age_seconds <= 86400:
                raise ValueError("financial cache TTL must be between zero and one day")
            namespace = hashlib.sha256(json.dumps([str(resume_key), str(start), str(end)]).encode()).hexdigest()
            base = Path(checkpoint_root) / ".management" / "financial_queries_v2"
            self._query_cache = dict(shared_root=str(base / "shared"), resume_root=str(base / namespace),
                                     max_age_seconds=cache_max_age_seconds, force_refresh=force_refresh,
                                     min_observed_at=datetime.combine(end, datetime_time.max,
                                                                      tzinfo=MARKET_TIMEZONE).timestamp())

        def fetch_once(pending: list[str]):
            warm, cold = [], []
            if isinstance(self._query_cache, dict):
                from traderharness.data.financial_checkpoints import CacheMissError

                class LocalOnly:
                    def __getattr__(self, name):
                        def missing(*args, **kwargs):
                            raise CacheMissError()
                        return missing

                fetcher = (_fetch_baostock_fundamentals if self.frequency == "fundamentals"
                           else _fetch_baostock_dividends)
                for code in pending:
                    try:
                        warm.append(fetcher(LocalOnly(), code, start, end, 0, query_cache=self._query_cache))
                    except CacheMissError:
                        cold.append(code)
            else:
                cold = pending
            frames, failed = self._fetch_once(cold, start, end) if cold else ([], [])
            return [*warm, *frames], failed

        frames, failed = retry_failed_batches(
            codes,
            fetch_once,
            max_attempts=self.max_attempts,
            retry_delay=self.retry_delay,
        )
        if failed and self.batch_size > 1:
            logger.warning(
                "Isolating %d residual BaoStock failures into single-code batches",
                len(failed),
            )
            original_batch_size = self.batch_size
            self.batch_size = 1
            try:
                isolated_frames, failed = retry_failed_batches(
                    failed,
                    fetch_once,
                    max_attempts=self.max_attempts,
                    retry_delay=self.retry_delay,
                )
                frames.extend(isolated_frames)
            finally:
                self.batch_size = original_batch_size
        self.last_failed = failed
        if self.last_failed:
            preview = ", ".join(self.last_failed[:10])
            raise RuntimeError(
                f"BaoStock {self.frequency} update failed for "
                f"{len(self.last_failed)} codes ({preview}). No partial update was written."
            )
        result = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
        if self.frequency in {"fundamentals", "dividends"}:
            from traderharness.data.financial_checkpoints import combine_receipts

            combine_receipts(result, frames, start, end, codes, dataset=self.frequency)
        return result

    def _fetch_once(
        self,
        codes: list[str],
        start: date,
        end: date,
    ) -> tuple[list[pd.DataFrame], list[str]]:
        batches = [codes[index : index + self.batch_size] for index in range(0, len(codes), self.batch_size)]
        frames: list[pd.DataFrame] = []
        failed: list[str] = []
        jobs = [(batch, start, end, self.frequency, self.socket_timeout, self.request_interval) for batch in batches]
        if getattr(self, "_query_cache", None) is not None:
            jobs = [(*job, self._query_cache) for job in jobs]
        executor = ProcessPoolExecutor(max_workers=self.workers)
        future_batches = {
            executor.submit(_fetch_baostock_batch, job): batch for job, batch in zip(jobs, batches, strict=True)
        }
        pending = set(future_batches)
        completed = 0
        stalled = False
        try:
            while pending:
                done, pending = wait(
                    pending,
                    timeout=self.stall_timeout,
                    return_when=FIRST_COMPLETED,
                )
                if not done:
                    stalled = True
                    timed_out_set = {code for future in pending for code in future_batches[future]}
                    timed_out = [code for code in codes if code in timed_out_set]
                    failed.extend(timed_out)
                    logger.warning(
                        "BaoStock %s stalled for %.0fs; retrying %d codes in a fresh pool",
                        self.frequency,
                        self.stall_timeout,
                        len(timed_out),
                    )
                    break
                for future in done:
                    batch = future_batches[future]
                    try:
                        frame, batch_failed = future.result()
                    except Exception as exc:
                        from traderharness.data.governance import QuotaExceededError

                        if isinstance(exc, QuotaExceededError):
                            raise
                        logger.exception("BaoStock %s batch failed", self.frequency)
                        frame, batch_failed = pd.DataFrame(), list(batch)
                    if not frame.empty or frame.attrs.get("query_receipt"):
                        frames.append(frame)
                    failed.extend(batch_failed)
                    completed += 1
                    if completed % 50 == 0:
                        logger.info(
                            "BaoStock %s: %d/%d batches",
                            self.frequency,
                            completed,
                            len(jobs),
                        )
        finally:
            if stalled:
                processes = list(getattr(executor, "_processes", {}).values())
                executor.shutdown(wait=False, cancel_futures=True)
                for process in processes:
                    if process.is_alive():
                        process.terminate()
                for process in processes:
                    process.join(timeout=5)
            else:
                executor.shutdown()
        return frames, failed


class BaostockDailyProvider(BaostockProvider):
    def __init__(self, **kwargs) -> None:
        super().__init__(frequency="d", batch_size=20, **kwargs)


class Baostock5MinProvider(BaostockProvider):
    def __init__(self, **kwargs) -> None:
        super().__init__(frequency="5", batch_size=5, **kwargs)


class BaostockValuationProvider(BaostockProvider):
    def __init__(self, **kwargs) -> None:
        super().__init__(frequency="valuation", batch_size=20, **kwargs)


class BaostockFundamentalsProvider(BaostockProvider):
    supports_query_checkpoints = True

    def __init__(self, **kwargs) -> None:
        super().__init__(frequency="fundamentals", batch_size=5, **kwargs)


class BaostockDividendsProvider(BaostockProvider):
    supports_query_checkpoints = True

    def __init__(self, **kwargs) -> None:
        super().__init__(frequency="dividends", batch_size=10, **kwargs)


class BaostockCsi300Provider:
    """Fetch the real CSI 300 index (sh.000300), unadjusted."""

    def __init__(self, *, max_attempts: int = 3, retry_delay: float = 5.0) -> None:
        self.max_attempts = max_attempts
        self.retry_delay = retry_delay

    def fetch(self, start: date, end: date) -> pd.DataFrame:
        import baostock as bs

        from traderharness.data.governance import baostock_session

        return baostock_session(self._fetch_owned)(bs, start, end)

    def _fetch_owned(self, bs, start: date, end: date) -> pd.DataFrame:

        last_error: Exception | None = None
        for attempt in range(1, self.max_attempts + 1):
            try:
                login = bs.login()
                if login.error_code != "0":
                    raise RuntimeError(f"BaoStock login failed: {login.error_msg}")
                result = bs.query_history_k_data_plus(
                    "sh.000300",
                    "date,code,open,high,low,close,volume,amount",
                    start_date=start.isoformat(),
                    end_date=end.isoformat(),
                    frequency="d",
                    adjustflag="3",
                )
                if result.error_code != "0":
                    raise RuntimeError(f"CSI 300 fetch failed: {result.error_msg}")
                rows = []
                while result.next():
                    rows.append(result.get_row_data())
                if result.error_code != "0":
                    raise RuntimeError(f"CSI 300 pagination failed: {result.error_msg}")
                frame = parse_baostock_rows("000300", rows, frequency="d")
                return frame.drop(columns=["stock_code"])
            except Exception as exc:  # noqa: BLE001 - socket client exposes generic errors
                last_error = exc
                if attempt < self.max_attempts:
                    time.sleep(self.retry_delay * attempt)
            finally:
                try:
                    bs.logout()
                except Exception:
                    pass
        raise RuntimeError(f"CSI 300 update failed after {self.max_attempts} attempts: {last_error}") from last_error


CNINFO_URL = "http://www.cninfo.com.cn/new/hisAnnouncement/query"
CNINFO_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Content-Type": "application/x-www-form-urlencoded",
    "Accept": "application/json",
    "Origin": "http://www.cninfo.com.cn",
    "Referer": "http://www.cninfo.com.cn/new/commonUrl?url=disclosure/list/notice",
}


def parse_cninfo_announcement(item: dict[str, Any]) -> dict:
    published = datetime.fromtimestamp(item.get("announcementTime", 0) / 1000, MARKET_TIMEZONE).replace(tzinfo=None)
    precision = "date" if published.time() == datetime_time.min else "timestamp"
    available = pd.Timestamp(published) + pd.Timedelta(days=1) if precision == "date" else pd.Timestamp(published)
    return {
        "stock_code": str(item.get("secCode", "")).strip(),
        "stock_name": item.get("secName", ""),
        "title": item.get("announcementTitle", ""),
        "announcement_time": published,
        "raw_announcement_time": published,
        "doc_date": published.date(),
        "time_precision": precision,
        "available_at": available,
        "pdf_url": item.get("adjunctUrl", ""),
        "ann_type": item.get("announcementTypeName", ""),
    }


class CninfoAnnouncementsProvider:
    requires_collection_receipt = True

    def __init__(self, *, request_interval: float | None = None, max_pages: int = 5000) -> None:
        if request_interval is None:
            max_rps = max(0.1, float(os.environ.get("TRADERHARNESS_CNINFO_RPS", "1")))
            request_interval = 1.0 / max_rps
        self.request_gate = SharedRequestGate("cninfo", request_interval, scope="history")
        self.max_pages = max_pages
        self._request_policy = RequestPolicy(max_attempts=3, base_backoff=1, max_backoff=30)

    def fetch(self, start: date, end: date, *, checkpoint_root=None, resume_key=None,
              checkpoint=None, progress=None, max_pages=None) -> pd.DataFrame:
        from traderharness.data.cninfo_partitions import collect_cninfo_ashare

        with httpx.Client(headers=CNINFO_HEADERS, timeout=30) as client:
            return collect_cninfo_ashare(
                lambda se_date, page, column, plate: self._page(client, se_date, page, column=column, plate=plate),
                self._parse_items, start, end,
                root=checkpoint_root, resume_key=resume_key, checkpoint=checkpoint, progress=progress,
                max_pages=self.max_pages if max_pages is None else max_pages,
            )

    @staticmethod
    def _parse_items(items: list[dict[str, Any]]) -> list[dict]:
        parsed = [parse_cninfo_announcement(item) for item in items]
        return [record for record in parsed if is_a_share_stock_code(record["stock_code"])]

    def _page(self, client: httpx.Client, se_date: str, page: int, *, column=None, plate=None) -> dict:
        data = {
            "pageNum": str(page),
            "pageSize": "30",
            "tabName": "fulltext",
            "seDate": se_date,
            "isHLtitle": "true",
        }
        if column is not None and plate is not None:
            data.update(column=column, plate=plate)
        response = resilient_request(
            client,
            "POST",
            CNINFO_URL,
            data=data,
            gate=self.request_gate,
            policy=self._request_policy,
        )
        return response.json()

    @staticmethod
    def partial(start, end, *, checkpoint_root=None, error, **options):
        from traderharness.data.cninfo_partitions import CONTRACT, SCOPE
        from traderharness.data.disclosure_checkpoints import find_disclosure_partial

        root = Path(checkpoint_root or os.getenv('TRADERHARNESS_HOME', Path.home() / '.traderharness'))
        if checkpoint_root is None:
            root = root / 'dataset'
        return find_disclosure_partial(root, 'cninfo', start, end, error=error,
                                       source_scope=SCOPE, partition_contract=CONTRACT)


CLS_URL = "https://www.cls.cn/v1/roll/get_roll_list"
CLS_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Referer": "https://www.cls.cn/telegraph",
}


def cls_sign(params: dict) -> str:
    query = "&".join(f"{key}={params[key]}" for key in sorted(params))
    return hashlib.md5(hashlib.sha1(query.encode()).hexdigest().encode()).hexdigest()


class ClsNewsProvider:
    requires_collection_receipt = True

    def __init__(self, delay: float | None = None, *, max_pages: int = 5000) -> None:
        if delay is None:
            max_rps = max(0.1, float(os.environ.get("TRADERHARNESS_CLS_RPS", "1.4")))
            delay = 1.0 / max_rps
        self.delay = delay
        self.max_pages = max_pages
        self.request_gate = SharedRequestGate("cls", delay, scope="history")
        self.live_request_gate = SharedRequestGate("cls", delay, scope="live")
        self._request_policy = RequestPolicy(max_attempts=3, base_backoff=1, max_backoff=30)
        self._live_request_policy = RequestPolicy(max_attempts=1)

    def fetch(self, start: date, end: date, *, checkpoint_root=None, resume_key=None,
              checkpoint=None, progress=None, max_pages=None) -> pd.DataFrame:
        from traderharness.data.disclosure_checkpoints import collect_cls

        with httpx.Client(headers=CLS_HEADERS, timeout=20) as client:
            return collect_cls(
                lambda cursor: self._raw_page(client, cursor), start, end, root=checkpoint_root,
                resume_key=resume_key, checkpoint=checkpoint, progress=progress,
                max_pages=self.max_pages if max_pages is None else max_pages,
            )

    def fetch_latest(
        self,
        since: datetime,
        until: datetime | None = None,
        *,
        deadline: float | None = None,
    ) -> pd.DataFrame:
        """Fetch one latest flash page for paper-trading broadcast.

        This deliberately performs one rate-gated request instead of walking
        historical pages. The caller de-duplicates IDs across minute polls.
        """
        since = market_timestamp(since)
        upper = market_timestamp(until if until is not None else datetime.now(MARKET_TIMEZONE))
        if pd.isna(since) or pd.isna(upper) or since > upper:
            raise ValueError("invalid CLS news time window")
        with httpx.Client(headers=CLS_HEADERS, timeout=20) as client:
            items = self._page(
                client, int(upper.tz_localize(MARKET_TIMEZONE).timestamp()) + 1,
                deadline=deadline, scope="live",
            )
        records = []
        for item in items:
            ctime = int(item.get("ctime", 0))
            displayed = datetime.fromtimestamp(ctime, MARKET_TIMEZONE).replace(tzinfo=None) if ctime else None
            if displayed is None or displayed < since or displayed > upper:
                continue
            records.append(
                {
                    "id": item.get("id", ""),
                    "title": item.get("title", ""),
                    "content": item.get("content", ""),
                    "ctime": ctime,
                    "display_time": displayed,
                    "level": item.get("level", ""),
                    "tags": ",".join(tag.get("name", "") for tag in item.get("tags", []) if isinstance(tag, dict)),
                    "stock_list": ",".join(
                        stock.get("name", "") for stock in item.get("stock_list", []) if isinstance(stock, dict)
                    ),
                }
            )
        return pd.DataFrame(records)

    def _page(
        self, client: httpx.Client, last_time: int, *, deadline: float | None = None, scope: str = "history"
    ) -> list[dict]:
        payload = self._raw_page(client, last_time, deadline=deadline, scope=scope)
        items = payload.get("data", {}).get("roll_data") if isinstance(payload, dict) else None
        if not isinstance(items, list):
            raise ValueError("财联社返回无效新闻页面")
        return items

    def _raw_page(
        self, client: httpx.Client, last_time: int, *, deadline: float | None = None, scope: str = "history"
    ) -> dict:
        params = {
            "app": "CailianpressWeb",
            "os": "web",
            "sv": "7.7.5",
            "rn": "50",
            "last_time": str(last_time),
            "refresh_type": "1",
        }
        params["sign"] = cls_sign(params)
        response = resilient_request(
            client,
            "GET",
            CLS_URL,
            params=params,
            gate=self.live_request_gate if scope == "live" else self.request_gate,
            policy=self._live_request_policy if scope == "live" else self._request_policy,
            deadline=deadline,
        )
        return response.json()
