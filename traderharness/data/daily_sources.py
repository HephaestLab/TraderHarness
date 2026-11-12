"""Bounded daily reads with explicit source capabilities and durable raw days."""

import hashlib
import json
import os
import re
import socket
import time
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeoutError
from datetime import date
from pathlib import Path

import httpx
import pandas as pd

from traderharness.core.checkpoint import read_state_text
from traderharness.data.governance import ProviderBudget, atomic_json, baostock_session
from traderharness.data.minute_sources import SharedRequestGate
from traderharness.data.network import RequestPolicy, resilient_request
from traderharness.data.update_providers import Eastmoney5MinProvider, baostock_code, parse_eastmoney_5min_klines

DAILY_FIELDS = "date,code,open,high,low,close,volume,amount,tradestatus,adjustflag"


class _IncompleteBaostockResponseError(ConnectionError):
    """A disconnected or truncated response, never a complete daily snapshot."""


def _transient_baostock_error(error):
    # Codes are from BaoStock 0.9.4 common/contants.py. Permission, login count,
    # parsing, parameter and quota errors must not be retried as network errors.
    if isinstance(error, (TimeoutError, _IncompleteBaostockResponseError)):
        return True
    if not isinstance(error, ConnectionError):
        return False
    code = re.search(r"\b(100\d{5})\b", str(error))
    if code:
        return code.group(1) in {f"1000200{n}" for n in range(1, 9)}
    return isinstance(error, (ConnectionResetError, ConnectionAbortedError, ConnectionRefusedError, BrokenPipeError))


def _batch_capability():
    try:
        import baostock as bs
    except ImportError:
        return False, "未安装 BaoStock；需要 baostock>=0.9.4，或使用独立日线备用源"
    if not callable(getattr(bs, "query_daily_history_k_AStock", None)):
        return False, "当前 BaoStock SDK 不支持按日全市场接口；需要 baostock>=0.9.4，已回退按股查询"
    return True, None


def _read_baostock_result(result):
    """Do not accept SDK pagination EOFs which leave error_code at zero."""
    rows = []
    while str(result.error_code) == "0":
        before = (
            getattr(result, "cur_page_num", None),
            len(getattr(result, "data", [])),
            getattr(result, "cur_row_num", 0),
        )
        if not result.next():
            after = (
                getattr(result, "cur_page_num", None),
                len(getattr(result, "data", [])),
                getattr(result, "cur_row_num", 0),
            )
            page_size = int(getattr(result, "per_page_count", 0) or 0)
            if page_size and before[1] == page_size and before[2] >= page_size and before == after:
                raise _IncompleteBaostockResponseError("BaoStock 翻页未返回完整响应，拒绝缓存截断结果")
            break
        rows.append(result.get_row_data())
    if str(result.error_code) != "0":
        raise ConnectionError(f"BaoStock {result.error_code}: {result.error_msg}")
    return {"fields": list(result.fields), "rows": rows}


def normalize_baostock_daily(payload):
    """Preserve real suspension prices; only documented blank turnover becomes zero."""
    fields, rows = payload["fields"], payload["rows"]
    if len(fields) != len(set(fields)) or set(DAILY_FIELDS.split(",")) - set(fields):
        raise ValueError("BaoStock 日线字段不完整")
    frame = pd.DataFrame(rows, columns=fields)
    if frame.empty:
        return pd.DataFrame(columns=["stock_code", *[x for x in fields if x != "code"]])
    if not frame.adjustflag.astype(str).eq("3").all():
        raise ValueError("BaoStock 返回复权数据，不能用于不复权执行价格")
    symbols = frame.code.astype(str)
    if not symbols.str.fullmatch(r"(?:sh|sz)\.\d{6}").all():
        raise ValueError("BaoStock 返回未知证券编码")
    frame["stock_code"] = symbols.str.split(".").str[-1]
    frame["tradestatus"] = frame.tradestatus.astype(str)
    if not frame.tradestatus.isin(["0", "1"]).all():
        raise ValueError("BaoStock 交易状态无效")
    suspended = frame.tradestatus.eq("0")
    for field in ("volume", "amount"):
        blank = frame[field].isna() | frame[field].astype(str).str.strip().eq("")
        frame.loc[suspended & blank, field] = "0"
        frame[field] = pd.to_numeric(frame[field], errors="coerce")
        if (suspended & frame[field].ne(0)).any():
            raise ValueError("停牌日量额无效，不能将有成交或未知量额标为停牌")
    for field in ("open", "high", "low", "close"):
        frame[field] = pd.to_numeric(frame[field], errors="coerce")
    frame["date"] = pd.to_datetime(frame.date, errors="coerce").dt.normalize()
    return frame.drop(columns="code")


