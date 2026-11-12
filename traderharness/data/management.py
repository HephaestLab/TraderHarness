"""Durable, independently running data jobs shared by the UI and Codex Skill."""

from __future__ import annotations

import argparse
import json
import os
import re
import socket
import subprocess
import sys
import time
import uuid
from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from traderharness.core.checkpoint import atomic_write, read_state_text
from traderharness.core.lease import FileLease
from traderharness.data import catalog
from traderharness.data.errors import CancelledError
from traderharness.data.updater import DataUpdater

ACTIVE = {"queued", "running"}
TERMINAL = {"completed", "partial", "failed", "cancelled", "interrupted"}


@contextmanager
def lease(path):
    owner = FileLease(path)
    owner.acquire()
    try:
        yield
    finally:
        owner.release()


def read(path, default=None):
    try:
        return json.loads(read_state_text(path))
    except FileNotFoundError:
        return default


def write(path, value):
    atomic_write(path, json.dumps(value, ensure_ascii=False, indent=2, default=str, allow_nan=False).encode("utf-8"))


def production_updater(root):
    from traderharness.data.benchmark_sources import Csi300Provider
    from traderharness.data.daily_pipeline import DailyPipeline
    from traderharness.data.eastmoney_disclosures import CascadingAnnouncementsProvider
    from traderharness.data.eastmoney_dividends import EastmoneyDividendsProvider
    from traderharness.data.eastmoney_fundamentals import EastmoneyFundamentalsProvider
    from traderharness.data.minute_pipeline import MinutePipeline
    from traderharness.data.update_providers import (
        BaostockFundamentalsProvider,
        ClsNewsProvider,
    )
    from traderharness.data.valuation_source import CostAwareValuationProvider

    updater = DataUpdater(
        root,
        daily_provider=DailyPipeline(root),
        min5_provider=MinutePipeline(root),
        valuation_provider=CostAwareValuationProvider(root),
        fundamentals_provider=BaostockFundamentalsProvider(max_attempts=1, request_interval=0, stall_timeout=90),
        fundamentals_summary_provider=EastmoneyFundamentalsProvider(),
        dividends_provider=EastmoneyDividendsProvider(),
        announcements_provider=CascadingAnnouncementsProvider(),
        news_provider=ClsNewsProvider(),
        benchmark_provider=Csi300Provider(root),
    )
    from traderharness.data.business_collector import BusinessSnapshotProvider

    updater.providers["business_snapshot"] = BusinessSnapshotProvider()
    return updater


