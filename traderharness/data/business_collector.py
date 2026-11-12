"""Collect validated business snapshots without rewriting old replay data.

Usage: python -m traderharness.data.business_collector --workers 2
The public endpoint is a current snapshot, not a versioned disclosure archive.
Its facts become visible the next day, never a guessed past deadline.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from datetime import datetime
from pathlib import Path
from uuid import uuid4

import httpx
import pandas as pd

from traderharness.core.checkpoint import atomic_write
from traderharness.data.business_segments import SNAPSHOT_FILENAME, SOURCE_COLUMNS, inspect_segments, normalize_segments
from traderharness.data.live_minutes import MARKET_TIMEZONE
from traderharness.data.network import RequestPolicy, SharedRequestGate, resilient_request
from traderharness.paths import dataset_dir

URL = "https://emweb.securities.eastmoney.com/PC_HSF10/BusinessAnalysis/PageAjax"
CONTRACT = "business-observed-snapshot-v2"


class BusinessSourceError(ValueError):
    def __init__(self, message, raw):
        super().__init__(message)
        self.raw_bytes = raw


def fetch_one_stock(code: str, *, client=None, gate=None) -> pd.DataFrame:
    if client is None:
        with httpx.Client(timeout=httpx.Timeout(20, connect=5)) as owned:
            return fetch_one_stock(code, client=owned, gate=gate)
    prefix = "BJ" if code.startswith(("4", "8", "92")) else "SH" if code.startswith(("6", "9")) else "SZ"
    response = resilient_request(
        client, "GET", URL, params={"code": prefix + code},
        gate=gate or SharedRequestGate("eastmoney", 0.5, scope="business_snapshot"),
        policy=RequestPolicy(max_attempts=2),
    )
    try:
        payload = response.json()
    except ValueError as exc:
        raise BusinessSourceError("Business endpoint returned invalid JSON", response.content) from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("zygcfx"), list):
        raise BusinessSourceError("主营接口未返回 zygcfx 数据列表", response.content)
    if not payload["zygcfx"]:
        raise BusinessSourceError("该证券没有可用的主营记录", response.content)
    if any(not isinstance(row, dict) or str(row.get("SECURITY_CODE", "")).zfill(6) != code
           for row in payload["zygcfx"]):
        raise BusinessSourceError("主营接口返回的证券与请求不一致", response.content)
    frame = pd.DataFrame(payload["zygcfx"]).rename(columns=SOURCE_COLUMNS)
    frame.attrs.update(raw_payload=payload, raw_bytes=response.content, source_url=URL)
    return frame


class BusinessSnapshotProvider:
    """Checkpoint each validated stock; availability remains its observation day + 1.

    A retry may reuse an older observation without backdating it. A new job gets
    a new observation, so the old CLI's indefinitely stale code-only cache is
    never interpreted as a fresh snapshot. Canonical commits belong to callers.
    """

    manages_shared_requests = True
    supplier_label = "Eastmoney observed business snapshot"

    def __init__(self, *, fetcher=None, clock=None, commit_batch_size=25):
        self.fetcher = fetcher
        self.clock = clock or (lambda: datetime.now(MARKET_TIMEZONE))
        self.commit_batch_size = max(1, commit_batch_size)

    def fetch(self, codes, start, end, *, checkpoint_root, resume_key, checkpoint=None,
              progress=None, on_batch=None):
        from traderharness.data.governance import ProviderCooldownError, QuotaExceededError
        from traderharness.data.network import ProviderBlockedError, ProviderCircuitOpenError

        checkpoint, progress = checkpoint or (lambda: None), progress or (lambda **kw: None)
        codes = list(dict.fromkeys(str(code) for code in codes))
        if any(len(code) != 6 or not code.isdigit() for code in codes):
            raise ValueError("Business snapshot requires six-digit securities")
        identity = [CONTRACT, str(resume_key), str(start), str(end)]
        digest = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
        folder = Path(checkpoint_root) / ".management" / "business_snapshots" / digest
        folder.mkdir(parents=True, exist_ok=True)
        frames, pending, pending_codes, failures = [], [], [], []
        reused = fresh = 0

        def flush():
            if pending and on_batch:
                checkpoint()
                on_batch(pd.concat(pending, ignore_index=True), list(pending_codes))
            pending.clear()
            pending_codes.clear()

        progress(total_units=len(codes), unit="security")
        for offset, code in enumerate(codes):
            checkpoint()
            manifest = folder / f"{code}.json"
            raw_path = folder / f"{code}.raw.json"
            now = self.clock()
            frame = None
            try:
                saved = json.loads(manifest.read_text(encoding="utf-8"))
                raw = raw_path.read_bytes()
                observed = datetime.fromisoformat(saved["observed_at"])
                if (saved["contract"] == CONTRACT and saved["stock_code"] == code
                        and saved["identity"] == identity and observed.tzinfo is not None and observed <= now
                        and hashlib.sha256(raw).hexdigest() == saved["sha256"]):
                    payload = json.loads(raw)
                    source = (pd.DataFrame(payload["zygcfx"]).rename(columns=SOURCE_COLUMNS)
                              if saved["raw_kind"] == "http_json" else pd.DataFrame(payload))
                    frame = pd.DataFrame(normalize_segments(source, code, observed_on=observed.date()))
                    if frame.empty:
                        raise ValueError("Business checkpoint is empty")
                    reused += 1
            except (OSError, ValueError, KeyError, TypeError):
                frame = None
            if frame is None:
                source = None
                try:
                    source = (self.fetcher or fetch_one_stock)(code)
                    observed = self.clock()
                    frame = pd.DataFrame(normalize_segments(source, code, observed_on=observed.date()))
                    if frame.empty:
                        raise ValueError("Business response contains no segments")
                    payload = source.attrs.get("raw_payload")
                    raw_kind = "http_json" if payload is not None else "source_records"
                    raw = source.attrs.get("raw_bytes") or (
                        json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None
                        else source.to_json(orient="records", force_ascii=False, date_format="iso").encode("utf-8")
                    )
                    atomic_write(raw_path, raw)
                    atomic_json(manifest, dict(contract=CONTRACT, stock_code=code, identity=identity,
                                               source_url=URL, observed_at=observed.isoformat(), raw_kind=raw_kind,
                                               sha256=hashlib.sha256(raw).hexdigest(), rows=len(frame)))
                    fresh += 1
                except (ProviderBlockedError, ProviderCircuitOpenError, ProviderCooldownError, QuotaExceededError):
                    flush()
                    raise
                except (httpx.HTTPError, ValueError, KeyError) as exc:
                    failure = dict(stock_code=code, reason=str(exc))
                    rejected_raw = getattr(exc, "raw_bytes", None)
                    if rejected_raw is None and source is not None:
                        rejected_raw = source.attrs.get("raw_bytes")
                    if rejected_raw:
                        digest = hashlib.sha256(rejected_raw).hexdigest()
                        rejected = folder / "rejected" / f"{code}-{digest}.raw.json"
                        rejected.parent.mkdir(parents=True, exist_ok=True)
                        atomic_write(rejected, rejected_raw)
                        failure.update(raw_sha256=digest, raw_path=str(rejected))
                    failures.append(failure)
                    progress(completed_units=offset + 1, failed_units=len(failures), reused_units=reused)
                    continue
            frames.append(frame)
            pending.append(frame)
            pending_codes.append(code)
            if len(pending) >= self.commit_batch_size:
                flush()
            progress(completed_units=offset + 1, checkpointed_units=len(frames), reused_units=reused,
                     failed_units=len(failures))
        flush()
        result = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
        quality = inspect_segments(result)
        quality["missing_by_field"] = {
            field: int(result[field].isna().sum()) if field in result else len(result)
            for field in ("segment_name", "revenue", "revenue_pct")
        }
        quality["complete"] = bool(len(result)) and not any(quality["missing_by_field"].values())
        receipt = dict(version=1, dataset="business_snapshot", source="eastmoney", source_scope="observed_snapshot",
                       start_date=str(start), end_date=str(end), complete=not failures, quality_complete=not failures,
                       securities_queried=len(codes), fresh_units=fresh, reused_units=reused,
                       rejected_records=failures, field_quality=quality, checkpoint_path=str(folder),
                       limitation="Current observed snapshots only; historical disclosure versions are not recovered.")
        atomic_json(folder / "collection.json", receipt)
        result.attrs["query_receipt"] = receipt
        return result


def atomic_json(path: Path, value: dict):
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temporary, path)


def main():
    from traderharness.data.write_lock import CanonicalWriteLock
    from traderharness.data.writers import TableWriter

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=dataset_dir() / SNAPSHOT_FILENAME)
    parser.add_argument("--codes", help="Comma-separated codes for an explicitly partial collection")
    parser.add_argument("--workers", type=int, default=1, choices=range(1, 5),
                        help="Compatibility option; shared provider pacing determines concurrency")
    parser.add_argument("--delay", type=float, default=0.5)
    parser.add_argument("--resume-key", help="Reuse this explicit collection's validated per-stock checkpoints")
    args = parser.parse_args()
    if args.output.name == "business_segments.parquet":
        parser.error("请写入新的快照文件，不能覆盖历史回放使用的 business_segments.parquet")
    if args.codes:
        codes = sorted(set(args.codes.split(",")))
    else:
        codes = sorted(pd.read_parquet(dataset_dir() / "daily.parquet", columns=["stock_code"]).stock_code.unique())
    if not all(str(code).isdigit() and len(str(code)) == 6 for code in codes):
        parser.error("证券代码必须为完整六位数字")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    writer = TableWriter(args.output, ["stock_code", "report_date", "segment_type", "segment_name", "pub_date"])
    lock = CanonicalWriteLock(args.output.parent, lambda: None)

    def commit(frame, batch):
        with lock:
            writer.merge(frame)

    resume_key = args.resume_key or uuid4().hex
    print(json.dumps(dict(resume_key=resume_key, requested_stocks=len(codes))), flush=True)
    # Stable query bounds let a retry on a later date recover the original
    # observations while newly fetched stocks keep their actual observed day.
    provider = BusinessSnapshotProvider()
    if args.delay > 0.5:
        gate = SharedRequestGate("eastmoney", args.delay, scope="business_snapshot")
        provider.fetcher = lambda code: fetch_one_stock(code, gate=gate)
    result = provider.fetch(codes, "current", "current", checkpoint_root=args.output.parent,
                            resume_key=resume_key, on_batch=commit,
                            progress=lambda **values: print(json.dumps(values), flush=True))
    receipt = result.attrs["query_receipt"]
    atomic_json(args.output.with_suffix(".collection.json"), receipt)
    return 0 if receipt["complete"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
