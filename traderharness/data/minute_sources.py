"""Small, bounded reads for the minute scheduler; no nested bulk retry loops."""

from __future__ import annotations

import os
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeoutError
from pathlib import Path

import httpx
import pandas as pd

from traderharness.data.governance import ProviderBudget
from traderharness.data.network import RequestPolicy, SharedRequestGate, resilient_request
from traderharness.data.update_providers import EASTMONEY_5MIN_COLUMNS, Eastmoney5MinProvider


def _with_coverage(frame, full, *, source, kind, raw_response=None, limit_reached=False):
    times = pd.to_datetime(full.get("datetime", pd.Series(dtype="datetime64[ns]")), errors="coerce").dropna()
    frame.attrs["coverage"] = dict(
        kind=kind,
        status="available" if not frame.empty else "range_unavailable" if len(times) else "empty_response",
        oldest_available=str(times.min().date()) if len(times) else None,
        newest_available=str(times.max().date()) if len(times) else None,
        rows_returned=len(full),
        limit_reached=limit_reached,
    )
    frame.attrs["source"] = source
    if raw_response is not None:
        frame.attrs["raw_response"] = raw_response
    return frame


class EastmoneyShardSource:
    quality_source = "eastmoney"

    def __init__(self, root):
        self.provider = Eastmoney5MinProvider(
            cache_dir=Path(root) / ".update_cache/eastmoney_5min", workers=1, max_attempts=2, max_passes=1, timeout=12
        )
        self.provider.request_gate = SharedRequestGate(
            "eastmoney", 1 / max(0.1, float(os.environ.get("TRADERHARNESS_EASTMONEY_RPS", "2")))
        )
        self.client = None

    @property
    def metrics(self):
        return dict(self.provider.request_gate.stats)

    def fetch(self, codes, start, end):
        if self.client is None:
            self.client = httpx.Client(
                timeout=12, headers={"User-Agent": "Mozilla/5.0", "Referer": "https://quote.eastmoney.com/"}
            )
        return self.provider._fetch_one(self.client, codes[0], start, end)

    def close(self):
        if self.client is not None:
            self.client.close()
            self.client = None


class BaostockShardSource:
    """Reuse one isolated Python worker; lease each login-to-logout transaction.

    Reusing the worker avoids thousands of Windows interpreter startups, while
    releasing the socket lease between shards lets other BaoStock datasets run.
    """

    quality_source = "baostock"

    def __init__(self, *, frequency="5"):
        self.pool = None
        self.frequency = frequency
        self.batch_size = 5 if frequency == "d" else 1

    @property
    def metrics(self):
        return ProviderBudget("baostock").snapshot()

    def fetch(self, codes, start, end):
        frame, failed = self.fetch_many(codes, start, end)
        if failed:
            raise ConnectionError("BaoStock 未返回完整请求结果")
        return frame

    def fetch_many(self, codes, start, end):
        """A bounded single-connection batch preserves each successful security."""
        from traderharness.data.update_providers import _fetch_baostock_batch

        if self.pool is None:
            self.pool = ProcessPoolExecutor(max_workers=1)
        future = self.pool.submit(_fetch_baostock_batch, (codes, start, end, self.frequency, 20, 0))
        try:
            frame, failed = future.result(timeout=165)
        except FutureTimeoutError:
            self.close(terminate=True)
            raise TimeoutError("BaoStock 请求超时，工作进程已回收；已保存分片可续传") from None
        return frame, failed

    def close(self, terminate=False):
        if self.pool is not None:
            processes = list(getattr(self.pool, "_processes", {}).values())
            self.pool.shutdown(wait=not terminate, cancel_futures=True)
            if terminate:
                for process in processes:
                    if process.is_alive():
                        process.terminate()
                for process in processes:
                    process.join(timeout=5)
            self.pool = None


