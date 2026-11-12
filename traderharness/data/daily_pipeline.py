"""Resumable, per-security daily candles with independent supplier lanes.

Validated responses are committed to staging immediately. One unavailable stock
cannot discard the other stocks. Canonical coverage is checked by the caller.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from collections import deque
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import ExitStack
from copy import deepcopy
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from traderharness.core.calendar import TradingCalendar
from traderharness.core.checkpoint import read_state_text
from traderharness.data.daily_gaps import record_missing
from traderharness.data.errors import CancelledError
from traderharness.data.governance import QuotaExceededError, atomic_json
from traderharness.data.minute_pipeline import MinuteCollection

DAILY_COLUMNS = ["stock_code", "date", "open", "high", "low", "close", "volume", "amount"]
logger = logging.getLogger(__name__)


class _DaySourcesUnavailableError(ConnectionError):
    """Every eligible bulk supplier has already recorded its own failure."""


def daily_turnover_valid(frame):
    """Shares/yuan must imply a traded price inside the daily price range.

    This is a rejection rule, never a heuristic which guesses or changes units.
    The small allowance covers price decimals and one rounded trading lot.
    """
    v, a = frame["volume"], frame["amount"]
    traded = v.gt(0) & a.gt(0)
    lower = (frame["low"] - 0.011).clip(lower=0) * (v - 100).clip(lower=0)
    upper = (frame["high"] + 0.011) * (v + 100)
    return (v.eq(0) & a.eq(0)) | (traded & a.ge(lower - 1) & a.le(upper + 1))


def valid_daily_rows(frame):
    """Vectorized row integrity; no missing value or guessed unit is coverage."""
    numeric = frame.reindex(columns=DAILY_COLUMNS[2:]).apply(pd.to_numeric, errors="coerce")
    valid = np.isfinite(numeric).all(axis=1)
    valid &= numeric[["open", "high", "low", "close"]].ge(0.000001).all(axis=1)
    valid &= numeric[["volume", "amount"]].ge(0).all(axis=1)
    valid &= numeric.high.ge(numeric[["open", "close", "low"]].max(axis=1))
    valid &= numeric.low.le(numeric[["open", "close", "high"]].min(axis=1))
    valid &= daily_turnover_valid(numeric)
    if "tradestatus" in frame:
        state = frame.tradestatus.astype("string")
        valid &= state.isna() | state.eq("1") | (state.eq("0") & numeric.volume.eq(0) & numeric.amount.eq(0))
    return valid.fillna(False)


def _merge_daily_frames(current, incoming):
    """Append validated non-overlapping dates without building an empty join.

    Bulk collection adds one new day per security. Neither conflict arithmetic
    nor deduplication is needed for disjoint dates. Overlap still uses the same
    source-consistency tolerances and retains the prior observation.
    """
    if not current["date"].array.isin(incoming["date"].array).any():
        return pd.concat([current, incoming], ignore_index=True)
    overlap = current.merge(incoming, on=["stock_code", "date"], suffixes=("_old", "_new"))
    for column in DAILY_COLUMNS[2:]:
        tolerance = (100, 0.001) if column == "volume" else (1, 0.005) if column == "amount" else (0.011, 0.0001)
        if (
            (overlap[f"{column}_old"] - overlap[f"{column}_new"]).abs()
            > tolerance[0] + overlap[f"{column}_old"].abs() * tolerance[1]
        ).any():
            raise ValueError(f"不同来源日线 {column} 冲突，保留原始已验证分片")
    return pd.concat([current, incoming], ignore_index=True).drop_duplicates(["stock_code", "date"], keep="first")


def validate_daily(frame, code, start, end):
    if frame.empty or set(DAILY_COLUMNS) - set(frame):
        raise ValueError("日线返回为空或缺少必要字段，不能视为补齐")
    columns = DAILY_COLUMNS + (["tradestatus"] if "tradestatus" in frame else [])
    frame = frame[columns].copy()
    if code is not None and not frame.stock_code.astype(str).eq(code).all():
        raise ValueError("日线响应证券不符")
    if not frame.stock_code.astype(str).str.fullmatch(r"\d{6}").all():
        raise ValueError("日线响应证券编码无效")
    frame["date"] = pd.to_datetime(frame.date, errors="coerce").dt.normalize()
    if frame.date.isna().any() or not frame.date.dt.date.between(start, end).all():
        raise ValueError("日线日期无效或超出请求区间")
    for column in DAILY_COLUMNS[2:]:
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
        values = frame[column]
        if not np.isfinite(values).all() or (values < (0 if column in {"volume", "amount"} else 0.000001)).any():
            raise ValueError(f"日线 {column} 无效")
    if "tradestatus" in frame:
        # A mixed-source shard may contain unknown status from an HTTP source;
        # never infer suspension for those rows. BaoStock normalizes strictly.
        frame["tradestatus"] = frame.tradestatus.astype("string")
        if not frame.tradestatus.dropna().isin(["0", "1"]).all():
            raise ValueError("日线交易状态无效")
        if (frame.tradestatus.eq("0") & (frame.volume.ne(0) | frame.amount.ne(0))).any():
            raise ValueError("停牌日不应存在成交量额")
    if (
        (frame.high < frame[["open", "close", "low"]].max(axis=1))
        | (frame.low > frame[["open", "close", "high"]].min(axis=1))
    ).any():
        raise ValueError("日线 OHLC 顺序不合法")
    if not daily_turnover_valid(frame).all():
        raise ValueError("日线量额与价格区间不符，请核验股/手及元的单位，拒绝自动猜测转换")
    if frame.groupby(["stock_code", "date"])[columns[2:]].nunique().gt(1).any().any():
        raise ValueError("同一日存在冲突的日线记录")
    return frame.drop_duplicates(["stock_code", "date"]).sort_values("date").reset_index(drop=True)


def _registry_sessions(lifetimes, sessions):
    """Resolve independently verified source lifetimes to canonical identities."""
    from traderharness.data.security_identity import AVIC_CODE_CHANGE_EFFECTIVE
    from traderharness.data.stock_registry_loader import is_a_share_stock_code

    if {"stock_code", "ipoDate", "outDate"} - set(lifetimes) or lifetimes.empty:
        raise ValueError("独立上市名录缺少完整证券与上市区间")
    first = pd.to_datetime(lifetimes.ipoDate, errors="coerce")
    last = pd.to_datetime(lifetimes.outDate, errors="coerce")
    if (first.isna().any() or (lifetimes.outDate.notna() & last.isna()).any()
            or (last.notna() & last.lt(first)).any()):
        raise ValueError("独立上市名录日期无效")
    result = {}
    effective = AVIC_CODE_CHANGE_EFFECTIVE.date()
    for code, beginning, ending in zip(lifetimes.stock_code, first.dt.date, last.dt.date, strict=True):
        if not isinstance(code, str) or not is_a_share_stock_code(code):
            raise ValueError("独立上市名录证券编码无效")
        days = {day for day in sessions if beginning <= day and (pd.isna(ending) or day <= ending)}
        if code == "300114":
            code, days = "302132", {day for day in days if day < effective}
        elif code == "302132":
            days = {day for day in days if day >= effective}
        result.setdefault(code, set()).update(days)
    return result


class DailyPipeline:
    def __init__(self, root, *, providers=None, universe=None, cooldown=1800):
        self.root = Path(root)
        self.cache = self.root / ".daily_shards"
        self.cache.mkdir(parents=True, exist_ok=True)
        if providers is None:
            from traderharness.data.archive_daily_market import ArchiveDailyMarketSource
            from traderharness.data.daily_archive import TdxDailyArchiveSource
            from traderharness.data.daily_sources import BaostockDailySource, TencentDailySource
            from traderharness.data.historical_universe import BaostockHistoricalUniverse
            from traderharness.data.zzshare_source import ZzshareDailySource

            universe = universe if universe is not None else BaostockHistoricalUniverse(self.root)
            archive = TdxDailyArchiveSource(self.root)
            providers = {"通达信历史市场": ArchiveDailyMarketSource(self.root, archive=archive, universe=universe),
                         "BaoStock": BaostockDailySource(self.root), "腾讯": TencentDailySource(),
                         "自在量化": ZzshareDailySource(self.root), "通达信日线整包": archive}
        self.providers, self.cooldown = providers, cooldown
        # Explicit providers own their external dependencies; tests and local
        # repair callers can inject the registry without enabling live sources.
        self.universe = universe
        self.metrics = {}

    def prefill_existing(self, codes, start, end, *, checkpoint=lambda: None, progress=lambda **_: None):
        from traderharness.data.daily_repair import prefill_existing

        small_selection = bool(codes) and len(set(codes)) < 32
        for name, provider in self.providers.items():
            prepare = getattr(provider, "prepare_interval", None)
            if callable(prepare) and not small_selection:
                checkpoint()
                try:
                    prepare(start, end, checkpoint=checkpoint, progress=progress)
                except CancelledError:
                    raise
                except Exception as exc:
                    logger.warning("%s historical preparation failed; using independent sources: %s", name, exc)
        # Skip expensive whole-market acquisition for a small selection, while
        # still allowing explicitly supplied bounded/local repair providers.
        return prefill_existing(self, codes, start, end, checkpoint=checkpoint, progress=progress,
                                allow_full_market_archive=not small_selection)

    def _existing(self, codes, start, end):
        path = self.root / "daily.parquet"
        if not path.exists():
            return {}
        with duckdb.connect() as con:
            query = "SELECT * FROM read_parquet(?) WHERE CAST(date AS DATE) BETWEEN ? AND ?"
            params = [str(path), start, end]
            if codes is not None:
                query += " AND stock_code IN (SELECT unnest(?))"
                params.append(codes)
            frame = con.execute(query, params).df()
        # Invalid stored rows must be requested again, never treated as coverage.
        for col in DAILY_COLUMNS[2:]:
            if col not in frame:
                return {}
            values = pd.to_numeric(frame[col], errors="coerce")
            frame[col] = values
            frame = frame[np.isfinite(values) & (values >= (0 if col in {"volume", "amount"} else 0.000001))]
        frame = frame[
            (frame.high >= frame[["open", "close", "low"]].max(axis=1))
            & (frame.low <= frame[["open", "close", "high"]].min(axis=1))
        ]
        frame = frame[daily_turnover_valid(frame)]
        if "tradestatus" in frame:
            state = frame.tradestatus.astype("string")
            frame = frame[state.isna() | state.eq("1") | (state.eq("0") & frame.volume.eq(0) & frame.amount.eq(0))]
        return {code: set(pd.to_datetime(rows.date).dt.date) for code, rows in frame.groupby("stock_code")}

    def collect(
        self, codes, start, end, *, checkpoint=lambda: None, progress=lambda **_: None, universe_mode="selected"
    ):
        if universe_mode not in {"selected", "all"}:
            raise ValueError("universe_mode 必须是 selected 或 all")
        sessions = set(TradingCalendar(strict=True).get_trading_days(start, end))
        from traderharness.data.catalog import latest_session

        completed_through = latest_session()
        if any(day > completed_through for day in sessions):
            raise ValueError("请求包含尚未收盘或盘后固定价交易尚未结束的日期，日线量额尚不能标记完整")
        registry = dict(status="not_requested")
        registered_sessions = {}
        warnings = []
        if universe_mode == "all" and self.universe is not None:
            checkpoint()
            progress(phase="refreshing_registry", membership_registry=dict(status="refreshing"))
            try:
                # This service already owns the 24-hour cache policy, complete
                # pagination validation and cross-process refresh lease. Keep
                # membership refresh independent of an expensive TDX prepass.
                lifetimes = self.universe.fetch_interval_lifetimes(start, end)
                receipt = lifetimes.attrs.get("universe_receipt", {})
                if (receipt.get("complete") is not True or receipt.get("endpoint") != "query_stock_basic"
                        or receipt.get("start_date") != str(start) or receipt.get("end_date") != str(end)
                        or not receipt.get("raw_sha256")):
                    raise ValueError("独立上市名录缺少完整区间验证凭据")
                registered_sessions = _registry_sessions(lifetimes, sessions)
                registry = dict(status="verified", receipt=receipt,
                                added_scope_codes=len(set(registered_sessions) - set(codes)))
            except CancelledError:
                raise
            except Exception as exc:
                registry = dict(status="refresh_failed", error=f"{type(exc).__name__}: {exc}")
                warnings.append(f"独立上市名录刷新失败：{exc}；保留已有证据与未确认缺口，不按缺报价推断退市。")
                logger.warning("Daily membership registry refresh failed: %s", exc)
            checkpoint()
            progress(phase="fetching", membership_registry=registry, warnings=warnings)
        codes = sorted(set(codes) | set(registered_sessions))
        existing = self._existing(None if universe_mode == "all" else codes, start, end)
        from traderharness.data.daily_status import confirmed_nontrading_days

        nontrading = confirmed_nontrading_days(self.root, start, end, None if universe_mode == "all" else codes,
                                             include_retrospective=True)
        from traderharness.data.listing_coverage import listing_sessions

        listed = listing_sessions(self.root, start, end, codes)
        listed.update(registered_sessions)
        activity_bounds = {}
        if universe_mode == "all" and (self.root / "daily.parquet").exists():
            with duckdb.connect() as con:
                activity_bounds = {
                    str(code): (first, last)
                    for code, first, last in con.execute(
                        "SELECT stock_code, min(CAST(date AS DATE)), max(CAST(date AS DATE)) "
                        "FROM read_parquet(?) GROUP BY stock_code",
                        [str(self.root / "daily.parquet")],
                    ).fetchall()
                }
        pending = deque()
        for code in sorted(set(codes)):
            expected = listed.get(code, sessions)
            days = sorted(expected - existing.get(code, set()) - nontrading.get(code, set()))
            if days:
                pending.append(
                    dict(
                        code=code,
                        start=days[0],
                        end=days[-1],
                        days=set(days),
                        key=f"{code}_{days[0]}_{days[-1]}",
                        tried=set(),
                    )
                )
        total = len(pending)
        # Keep the identities of fully cached shards after they leave pending.
        # Staging is not canonical coverage and must not rediscover these codes.
        requested_shards = {shard["code"]: shard for shard in pending}
        # Publish known gaps before any partial canonical merge. Successful days
        # are removed only after the caller has actually committed the candles.
        record_missing(self.root, {s["code"]: s["days"] for s in pending}, existing)
        result, saved, frames, failures = MinuteCollection(), {}, {}, {}
        bulk_rows = 0
        staged_paths = []
        discovered_codes = set()
        scope_excluded_codes = set()
        blocked_batch_days = set()
        health_path = self.cache / "suppliers.json"
        try:
            health = json.loads(read_state_text(health_path))
        except (FileNotFoundError, ValueError):
            health = {}
        states = {
            name: dict(health.get(name, {}), active_shard=None, completed_shards=0, rows=0, seconds=0.0, errors=0)
            for name in self.providers
            if not getattr(self.providers[name], "historical_prefill", False)
            and (not getattr(self.providers[name], "bulk_only", False)
                 or getattr(self.providers[name], "supports_day_batch", True))
        }
        batch_days = 0
        discovery_errors = []
        started = time.monotonic()

        def notify():
            for name, row in states.items():
                row["status"] = (
                    "cooldown"
                    if row.get("cooldown_until", 0) > time.time()
                    else "fetching"
                    if row["active_shard"]
                    else "ready"
                )
                stats = getattr(self.providers[name], "metrics", None)
                if isinstance(stats, dict):
                    row["requests"] = stats
            resolved_without_rows = sum(
                not shard["days"] and shard["key"] not in saved
                for code, shard in requested_shards.items()
                if code in scope_excluded_codes
            )
            self.metrics = dict(
                suppliers=deepcopy(states),
                saved_shards=len(saved),
                total_shards=total,
                reused_shards=result.reused,
                validated_rows=bulk_rows + sum(len(f) for f in frames.values()),
                failed_shards=len(failures),
                local_complete_codes=sum(sessions <= existing.get(code, set()) for code in set(codes)),
                collection_mode="daily_batch" if batch_days else "per_security",
                universe_mode=universe_mode,
                membership_registry=deepcopy(registry),
                warnings=list(warnings),
                batch_days=batch_days,
                discovered_codes=len(discovered_codes),
                resolved_without_rows=resolved_without_rows,
                elapsed_seconds=round(time.monotonic() - started, 1),
            )
            progress(
                **self.metrics,
                completed_units=len(saved) + resolved_without_rows,
                total_units=total,
                unit="shards",
            )

        def stage(path, frame, supplier):
            temp = path.with_suffix(".tmp")
            frame.to_parquet(temp, index=False, compression="zstd")
            temp.replace(path)
            atomic_json(
                path.with_suffix(".json"),
                dict(
                    version=1,
                    source=supplier,
                    sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                    rows=len(frame),
                    saved_at=time.time(),
                ),
            )
            staged_paths.append(path)

        def save(shard, frame, supplier, *, persist=True):
            key = shard["key"]
            if key in frames:
                frame = _merge_daily_frames(frames[key], frame)
            path = self.cache / (key + ".parquet")
            if persist:
                stage(path, frame, supplier)
                saved[key] = path
            frames[key] = frame

        todo = deque()
        for shard in pending:
            checkpoint()
            path = self.cache / (shard["key"] + ".parquet")
            try:
                record = json.loads(read_state_text(path.with_suffix(".json")))
                if record.get("version") != 1 or record["sha256"] != hashlib.sha256(path.read_bytes()).hexdigest():
                    raise ValueError("缓存摘要不符")
                cached = validate_daily(pd.read_parquet(path), shard["code"], shard["start"], shard["end"])
                cached = cached[cached.date.dt.date.isin(shard["days"])].copy()
                if not cached.empty:
                    save(shard, cached, record.get("source", "cached"))
                    result.reused += 1
                    shard["days"] -= set(cached.date.dt.date)
            except (OSError, ValueError, KeyError):
                pass
            if shard["days"]:
                todo.append(shard)
        pending = todo
        notify()

        def fetch(name, group):
            begin = time.monotonic()
            eligible_days = group[0]["days"] - blocked_batch_days
            first, last = min(eligible_days), max(eligible_days)
            provider = self.providers[name]
            if callable(getattr(provider, "fetch_many", None)):
                frame, failed = provider.fetch_many([s["code"] for s in group], first, last)
            else:
                frame, failed = provider.fetch([group[0]["code"]], first, last), []
            if not frame.empty and not frame.stock_code.astype(str).isin([s["code"] for s in group]).all():
                raise ValueError("供应商返回请求范围外的证券")
            outcomes = []
            for shard in group:
                try:
                    if shard["code"] in failed:
                        raise ConnectionError("BaoStock 未返回此证券；同批成功证券已保留")
                    selected = frame[frame.stock_code.astype(str) == shard["code"]] if len(group) > 1 else frame
                    value = validate_daily(selected, shard["code"], first, last)
                    # A range query may include covered days between two holes.
                    # Those are not a license to overwrite canonical history.
                    value = value[value.date.dt.date.isin(shard["days"] - blocked_batch_days)].copy()
                    if value.empty:
                        raise ValueError("日线响应未包含任何请求缺口")
                except Exception as exc:
                    value = exc
                outcomes.append(value)
            return outcomes, (time.monotonic() - begin) / len(group)

        def fetch_market_day(day, sources):
            errors = []
            for name, provider in sources:
                row = states[name]
                if row.get("cooldown_until", 0) > time.time():
                    continue
                checkpoint()
                row["active_shard"] = f"market_{day}"
                notify()
                try:
                    frame = provider.fetch_day(day)
                    from traderharness.data.security_identity import canonical_daily_symbols

                    frame = canonical_daily_symbols(frame)
                    if frame.empty or not {"stock_code", "date"} <= set(frame):
                        raise ValueError("全市场日线为空或缺少证券/日期字段")
                    if not pd.to_datetime(frame.date, errors="coerce").dt.date.eq(day).all():
                        raise ValueError("全市场响应日期与请求不符")
                    from traderharness.data.stock_registry_loader import is_a_share_stock_code

                    quotes = set(frame.stock_code.astype(str))
                    expected_members = getattr(provider, "expected_members", None)
                    members = set(expected_members(day)) if callable(expected_members) else quotes
                    if callable(expected_members) and (
                        not members or any(not isinstance(code, str) or not is_a_share_stock_code(code)
                                           for code in members) or not quotes <= members
                    ):
                        raise ValueError("全市场历史成员清单无效或报价包含清单外证券")
                    if universe_mode == "all" and getattr(provider, "authoritative_day_universe", False):
                        supports = getattr(provider, "supports_code", lambda c: c.startswith(("0", "3", "6")))
                        omitted_active = [
                            code for code, (first, last) in activity_bounds.items()
                            if first <= day <= last and is_a_share_stock_code(code)
                            and code not in members and supports(code)
                        ]
                        if omitted_active:
                            # A successful HTTP response can still be incomplete.
                            # Try the other bulk source before marking this day
                            # unavailable, without fan-out to thousands of stocks.
                            raise ValueError(
                                "全市场日线遗漏本机已知活动证券，无法确认当日范围: "
                                + ", ".join(sorted(omitted_active)[:10])
                            )
                    return name, provider, frame, members
                except CancelledError:
                    raise
                except Exception as exc:
                    row.update(errors=row["errors"] + 1, last_error=str(exc)[:350],
                               consecutive_errors=row.get("consecutive_errors", 0) + 1)
                    if (row["consecutive_errors"] >= 2 or isinstance(exc, QuotaExceededError)
                            or getattr(exc, "retry_after_seconds", 0)):
                        row["cooldown_until"] = time.time() + max(self.cooldown, getattr(exc, "retry_after_seconds", 0))
                    errors.append(f"{name}: {exc}")
                finally:
                    row["active_shard"] = None
            raise _DaySourcesUnavailableError("; ".join(errors) or "所有全市场日线供应商正在冷却")

        running = {}
        with ExitStack() as cleanup, ThreadPoolExecutor(max_workers=max(1, len(states))) as pool:
            for provider in self.providers.values():
                if callable(getattr(provider, "close", None)):
                    cleanup.callback(provider.close)
            # The daily endpoint returns the complete market in one query.
            # Run it once per day before assigning residual stock gaps, never
            # once per scheduler stock group. A source cache survives crashes
            # between this response and the per-security staging writes.
            day_sources = [
                (name, provider)
                for name, provider in self.providers.items()
                if name in states and callable(getattr(provider, "fetch_day", None))
                and getattr(provider, "supports_day_batch", True)
            ]
            # Batch preference is independent of the per-security scheduler.
            # A currently healthy market snapshot must not wait for a failed
            # socket supplier before every requested date.
            day_sources.sort(key=lambda item: getattr(item[1], "day_batch_priority", 100))
            days = sorted(sessions if universe_mode == "all" else {day for s in pending for day in s["days"]})
            use_batch = universe_mode == "all" or (len(pending) >= 32 and len(days) <= len(pending))
            if use_batch and day_sources:
                by_code = requested_shards
                for day in days:
                    checkpoint()
                    name, provider = next(
                        ((n, p) for n, p in day_sources if states[n].get("cooldown_until", 0) <= time.time()),
                        day_sources[0],
                    )
                    row = states[name]
                    affected = [s for s in pending if day in s["days"]]
                    if row.get("cooldown_until", 0) > time.time():
                        if universe_mode == "all":
                            blocked_batch_days.add(day)
                            discovery_errors.append(
                                dict(
                                    code="__universe__",
                                    start=str(day),
                                    end=str(day),
                                    error="全市场日线发现未完成：批量源处于冷却状态，不能只用旧证券名单宣称完整",
                                )
                            )
                        continue
                    for shard in affected:
                        shard["tried"].add(name)
                    row["active_shard"] = f"market_{day}"
                    notify()
                    begin = time.monotonic()
                    try:
                        name, provider, frame, members = fetch_market_day(day, day_sources)
                        row = states[name]
                        if frame.empty or "stock_code" not in frame:
                            raise ValueError("全市场日线为空或缺少证券字段")
                        if "date" not in frame or not pd.to_datetime(frame.date, errors="coerce").dt.date.eq(day).all():
                            raise ValueError("全市场日线日期与请求不符，不能证明当日证券范围")
                        if universe_mode == "all":
                            from traderharness.data.stock_registry_loader import is_a_share_stock_code

                            supports = getattr(provider, "supports_code", lambda c: c.startswith(("0", "3", "6")))
                            # A fresh independent IPO registry remains an
                            # expectation even when a quote-only market source
                            # omits that security. Absence cannot withdraw it.
                            members.update(code for code, listed_days in registered_sessions.items()
                                           if day in listed_days and supports(code))
                            members = {code for code in members if is_a_share_stock_code(code)}
                            if getattr(provider, "authoritative_day_universe", False):
                                supports = getattr(provider, "supports_code", lambda c: c.startswith(("0", "3", "6")))
                                # A historic static registry is not a list of
                                # stocks listed on every requested day. Do not
                                # turn its retired/future codes into hundreds
                                # of futile per-security fallback requests.
                                excluded = [
                                    s
                                    for s in affected
                                    if supports(s["code"]) and s["code"] not in members
                                    # A quote-only snapshot cannot end an
                                    # already observed security's lifetime.
                                    # Keep tail omissions pending unless an
                                    # independent dated membership contract
                                    # proves the exclusion.
                                    and (callable(getattr(provider, "expected_members", None))
                                         or s["code"] not in activity_bounds
                                         or activity_bounds[s["code"]][1] >= day
                                         or (s["code"] in listed and day not in listed[s["code"]]))
                                ]
                                from traderharness.data.daily_gaps import record_daily_scope

                                record_daily_scope(self.root, day, members, [s["code"] for s in excluded], source=name)
                                for shard in excluded:
                                    shard["days"].discard(day)
                                    scope_excluded_codes.add(shard["code"])
                            for code in sorted(members):
                                if (not is_a_share_stock_code(code) or day in existing.get(code, set())
                                        or day in nontrading.get(code, set())):
                                    continue
                                if code not in by_code:
                                    shard = dict(
                                        code=code,
                                        start=start,
                                        end=end,
                                        days=set(),
                                        key=f"{code}_{start}_{end}",
                                        tried={name},
                                        discovered=True,
                                    )
                                    by_code[code] = shard
                                    pending.append(shard)
                                    discovered_codes.add(code)
                                    total += 1
                                if by_code[code].get("discovered"):
                                    by_code[code]["days"].add(day)
                            affected = [s for s in pending if day in s["days"]]
                            record_missing(self.root, {s["code"]: s["days"] for s in affected}, {})
                        accepted = []
                        try:
                            complete = validate_daily(frame, None, day, day)
                            prevalidated = True
                        except ValueError:
                            # An invalid security must not discard the other
                            # thousands. The usual valid day stays vectorized.
                            complete, prevalidated = frame, False
                        if prevalidated:
                            available = set(complete.stock_code.astype(str))
                            accepted = [s for s in affected if s["code"] in available]
                            delta = complete[complete.stock_code.isin([s["code"] for s in accepted])]
                            for shard in affected:
                                if shard["code"] not in available:
                                    shard["error"] = f"{name}: 全市场响应缺少请求证券"
                        else:
                            grouped = {str(code): group for code, group in complete.groupby("stock_code")}
                            parts = []
                            for shard in affected:
                                try:
                                    selected = grouped.get(shard["code"], pd.DataFrame())
                                    validated = validate_daily(selected, shard["code"], day, day)
                                    accepted.append(shard)
                                    parts.append(validated)
                                except ValueError as exc:
                                    shard["error"] = f"{name}: {exc}"
                                    row["errors"] += 1
                            delta = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()
                        if accepted:
                            source_key = hashlib.sha256(name.encode()).hexdigest()[:10]
                            path = self.cache / f"market_{source_key}_{day}.parquet"
                            stage(path, delta, name)
                            bulk_rows += len(delta)
                            row["rows"] += len(delta)
                            for shard in accepted:
                                saved[shard["key"]] = path
                                shard["days"].discard(day)
                                row["completed_shards"] += 1
                        row.update(consecutive_errors=0, cooldown_until=0)
                        batch_days += 1
                    except CancelledError:
                        raise
                    except Exception as exc:
                        if not isinstance(exc, _DaySourcesUnavailableError):
                            row.update(
                                errors=row["errors"] + 1,
                                last_error=str(exc)[:350],
                                consecutive_errors=row.get("consecutive_errors", 0) + 1,
                            )
                        for shard in affected:
                            shard["error"] = f"{name}: {type(exc).__name__}: {exc}"
                        if universe_mode == "all":
                            # Per-security fallback cannot establish a failed
                            # day's market universe. Preserve that gap without
                            # expanding it into thousands of futile requests.
                            blocked_batch_days.add(day)
                            discovery_errors.append(
                                dict(
                                    code="__universe__",
                                    start=str(day),
                                    end=str(day),
                                    error=f"全市场日线发现失败: {exc}",
                                )
                            )
                        if row["consecutive_errors"] >= 2 or isinstance(exc, QuotaExceededError):
                            row["cooldown_until"] = time.time() + max(
                                self.cooldown, getattr(exc, "retry_after_seconds", 0)
                            )
                    finally:
                        row["active_shard"] = None
                        row["seconds"] += time.monotonic() - begin
                        atomic_json(health_path, states)
                        notify()
                pending = deque(s for s in pending if s["days"])
            elif universe_mode == "all":
                discovery_errors.append(
                    dict(
                        code="__universe__",
                        start=str(start),
                        end=str(end),
                        error="缺少可用的按日全市场能力；需要 BaoStock >=0.9.4，按旧名单补齐不能证明新上市证券完整",
                    )
                )
            while pending or running:
                checkpoint()
                for name, row in states.items():
                    if getattr(self.providers[name], "bulk_only", False):
                        continue
                    if row["active_shard"] or row.get("cooldown_until", 0) > time.time():
                        continue
                    shard = next(
                        (s for s in pending if name not in s["tried"] and s["days"] - blocked_batch_days), None
                    )
                    if shard is not None:
                        group = [
                            s
                            for s in pending
                            if name not in s["tried"]
                            and s["days"] - blocked_batch_days
                            and min(s["days"] - blocked_batch_days) == min(shard["days"] - blocked_batch_days)
                            and max(s["days"] - blocked_batch_days) == max(shard["days"] - blocked_batch_days)
                        ]
                        group = group[: max(1, min(5, getattr(self.providers[name], "batch_size", 1)))]
                        for item in group:
                            pending.remove(item)
                            item["tried"].add(name)
                        row["active_shard"] = shard["key"]
                        running[pool.submit(fetch, name, group)] = (name, group)
                notify()
                if not running:
                    break
                completed, _ = wait(running, timeout=0.5, return_when=FIRST_COMPLETED)
                for future in completed:
                    name, group = running.pop(future)
                    row = states[name]
                    row["active_shard"] = None
                    try:
                        outcomes, seconds = future.result()
                    except Exception as exc:
                        outcomes, seconds = [exc] * len(group), 0
                    transport_error, batch_success = None, False
                    for shard, value in zip(group, outcomes, strict=True):
                        try:
                            if isinstance(value, Exception):
                                raise value
                            frame = value
                            save(shard, frame, name)
                            batch_success = True
                            row.update(
                                completed_shards=row["completed_shards"] + 1,
                                rows=row["rows"] + len(frame),
                                seconds=row["seconds"] + seconds,
                            )
                            shard["days"] -= set(frame.date.dt.date)
                            if shard["days"]:
                                shard["error"] = f"缺少 {len(shard['days'])} 个交易日，需核验上市、停牌或上游遗漏"
                        except Exception as exc:
                            shard["error"] = f"{name}: {type(exc).__name__}: {exc}"
                            row.update(errors=row["errors"] + 1, last_error=str(exc)[:350])
                            if not isinstance(exc, ValueError):
                                transport_error = exc
                        if shard["days"]:
                            pending.append(shard)
                    # A single disconnected socket can fail every code in a
                    # batch. Count the connection outcome once, not per stock.
                    if transport_error is not None and not batch_success:
                        row["consecutive_errors"] = row.get("consecutive_errors", 0) + 1
                        if row["consecutive_errors"] >= 2 or isinstance(transport_error, QuotaExceededError):
                            row["cooldown_until"] = time.time() + max(
                                self.cooldown, getattr(transport_error, "retry_after_seconds", 0)
                            )
                    else:
                        row.update(consecutive_errors=0, cooldown_until=0)
                    atomic_json(health_path, states)
                    notify()
            for shard in pending:
                failures[shard["key"]] = dict(
                    code=shard["code"],
                    start=str(min(shard["days"])),
                    end=str(max(shard["days"])),
                    error=shard.get("error", "供应商暂不可用；成功分片已保存，稍后只重试缺口"),
                )
        result.paths = sorted(set(staged_paths + list(saved.values())))
        result.rows = bulk_rows + sum(len(frame) for frame in frames.values())
        result.failures = list(failures.values()) + discovery_errors
        notify()
        atomic_json(self.cache / "latest.json", dict(self.metrics, failures=result.failures, finished_at=time.time()))
        return result

    def confirm_committed(self, codes, start, end):
        # A whole-market response can discover IPOs absent from the seed list.
        # Clear only real canonical rows, including those discovered securities.
        record_missing(self.root, {}, self._existing(None, start, end))
