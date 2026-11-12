"""Append verified document identities while preserving the existing archive multiset."""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from datetime import date, datetime
from pathlib import Path
from urllib.parse import urlparse
from uuid import uuid4

import pandas as pd

from traderharness.core.checkpoint import atomic_write
from traderharness.data.writers import TableWriter, WriteResult

IDENTITY_COLUMNS = ("stock_code", "pdf_url", "announcement_source", "announcement_id", "source", "source_id")


def _plain(value):
    if value is None or pd.isna(value):
        return None
    if isinstance(value, (datetime, date, pd.Timestamp)):
        return value.isoformat()
    return value.item() if hasattr(value, "item") else value


def announcement_identity(row):
    """A security plus a known publisher ID or exact stable document URL."""
    code = str(row.get("stock_code", "")).strip()
    if not code:
        return None
    source, identifier = _plain(row.get("announcement_source")), _plain(row.get("announcement_id"))
    if source and identifier:
        return code, "id:" + str(source) + ":" + str(identifier)
    # The original Eastmoney transport used these aliases. Recognize that
    # known publisher so old rows retain their identity after schema upgrades.
    if _plain(row.get("source")) == "eastmoney" and (identifier := _plain(row.get("source_id"))):
        return code, "id:eastmoney:" + str(identifier)
    url = _plain(row.get("pdf_url"))
    if not isinstance(url, str) or not url.strip():
        return None
    url = url.strip()
    parsed = urlparse(url)
    if not parsed.netloc or parsed.hostname == "static.cninfo.com.cn":
        match = re.fullmatch(r"/?finalpage/\d{4}-\d{2}-\d{2}/(\d+)\.pdf", parsed.path, re.IGNORECASE)
        if match:
            return code, "id:cninfo:" + match.group(1)
    return code, "url:" + url


def _fingerprint(row, columns):
    return json.dumps({key: _plain(row.get(key)) for key in columns}, sort_keys=True, ensure_ascii=False, default=str)


def _differences(old, incoming, columns):
    differences = []
    for column in columns:
        left, right = _plain(old.get(column)), _plain(incoming.get(column))
        if left is None or right is None:
            continue  # Missing information never rewrites a historical observation.
        if column == "pdf_url":
            def location(value):
                parsed = urlparse(str(value))
                if not parsed.netloc or parsed.hostname == "static.cninfo.com.cn":
                    return "cninfo:" + parsed.path.lstrip("/")
                return value

            if location(left) == location(right):
                continue  # Equivalent official relative/absolute URL spelling.
        if left != right:
            differences.append(column)
    return differences


def _observed_conflicts(incoming, existing):
    """Recompute observations from retained rows, including within-input conflicts."""
    index, conflicts = {}, []
    for record in existing.to_dict("records"):
        if identity := announcement_identity(record):
            index.setdefault(identity, []).append(record)
    for record in incoming.to_dict("records"):
        identity = announcement_identity(record)
        if identity is None:
            continue
        if identity in index:
            prior = index[identity]
            if not any(not _differences(old, record, incoming.columns) for old in prior):
                fields = {key for old in prior for key in _differences(old, record, incoming.columns)}
                conflicts.append(dict(identity=list(identity), incoming=record, existing=prior,
                                      differing_fields=sorted(fields)))
        else:
            index[identity] = [record]
    return conflicts


