"""Durable, quality-gated minute shards claimed by independent suppliers."""

from __future__ import annotations

import hashlib
import json
import tempfile
import time
from collections import defaultdict
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import ExitStack
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from threading import Lock
from uuid import uuid4

import duckdb
import pandas as pd

from traderharness.data.errors import CancelledError
from traderharness.data.governance import ProviderBudget, QuotaExceededError, atomic_json
from traderharness.data.minute_conflict_retry import legacy_rejection_unchanged, unresolved_source_conflicts
from traderharness.data.minute_gaps import update_minute_gaps
from traderharness.data.minute_quality import QUALITY_VERSION, compare_minute_shards, source_id, validate_minute_shard
from traderharness.data.minute_reuse import validated_canonical_days


@dataclass
class MinuteCollection:
    paths: list[Path] = field(default_factory=list)
    failures: list[dict] = field(default_factory=list)
    reused: int = 0
    rows: int = 0
    anchor_digest: str | None = None
    canonical_rows: int = 0
    legacy_recoveries: list[dict] = field(default_factory=list)


class _SourceComparisonError(ValueError):
    """Only a comparison of two already validated observations may create a conflict."""


class MinutePipeline:
    def __init__(self, root, *, providers=None, crosscheck_every=100, cooldown=1800):
        self.root = Path(root)
        self.cache = self.root / ".minute_shards"
        self.cache.mkdir(parents=True, exist_ok=True)
        self.providers = providers if providers is not None else production_minute_sources(self.root)
        self.crosscheck_every, self.cooldown = crosscheck_every, cooldown
        self.metrics = {}

    def _daily(self, codes, start, end):
        with duckdb.connect() as con:
            return con.execute(
                "SELECT * FROM read_parquet(?) WHERE CAST(date AS DATE) BETWEEN ? AND ? "
                "AND stock_code IN (SELECT unnest(?)) AND volume > 0",
                [str(self.root / "daily.parquet"), start, end, codes],
            ).df()

    def collect(self, codes, start, end, *, daily=None, checkpoint=lambda: None, progress=lambda **_: None):
        started_at = time.monotonic()
        # Read the canonical range once, not once per security. A bounded DuckDB
        # export lets each shard reuse validated local candles without keeping
        # a whole-market minute frame in Python memory.
        canonical_anchors = daily is None
        daily = self._daily(codes, start, end) if canonical_anchors else daily

        before = self._anchor_digest(daily) if canonical_anchors else None
        with tempfile.TemporaryDirectory(prefix="canonical-", dir=self.cache) as temporary:
            staging = Path(temporary).resolve()
            if not staging.is_relative_to(self.cache.resolve()):
                raise ValueError("临时分钟缓存目录超出预期范围")
            canonical = self._stage_canonical(codes, start, end, staging, checkpoint)
            result = self._collect(
                codes, start, end, daily=daily, checkpoint=checkpoint, progress=progress, canonical=canonical,
                started_at=started_at, preparation_seconds=time.monotonic() - started_at,
            )
            # A long collection can overlap a daily repair. Never commit minute
            # observations whose quality receipt used a superseded anchor.
            # Durable shards remain available; the ordinary retry revalidates
            # only changed signatures and reuses unchanged verified content.
            result.anchor_digest = before
            self.confirm_anchors(result, codes, start, end)
            return result

    @staticmethod
    def _anchor_digest(frame):
        ordered = frame.sort_values(["stock_code", "date"]).reset_index(drop=True)
        return hashlib.sha256(ordered.to_json(orient="split", index=False, date_format="iso").encode()).hexdigest()

    def confirm_anchors(self, result, codes, start, end):
        """Repeat under the canonical writer lease immediately before commit."""
        if any(not legacy_rejection_unchanged(item) for item in result.legacy_recoveries):
            raise ValueError("legacy_rejection_changed：原分钟异常证据或目标缺口已改变，拒绝入库和清除缺口")
        if (result.anchor_digest is not None
                and result.anchor_digest != self._anchor_digest(self._daily(codes, start, end))):
            raise ValueError(
                "daily_anchor_changed：分钟采集中日线锚点已改变，已保存分片；请重试按新锚点核验后入库"
            )

    def confirm_committed_legacy(self, result, accepted, *, checkpoint=lambda: None):
        """Verify only appended legacy recovery days before their gaps are cleared.

        Repaired days already receive the repair transaction's exact post-write
        fingerprint check. This closes the corresponding normal-append boundary,
        materializing at most one security-day (48 bars) at a time.
        """
        from traderharness.data.min5_clean import clean_min5
        from traderharness.data.minute_repair import _fingerprint
        from traderharness.data.minute_storage import canonical_files, select_files

        accepted = {str(Path(path).resolve()) for path in accepted}
        recoveries = [item for item in result.legacy_recoveries
                      if str(Path(item["_candidate_path"]).resolve()) in accepted]
        if not recoveries:
            return
        keys = {(item["recovery"]["code"], item["recovery"]["date"]) for item in recoveries}
        paths = select_files(canonical_files(self.root / "5min_clean"), keys=keys, checkpoint=checkpoint).affected
        if not paths:
            raise ValueError("legacy_rejection_commit_unverified：分钟写入后目标证券日缺失，保留缺口")
        with duckdb.connect(config={"memory_limit": "128MB", "threads": 1}) as con:
            con.read_parquet([str(path) for path in paths], hive_partitioning=False,
                             union_by_name=True).create_view("observations")
            for item in recoveries:
                checkpoint()
                if not legacy_rejection_unchanged(item):
                    raise ValueError("legacy_rejection_commit_unverified：分钟写入期间绑定证据改变，保留缺口")
                recovery = item["recovery"]
                where = ("FROM observations WHERE stock_code=? AND datetime>=CAST(? AS DATE) "
                         "AND datetime<CAST(? AS DATE)+INTERVAL 1 DAY")
                values = [recovery["code"], recovery["date"], recovery["date"]]
                count = con.execute("SELECT count(*) " + where, values).fetchone()[0]
                if not 0 < count <= 48:
                    raise ValueError("legacy_rejection_commit_unverified：分钟写入后行数不符，保留缺口")
                actual = con.execute("SELECT * " + where, values).df()
                # The existing append writer omits zero-volume observations;
                # bind that documented canonical representation exactly while
                # retaining/hash-checking the complete fresh source candidate.
                expected = clean_min5(pd.read_parquet(item["_candidate_path"]))
                fingerprint = _fingerprint(expected)
                if _fingerprint(actual) != fingerprint:
                    raise ValueError("legacy_rejection_commit_unverified：分钟写入后原文指纹不符，保留缺口")
                receipt = self.cache / "reclassified" / (
                    f"{recovery['code']}_{recovery['date']}.{uuid4().hex}.verified.json")
                atomic_json(receipt, dict(
                    kind="legacy_provider_rejection_commit", version=1,
                    code=recovery["code"], date=recovery["date"], rows=count,
                    fingerprint=fingerprint, candidate=item["_candidate_path"],
                    bound_files=item["_candidate_digests"], verified_at=time.time(),
                ))
                item["canonical_verification"] = str(receipt)

    def _stage_canonical(self, codes, start, end, staging, checkpoint):
        from traderharness.data.catalog import source_files

        checkpoint()
        paths = source_files(self.root, "5min_clean/**/*.parquet")
        if not paths:
            return {}
        target = str(staging).replace("'", "''")
        with duckdb.connect() as con:
            con.execute("SET threads=2")
            con.execute(
                "COPY (SELECT *, 'c'||stock_code AS bucket "
                "FROM read_parquet(?, hive_partitioning=true, union_by_name=true) "
                "WHERE CAST(datetime AS DATE) BETWEEN ? AND ? AND stock_code IN (SELECT unnest(?))) "
                f"TO '{target}' (FORMAT parquet, PARTITION_BY(bucket))",
                [[str(path) for path in paths], start, end, codes],
            )
        checkpoint()
        return {
            folder.name.removeprefix("bucket=c"): list(folder.glob("*.parquet"))
            for folder in staging.iterdir()
            if folder.is_dir()
        }

    def _collect(self, codes, start, end, *, daily, checkpoint, progress, canonical,
                 started_at=None, preparation_seconds=0.0):
        started = time.monotonic()
        started_at = started if started_at is None else started_at
        local_check_finished = None
        local_checked_securities = 0
        cache_counts = dict(checkpoint_files=0, checkpoint_candidates=0, checkpoint_skipped_outside_scope=0)
        progress(phase="checking_local", local_checked_securities=0, local_total_securities=len(set(codes)))
        daily = daily.copy() if daily is not None else self._daily(codes, start, end)
        daily["date"] = pd.to_datetime(daily["date"]).dt.date
        daily["stock_code"] = daily["stock_code"].astype(str).str.zfill(6)
        daily = daily[daily["stock_code"].isin(codes) & daily["date"].between(start, end) & (daily["volume"] > 0)]
        anchors = {code: frame.sort_values("date") for code, frame in daily.groupby("stock_code")}
        source_conflicts = unresolved_source_conflicts(self.root, start, end, codes)
        shards = []
        shards_by_code = defaultdict(list)
        for code in sorted(anchors):
            for day, anchor in anchors[code].groupby("date"):
                signature = hashlib.sha256(anchor.to_json(orient="split", index=False).encode()).hexdigest()
                shards.append(
                    dict(
                        key=f"{code}_{day}_{day}",
                        code=code,
                        start=day,
                        end=day,
                        signature=signature,
                        tried=set(),
                        attempts=[],
                    )
                )
                shards_by_code[code].append(shards[-1])
        result = MinuteCollection()
        by_key, pending, failed = {}, {}, {}
        canonical_complete = set()
        canonical_bad = set()
        gap_updates, gap_clears = {}, set()
        health_path = self.cache / "suppliers.json"
        try:
            health = json.loads(health_path.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            health = {}
        states = {
            name: dict(
                health.get(name, {}),
                active_shard=None,
                completed_shards=0,
                rows=0,
                seconds=0.0,
                errors=0,
                error_count_scope="requests_and_quality",
                quality_rejections=0,
                range_unavailable=0,
                empty_responses=0,
                previous_health={
                    key: health.get(name, {}).get(key) for key in ("last_error", "last_outcome")
                    if health.get(name, {}).get(key) is not None
                },
                last_error=None,
                last_outcome="not_attempted",
            )
            for name in self.providers
        }
        primary_names = {
            name for name, provider in self.providers.items() if getattr(provider, "canonical_primary", False)
        }

        def persist_health():
            # Source-restricted retries must not erase another supplier's
            # persisted circuit. Merge under a short process-shared file lease.
            with ProviderBudget("minute-suppliers", root=self.cache).session(suffix="state"):
                try:
                    previous = json.loads(health_path.read_text(encoding="utf-8"))
                except (FileNotFoundError, ValueError):
                    previous = {}
                atomic_json(health_path, {**previous, **states})
        crosschecked = 0
        crosscheck_candidates = set()
        crosscheck_attempts = 0
        crosscheck_conflicts = 0
        timing_lock = Lock()

        def gap(shard, status, error, source, evidence=None):
            key = (shard["code"], str(shard["start"]))
            # A fresh staging success cannot clear a bad canonical day before
            # the writer has successfully committed it (or rejected conflict).
            if key in canonical_bad and source != "canonical":
                return
            gap_updates[key] = dict(
                code=key[0], date=key[1], status=status, error=error, source=source, quality_version=QUALITY_VERSION
            )
            if evidence:
                gap_updates[key]["evidence"] = evidence
            gap_clears.discard(key)

        def flush_gaps():
            if gap_updates or gap_clears:
                update_minute_gaps(self.root, gap_updates.values(), cleared=gap_clears)
                gap_updates.clear()
                gap_clears.clear()

        def enqueue(shard):
            pending.setdefault(shard["code"], []).append(shard)

        def record_failure(shard):
            if shard["key"] in source_conflicts:
                retain_source_conflict(shard)
                return
            detail = (
                shard["attempts"][-1]
                if shard["attempts"]
                else dict(status="provider_unavailable", error="当前供应商均不可用或处于冷却，请稍后续传")
            )
            failed[shard["key"]] = dict(
                code=shard["code"],
                start=str(shard["start"]),
                end=str(shard["end"]),
                status=detail["status"],
                error=detail["error"],
                attempts=shard["attempts"],
            )
            gap(shard, detail["status"], detail["error"], detail.get("source", "unknown"), detail.get("evidence"))

        def retain_source_conflict(shard):
            previous = source_conflicts[shard["key"]]
            failure = dict(code=shard["code"], start=str(shard["start"]), end=str(shard["end"]),
                           status="source_conflict", error="既有双源冲突尚未由原来源重新核验解决",
                           attempts=shard["attempts"])
            if previous.get("evidence"):
                failure["evidence"] = previous["evidence"]
            failed[shard["key"]] = failure
            if previous.get("recovery"):
                # Keep the original legacy ledger untouched until a fresh
                # candidate commits. Attempts have their own retained evidence.
                return
            gap(shard, "source_conflict", failure["error"], "source_comparison", failure.get("evidence"))

        def fallback(shard):
            if len(shard["tried"]) == len(self.providers):
                record_failure(shard)
            else:
                enqueue(shard)

        def notify():
            for name, row in states.items():
                row["status"] = (
                    "cooldown"
                    if row.get("cooldown_until", 0) > time.time()
                    else ("fetching" if row["active_shard"] else "ready")
                )
                provider_metrics = getattr(self.providers[name], "metrics", None)
                if isinstance(provider_metrics, dict):
                    row["requests"] = provider_metrics
                transport_status = getattr(self.providers[name], "transport_status", None)
                if isinstance(transport_status, dict):
                    row["transport"] = transport_status
            self.metrics = dict(
                suppliers=deepcopy(states),
                saved_shards=len(by_key) + len(canonical_complete),
                total_shards=len(shards),
                reused_shards=result.reused,
                validated_rows=result.rows,
                failed_shards=len(failed),
                shard_granularity="stock_day",
                quality_version=QUALITY_VERSION,
                crosschecked_shards=crosschecked,
                crosscheck_candidates=len(crosscheck_candidates),
                crosscheck_attempts=crosscheck_attempts,
                crosscheck_conflicts=crosscheck_conflicts,
                source_policy=(
                    "canonical_primary_then_validated_day_fallback" if primary_names else "independent_suppliers"
                ),
                elapsed_seconds=round(time.monotonic() - started_at, 3),
                collection_seconds=round(time.monotonic() - started, 3),
                preparation_seconds=round(preparation_seconds, 3),
                checking_local_seconds=round((local_check_finished or time.monotonic()) - started, 3),
                local_checked_securities=local_checked_securities,
                local_total_securities=len(anchors),
                **cache_counts,
            )
            progress(**self.metrics, completed_units=len(by_key) + len(canonical_complete),
                     total_units=len(shards), unit="shards")

        def saved(shard, frame, quality, *, reused=False):
            path = self.cache / (shard["key"] + ".parquet")
            temporary = path.with_suffix(".tmp")
            frame.to_parquet(temporary, index=False, compression="zstd")
            temporary.replace(path)
            atomic_json(
                path.with_suffix(".json"),
                dict(
                    version=1,
                    source=quality["source"],
                    signature=shard["signature"],
                    sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                    rows=len(frame),
                    quality=quality,
                    saved_at=time.time(),
                ),
            )
            by_key[shard["key"]] = path
            result.rows += len(frame)
            result.reused += int(reused)
            # Durable staging is resumable evidence, not a canonical commit.
            # Leave both prior and pending gap diagnostics until the writer
            # commits, including ordinary unavailable/empty-response gaps.

        def evidence(folder_name, name, batch, raw=None, **details):
            folder = self.cache / folder_name
            folder.mkdir(exist_ok=True)
            key = f"{batch[0]['code']}_{batch[0]['start']}_{batch[-1]['end']}.{uuid4().hex}"
            record = dict(source=name, saved_at=time.time(), **details)
            if isinstance(raw, pd.DataFrame):
                record["coverage"] = raw.attrs.get("coverage", {})
                record["raw_response"] = raw.attrs.get("raw_response") if "staging" not in details else None
                frame = raw.copy()
                frame.attrs = {}
                target = folder / (key + ".parquet")
                try:
                    frame.to_parquet(target.with_suffix(".tmp"), index=False)
                    target.with_suffix(".tmp").replace(target)
                    record["parquet"] = target.name
                except (ValueError, TypeError, OverflowError) as exc:
                    record["raw_table"] = frame.to_json(orient="split", default_handler=str)
                    record["parquet_error"] = str(exc)
            # Raw response text remains text so invalid upstream JSON/NaN is
            # retained rather than silently normalized by our JSON writer.
            if record.get("raw_response") is not None and not isinstance(record["raw_response"], str):
                record["raw_response"] = json.dumps(record["raw_response"], ensure_ascii=False, default=str)
            path = folder / (key + ".json")
            atomic_json(path, record)
            return str(path)

        def evidence_proof(path):
            path = Path(path)
            proof = dict(record=str(path), sha256=hashlib.sha256(path.read_bytes()).hexdigest())
            raw_path = path.with_suffix(".parquet")
            if raw_path.is_file():
                proof.update(raw=str(raw_path), raw_sha256=hashlib.sha256(raw_path.read_bytes()).hexdigest())
            return proof

        # Reuse whole validated days, including old multi-day checkpoints. Read
        # each security's local files once; never keep the whole market in RAM.
        cached_paths = defaultdict(list)
        for path in self.cache.glob("*.parquet"):
            cache_counts["checkpoint_files"] += 1
            code, *window = path.stem.split("_")
            if code not in anchors:
                continue
            if len(window) == 2:
                try:
                    first, last = (date.fromisoformat(value) for value in window)
                except ValueError:
                    pass
                else:
                    if first <= last and (last < start or first > end):
                        # Filenames only decline an optional cache candidate.
                        # A wrong name leaves the requested day unresolved; it
                        # never supplies coverage or bypasses content proofs.
                        cache_counts["checkpoint_skipped_outside_scope"] += 1
                        continue
            # Old multi-day or unknown-name checkpoints remain eligible. Every
            # included candidate still needs its manifest hash and quality gate.
            cached_paths[code].append(path)
            cache_counts["checkpoint_candidates"] += 1
        last_local_progress = time.monotonic()
        progress(phase="checking_local")
        for code in sorted(anchors):
            local = []
            verified = {}
            code_shards = {shard["key"]: shard for shard in shards_by_code[code]}
            if canonical.get(code):
                local.append(
                    ("canonical", pd.concat([pd.read_parquet(p) for p in canonical[code]], ignore_index=True), None)
                )
            for path in sorted(cached_paths[code]):
                try:
                    record = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
                    if (
                        record.get("version") != 1
                        or record.get("sha256") != hashlib.sha256(path.read_bytes()).hexdigest()
                    ):
                        continue
                    shard = code_shards.get(path.stem)
                    quality = record.get("quality", {})
                    rows = record.get("rows", 0)
                    if (
                        shard is not None and record.get("signature") == shard["signature"]
                        and quality.get("version") == QUALITY_VERSION
                        and quality.get("bar_price_volume_checked") is True
                        and quality.get("daily_reconciled") is True
                        and quality.get("days") == 1
                        and quality.get("source") == record.get("source")
                        and isinstance(rows, int) and 0 < rows <= 48
                    ):
                        # The receipt binds validated bars to their content hash,
                        # exact daily anchor and validator version. Reusing that
                        # proof avoids parsing/rewriting thousands of tiny files.
                        verified[path.stem] = (path, rows)
                        continue
                    local.append(("checkpoint", pd.read_parquet(path), record.get("source", "unknown")))
                except (OSError, ValueError, KeyError):
                    continue
            legacy = self.root / ".update_cache/eastmoney_5min" / f"{start}_{end}" / f"{code}.parquet"
            if legacy.is_file():
                try:
                    local.append(("legacy", pd.read_parquet(legacy), "eastmoney"))
                except (OSError, ValueError, KeyError):
                    pass
            # Group dates once per local response instead of repeatedly parsing
            # and filtering the same full-history frame for each trading day.
            local_days = []
            canonical_valid = {}
            for kind, frame, origin in local:
                if "datetime" in frame:
                    dates = pd.to_datetime(frame["datetime"], errors="coerce").dt.date
                    if kind == "canonical":
                        canonical_valid = validated_canonical_days(frame, anchors[code], code, start, end)
                        # Already-canonical valid days need neither new files
                        # nor thousands of individual pandas group objects.
                        frame = frame.loc[~dates.isin(canonical_valid)]
                        dates = dates.loc[frame.index]
                    local_days.append((kind, dict(tuple(frame.groupby(dates))), origin))
            for shard in shards_by_code[code]:
                checkpoint()
                if shard["key"] in source_conflicts:
                    # A single-source cache or already-canonical candle cannot
                    # resolve a previously observed disagreement between sources.
                    recovery = source_conflicts[shard["key"]].get("recovery")
                    if recovery:
                        shard["legacy_rejection_record"] = evidence(
                            "reclassified", "legacy_provider_rejection", [shard],
                            status="pending_fresh_validation", correction=recovery,
                        )
                    enqueue(shard)
                    continue
                if shard["start"] in canonical_valid:
                    canonical_complete.add(shard["key"])
                    result.rows += canonical_valid[shard["start"]]
                    result.canonical_rows += canonical_valid[shard["start"]]
                    result.reused += 1
                    key = (code, str(shard["start"]))
                    gap_updates.pop(key, None)
                    gap_clears.add(key)
                    continue
                for kind, days, origin in local_days:
                    day_frame = days.get(shard["start"])
                    if day_frame is None or day_frame.empty:
                        continue
                    try:
                        clean, quality = validate_minute_shard(
                            day_frame, anchors[code], code, shard["start"], shard["end"], source=origin
                        )
                    except (ValueError, KeyError) as exc:
                        rejected = evidence(
                            "rejected", kind, [shard], day_frame, error=str(exc), status="quality_failed"
                        )
                        if kind == "canonical":
                            canonical_bad.add((code, str(shard["start"])))
                            gap(shard, "quality_failed", str(exc), "canonical", evidence_proof(rejected))
                            flush_gaps()
                        continue
                    if kind == "canonical":
                        canonical_complete.add(shard["key"])
                        result.rows += len(clean)
                        result.canonical_rows += len(clean)
                        result.reused += 1
                        key = (code, str(shard["start"]))
                        gap_updates.pop(key, None)
                        gap_clears.add(key)
                    else:
                        saved(shard, clean, quality, reused=True)
                    break
                if shard["key"] not in by_key and shard["key"] not in canonical_complete and shard["key"] in verified:
                    path, rows = verified[shard["key"]]
                    by_key[shard["key"]] = path
                    result.rows += rows
                    result.reused += 1
                if shard["key"] not in by_key and shard["key"] not in canonical_complete:
                    enqueue(shard)
            local_checked_securities += 1
            if time.monotonic() - last_local_progress >= 1:
                notify()
                last_local_progress = time.monotonic()
        flush_gaps()
        local_check_finished = time.monotonic()
        progress(phase="fetching")
        notify()

        def fetch(name, batch):
            begin = time.monotonic()
            try:
                return fetch_body(name, batch)
            finally:
                # Include rejected transports, malformed responses and optional
                # crosschecks. Timing is measured in the worker, without adding
                # scheduler polling time, and never changes retry semantics.
                with timing_lock:
                    states[name]["seconds"] += time.monotonic() - begin

        def fetch_body(name, batch):
            begin = time.monotonic()
            first, last = batch[0], batch[-1]
            try:
                raw = self.providers[name].fetch([first["code"]], first["start"], last["end"])
            except CancelledError:
                raise
            except ValueError as exc:
                # Some adapters reject malformed candles before returning a
                # frame. This is a source-local quality failure, never proof
                # that two otherwise valid observations disagree.
                rejected = evidence(
                    "rejected", name, batch, error=str(exc), status="quality_failed",
                    raw_response=getattr(exc, "raw_response", None),
                )
                proof = evidence_proof(rejected)
                return [(shard, None, dict(status="quality_failed", error=str(exc), evidence=proof))
                        for shard in batch], time.monotonic() - begin
            except Exception as exc:
                evidence(
                    "rejected",
                    name,
                    batch,
                    error=str(exc),
                    status="provider_error",
                    raw_response=getattr(exc, "raw_response", None),
                )
                raise
            # A known out-of-retention interval has no raw candles to archive.
            # Its capability metadata remains in per-shard attempts/ledger;
            # do not create thousands of identical empty parquet/JSON files.
            known_unavailable = isinstance(raw, pd.DataFrame) and raw.empty and (
                raw.attrs.get("coverage", {}).get("status") == "range_unavailable"
            )
            staging = None if known_unavailable else evidence("staging", name, batch, raw, status="received")
            outcomes = []
            if not isinstance(raw, pd.DataFrame):
                raise ValueError("分钟供应商未返回表格")
            observed = pd.to_datetime(raw.get("datetime", pd.Series(dtype="datetime64[ns]")), errors="coerce")
            coverage = raw.attrs.get("coverage", {})
            origin = getattr(self.providers[name], "quality_source", source_id(name))
            # Bad schema/NaT cannot be discarded while pretending every day is
            # merely outside retention. Quarantine the entire response instead.
            structural_error = (
                "分钟响应缺少时间字段或含无效时间"
                if (not raw.empty and ("datetime" not in raw or observed.isna().any()))
                else None
            )
            for shard in batch:
                part = raw.loc[observed.dt.date == shard["start"]].copy() if len(observed) else raw.copy()
                try:
                    if structural_error:
                        raise ValueError(structural_error)
                    rejected = coverage.get("rejected_days", {})
                    if isinstance(rejected, dict) and str(shard["start"]) in rejected:
                        raise ValueError(str(rejected[str(shard["start"])]))
                    if part.empty:
                        status = (
                            "empty_response"
                            if raw.empty and coverage.get("status") != "range_unavailable"
                            else "range_unavailable"
                        )
                        error = (
                            "供应商返回空响应，不能证明该日无成交"
                            if status == "empty_response"
                            else "该交易日不在此次供应商返回窗口内"
                        )
                        if coverage.get("limit_reached"):
                            error += "（已达本地分页上限）"
                        outcomes.append((shard, None, dict(status=status, error=error, coverage=coverage)))
                        if status != "range_unavailable":
                            evidence("rejected", name, [shard], part, status=status, error=error, staging=staging)
                        continue
                    clean, quality = validate_minute_shard(
                        part, anchors[shard["code"]], shard["code"], shard["start"], shard["end"], source=origin
                    )
                except (ValueError, KeyError) as exc:
                    rejected_path = evidence(
                        "rejected", name, [shard], part, status="quality_failed", error=str(exc), staging=staging
                    )
                    proof = evidence_proof(rejected_path)
                    outcomes.append((shard, None, dict(status="quality_failed", error=str(exc), evidence=proof)))
                else:
                    quality["staging"] = staging
                    outcomes.append((shard, clean, quality))
            return outcomes, time.monotonic() - begin

        running = {}
        interrupted = None

        def provider_origin(name):
            return source_id(getattr(self.providers[name], "quality_source", source_id(name)))

        def allowed_provider(name, shard):
            previous = source_conflicts.get(shard["key"])
            return previous is None or bool(previous.get("recovery")) or provider_origin(name) in previous["sources"]

        def may_claim(name, shard):
            if name in shard["tried"] or not allowed_provider(name, shard):
                return False
            # Prefer one documented native series. Other providers may fill a
            # whole rejected/unavailable day, never race healthy primary data
            # or splice fields/bars into a primary day. A persisted primary
            # outage permits fallback immediately without clearing its circuit.
            return name in primary_names or not any(
                p not in shard["tried"] and states[p].get("cooldown_until", 0) <= time.time()
                for p in primary_names if allowed_provider(p, shard)
            )
        with (
            ExitStack() as cleanup,
            ThreadPoolExecutor(max_workers=max(1, len(states)), thread_name_prefix="minute-supplier") as pool,
        ):
            for provider in self.providers.values():
                if callable(getattr(provider, "set_checkpoint", None)):
                    provider.set_checkpoint(checkpoint)
                if callable(getattr(provider, "close", None)):
                    cleanup.callback(provider.close)
            while pending or running:
                try:
                    checkpoint()
                except BaseException as exc:
                    interrupted = exc
                    pending.clear()
                if interrupted is None:
                    for name, row in states.items():
                        if row["active_shard"] or row.get("cooldown_until", 0) > time.time():
                            continue
                        first = next((s for days in pending.values() for s in days if may_claim(name, s)), None)
                        if first is None:
                            continue
                        # Group transport requests, not acceptance: a nine-day
                        # response with one bad day retains eight good days.
                        batch = sorted(
                            (
                                s
                                for s in pending[first["code"]]
                                if s["code"] == first["code"]
                                and may_claim(name, s)
                                and 0 <= (s["start"] - first["start"]).days <= 30
                            ),
                            key=lambda s: s["start"],
                        )
                        for shard in batch:
                            pending[first["code"]].remove(shard)
                            shard["tried"].add(name)
                        if not pending[first["code"]]:
                            pending.pop(first["code"])
                        row["active_shard"] = f"{first['code']}_{batch[0]['start']}_{batch[-1]['end']}"
                        running[pool.submit(fetch, name, batch)] = (name, batch)
                    notify()
                if not running:
                    for days in pending.values():
                        for shard in days:
                            record_failure(shard)
                    pending.clear()
                    flush_gaps()
                    break
                completed, _ = wait(running, timeout=0.5, return_when=FIRST_COMPLETED)
                for future in completed:
                    name, batch = running.pop(future)
                    row = states[name]
                    row["active_shard"] = None
                    try:
                        outcomes, _ = future.result()
                    except CancelledError as exc:
                        interrupted = exc
                        pending.clear()
                    except Exception as exc:
                        row["last_error"] = str(exc)[:350]
                        row["last_outcome"] = "provider_error"
                        row["errors"] += 1
                        if not isinstance(exc, ValueError):
                            row["consecutive_errors"] = row.get("consecutive_errors", 0) + 1
                            if row["consecutive_errors"] >= 2 or isinstance(exc, QuotaExceededError):
                                row["cooldown_until"] = time.time() + self.cooldown
                            if getattr(exc, "retry_after_seconds", 0):
                                row["cooldown_until"] = time.time() + max(self.cooldown, exc.retry_after_seconds)
                        for shard in batch:
                            shard["attempts"].append(
                                dict(source=name, status="provider_error", error=f"{type(exc).__name__}: {exc}")
                            )
                            if interrupted is None:
                                fallback(shard)
                    else:
                        row.update(consecutive_errors=0, cooldown_until=0)
                        for shard, frame, quality in outcomes:
                            if frame is None:
                                row["errors"] += int(quality["status"] != "range_unavailable")
                                row["last_error"], row["last_outcome"] = quality["error"][:350], quality["status"]
                                counter = {
                                    "quality_failed": "quality_rejections",
                                    "empty_response": "empty_responses",
                                    "range_unavailable": "range_unavailable",
                                }[quality["status"]]
                                row[counter] += 1
                                shard["attempts"].append(dict(quality, source=name))
                                if interrupted is None:
                                    fallback(shard)
                                continue
                            fresh_candidate = shard["key"] not in crosscheck_candidates
                            crosscheck_candidates.add(shard["key"])
                            prior_failure = source_conflicts.get(shard["key"])
                            legacy_recovery = prior_failure is not None and bool(prior_failure.get("recovery"))
                            previous_conflict = None if legacy_recovery else prior_failure
                            resolved_conflict = False
                            if (
                                (previous_conflict is not None or (
                                    self.crosscheck_every and fresh_candidate
                                    and len(crosscheck_candidates) % self.crosscheck_every == 0))
                                and interrupted is None
                            ):
                                alternate = next(
                                    (
                                        n
                                        for n, r in states.items()
                                        if n != name
                                        and not r["active_shard"]
                                        and r.get("cooldown_until", 0) <= time.time()
                                        and (previous_conflict is None or (
                                            len(previous_conflict["sources"]) == 2
                                            and {quality["source"], provider_origin(n)}
                                            == set(previous_conflict["sources"])))
                                    ),
                                    None,
                                )
                                if alternate:
                                    other = None
                                    try:
                                        crosscheck_attempts += 1
                                        checks, _ = fetch(alternate, [shard])
                                        _, other, other_quality = checks[0]
                                        if other is None:
                                            quality["crosscheck_unavailable"] = dict(source=alternate, **other_quality)
                                            alternate_state = states[alternate]
                                            status = other_quality["status"]
                                            alternate_state["errors"] += int(status != "range_unavailable")
                                            alternate_state["last_error"] = other_quality["error"][:350]
                                            alternate_state["last_outcome"] = status
                                            alternate_state[{
                                                "quality_failed": "quality_rejections",
                                                "empty_response": "empty_responses",
                                                "range_unavailable": "range_unavailable",
                                            }[status]] += 1
                                        else:
                                            try:
                                                compare_minute_shards(frame, other)
                                            except ValueError as exc:
                                                raise _SourceComparisonError(str(exc)) from exc
                                            quality["crosschecked_with"] = alternate
                                            crosschecked += 1
                                            if previous_conflict is not None:
                                                quality["resolved_source_conflict"] = dict(
                                                    version=1, code=shard["code"], date=str(shard["start"]),
                                                    anchor_signature=shard["signature"],
                                                    quality_version=QUALITY_VERSION,
                                                    previous_evidence=previous_conflict["evidence"],
                                                    sources=[
                                                        dict(source=provider, quality_source=receipt["source"],
                                                             **evidence_proof(receipt["staging"]))
                                                        for provider, receipt in ((name, quality),
                                                                                  (alternate, other_quality))
                                                    ],
                                                )
                                                resolved_conflict = True
                                    except CancelledError as exc:
                                        interrupted = exc
                                        pending.clear()
                                        break
                                    except _SourceComparisonError as exc:
                                        crosscheck_conflicts += 1
                                        failure = dict(
                                            code=shard["code"],
                                            start=str(shard["start"]),
                                            end=str(shard["end"]),
                                            status="source_conflict",
                                            error=str(exc),
                                        )
                                        if other is not None:
                                            # Bind the observations used in this comparison, not a later
                                            # same-day response. A staging file may contain multiple days;
                                            # its full content hash and this exact day scope are distinct.
                                            failure["evidence"] = dict(
                                                kind="source_comparison",
                                                version=1,
                                                code=shard["code"],
                                                start=str(shard["start"]),
                                                end=str(shard["end"]),
                                                quality_version=QUALITY_VERSION,
                                                anchor_signature=shard["signature"],
                                                error=str(exc),
                                                sources=[
                                                    dict(source=provider, quality_source=receipt["source"],
                                                         **evidence_proof(receipt["staging"]))
                                                    for provider, receipt in (
                                                        (name, quality), (alternate, other_quality)
                                                    )
                                                ],
                                            )
                                            legacy_correction = (
                                                evidence_proof(shard["legacy_rejection_record"]) if legacy_recovery
                                                else (previous_conflict or {}).get("evidence", {}).get(
                                                    "legacy_correction")
                                            )
                                            if legacy_correction:
                                                failure["evidence"]["legacy_correction"] = legacy_correction
                                        failed[shard["key"]] = failure
                                        gap(shard, "source_conflict", str(exc), name, failure.get("evidence"))
                                        if failure.get("evidence", {}).get("legacy_correction"):
                                            # The corrected legacy sidecar remains original evidence.
                                            # A new real pair is bound in the active ledger and its
                                            # own immutable comparison record instead.
                                            evidence("conflicts", name, [shard], **failure)
                                        else:
                                            atomic_json(self.cache / (shard["key"] + ".conflict.json"), failure)
                                        continue
                                    except Exception as exc:
                                        quality["crosscheck_unavailable"] = f"{alternate}: {type(exc).__name__}"
                                        states[alternate].update(
                                            last_error=str(exc)[:350], cooldown_until=time.time() + self.cooldown
                                        )
                            if previous_conflict is not None and not resolved_conflict:
                                retain_source_conflict(shard)
                                continue
                            if legacy_recovery:
                                if not legacy_rejection_unchanged(prior_failure):
                                    retain_source_conflict(shard)
                                    continue
                                quality["legacy_source_conflict_resolution"] = dict(
                                    version=1, code=shard["code"], date=str(shard["start"]),
                                    quality_version=QUALITY_VERSION, anchor_signature=shard["signature"],
                                    correction=evidence_proof(shard["legacy_rejection_record"]),
                                    candidate=dict(source=name, quality_source=quality["source"],
                                                   **evidence_proof(quality["staging"])),
                                    cross_source_agreement=bool(quality.get("crosschecked_with")),
                                )
                            row["last_outcome"] = "accepted"
                            saved(shard, frame, quality)
                            if legacy_recovery:
                                resolution = quality["legacy_source_conflict_resolution"]
                                candidate = by_key[shard["key"]]
                                confirmation = dict(prior_failure)
                                confirmation["_candidate_path"] = str(candidate)
                                confirmation["_candidate_digests"] = {
                                    str(candidate): hashlib.sha256(candidate.read_bytes()).hexdigest(),
                                    str(candidate.with_suffix(".json")): hashlib.sha256(
                                        candidate.with_suffix(".json").read_bytes()).hexdigest(),
                                    resolution["correction"]["record"]: resolution["correction"]["sha256"],
                                    resolution["candidate"]["record"]: resolution["candidate"]["sha256"],
                                    resolution["candidate"]["raw"]: resolution["candidate"]["raw_sha256"],
                                }
                                result.legacy_recoveries.append(confirmation)
                            row["completed_shards"] += 1
                            row["rows"] += len(frame)
                    flush_gaps()
                    persist_health()
                    notify()
        if interrupted is not None:
            notify()
            raise interrupted
        result.paths = [by_key[k] for k in sorted(by_key)]
        result.failures = list(failed.values())
        notify()
        persist_health()
        atomic_json(
            self.cache / "latest.json", dict(self.metrics, failures=result.failures[:100], finished_at=time.time())
        )
        return result


def production_minute_sources(root):
    from traderharness.data.minute_archive import ArchiveMinuteSource
    from traderharness.data.minute_sources import (
        BaostockShardSource,
        EastmoneyShardSource,
        SinaShardSource,
        TdxShardSource,
    )
    from traderharness.data.zzshare_minute import ZzshareMinuteSource

    return {
        "新浪": SinaShardSource(),
        "自在量化分钟": ZzshareMinuteSource(root),
        "BaoStock": BaostockShardSource(),
        "东方财富": EastmoneyShardSource(root),
        "通达信": TdxShardSource(),
        "公开分钟归档": ArchiveMinuteSource(root),
    }