class TdxShardSource:
    """Community TDX protocol; one configured endpoint, no IP rotation."""

    quality_source = "tdx"

    def __init__(self):
        self.budget = ProviderBudget("tdx", interval=1)
        self.requests = 0
        self._checkpoint = lambda: None

    def set_checkpoint(self, checkpoint):
        self._checkpoint = checkpoint

    @staticmethod
    def _ordered_page_times(page):
        """Only familiar, strictly ordered pages may prove an offset boundary."""
        fields = {"datetime", "open", "high", "low", "close", "vol", "amount"}
        if not isinstance(page, list) or not 0 < len(page) <= 800:
            return None
        if not all(isinstance(row, dict) and fields.issubset(row) for row in page):
            return None
        try:
            times = pd.to_datetime([row["datetime"] for row in page], errors="coerce", format="mixed")
            if times.tz is not None or times.hasnans or not times.is_unique or not times.is_monotonic_increasing:
                return None
        except (ValueError, TypeError, AttributeError):
            return None
        return times

    @property
    def metrics(self):
        return {"requests": self.requests}

    def fetch(self, codes, start, end):
        from mootdx.consts import HQ_HOSTS
        from tdxpy.hq import TdxHq_API
        from tdxpy.parser.setup_commands import SetupCmd1

        class SingleHandshakeTdxAPI(TdxHq_API):
            def setup(self):
                # Additional legacy setup commands caused truncated K-line
                # responses in the same-server audit. Keep the SDK change local.
                SetupCmd1(self.client).call_api()

        code = codes[0]
        if not code.startswith(("0", "3", "6")):
            raise ValueError("此通达信通道仅支持沪深股票")
        endpoint = os.environ.get("TRADERHARNESS_TDX_HOST", HQ_HOSTS[0][1])
        api = SingleHandshakeTdxAPI(heartbeat=False, auto_retry=False, raise_exception=True)
        rows = []
        exhausted_limit = True
        strategy = "sequential"
        market = 1 if code.startswith("6") else 0
        raw_response = dict(
            kind="tdx_decoded_pages", version=1, endpoint=endpoint, port=7709,
            code=code, market=market, category=0, page_size=800, offset_limit=24000,
            requested_start=str(start), requested_end=str(end), pages=[],
        )
        pages = {}

        def read_page(offset):
            self._checkpoint()
            if offset in pages:
                return pages[offset]
            self.budget.reserve()
            self._checkpoint()
            self.requests += 1
            receipt = dict(offset=offset, count=800, status="requested")
            raw_response["pages"].append(receipt)
            try:
                page = api.get_security_bars(0, market, code, offset, 800)
            except Exception as exc:
                receipt.update(status="error", error=f"{type(exc).__name__}: {exc}")
                raise
            receipt.update(status="received", rows=page)
            pages[offset] = page
            self._checkpoint()
            return page

        with self.budget.session(timeout=15, checkpoint=self._checkpoint):
            try:
                self._checkpoint()
                self.budget.reserve()
                self._checkpoint()
                self.requests += 1
                if not api.connect(endpoint, 7709, time_out=5):
                    raise ConnectionError("通达信连接失败")
                previous = None
                for offset in range(0, 24000, 800):
                    page = read_page(offset)
                    if not page:
                        exhausted_limit = False
                        break
                    if offset == 0 and len(page) == 800:
                        head_times = self._ordered_page_times(page)
                        if head_times is not None and head_times[0].date() > end:
                            strategy = "sequential_after_probe"
                            tail = read_page(23200)
                            tail_times = self._ordered_page_times(tail)
                            if (
                                tail_times is not None
                                and tail_times[-1] < head_times[0]
                                and tail_times[0].date() > end
                            ):
                                # Offset order is the same contract used by the
                                # sequential reader. This proves only that the
                                # current local 24,000-bar window misses this
                                # request, never a permanent retention period.
                                rows.extend(page)
                                rows.extend(tail)
                                strategy = "head_tail_boundary"
                                break
                    oldest = min(str(row["datetime"]) for row in page)
                    if previous is not None and oldest >= previous:
                        raise ValueError("通达信翻页重复，拒绝标记历史区间完整")
                    rows.extend(page)
                    previous = oldest
                    # A page can begin halfway through the requested first day.
                    # Keep paging until that day's opening window is included.
                    oldest_time = pd.Timestamp(oldest)
                    if oldest_time.date() < start or (
                        oldest_time.date() == start and oldest_time.hour * 60 + oldest_time.minute <= 575
                    ):
                        exhausted_limit = False
                        break
                    if len(page) < 800:
                        exhausted_limit = False
                        break
            except Exception as exc:
                # Keep partial wire evidence when a later page/transport fails.
                exc.raw_response = raw_response
                raise
            finally:
                api.disconnect()
        if not rows:
            empty = pd.DataFrame(columns=EASTMONEY_5MIN_COLUMNS)
            result = _with_coverage(empty, empty, source="tdx", kind="bounded_pagination", raw_response=raw_response)
            result.attrs["coverage"].update(pagination_strategy=strategy, offset_limit=24000)
            return result
        try:
            full = pd.DataFrame(rows)
            full["datetime"] = pd.to_datetime(full["datetime"])
            frame = full[full["datetime"].dt.date.between(start, end)].copy()
            frame["stock_code"] = code
            # tdxpy category=0 already decodes A-share minute volume in shares.
            frame["volume"] = pd.to_numeric(frame["vol"])
        except Exception as exc:
            exc.raw_response = raw_response
            raise
        # Protocol amount is CNY; the official tqserver Amount (10k CNY) is a
        # different API and must not be passed through this adapter.
        result = _with_coverage(
            frame, full, source="tdx", kind="bounded_pagination", raw_response=raw_response,
            limit_reached=exhausted_limit,
        )
        result.attrs["coverage"].update(pagination_strategy=strategy, offset_limit=24000)
        return result