class DataManagement:
    def __init__(self, root, *, launch=True):
        self.root = Path(root).resolve()
        self.jobs = self.root / ".management" / "jobs"
        self.launch = launch

    def inventory(self):
        return catalog.inventory(self.root)

    def check(self, datasets, start_date, end_date, codes=None):
        return catalog.check(self.root, datasets, start_date, end_date, codes)

    def plan_latest(self, datasets=None, codes=None):
        from traderharness.data.latest import plan_latest

        return plan_latest(self, datasets, codes)

    def plan(self, datasets, start_date, end_date, codes=None):
        selected, start, end, codes = catalog.validate_request(datasets, start_date, end_date, codes, pull=True)
        warnings = ["补齐后仍需检查覆盖；旧回测和已经载入内存的交易阶段不会被改写。"]
        if "5min" in selected:
            warnings.append("分钟行情以所选区间有日线成交的证券为范围，先处理日线再处理分钟。")
            warnings.append(
                "分钟分片经价格、量额与日线核对后保存；健康供应商并行分担，"
                "BaoStock 单连接且每日本地预算 45000 次。停止后可复用已保存分片。"
            )
        if "business_snapshot" in selected:
            warnings.append("主营采集为当前快照，日期输入不改变其公开时间，不能补成历史披露。")
        if not codes and any(
            x in selected for x in ["daily", "5min", "valuation", "fundamentals", "dividends", "business_snapshot"]
        ):
            warnings.append("全市场日线按日查询动态证券名录；分钟和披露按本地证券及实际成交范围补齐。")
        return {
            "datasets": selected,
            "start_date": str(start),
            "end_date": str(end),
            "codes": codes,
            "scope": f"指定 {len(codes)} 只证券" if codes else "本地证券名录 / 数据源全量",
            "warnings": warnings,
            "check": self.check(selected, str(start), str(end), codes),
        }

    def _path(self, job_id):
        if not isinstance(job_id, str) or not re.fullmatch("[0-9a-f]{32}", job_id):
            raise ValueError("任务编号无效")
        return self.jobs / f"{job_id}.json"

    def get(self, job_id):
        path = self._path(job_id)
        job = read(path)
        if job is None:
            raise FileNotFoundError("找不到补数任务")
        if job["status"] in ACTIVE and time.time() - job["updated_at"] > 30:
            try:
                with lease(path.with_suffix(".lock")):
                    # Re-read under the ownership lease: a worker may have just finished.
                    job = read(path)
                    if job["status"] in ACTIVE:
                        job.update(
                            status="interrupted",
                            error="补数进程已退出，已保存的合并结果保留，可重试未完成的数据。",
                            updated_at=time.time(),
                        )
                        write(path, job)
            except RuntimeError:
                pass
        job["cancel_requested"] = path.with_suffix(".cancel").exists()
        return job

    def list(self):
        files = sorted(self.jobs.glob("*.json"), key=lambda p: p.stat().st_mtime_ns, reverse=True)[:50]
        return [self.get(path.stem) for path in files]

    def create(self, datasets, start_date, end_date, codes=None, request_id=None, ranges=None, *, resume_origin=None,
               purpose=None):
        selected, start, end, codes = catalog.validate_request(datasets, start_date, end_date, codes, pull=True)
        if purpose not in {None, 'paper_preparation'}:
            raise ValueError('数据任务用途无效')
        if purpose == 'paper_preparation' and not set(selected).issubset({'daily', 'benchmark'}):
            raise ValueError('模拟盘开盘准备仅允许日线和基准')
        if request_id is not None and (
            not isinstance(request_id, str) or not re.fullmatch("[a-zA-Z0-9_-]{1,80}", request_id)
        ):
            raise ValueError("request_id 格式无效")
        spec = {"datasets": selected, "start_date": str(start), "end_date": str(end), "codes": codes}
        if purpose is not None:
            spec['purpose'] = purpose
        if resume_origin is not None:
            self._path(resume_origin)  # Validate before using it as a cache namespace.
            spec["resume_origin"] = resume_origin
        if ranges is not None:
            if not isinstance(ranges, dict) or set(ranges) != set(selected):
                raise ValueError("每类数据必须有且只有一个对应区间")
            for name, bounds in ranges.items():
                if not isinstance(bounds, dict) or set(bounds) != {"start_date", "end_date"}:
                    raise ValueError("数据区间字段无效")
                _, first, last, _ = catalog.validate_request([name], **bounds, codes=codes, pull=True)
                if first < start or last > end:
                    raise ValueError("数据区间超出任务范围")
            spec["ranges"] = ranges
        with lease(self.root / ".management" / "control.lock"):
            existing = self.list()
            for item in existing:
                if request_id and item.get("request_id") == request_id:
                    if any(item.get(k) != v for k, v in spec.items()) or item.get("ranges") != ranges:
                        raise ValueError("request_id 已被用于不同的拉取范围")
                    return item
            active = [item for item in existing if item['status'] in ACTIVE]
            if purpose == 'paper_preparation':
                blocked = any(item.get('purpose') == 'paper_preparation' for item in active)
            else:
                # Disjoint datasets may acquire concurrently. Provider budgets
                # remain cross-process and every commit holds the same lease.
                blocked = (sum(item.get('purpose') != 'paper_preparation' for item in active) >= 4
                           or any(set(selected).intersection(item['datasets']) for item in active))
            if blocked:
                raise RuntimeError("同类数据已有补数任务正在执行，或已达到 4 个并行任务上限；"
                                   "请等待完成或停止后再创建。")
            job = {
                "id": uuid.uuid4().hex,
                **spec,
                "request_id": request_id,
                "status": "queued",
                "created_at": time.time(),
                "updated_at": time.time(),
                "results": {},
                "current_dataset": None,
                "phase": "queued",
            }
            write(self._path(job["id"]), job)
            if self.launch:
                try:
                    self._launch(job["id"])
                except OSError as exc:
                    job.update(status="failed", error=str(exc), updated_at=time.time())
                    write(self._path(job["id"]), job)
                    raise
            return job

    def _launch(self, job_id):
        flags = (subprocess.CREATE_BREAKAWAY_FROM_JOB | subprocess.CREATE_NO_WINDOW) if os.name == "nt" else 0
        env = dict(os.environ, PYTHONHASHSEED="0", PYTHONIOENCODING="utf-8")
        root = str(Path(__file__).resolve().parents[2])
        env["PYTHONPATH"] = root + os.pathsep + env.get("PYTHONPATH", "")
        with self._path(job_id).with_suffix(".log").open("ab") as log:
            subprocess.Popen(
                [sys.executable, "-m", "traderharness.data.management", "--root", str(self.root), "--job", job_id],
                cwd=root,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=log,
                creationflags=flags,
                start_new_session=os.name != "nt",
                close_fds=True,
            )

    def cancel(self, job_id):
        job = self.get(job_id)
        if job["status"] in ACTIVE:
            self._path(job_id).with_suffix(".cancel").touch()
        return self.get(job_id)

    def retry(self, job_id):
        old = self.get(job_id)
        if old["status"] not in TERMINAL:
            raise ValueError("请等待当前任务停止后重试")
        selected = [x for x in old["datasets"] if old["results"].get(x, {}).get("status") != "completed"]
        if not selected:
            raise ValueError("没有需要重试的数据；如需重新拉取，请新建任务")
        ranges = {name: old["ranges"][name] for name in selected} if old.get("ranges") else None
        return self.create(
            selected, old["start_date"], old["end_date"], old["codes"], ranges=ranges,
            resume_origin=old.get("resume_origin", old["id"]),
            purpose=old.get('purpose'),
        )

    def run(self, job_id, *, providers=None):
        path = self._path(job_id)
        with lease(path.with_suffix(".lock")):
            job = read(path)
            if not job or job["status"] not in ACTIVE:
                return

            def progress(**values):
                job.update(**values, updated_at=time.time())
                write(path, job)

            def checkpoint():
                if path.with_suffix(".cancel").exists():
                    raise CancelledError()

            try:
                checkpoint()
                progress(status="running", pid=os.getpid())
                updater = production_updater(self.root) if providers is None else DataUpdater(self.root)
                if providers is not None:
                    updater.providers.update(providers)
                from traderharness.data.parallel import run_sources

                # Each actual merge takes the cross-process canonical lease.
                # Remote acquisition must not reserve it for hours.
                order = run_sources(self, updater, job, path, checkpoint, progress)
                done = sum(x["status"] == "completed" for x in job["results"].values())
                has_data = any(x.get("committed_rows", x.get("rows_received", 0)) > 0
                               or x.get("canonical_reused_rows", 0) > 0 for x in job["results"].values())
                progress(
                    status="completed" if done == len(order) else "partial" if done or has_data else "failed",
                    phase="done",
                    current_dataset=None,
                )
            except CancelledError:
                progress(status="cancelled", phase="stopped")
            except Exception as exc:
                progress(status="failed", error=str(exc), phase="stopped")

    def _update_one(self, updater, name, job, checkpoint, progress, *, merge_lock=None, lanes=None):
        bounds = job.get("ranges", {}).get(name, job)
        incremental_added, incremental_received = 0, 0

        def commit_batch(frame, batch_codes):
            nonlocal incremental_added, incremental_received
            if frame.empty:
                return
            self._validate_delta(name, frame, batch_codes, start, end, root=self.root)
            progress(phase="waiting_write")
            with merge_lock if merge_lock else nullcontext():
                checkpoint()
                progress(phase="merging")
                if name == "business_snapshot":
                    from traderharness.data.writers import TableWriter

                    writer = TableWriter(self.root / catalog.SOURCES[name][1],
                                         ["stock_code", "report_date", "segment_type", "segment_name", "pub_date"])
                else:
                    writer = updater._writer(name)
                merged = writer.merge(frame)
                metadata_path = self.root / "metadata.json"
                metadata = read(metadata_path, {})
                metadata.setdefault("watermarks", {}).pop(name, None)
                metadata["last_managed_update"] = datetime.now(timezone.utc).isoformat()
                write(metadata_path, metadata)
                incremental_added += merged.rows_added
                incremental_received += len(frame)
            progress(phase="fetching", committed_rows=incremental_received,
                     committed_rows_added=incremental_added)
        start, end = catalog.validate_request(job["datasets"], bounds["start_date"], bounds["end_date"], job["codes"])[
            1:3
        ]
        codes = job["codes"]
        bulk_dividends = name == "dividends" and getattr(
            updater.providers.get(name), "supports_bulk_disclosures", False
        )
        if (name in {"daily", "valuation", "fundamentals", "dividends", "5min", "business_snapshot"}
                and not bulk_dividends):
            if not codes:
                if (self.root / "daily.parquet").is_file():
                    if name == "valuation":
                        import duckdb

                        # Historical retired/future names must not force empty
                        # valuation batches for a recent market snapshot.
                        with duckdb.connect(config={"memory_limit": "256MB", "threads": 2}) as con:
                            codes = [row[0] for row in con.execute(
                                "SELECT DISTINCT stock_code FROM read_parquet(?) "
                                "WHERE CAST(date AS DATE) BETWEEN ? AND ? ORDER BY stock_code",
                                [str(self.root / "daily.parquet"), start, end],
                            ).fetchall()]
                    else:
                        codes = (updater._stock_codes_with_trades(start, end)
                                 if name == "5min" else updater._stock_codes())
                else:
                    from traderharness.data.stock_registry_loader import get_stock_registry

                    codes = sorted(get_stock_registry())
            if name == "daily":
                from traderharness.data.daily_pipeline import DailyPipeline

                if isinstance(updater.providers[name], DailyPipeline):
                    return self._update_daily(updater, job, codes, start, end, checkpoint, progress, merge_lock)
            if name == "5min":
                daily = self.check(["daily"], str(start), str(end), job["codes"])["checks"][0]
                if not daily["ready"]:
                    raise ValueError("五分钟补数需要先补齐所选区间日线，再确定实际交易证券。")
                from traderharness.data.minute_pipeline import MinutePipeline

                if isinstance(updater.providers[name], MinutePipeline):
                    return self._update_minutes(updater, job, codes, start, end, checkpoint, progress, merge_lock)
        if name == "fundamentals_summary" or bulk_dividends:
            provider = updater.providers[name]
            if not getattr(provider, "supports_bulk_disclosures", False):
                raise ValueError("披露数据需要支持完整分页的批量提供器")
            delta = provider.fetch(
                codes, start, end, checkpoint_root=self.root,
                resume_key=job.get("resume_origin", job["id"]), checkpoint=checkpoint, progress=progress,
            )
            receipt = delta.attrs.get("query_receipt", {})
            scope = "current_implemented_dividend_index" if bulk_dividends else "current_financial_summary_index"
            if not (receipt.get("version") == 1 and receipt.get("complete") is True
                    and receipt.get("dataset") == name
                    and receipt.get("source_scope") == scope
                    and receipt.get("start_date") == str(start) and receipt.get("end_date") == str(end)):
                raise ValueError("披露数据缺少完整批量查询凭据，未写入；请重试继续未完成页面。")
        elif name == "business_snapshot":
            from traderharness.data.business_collector import BusinessSnapshotProvider

            provider = updater.providers.get(name) or BusinessSnapshotProvider()
            delta = provider.fetch(codes, start, end, checkpoint_root=self.root,
                                   resume_key=job.get("resume_origin", job["id"]),
                                   checkpoint=checkpoint, progress=progress, on_batch=commit_batch)
        elif name in {"daily", "valuation", "fundamentals", "dividends", "5min"}:
            from traderharness.data.batch_checkpoints import collect_batches

            delta = collect_batches(
                self.root, name, job, updater.providers[name], codes, start, end,
                checkpoint=checkpoint, progress=progress,
                validate=lambda frame, batch: self._validate_delta(name, frame, batch, start, end, root=self.root),
                on_batch=commit_batch if name == "fundamentals" else None,
            )
            if name in {"fundamentals", "dividends"} and getattr(
                updater.providers[name], "supports_query_checkpoints", False
            ):
                delta.attrs.setdefault("query_receipt", dict(
                    complete=True, source="baostock", source_scope="selected_securities_report_periods",
                    start_date=str(start), end_date=str(end), securities_queried=len(codes),
                    report_year_start=start.year - 1, report_year_end=end.year,
                ))
        else:
            provider = updater.providers[name]
            if name in {"news", "announcements"} and getattr(provider, "requires_collection_receipt", False):
                delta = provider.fetch(
                    start, end, checkpoint_root=self.root, resume_key=job.get("resume_origin", job["id"]),
                    checkpoint=checkpoint, progress=progress,
                )
                receipt = delta.attrs.get("collection_receipt", {})
                from traderharness.data.disclosure_checkpoints import complete_disclosure_scope

                complete_scope = complete_disclosure_scope(self.root, receipt, delta)
                partial = receipt.get('complete') is False and receipt.get('source_scope') == 'validated_pages'
                if partial:
                    from traderharness.data.disclosure_checkpoints import validate_disclosure_partial

                    validate_disclosure_partial(self.root, receipt, delta)
                if not (receipt.get("version") == 1 and receipt.get("dataset") == name
                        and (partial or (receipt.get("complete") is True
                             and (complete_scope or receipt.get("source_scope") == "nominal_date_window")))
                        and receipt.get("start_date") == str(start) and receipt.get("end_date") == str(end)):
                    raise ValueError("披露数据缺少完整采集凭据，未写入；请重试继续未完成页面。")
            else:
                delta = provider.fetch(start, end)
        checkpoint()
        if delta.empty:
            if name in catalog.PERIODIC and catalog.TradingCalendar(strict=True).get_trading_days(start, end):
                raise ValueError("数据源返回零条行情，未写入，也未标记补齐。请检查上游可用性与日期。")
            receipt = delta.attrs.get("collection_receipt")
            query_receipt = delta.attrs.get("query_receipt")
            if receipt and receipt.get('complete') is True:
                from traderharness.data.disclosure_checkpoints import commit_disclosure_receipt

                commit_disclosure_receipt(self.root, job["id"], receipt)
            report = self.check([name], str(start), str(end), job["codes"])["checks"][0]
            status = "completed" if query_receipt or report["ready"] is not False else "incomplete"
            detail = "数据源返回零条，原文件保留；不代表区间已完整。"
            if query_receipt:
                detail = "已完成所选证券和报表周期查询，返回零条；不证明全部披露已齐全。"
                if query_receipt.get("limitation"):
                    detail += query_receipt["limitation"]
            if receipt:
                from traderharness.data.disclosure_checkpoints import complete_disclosure_scope

                status = "completed" if complete_disclosure_scope(self.root, receipt) else "incomplete"
                detail = receipt.get("limitation") or receipt.get("scope_detail") or (
                    "已完整查询该来源的所选区间，返回零条披露；原文件保留。")
            return self._apply_query_quality({
                "status": status,
                "rows_added": 0,
                "rows_received": 0,
                "detail": detail,
                "check": report,
                **({"collection_receipt": receipt} if receipt else {}),
                **({"query_receipt": query_receipt} if query_receipt else {}),
            }, query_receipt)
        self._validate_delta(name, delta, codes, start, end, root=self.root)
        progress(phase="waiting_write")
        with merge_lock if merge_lock else nullcontext():
            checkpoint()
            outcome = self._apply_query_quality(
                self._commit(updater, name, job, start, end, delta, progress), delta.attrs.get("query_receipt")
            )
            outcome["rows_added"] += incremental_added
            if incremental_received:
                outcome["incrementally_committed_rows"] = incremental_received
            return outcome

    @staticmethod
    def _apply_query_quality(outcome, receipt):
        if receipt:
            outcome["acquisition_complete"] = receipt.get("complete") is True
            if receipt.get("field_quality"):
                outcome["field_quality"] = receipt["field_quality"]
                outcome["data_complete"] = (receipt.get("complete") is True
                                            and receipt["field_quality"].get("complete") is True)
        rejected = (receipt or {}).get("rejected_records", [])
        if rejected or (receipt or {}).get("quality_complete") is False:
            outcome.update(status="incomplete", failed_shards=len(rejected), missing_shards=[
                dict(code=row.get("stock_code"), start=row.get("ex_date"), error=row.get("reason"))
                for row in rejected[:30]
            ])
            outcome["check"].update(ready=False, coverage="gaps")
            outcome["detail"] += f" {len(rejected)} 条记录未通过口径或公开时间核验，仍需处理。"
        return outcome

    @staticmethod
    def _validate_delta(name, delta, codes, start, end, *, root=None):
        if delta.empty:
            if name in catalog.PERIODIC and catalog.TradingCalendar(strict=True).get_trading_days(start, end):
                raise ValueError("数据源返回零条行情，未标记完成。")
            return
        column = catalog.SOURCES[name][2]
        if column not in delta.columns:
            raise ValueError(f"上游返回缺少必要字段 {column}")
        if name != "business_snapshot":
            dates = pd.to_datetime(delta[column], errors="coerce").dt.date
            in_range = dates.between(start, end)
            if name == "dividends" and "ex_date" in delta:
                in_range |= pd.to_datetime(delta["ex_date"], errors="coerce").dt.date.between(start, end)
            if dates.isna().any() or not in_range.all():
                raise ValueError("上游返回超出所选时间范围或无效日期，已拒绝写入。")
        if name in {
            "daily", "valuation", "fundamentals", "fundamentals_summary", "dividends", "5min", "business_snapshot",
        }:
            valid_codes = "stock_code" in delta and (
                delta["stock_code"].astype(str).str.fullmatch(r"[036]\d{5}").all()
                if name in {"fundamentals_summary", "dividends"} and not codes else
                "stock_code" in delta and delta["stock_code"].isin(codes).all()
            )
            if not valid_codes:
                raise ValueError("上游返回缺少证券代码或包含所选范围外证券，已拒绝写入。")
        if name == "valuation":
            from traderharness.data.valuation_quality import validate_valuation_delta

            validate_valuation_delta(delta, root=root)
        if name in catalog.PRICE_SOURCES:
            for field in ["open", "high", "low", "close"]:
                if field not in delta:
                    raise ValueError(f"上游返回缺少必要字段 {field}")
                values = pd.to_numeric(delta[field], errors="coerce")
                if not (np.isfinite(values) & (values > 0)).all():
                    raise ValueError(f"上游返回无效价格 {field}，已拒绝写入。")

    def _commit(self, updater, name, job, start, end, delta, progress):
        progress(phase="merging")
        if name == "business_snapshot":
            from traderharness.data.writers import TableWriter

            writer = TableWriter(
                self.root / catalog.SOURCES[name][1],
                ["stock_code", "report_date", "segment_type", "segment_name", "pub_date"],
            )
        else:
            writer = updater._writer(name)
        if name in {"daily", "valuation"}:
            import tempfile

            from traderharness.data.writers import DailyWriter

            # The interval delta is small; canonical daily history is not.
            # Reuse the bounded writer already used by historical repair.
            # Valuation shares the exact stock_code/date keys and may be just
            # as large; provider validation remains dataset-specific above.
            with tempfile.TemporaryDirectory(prefix=f".{name}-input-", dir=self.root) as temporary:
                incoming = Path(temporary) / "incoming.parquet"
                delta.to_parquet(incoming, index=False, compression="zstd")
                merged = DailyWriter(writer.path).merge_files([incoming])
        elif name == "announcements":
            merged = writer.merge(delta, isolate_conflicts=True)
        else:
            merged = writer.merge(delta)
        # Publish the successful canonical replacement before any later proof
        # reads can fail, so exception recovery retains the real committed work.
        if name == "announcements" and merged.rows_added:
            progress(committed_rows=merged.rows_added, committed_rows_added=merged.rows_added)
        receipt = delta.attrs.get("collection_receipt")
        identity_conflicts = 0
        if name == "announcements":
            from traderharness.data.announcement_writer import announcement_conflict_report

            identity_conflicts = announcement_conflict_report(self.root, start, end)["unresolved_identity_conflicts"]
        if name in {"news", "announcements"} and receipt and receipt.get('complete') is True and not identity_conflicts:
            from traderharness.data.disclosure_checkpoints import commit_disclosure_receipt

            commit_disclosure_receipt(self.root, job["id"], receipt)
        # Remove stale cached watermarks so existing readers derive the new
        # bounds from the canonical files, without inventing full coverage.
        metadata_path = self.root / "metadata.json"
        metadata = read(metadata_path, {})
        metadata.setdefault("watermarks", {}).pop(name, None)
        metadata["last_managed_update"] = datetime.now(timezone.utc).isoformat()
        if name == "daily":
            from traderharness.data.daily_metadata import daily_metadata_summary

            metadata.setdefault("daily", {}).update(
                daily_metadata_summary(self.root), refreshed_at=metadata["last_managed_update"],
            )
        write(metadata_path, metadata)
        if name == "daily":
            from traderharness.data.daily_pipeline import DailyPipeline

            provider = updater.providers[name]
            if isinstance(provider, DailyPipeline):
                provider.confirm_committed(job["codes"] or updater._stock_codes(), start, end)
        progress(phase="checking")
        report = self.check([name], str(start), str(end), job["codes"])["checks"][0]
        from traderharness.data.disclosure_checkpoints import complete_disclosure_scope

        return {
            "status": "incomplete" if identity_conflicts or (
                receipt and not complete_disclosure_scope(self.root, receipt))
            else "completed" if report["ready"] is not False else "incomplete",
            "rows_received": len(delta),
            "rows_added": merged.rows_added,
            "rows_after": merged.rows_after,
            "check": report,
            "detail": (f"已保存无冲突公告；{identity_conflicts} 个公告身份仍隔离待核验，未发布完整覆盖凭据。")
            if identity_conflicts else ("已保存备用来源的真实披露；" + receipt["limitation"])
            if receipt and receipt.get("limitation") else
            ("已保存批量披露；" + delta.attrs["query_receipt"]["limitation"])
            if delta.attrs.get("query_receipt", {}).get("limitation") else
            receipt["scope_detail"] if receipt and receipt.get("scope_detail") else "已去重合并；覆盖结果见区间检查。",
            **({"collection_receipt": receipt} if receipt else {}),
            **({"query_receipt": delta.attrs["query_receipt"]} if delta.attrs.get("query_receipt") else {}),
            **({"write_report": writer.last_report} if hasattr(writer, "last_report") else {}),
        }

    def _update_price_windows(self, name, updater, job, codes, start, end, checkpoint, progress, merge_lock):
        """Bound memory and commit each historical window before continuing.

        Cancellation keeps earlier canonical commits and current source shards.
        Retry derives missing coverage from disk, never from a global max date.
        """
        from calendar import monthrange

        outcomes, windows = [], []
        cursor = start
        while cursor <= end:
            finish = min(end, cursor.replace(day=monthrange(cursor.year, cursor.month)[1]))
            windows.append((cursor, finish))
            cursor = finish + timedelta(days=1)
        total = len(windows)
        handler = self._update_daily if name == "daily" else self._update_minutes
        for cursor, finish in windows:
            checkpoint()

            def window_progress(**values):
                if name == "5min":
                    for field in ("committed_rows", "committed_rows_added", "rows_repaired",
                                  "repaired_days", "canonical_reused_rows"):
                        if field in values:
                            prior_field = "rows_added" if field == "committed_rows_added" else field
                            values[field] += sum(item.get(prior_field, 0) for item in outcomes)
                    if "repair_revisions" in values:
                        values["repair_revisions"] = [
                            revision for item in outcomes for revision in item.get("repair", {}).get("revisions", [])
                        ] + values["repair_revisions"]
                progress(**dict(values, completed_windows=sum(item["status"] == "completed" for item in outcomes),
                                processed_windows=len(outcomes), total_windows=total,
                                window_start=str(cursor), window_end=str(finish)))

            window_progress(phase="fetching")
            outcome = handler(updater, job, codes, cursor, finish, checkpoint, window_progress, merge_lock)
            outcomes.append(outcome)
            phase = ("window_committed" if outcome["status"] == "completed" else
                     "window_incomplete" if outcome.get("rows_added", 0) > 0 else "window_failed")
            window_progress(phase=phase)
        report = self.check([name], str(start), str(end), job["codes"])["checks"][0]
        failures = sum(item.get("failed_shards", 0) for item in outcomes)
        incomplete = any(item["status"] != "completed" for item in outcomes) or report["ready"] is False
        if incomplete:
            report.update(ready=False, coverage="gaps")
        minute_progress = ({field: sum(item.get(field, 0) for item in outcomes)
                            for field in ("committed_rows", "canonical_reused_rows", "rows_repaired", "repaired_days")}
                           if name == "5min" else {})
        failed = (name == "5min" and incomplete
                  and not minute_progress["committed_rows"] and not minute_progress["canonical_reused_rows"])
        return dict(
            status="failed" if failed else "incomplete" if incomplete else "completed", check=report,
            **minute_progress,
            rows_received=sum(item.get("rows_received", 0) for item in outcomes),
            rows_added=sum(item.get("rows_added", 0) for item in outcomes),
            failed_shards=failures,
            missing_shards=[gap for item in outcomes for gap in item.get("missing_shards", [])][:30],
            completed_windows=sum(item["status"] == "completed" for item in outcomes),
            processed_windows=len(outcomes), total_windows=total,
            window_results=[dict(start_date=str(windows[i][0]),
                                 end_date=str(windows[i][1]),
                                 status=item["status"], rows_added=item.get("rows_added", 0),
                                 failed_shards=item.get("failed_shards", 0)) for i, item in enumerate(outcomes)],
            detail=(f"已处理 {len(outcomes)} 个月份区间，其中 "
                    f"{sum(item['status'] == 'completed' for item in outcomes)} 个完整；"
                    f"{failures} 项缺口尚需处理。已保存数据可复用。"),
        )

    def _update_daily(self, updater, job, codes, start, end, checkpoint, progress, merge_lock):
        if (end - start).days > 30:
            repair = updater.providers["daily"].prefill_existing(
                codes if job["codes"] else [], start, end, checkpoint=checkpoint, progress=progress,
            )
            checkpoint()
            if repair.paths:
                progress(phase="repairing_daily", rows_repaired=0)
                with merge_lock if merge_lock else nullcontext():
                    checkpoint()
                    updater._writer("daily").merge_files(repair.paths, checkpoint=checkpoint)
                    metadata_path = self.root / "metadata.json"
                    metadata = read(metadata_path, {})
                    metadata.setdefault("watermarks", {}).pop("daily", None)
                    metadata["last_managed_update"] = datetime.now(timezone.utc).isoformat()
                    from traderharness.data.daily_metadata import daily_metadata_summary

                    metadata.setdefault("daily", {}).update(
                        daily_metadata_summary(self.root), refreshed_at=metadata["last_managed_update"],
                    )
                    write(metadata_path, metadata)
                progress(rows_repaired=repair.rows)
            # The archive only repairs known invalid observations. It cannot
            # establish historical membership or clear coverage/gap records.
            outcome = self._update_price_windows("daily", updater, job, codes, start, end,
                                                 checkpoint, progress, merge_lock)
            outcome["rows_repaired"] = repair.rows
            outcome["rows_received"] += repair.rows
            outcome["repair_unresolved_shards"] = len(repair.failures)
            if repair.rows:
                outcome["detail"] = f"已修复 {repair.rows} 条既有无效日线；" + outcome["detail"]
            return outcome
        result = updater.providers["daily"].collect(
            codes, start, end, checkpoint=checkpoint, progress=progress,
            universe_mode="selected" if job["codes"] else "all",
        )
        checkpoint()
        with merge_lock if merge_lock else nullcontext():
            checkpoint()
            if result.paths:
                delta = pd.concat([pd.read_parquet(path) for path in result.paths], ignore_index=True)
                outcome = self._commit(updater, "daily", job, start, end, delta, progress)
            else:
                report = self.check(["daily"], str(start), str(end), job["codes"])["checks"][0]
                outcome = dict(
                    status="completed" if report["ready"] else "incomplete", check=report, rows_received=0, rows_added=0
                )
            progress(merged_shards=len(result.paths))
        if result.failures:
            outcome.update(status="incomplete" if result.rows else "failed")
            outcome["check"].update(
                ready=False,
                coverage="gaps",
                detail=f"{len(result.failures)} 只证券仍有未确认的日线缺口，已保存其他成功数据。",
            )
        outcome.update(
            failed_shards=len(result.failures),
            missing_shards=result.failures[:30],
            detail=(
                f"已保存并核验日线；{len(result.failures)} 项缺口需重试或核验。"
                "完整日期复用批量缓存，剩余缺口按证券补齐。"
            ),
        )
        return outcome

    def _update_minutes(self, updater, job, codes, start, end, checkpoint, progress, merge_lock):
        if (end - start).days > 30:
            return self._update_price_windows("5min", updater, job, codes, start, end,
                                              checkpoint, progress, merge_lock)
        provider = updater.providers["5min"]
        progress(supplier="多源分片采集", active_supplier=None)
        result = provider.collect(codes, start, end, checkpoint=checkpoint, progress=progress)
        canonical_rows = result.canonical_rows
        progress(canonical_reused_rows=canonical_rows)
        checkpoint()
        if not result.paths:
            errors = "; ".join(x["error"] for x in result.failures[:3])
            report = self.check(["5min"], str(start), str(end), job["codes"])["checks"][0]
            return dict(
                status="completed" if not result.failures and report["ready"] else
                "incomplete" if canonical_rows else "failed",
                rows_received=result.rows, rows_added=0, committed_rows=0, canonical_reused_rows=canonical_rows,
                rows_repaired=0, repaired_days=0, failed_shards=len(result.failures),
                missing_shards=result.failures[:30], check=report,
                detail=f"未新增分钟分片，已保存断点保留。{errors}",
            )
        progress(phase="waiting_write")
        with merge_lock if merge_lock else nullcontext():
            checkpoint()
            progress(phase="merging")
            provider.confirm_anchors(result, codes, start, end)
            writer = updater._writer("5min")
            from traderharness.data.minute_repair import repair_invalid_days

            repairs = repair_invalid_days(self.root, writer, result.paths, checkpoint=checkpoint, progress=progress)
            repaired_paths = set(repairs["committed_input_paths"])
            remaining_paths = [p for p in result.paths if str(Path(p).resolve()) not in repaired_paths]
            with writer.prepared_files(remaining_paths, checkpoint=checkpoint, progress=progress) as prepared:
                progress(phase="merging")
                accepted, conflicts = writer.isolate_conflicts(prepared)
                result.paths = [*accepted, *(Path(p) for p in repaired_paths)]
                result.failures.extend(conflicts)
                # Count only accepted canonical observations, excluding repair
                # days that can also occur inside a partially repaired shard.
                with writer._connect(prepared.folder) as con:
                    con.read_parquet(str(prepared.path)).create_view("accepted")
                    exclude_repaired = ""
                    if repairs["revisions"]:
                        con.read_parquet([str(self.root / ".minute_revisions" / revision / "new.parquet")
                                          for revision in repairs["revisions"]]).create_view("repaired")
                        exclude_repaired = ("AND NOT EXISTS (SELECT 1 FROM repaired r "
                                            "WHERE r.stock_code=a.stock_code AND r.datetime=a.datetime)")
                    accepted_rows = con.execute(
                        "SELECT count(*) FROM (SELECT DISTINCT stock_code,datetime FROM accepted a "
                        f"WHERE volume>0 {exclude_repaired})").fetchone()[0]
                merged = writer.merge_files(prepared)
                committed_rows = accepted_rows + repairs["rows_repaired"]
                progress(committed_rows=committed_rows, committed_rows_added=merged.rows_added + repairs["rows_added"],
                         rows_repaired=repairs["rows_repaired"], repaired_days=repairs["repaired_days"],
                         repair_revisions=list(repairs["revisions"]))
                from traderharness.data.minute_gaps import clear_committed_minute_gaps

                provider.confirm_committed_legacy(result, accepted, checkpoint=checkpoint)
                clear_committed_minute_gaps(self.root, [prepared.path] if accepted else [])
            metadata_path = self.root / "metadata.json"
            metadata = read(metadata_path, {})
            metadata.setdefault("watermarks", {}).pop("5min", None)
            metadata["last_managed_update"] = datetime.now(timezone.utc).isoformat()
            write(metadata_path, metadata)
            progress(phase="checking", merged_shards=len(result.paths), failed_shards=len(result.failures))
            report = self.check(["5min"], str(start), str(end), job["codes"])["checks"][0]
        incomplete = bool(result.failures) or report["ready"] is False
        if result.failures:
            report.update(
                ready=False,
                coverage="gaps",
                detail=f"{len(result.failures)} 个分钟分片尚未通过质量校验，不能视为区间完整。",
            )
        return dict(
            status=("incomplete" if committed_rows or canonical_rows else "failed") if incomplete else "completed",
            rows_received=result.rows,
            committed_rows=committed_rows, canonical_reused_rows=canonical_rows,
            rows_repaired=repairs["rows_repaired"], repaired_days=repairs["repaired_days"],
            rows_added=merged.rows_added + repairs["rows_added"],
            rows_after=merged.rows_after if remaining_paths else repairs["rows_after"],
            rows_after_scope="affected_years",
            repair=repairs,
            check=report,
            failed_shards=len(result.failures),
            missing_shards=result.failures[:30],
            detail=(
                f"已保存并合并 {len(result.paths)} 个有效分片，复用 {result.reused} 个；"
                f"{len(result.failures)} 个分片需重试。来源与核验记录已保留。"
            ),
        )


if __name__ == "__main__":
    socket.setdefaulttimeout(20)
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--job", required=True)
    args = parser.parse_args()
    DataManagement(args.root).run(args.job)