def normalize_baostock_universe(payload, day):
    """Keep the historical HS A-share/CDR universe, including suspended stocks."""
    fields, rows = payload["fields"], payload["rows"]
    if len(fields) != len(set(fields)) or {"code", "tradeStatus", "code_name"} - set(fields):
        raise ValueError("BaoStock 证券名录字段不完整")
    frame = pd.DataFrame(rows, columns=fields)
    symbols = frame.code.astype(str)
    if not symbols.str.fullmatch(r"(?:sh|sz)\.\d{6}").all() or symbols.duplicated().any():
        raise ValueError("BaoStock 证券名录编码未知或重复")
    if not frame.tradeStatus.astype(str).isin(["0", "1"]).all():
        raise ValueError("BaoStock 证券名录交易状态无效")
    # 399xxx are Shenzhen indices, although their unqualified codes start in 3.
    frame = frame.loc[symbols.str.fullmatch(r"(?:sh\.6\d{5}|sz\.(?:00|30)\d{4})")].copy()
    if frame.empty:
        raise ValueError("BaoStock 证券名录为空，不能证明完整覆盖")
    frame["stock_code"] = frame.code.str[3:]
    frame["date"] = pd.Timestamp(day)
    frame["tradestatus"] = frame.tradeStatus.astype(str)
    return frame[["stock_code", "date", "tradestatus", "code_name"]].sort_values("stock_code").reset_index(drop=True)


@baostock_session
def _query_baostock_daily(mode, codes, start, end):
    """Runs in one isolated worker; shared transport budget counts every message."""
    import baostock as bs

    socket.setdefaulttimeout(20)
    if mode == "day" and not callable(getattr(bs, "query_daily_history_k_AStock", None)):
        raise RuntimeError("需要 BaoStock >=0.9.4 才能按日批量获取日线")
    login = bs.login()
    if str(login.error_code) != "0":
        raise ConnectionError(f"BaoStock {login.error_code}: 登录失败: {login.error_msg}")
    responses, failed = [], []
    try:
        if mode == "universe":
            result = bs.query_all_stock(day=str(start))
            response_day = getattr(result, "day", None)
            responses.append(_read_baostock_result(result))
            return {"responses": responses, "failed": failed, "response_day": response_day}
        elif mode == "day":
            responses.append(_read_baostock_result(bs.query_daily_history_k_AStock(date=str(start))))
        else:
            for code in codes:
                try:
                    result = bs.query_history_k_data_plus(
                        baostock_code(code),
                        DAILY_FIELDS,
                        start_date=str(start),
                        end_date=str(end),
                        frequency="d",
                        adjustflag="3",
                    )
                    responses.append(_read_baostock_result(result))
                except Exception:
                    # Do not continue querying a broken connection. Successful
                    # preceding securities remain recoverable for the caller.
                    failed.extend(codes[len(responses) :])
                    break
        return {"responses": responses, "failed": failed}
    finally:
        bs.logout()