def _legacy_existing_observations(root, identities):
    """Bound memory while checking old archives against the append-only canonical."""
    import pyarrow.dataset as ds

    canonical = Path(root) / "announcements.parquet"
    if not canonical.is_file():
        return pd.DataFrame()
    dataset = ds.dataset(canonical, format="parquet")
    codes = sorted({identity[0] for identity in identities})
    scanner = dataset.scanner(filter=ds.field("stock_code").isin(codes), batch_size=16384,
                              batch_readahead=2, fragment_readahead=1, use_threads=False)
    frames = []
    for batch in scanner.to_batches():
        frame = batch.to_pandas()
        columns = list(frame.columns)
        positions = [(key, columns.index(key)) for key in IDENTITY_COLUMNS if key in columns]
        selected = [position for position, values in enumerate(frame.itertuples(index=False, name=None))
                    if announcement_identity({key: values[i] for key, i in positions}) in identities]
        if selected:
            frames.append(frame.iloc[selected])
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def _conflict_signature(conflict, incoming, existing):
    columns = list(dict.fromkeys([*existing.columns, *incoming.columns]))
    dates = {column for frame in (existing, incoming) for column in frame.columns
             if pd.api.types.is_datetime64_any_dtype(frame[column])}

    def binding(record):
        value = dict(record)
        for column in dates:
            if value.get(column) is not None:
                value[column] = pd.Timestamp(value[column])
        return _fingerprint(value, columns)

    identity = tuple(conflict["identity"])
    if len(identity) != 2 or not all(isinstance(value, str) and value for value in identity):
        raise ValueError("invalid announcement conflict identity")
    if announcement_identity(conflict["incoming"]) != identity:
        raise ValueError("announcement conflict identity does not match its observation")
    return (identity, binding(conflict["incoming"]),
            tuple(sorted(binding(row) for row in conflict["existing"])),
            tuple(sorted(conflict["differing_fields"])))


def _evidence_key(incoming, existing, conflicts):
    # Collection receipts remain in their query journals. A later traversal
    # observing exactly the same rows need not duplicate this quarantine.
    content = [
        [_fingerprint(row, incoming.columns) for row in incoming.to_dict("records")],
        sorted(_conflict_signature(row, incoming, existing) for row in conflicts),
    ]
    return hashlib.sha256(json.dumps(content, ensure_ascii=False).encode("utf-8")).hexdigest()


def _sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def unresolved_announcement_conflicts(root, *, _archives=None):
    """Retained conflicting observations stay unresolved across ordinary retries.

    No automatic timestamp preference can resolve a publisher identity conflict.
    Corrupt evidence fails closed instead of silently clearing the quarantine.
    """
    records = {}
    for path in (Path(root) / ".announcement_identity_conflicts").glob("*/conflicts.json"):
        try:
            payload = json.loads(path.read_text("utf-8"))
            incoming = path.parent / "incoming.parquet"
            if _sha256(incoming) != payload["report"]["incoming_sha256"]:
                raise ValueError("announcement conflict evidence digest mismatch")
            conflicts = payload["conflicts"]
            if not isinstance(conflicts, list) or not conflicts or payload["report"]["identity_conflicts"] < 1:
                raise ValueError("announcement conflict evidence cannot be empty")
            frame = pd.read_parquet(incoming)
            identities = {tuple(conflict["identity"]) for conflict in conflicts}
            if payload.get("evidence_version") == 2:
                previous = path.parent / "existing-observations.parquet"
                if _sha256(previous) != payload["existing_observations_sha256"]:
                    raise ValueError("announcement existing observations digest mismatch")
                existing = pd.read_parquet(previous)
                if payload["observed_conflict_count"] != len(conflicts):
                    raise ValueError("announcement conflict evidence count mismatch")
            elif payload.get("evidence_version") is None:
                if len(identities) != payload["report"]["identity_conflicts"]:
                    raise ValueError("legacy announcement conflict identity count mismatch")
                # Derive the scope from retained input, never from the mutable
                # conflict list: deleting one item and changing its count must
                # not hide an old canonical-versus-incoming conflict.
                targets = {key for record in frame.to_dict("records")
                           if (key := announcement_identity(record))}
                existing = _legacy_existing_observations(root, targets)
            else:
                raise ValueError("unsupported announcement conflict evidence version")
            expected = _observed_conflicts(frame, existing)
            if Counter(_conflict_signature(item, frame, existing) for item in conflicts) != Counter(
                _conflict_signature(item, frame, existing) for item in expected
            ):
                raise ValueError("announcement conflict set is not bound to retained observations")
            evidence_key = _evidence_key(frame, existing, conflicts)
            if payload.get("evidence_key", evidence_key) != evidence_key:
                raise ValueError("announcement conflict evidence key mismatch")
            if _archives is not None:
                _archives[evidence_key] = dict(path=path, report=payload["report"])
            for conflict in conflicts:
                identity = tuple(conflict["identity"])
                records.setdefault(identity, []).append(conflict)
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            raise ValueError(f"无法核验公告身份冲突证据 {path}: {exc}") from exc
    return records


