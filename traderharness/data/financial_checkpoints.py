"""Versioned raw financial query receipts with bounded cross-job freshness.

Explicit retries retain their original observation. New jobs can reuse recent
raw responses, including empty responses, for at most the declared TTL. This is
query reuse, never proof that all historical disclosure revisions are available.
"""

from __future__ import annotations

import hashlib
import json
import math
import time
from pathlib import Path

import pandas as pd

from traderharness.core.checkpoint import atomic_write
from traderharness.data.disclosure_checkpoints import cached_disclosure_query

CONTRACT = "baostock-financial-raw-v2"
FINANCIAL_FIELDS = (
    "roe", "net_profit_margin", "gross_margin", "net_profit", "eps_ttm", "revenue",
    "yoy_equity", "yoy_asset", "yoy_net_profit", "yoy_eps", "yoy_pni",
)


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False).encode("utf-8")


def validate_records(key, records):
    """Check raw query identity and values before publishing a reusable pointer."""
    if not isinstance(records, list) or not all(isinstance(row, dict) for row in records):
        raise ValueError("financial response must contain record dictionaries")
    kind, code = key[:2]
    for row in records:
        if row.get("code") and str(row["code"]).split(".")[-1] != code:
            raise ValueError("financial response security differs from request")
        if kind in {"profit", "growth"}:
            stamp = pd.to_datetime(row.get("statDate"), errors="coerce")
            pub = pd.to_datetime(row.get("pubDate"), errors="coerce")
            if pd.isna(stamp) or (stamp.year, stamp.quarter) != tuple(key[2:4]):
                raise ValueError("financial response report period differs from request")
            if pd.isna(pub) or stamp > pub:
                raise ValueError("financial response publication date is invalid")
            for field in ("roeAvg", "npMargin", "gpMargin", "netProfit", "epsTTM", "MBRevenue",
                          "YOYEquity", "YOYAsset", "YOYNI", "YOYEPSBasic", "YOYPNI"):
                value = pd.to_numeric(row.get(field), errors="coerce")
                if pd.notna(value) and not math.isfinite(float(value)):
                    raise ValueError(f"financial response field {field} must be finite")
        elif kind == "dividends":
            from traderharness.data.update_providers import parse_baostock_dividends

            parse_baostock_dividends(code, [row])


class CacheMissError(LookupError):
    """A local-only probe needs an upstream request."""


class FinancialQueryCache:
    def __init__(self, options):
        self.options = options
        self.stats = dict(fresh_queries=0, reused_queries=0, oldest_observation=None,
                          max_age_seconds=options.get("max_age_seconds", 86400) if isinstance(options, dict) else 0)

    def query(self, key, fetch):
        if not isinstance(self.options, dict):
            return cached_disclosure_query(self.options, key, fetch)
        options = self.options
        now = options.get("now", time.time())
        identity = [CONTRACT, *key]
        filename = hashlib.sha256(encoded(identity)).hexdigest() + ".json"
        resume = Path(options["resume_root"]) / filename
        shared = Path(options["shared_root"]) / filename
        receipt = None
        for path, bound in ((resume, None), (shared, options.get("max_age_seconds", 86400))):
            if path == shared and options.get("force_refresh"):
                continue
            try:
                saved = json.loads(path.read_text(encoding="utf-8"))
                age = now - saved["observed_at"]
                if (saved["identity"] == identity and math.isfinite(age) and age >= 0
                        and (bound is None or (age <= bound
                             and saved["observed_at"] >= options.get("min_observed_at", 0)))
                        and isinstance(saved["records"], list)
                        and all(isinstance(row, dict) for row in saved["records"])
                        and hashlib.sha256(encoded(saved["records"])).hexdigest() == saved["sha256"]):
                    receipt = saved
                    validate_records(key, receipt["records"])
                    break
            except (OSError, ValueError, KeyError, TypeError):
                receipt = None
                continue
        if receipt is None:
            records = fetch()  # Failed/incomplete SDK queries never become receipts.
            if not isinstance(records, list) or not all(isinstance(row, dict) for row in records):
                raise ValueError("financial response must contain record dictionaries")
            digest = hashlib.sha256(encoded(records)).hexdigest()
            receipt = dict(identity=identity, observed_at=now, records=records, sha256=digest)
            shared.parent.mkdir(parents=True, exist_ok=True)
            # Preserve superseded raw observations as well as the current pointer.
            archive = shared.parent / "raw" / (hashlib.sha256(encoded(receipt)).hexdigest() + ".json")
            archive.parent.mkdir(parents=True, exist_ok=True)
            atomic_write(archive, encoded(receipt))
            validate_records(key, records)
            atomic_write(shared, encoded(receipt))
            self.stats["fresh_queries"] += 1
        else:
            self.stats["reused_queries"] += 1
        resume.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(resume, encoded(receipt))
        oldest = self.stats["oldest_observation"]
        self.stats["oldest_observation"] = (
            min(oldest, receipt["observed_at"]) if oldest is not None else receipt["observed_at"]
        )
        return receipt["records"]


def field_quality(frame):
    missing = {field: int(pd.to_numeric(frame[field], errors="coerce").isna().sum())
               if field in frame else len(frame) for field in FINANCIAL_FIELDS}
    return dict(rows=len(frame), missing_by_field=missing, complete=bool(len(frame)) and not any(missing.values()),
                meaning="Non-null field coverage; source measures are never substituted for missing measures.")


def query_receipt(frame, start, end, codes, *, cache=None, dataset="fundamentals"):
    result = dict(complete=True, source="baostock", source_scope="selected_securities_report_periods",
                  start_date=str(start), end_date=str(end), securities_queried=len(codes),
                  report_year_start=start.year - 1, report_year_end=end.year,
                  limitation="Query completion does not prove all historical disclosure revisions or fields exist.")
    if cache is not None:
        result["cache"] = cache
    if dataset == "fundamentals":
        result["field_quality"] = field_quality(frame)
    return result


def combine_receipts(frame, frames, start, end, codes, *, dataset="fundamentals"):
    caches = [item.attrs.get("query_receipt", {}).get("cache", {}) for item in frames]
    observed = [item["oldest_observation"] for item in caches if item.get("oldest_observation") is not None]
    cache = dict(fresh_queries=sum(item.get("fresh_queries", 0) for item in caches),
                 reused_queries=sum(item.get("reused_queries", 0) for item in caches),
                 oldest_observation=min(observed) if observed else None,
                 max_age_seconds=max((item.get("max_age_seconds", 0) for item in caches), default=0))
    frame.attrs["query_receipt"] = query_receipt(frame, start, end, codes, cache=cache, dataset=dataset)
    return frame