class SinaShardSource:
    """Audited unadjusted rolling 5-minute endpoint, including actual turnover.

    This endpoint exposes a bounded recent window, not arbitrary date pagination.
    Returning no requested rows never proves that the security did not trade.
    """

    quality_source = "sina"
    canonical_primary = True
    interval_contract = "sina_native_5m_right_end_v1"

    def __init__(self, *, client=None):
        self.client = client
        self._last_transport_status = {}
        self.request_gate = SharedRequestGate(
            "sina", 1 / max(0.1, float(os.environ.get("TRADERHARNESS_SINA_RPS", "1"))), scope="history"
        )

    @property
    def metrics(self):
        return dict(self.request_gate.stats)

    @property
    def transport_status(self):
        return getattr(self.client, "transport_status", self._last_transport_status)

    def fetch(self, codes, start, end):
        code = str(codes[0]).zfill(6)
        if not code.startswith(("0", "3", "6")):
            raise ValueError("此新浪分钟通道仅支持沪深股票")
        if self.client is None:
            from traderharness.data.browser_transport import HistoryHttpClient

            self.client = HistoryHttpClient(
                timeout=12, headers={"User-Agent": "Mozilla/5.0", "Referer": "https://finance.sina.com.cn/"}
            )
        response = resilient_request(
            self.client,
            "GET",
            "https://quotes.sina.cn/cn/api/json_v2.php/CN_MarketData.getKLineData",
            gate=self.request_gate,
            # A single transient TCP/TLS reset should not consume a whole
            # stock-day attempt and open the supplier circuit. The one bounded
            # retry still reserves the same persistent supplier allowance;
            # 403/429 retain the shared access-denial policy.
            policy=RequestPolicy(max_attempts=2, base_backoff=2, max_backoff=4),
            params={
                "symbol": ("sh" if code.startswith("6") else "sz") + code,
                "scale": "5",
                "ma": "no",
                "datalen": "1970",
            },
        )
        try:
            payload = response.json()
            if payload is None:
                payload = []
            if not isinstance(payload, list):
                raise ValueError("新浪分钟响应不是行情列表")
            if not payload:
                empty = pd.DataFrame(columns=EASTMONEY_5MIN_COLUMNS)
                return _with_coverage(empty, empty, source="sina", kind="rolling_window", raw_response=response.text)
            full = pd.DataFrame(payload).rename(columns={"day": "datetime"})
            needed = ["datetime", "open", "high", "low", "close", "volume", "amount"]
            if set(needed) - set(full):
                raise ValueError("新浪分钟响应缺少实际价格、成交量或成交额；禁止推算成交额")
            full["datetime"] = pd.to_datetime(full["datetime"], errors="raise")
            for key in needed[1:]:
                full[key] = pd.to_numeric(full[key], errors="raise")
            full["stock_code"] = code
            frame = full[full["datetime"].dt.date.between(start, end)].copy()
            return _with_coverage(frame, full, source="sina", kind="rolling_window", raw_response=response.text)
        except (ValueError, TypeError, KeyError) as exc:
            exc.raw_response = response.text
            raise

    def close(self):
        if self.client is not None:
            self._last_transport_status = self.transport_status
            self.client.close()
            self.client = None