def announcement_conflict_report(root, start, end, codes=()):
    start, end = pd.Timestamp(start).date(), pd.Timestamp(end).date()
    selected = {}
    for identity, conflicts in unresolved_announcement_conflicts(root).items():
        if codes and identity[0] not in codes:
            continue
        observations = [row for conflict in conflicts
                        for row in [conflict["incoming"], *conflict["existing"]]]
        dates = pd.to_datetime([row.get("announcement_time") for row in observations], errors="coerce")
        if dates.isna().any() or any(start <= stamp.date() <= end for stamp in dates):
            selected[identity] = conflicts
    return dict(unresolved_identity_conflicts=len(selected), identity_conflict_examples=[
        dict(stock_code=identity[0], identity=identity[1], differing_fields=sorted({
            field for conflict in conflicts for field in conflict["differing_fields"]
        })) for identity, conflicts in list(selected.items())[:30]
    ])


class AnnouncementsWriter(TableWriter):
    def __init__(self, path):
        super().__init__(path, [])
        self.last_report = {}

    def merge(self, delta, *, isolate_conflicts=False):
        archives = {}
        historical_conflicts = (unresolved_announcement_conflicts(self.path.parent, _archives=archives)
                                if isolate_conflicts else {})
        existing = pd.read_parquet(self.path) if self.path.exists() else pd.DataFrame()
        if not existing.empty and not delta.empty:
            delta = self._align_delta_schema(existing, delta)
        # Avoid float promotion (and lost integer precision) in old-only fields.
        for column in existing.columns.difference(delta.columns):
            if pd.api.types.is_integer_dtype(existing[column]):
                dtype = "UInt64" if pd.api.types.is_unsigned_integer_dtype(existing[column]) else "Int64"
                delta[column] = pd.Series(pd.NA, index=delta.index, dtype=dtype)
        columns = list(dict.fromkeys([*existing.columns, *delta.columns]))
        incoming_records = delta.to_dict("records")
        targets = {key for record in incoming_records if (key := announcement_identity(record))}
        unknown = {_fingerprint(record, columns) for record in incoming_records
                   if announcement_identity(record) is None}
        index, exact, existing_positions = {}, set(), []
        old_columns = list(existing.columns)
        identity_columns = [key for key in IDENTITY_COLUMNS
                            if key in old_columns]
        positions = [(key, old_columns.index(key)) for key in identity_columns]
        codes = {key[0] for key in targets}
        for position, values in enumerate(existing.itertuples(index=False, name=None)):
            fields = {key: values[position] for key, position in positions}
            if not unknown and str(fields.get("stock_code", "")) not in codes:
                continue
            identity = announcement_identity(fields)
            if identity in targets:
                index.setdefault(identity, []).append(dict(zip(old_columns, values)))
                existing_positions.append(position)
            elif unknown and identity is None:
                fingerprint = _fingerprint(dict(zip(old_columns, values)), columns)
                if fingerprint in unknown:
                    exact.add(fingerprint)
        accepted, conflicts, skipped = [], [], 0
        for position, record in enumerate(incoming_records):
            identity = announcement_identity(record)
            fingerprint = _fingerprint(record, columns)
            if identity and identity in index:
                prior = index[identity]
                if not any(not _differences(old, record, delta.columns) for old in prior):
                    fields = {key for old in prior for key in _differences(old, record, delta.columns)}
                    conflicts.append(dict(identity=list(identity), incoming=record, existing=prior,
                                          differing_fields=sorted(fields)))
                skipped += 1
                continue
            if fingerprint in exact:
                skipped += 1
                continue
            accepted.append(position)
            exact.add(fingerprint)
            if identity:
                index.setdefault(identity, []).append(record)
        blocked = {tuple(conflict["identity"]) for conflict in conflicts} | (targets & historical_conflicts.keys())
        if isolate_conflicts:
            accepted = [position for position in accepted
                        if announcement_identity(incoming_records[position]) not in blocked]
        self.last_report = dict(rows_before=len(existing), new_identities=len(accepted),
                                preserved_existing_rows=len(existing), skipped_existing=skipped,
                                identity_conflicts=len(blocked))
        if conflicts:
            evidence_key = _evidence_key(delta, existing, conflicts)
            if evidence_key in archives:
                archived = archives[evidence_key]
                folder = archived["path"].parent
                self.last_report.update(incoming_evidence_path=str(folder / "incoming.parquet"),
                                        incoming_sha256=archived["report"]["incoming_sha256"],
                                        conflict_evidence_reused=True)
            else:
                folder = self.path.parent / ".announcement_identity_conflicts" / evidence_key
                if folder.exists():
                    # Preserve any interrupted or unverified prior archive.
                    folder = folder.with_name(f"{evidence_key}-{uuid4().hex}")
                folder.mkdir(parents=True)
                incoming = folder / "incoming.parquet"
                delta.to_parquet(incoming, index=False)
                previous = folder / "existing-observations.parquet"
                existing.iloc[existing_positions].to_parquet(previous, index=False)
                self.last_report.update(incoming_evidence_path=str(incoming),
                                        incoming_sha256=_sha256(incoming),
                                        existing_sha256=_sha256(self.path) if self.path.exists() else None)
                evidence = dict(report=self.last_report, conflicts=conflicts, evidence_version=2,
                                evidence_key=evidence_key, observed_conflict_count=len(conflicts),
                                existing_observations_sha256=_sha256(previous))
                atomic_write(folder / "conflicts.json", json.dumps(evidence,
                             ensure_ascii=False, default=str, indent=2).encode("utf-8"))
            if not isolate_conflicts:
                raise ValueError(f"{len(conflicts)} 条公告身份冲突；旧归档原样保留，来稿证据已保存至 {folder}")
        if not accepted:
            return WriteResult(len(existing), len(existing))
        combined = pd.concat([existing, delta.iloc[accepted]], ignore_index=True)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(f".{self.path.name}-{uuid4().hex}.tmp")
        try:
            combined.to_parquet(temporary, index=False, compression="zstd")
            temporary.replace(self.path)
        finally:
            temporary.unlink(missing_ok=True)
        return WriteResult(len(existing), len(combined))


def missing_announcement_identities(canonical, incoming):
    """Scan only identity columns in bounded batches, retaining only requested IDs."""
    records = incoming.to_dict("records")
    remaining = {key for row in records if (key := announcement_identity(row))}
    keys = IDENTITY_COLUMNS
    if isinstance(canonical, pd.DataFrame):
        columns = [key for key in keys if key in canonical.columns]
        batches = (canonical[columns],)
    else:
        import pyarrow.parquet as pq

        file = pq.ParquetFile(canonical)
        columns = [key for key in keys if key in file.schema_arrow.names]
        batches = (batch.to_pandas() for batch in file.iter_batches(batch_size=16384, columns=columns))
    for batch in batches:
        for values in batch.itertuples(index=False, name=None):
            remaining.discard(announcement_identity(dict(zip(columns, values))))
        if not remaining:
            break
    missing = []
    for row in records:
        identity = announcement_identity(row)
        if identity is None or identity in remaining:
            missing.append(dict(stock_code=row.get("stock_code"), pdf_url=row.get("pdf_url"), identity=identity))
    return missing
