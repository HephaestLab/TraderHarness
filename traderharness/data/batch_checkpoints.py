"""Retry-scoped checkpoints for slow per-security disclosure/valuation calls."""

from __future__ import annotations

import hashlib
import io
import json

import pandas as pd

from traderharness.core.checkpoint import atomic_write
from traderharness.data.errors import CancelledError

BATCH_SIZE = 25


def collect_batches(root, name, job, provider, codes, start, end, *, checkpoint, progress, validate, on_batch=None):
    # A deliberate new refresh gets a new namespace. Only explicit retry reuses
    # successful batches, so sparse empty replies are not cached indefinitely.
    folder = root / ".management" / "checkpoints" / job.get("resume_origin", job["id"]) / name
    frames, reused = [], 0
    selection = None
    selector = getattr(provider, 'select_for_request', None)
    if callable(selector):
        checkpoint()
        router = provider
        provider = selector(codes, start, end, checkpoint=checkpoint)
        selection = dict(getattr(router, 'selection_receipt', {}))
        progress(phase='fetching', valuation_route=selection)
    progress(total_units=len(codes))
    for offset in range(0, len(codes), BATCH_SIZE):
        checkpoint()
        batch = codes[offset : offset + BATCH_SIZE]
        identity = json.dumps([2, name, type(provider).__qualname__, batch, str(start), str(end)])
        path = folder / (hashlib.sha256(identity.encode()).hexdigest() + ".parquet")
        manifest = path.with_suffix(".json")
        frame = None
        if path.exists():
            try:
                saved = json.loads(manifest.read_text(encoding="utf-8"))
                body = path.read_bytes()
                if saved["identity"] != identity or hashlib.sha256(body).hexdigest() != saved["sha256"]:
                    raise ValueError("batch checkpoint hash or scope changed")
                frame = pd.read_parquet(io.BytesIO(body))
                validate(frame, batch)
            except CancelledError:
                raise
            except Exception:
                frame = None  # Damaged or outdated cache is never trusted.
        if frame is None:
            options = {}
            if name in {"fundamentals", "dividends"} and getattr(provider, "supports_query_checkpoints", False):
                options = dict(checkpoint_root=root, resume_key=job.get("resume_origin", job["id"]))
            frame = provider.fetch(batch, start, end, **options)
            checkpoint()
            validate(frame, batch)
            payload = io.BytesIO()
            frame.to_parquet(payload, index=False)
            folder.mkdir(parents=True, exist_ok=True)
            body = payload.getvalue()
            atomic_write(path, body)
            atomic_write(manifest, json.dumps(dict(identity=identity,
                                                   sha256=hashlib.sha256(body).hexdigest())).encode())
        else:
            reused += len(batch)
            receipt = frame.attrs.get("query_receipt", {})
            cache = receipt.get("cache")
            if cache:
                receipt["cache"] = dict(cache, fresh_queries=0,
                                        reused_queries=cache.get("fresh_queries", 0) + cache.get("reused_queries", 0))
        if on_batch is not None:
            checkpoint()
            on_batch(frame, batch)
        frames.append(frame)
        progress(completed_units=offset + len(batch), reused_units=reused, checkpointed_units=offset + len(batch))
    result = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    if selection is not None:
        result.attrs['valuation_route'] = selection
    if name in {"fundamentals", "dividends"} and getattr(provider, "supports_query_checkpoints", False):
        from traderharness.data.financial_checkpoints import combine_receipts

        combine_receipts(result, frames, start, end, codes, dataset=name)
    return result