class BaostockDailySource:
    """One persistent worker and one raw, complete, all-market response per day."""

    batch_size = 5
    day_batch_priority = 20
    # This is the explicit full-market API contract, not a per-stock query or
    # a successful transport response from an arbitrary web endpoint.
    authoritative_day_universe = True
    universe_markets = ("SH", "SZ")

    @staticmethod
    def supports_code(code):
        return str(code).startswith(("0", "3", "6"))

    def __init__(self, root):
        self.cache = Path(root) / ".daily_shards/baostock_days"
        self.universe_cache = Path(root) / ".daily_shards/baostock_universes"
        self.pool = None
        self.supports_day_batch, self.capability_warning = _batch_capability()
        self.cached_days = 0
        self.cached_universes = 0

    @property
    def metrics(self):
        return dict(
            ProviderBudget("baostock").snapshot(),
            cached_days=self.cached_days,
            cached_universes=self.cached_universes,
            supports_day_batch=self.supports_day_batch,
            capability_warning=self.capability_warning,
        )

    def _request(self, mode, codes, start, end):
        if self.pool is None:
            self.pool = ProcessPoolExecutor(max_workers=1)
        future = self.pool.submit(_query_baostock_daily, mode, codes, start, end)
        try:
            return future.result(timeout=165)
        except FutureTimeoutError:
            self.close(terminate=True)
            raise TimeoutError("BaoStock 日线请求超时，已回收工作进程，可从缓存日续传") from None

    @staticmethod
    def _digest(payload):
        return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()

    def fetch_universe(self, day):
        """Read one complete dated registry without requesting candle fields.

        This is an opt-in capability: pagination may cost more requests than the
        bulk daily endpoint. It must never be an extra query for ordinary daily
        pulls, whose complete raw responses already contain their universe.
        """
        day = date.fromisoformat(str(day))
        path = self.universe_cache / f"{day}.json"

        def validate(record):
            if (
                record["version"] != 1
                or record["endpoint"] != "query_all_stock"
                or record["date"] != str(day)
                or record["response_day"] != str(day)
                or record["sha256"] != self._digest(record["payload"])
            ):
                raise ValueError("证券名录响应日期或原始缓存摘要不符")
            frame = normalize_baostock_universe(record["payload"], day)
            frame.attrs["universe_receipt"] = {
                "complete": True,
                "date": str(day),
                "endpoint": "query_all_stock",
                "markets": ["SH", "SZ"],
                "includes_suspensions": True,
                "raw_sha256": record["sha256"],
                "cache_path": str(path),
            }
            return frame

        try:
            frame = validate(json.loads(read_state_text(path)))
            self.cached_universes += 1
            return frame
        except (OSError, ValueError, KeyError, TypeError):
            pass
        for attempt in range(2):
            try:
                result = self._request("universe", [], day, day)
                if result["failed"] or len(result["responses"]) != 1:
                    raise _IncompleteBaostockResponseError("BaoStock 证券名录未完整返回")
                break
            except Exception as error:
                if not _transient_baostock_error(error):
                    raise
                self.close(terminate=True)
                if attempt == 1:
                    raise
                time.sleep(0.5)
        payload = result["responses"][0]
        record = dict(
            version=1,
            date=str(day),
            response_day=result.get("response_day"),
            endpoint="query_all_stock",
            payload=payload,
            sha256=self._digest(payload),
            saved_at=time.time(),
        )
        frame = validate(record)
        atomic_json(path, record)
        return frame

    def fetch_day(self, day):
        path = self.cache / f"{day}.json"
        try:
            record = json.loads(read_state_text(path))
            if (
                record["version"] != 1
                or record["date"] != str(day)
                or record["sha256"] != self._digest(record["payload"])
            ):
                raise ValueError("日线原始缓存摘要不符")
            frame = normalize_baostock_daily(record["payload"])
            if frame.empty or not frame.date.dt.date.eq(day).all():
                raise ValueError("日线缓存日期或行数不符")
            self.cached_days += 1
            return frame
        except (OSError, ValueError, KeyError, TypeError):
            pass
        if not self.supports_day_batch:
            raise RuntimeError(self.capability_warning)
        # A single receive failure must not turn one market-wide request into
        # thousands of per-security fallbacks. Restart the failed worker once;
        # every attempt still takes the same global session/budget and timeout.
        for attempt in range(2):
            try:
                result = self._request("day", [], day, day)
                if result["failed"] or len(result["responses"]) != 1:
                    raise _IncompleteBaostockResponseError("BaoStock 全市场日线未完整返回")
                break
            except Exception as error:
                if not _transient_baostock_error(error):
                    raise
                self.close(terminate=True)
                if attempt == 1:
                    raise
                time.sleep(0.5)
        payload = result["responses"][0]
        frame = normalize_baostock_daily(payload)
        if frame.empty:
            raise ValueError("BaoStock 当日日线为空，可能尚未发布；不能标记已补齐")
        if not frame.date.dt.date.eq(day).all():
            raise ValueError("BaoStock 全市场日线日期与请求不符")
        # Retain every original field (including valuation and suspension), not
        # just the selected universe. Invalid per-stock prices are gated later.
        atomic_json(
            path,
            dict(
                version=1,
                date=str(day),
                endpoint="query_daily_history_k_AStock",
                adjustment="unadjusted",
                payload=payload,
                sha256=self._digest(payload),
                saved_at=time.time(),
            ),
        )
        return frame

    def fetch_many(self, codes, start, end):
        eligible = [code for code in codes if str(code).startswith(("0", "3", "6"))]
        failed = [code for code in codes if code not in eligible]
        if not eligible:
            return pd.DataFrame(), failed
        result = self._request("range", eligible, start, end)
        frames = [normalize_baostock_daily(payload) for payload in result["responses"]]
        return (pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()), failed + result["failed"]

    def fetch(self, codes, start, end):
        frame, failed = self.fetch_many(codes, start, end)
        if failed:
            raise ConnectionError(f"BaoStock 日线未返回证券: {', '.join(failed)}")
        return frame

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


def _tencent_symbol(code):
    if code.startswith("6"):
        return "sh" + code
    if code.startswith(("0", "3")):
        return "sz" + code
    raise ValueError("腾讯日线当前已验证能力仅限沪深 A 股；不猜测其他市场单位")


def parse_tencent_daily(code, payload):
    symbol = _tencent_symbol(code)
    if payload.get("code") not in (None, 0):
        raise ConnectionError(f"腾讯日线错误: {payload.get('code')}")
    stock = payload.get("data", {}).get(symbol, {})
    if "day" not in stock:
        raise ValueError("腾讯未返回不复权日线，不能以 qfqday 替代")
    rows = []
    for value in stock["day"]:
        if len(value) < 9:
            raise ValueError("腾讯日线缺少已核验的量额字段")
        rows.append(
            dict(
                stock_code=code,
                date=value[0],
                open=value[1],
                close=value[2],
                high=value[3],
                low=value[4],
                volume=float(value[5]) * (1 if code.startswith("688") else 100),
                amount=float(value[8]) * 10000,
            )
        )
    return pd.DataFrame(rows, columns=["stock_code", "date", "open", "high", "low", "close", "volume", "amount"])


class TencentDailySource:
    def __init__(self):
        self.gate = SharedRequestGate("tencent", 1)
        self.client = None

    @property
    def metrics(self):
        return dict(self.gate.stats)

    def fetch(self, codes, start, end):
        code = codes[0]
        symbol = _tencent_symbol(code)
        if self.client is None:
            self.client = httpx.Client(
                timeout=15, headers={"User-Agent": "Mozilla/5.0", "Referer": "https://gu.qq.com/"}
            )
        frames = []
        # At most one calendar year (under 640 sessions) per request. Explicit
        # ranges avoid taking only the latest tail for a multi-year backfill.
        for year in range(start.year, end.year + 1):
            first, last = max(start, date(year, 1, 1)), min(end, date(year, 12, 31))
            response = resilient_request(
                self.client,
                "GET",
                "https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get",
                gate=self.gate,
                policy=RequestPolicy(max_attempts=2, base_backoff=1, max_backoff=10),
                params={"param": f"{symbol},day,{first},{last},640,"},
            )
            frame = parse_tencent_daily(code, response.json())
            if not frame.empty:
                frame["date"] = pd.to_datetime(frame.date, errors="coerce")
                frame = frame[frame.date.dt.date.between(first, last)]
            frames.append(frame)
        return pd.concat(frames, ignore_index=True)

    def close(self):
        if self.client is not None:
            self.client.close()
            self.client = None


class EastmoneyDailySource:
    def __init__(self):
        self.gate = SharedRequestGate(
            "eastmoney", 1 / max(0.1, float(os.environ.get("TRADERHARNESS_EASTMONEY_RPS", "2")))
        )
        self.client = None

    @property
    def metrics(self):
        return dict(self.gate.stats)

    def fetch(self, codes, start, end):
        if self.client is None:
            self.client = httpx.Client(
                timeout=12, headers={"User-Agent": "Mozilla/5.0", "Referer": "https://quote.eastmoney.com/"}
            )
        code = codes[0]
        response = resilient_request(
            self.client,
            "GET",
            Eastmoney5MinProvider._URL,
            gate=self.gate,
            policy=RequestPolicy(max_attempts=2, base_backoff=1, max_backoff=10),
            params={
                "secid": f"{Eastmoney5MinProvider._market(code)}.{code}",
                "klt": "101",
                "fqt": "0",
                "beg": start.strftime("%Y%m%d"),
                "end": end.strftime("%Y%m%d"),
                "lmt": "1000000",
                "fields1": Eastmoney5MinProvider._FIELDS1,
                "fields2": Eastmoney5MinProvider._FIELDS2,
                "ut": "7eea3edcaed734bea9cbfc24409ed989",
            },
        )
        payload = response.json()
        if payload.get("rc") not in (None, 0):
            raise RuntimeError(f"东方财富日线 rc={payload.get('rc')}")
        data = payload.get("data") or {}
        if data.get("code") not in (None, code):
            raise ValueError("东方财富返回其他证券")
        return parse_eastmoney_5min_klines(code, data.get("klines") or []).drop(columns="datetime")

    def close(self):
        if self.client is not None:
            self.client.close()
            self.client = None
