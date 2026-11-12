"""Conservative footer pruning for immutable canonical minute segments.

Only complete typed Parquet statistics prove that a file cannot overlap a
request. Missing, nullable or unrecognized statistics always retain the file.
The caller holds the canonical writer lease while selecting and installing.
"""

from __future__ import annotations

import os
import re
import shutil
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from traderharness.data.min5_clean import MIN5_COLUMNS


@dataclass(frozen=True)
class Bounds:
    first: pd.Timestamp
    last: pd.Timestamp
    code_first: str
    code_last: str


@dataclass(frozen=True)
class Selection:
    affected: list[Path]
    untouched: list[Path]
    rows_before: int
    untouched_rows: int


def canonical_files(root):
    """Find visible data files, excluding transaction/backup working folders."""
    root = Path(root)
    return sorted(path for path in root.rglob("*.parquet")
                  if not any(part.startswith(".") for part in path.relative_to(root).parts))


def key_bounds(keys):
    """Return day bounds for explicit stock/day keys, without assuming file layout."""
    return [Bounds(pd.Timestamp(day), pd.Timestamp(day) + pd.Timedelta(days=1)
                   - pd.Timedelta(nanoseconds=1), str(code), str(code))
            for code, day in sorted(keys)]


def incoming_bounds(path, year):
    """Derive safe ranges from incoming row-group footers, without loading rows."""
    start = pd.Timestamp(year=year, month=1, day=1)
    end = pd.Timestamp(year=year + 1, month=1, day=1) - pd.Timedelta(nanoseconds=1)
    bounds = []
    with pq.ParquetFile(path) as source:
        for index in range(source.metadata.num_row_groups):
            group = source.metadata.row_group(index)
            times = _stats(group, source.schema_arrow.names, "datetime")
            codes = _stats(group, source.schema_arrow.names, "stock_code")
            if times is None or codes is None:
                return [Bounds(start, end, "000000", "999999")]
            first, last = pd.Timestamp(times[0]), pd.Timestamp(times[1])
            if first <= end and last >= start:
                bounds.append(Bounds(max(first, start), min(last, end), codes[0], codes[1]))
    return bounds


def incoming_presence_keys(path, year, *, checkpoint=lambda: None, max_rows=262144):
    """Return bounded stock/day membership, or None to keep footer-only selection.

    This is an optional absence proof for small append jobs, not a replacement
    scope. Read every incoming key including zero-volume observations, which
    still participate in conflict detection. Oversized or uncertain input must
    disable the optimization rather than produce a truncated set of keys.
    """
    checkpoint()
    try:
        with pq.ParquetFile(path) as source:
            if source.metadata.num_rows > max_rows:
                return None
            schema = source.schema_arrow
            if not {"stock_code", "datetime"} <= set(schema.names):
                return None
            code_type, time_type = schema.field("stock_code").type, schema.field("datetime").type
            if (not (pa.types.is_string(code_type) or pa.types.is_large_string(code_type))
                    or not pa.types.is_timestamp(time_type) or time_type.tz is not None):
                return None
            keys = set()
            for batch in source.iter_batches(batch_size=65536, columns=["stock_code", "datetime"],
                                             use_threads=False):
                checkpoint()
                codes, times = batch.column("stock_code"), batch.column("datetime")
                if codes.null_count or times.null_count or not pc.all(
                    pc.match_substring_regex(codes, pattern=r"^[0-9]{6}$")
                ).as_py():
                    return None
                days = pc.cast(times, pa.date32())
                keys.update((code, day.isoformat()) for code, day in zip(codes.to_pylist(), days.to_pylist(),
                                                                       strict=True) if day.year == year)
            return tuple(sorted(keys))
    except (OSError, ValueError, TypeError, OverflowError, pa.ArrowException):
        return None


def _stats(group, names, column):
    if column not in names:
        return None
    stats = group.column(names.index(column)).statistics
    if stats is None or not stats.has_min_max or stats.null_count != 0:
        return None
    return stats.min, stats.max


def _could_overlap(group, names, bounds):
    times, codes = _stats(group, names, "datetime"), _stats(group, names, "stock_code")
    if times is None or codes is None:
        return True
    if not all(isinstance(code, str) and re.fullmatch(r"\d{6}", code) for code in codes):
        return True
    try:
        first, last = (pd.Timestamp(value) for value in times)
        if pd.isna(first) or pd.isna(last) or first.tzinfo is not None or last.tzinfo is not None:
            return True
        return any(first <= item.last and last >= item.first
                   and codes[0] <= item.code_last and codes[1] >= item.code_first for item in bounds)
    except (TypeError, ValueError, OverflowError):
        return True


def _canonical_schema(source):
    """Legacy provenance must be normalized once before directory-level reads."""
    schema = source.schema_arrow
    if not {*MIN5_COLUMNS, "data_source", "quality_version"} <= set(schema.names):
        return False
    if not (pa.types.is_string(schema.field("data_source").type)
            or pa.types.is_large_string(schema.field("data_source").type)):
        return False
    if not pa.types.is_integer(schema.field("quality_version").type):
        return False
    for index in range(source.metadata.num_row_groups):
        group = source.metadata.row_group(index)
        for name in ("data_source", "quality_version"):
            stats = group.column(schema.names.index(name)).statistics
            if stats is None or stats.null_count != 0:
                return False
    return True


def compact_segments(paths, output, *, checkpoint):
    """Pack tiny new bucket files without loading their combined rows into memory."""
    with pq.ParquetFile(paths[0]) as first:
        schema = first.schema_arrow
    pending, count = [], 0
    with pq.ParquetWriter(output, schema, compression="zstd") as writer:
        for path in paths:
            checkpoint()
            with pq.ParquetFile(path) as source:
                for batch in source.iter_batches(batch_size=65536):
                    checkpoint()
                    pending.append(batch)
                    count += len(batch)
                    if count >= 65536:
                        writer.write_table(pa.Table.from_batches(pending, schema=schema).combine_chunks(),
                                           row_group_size=65536)
                        pending, count = [], 0
        if pending:
            writer.write_table(pa.Table.from_batches(pending, schema=schema).combine_chunks(),
                               row_group_size=65536)
    for path in paths:
        path.unlink()


def _contains_keys(source, keys, checkpoint):
    """Prove absence using two bounded columns, never guessed bucket membership."""
    schema = source.schema_arrow
    if not {'stock_code', 'datetime'} <= set(schema.names):
        return True
    code_type, time_type = schema.field('stock_code').type, schema.field('datetime').type
    if (not (pa.types.is_string(code_type) or pa.types.is_large_string(code_type))
            or not pa.types.is_timestamp(time_type) or time_type.tz is not None):
        return True
    try:
        if any(not re.fullmatch(r'\d{6}', str(code)) for code, _ in keys):
            return True
        wanted_codes = pa.array(sorted({str(code) for code, _ in keys}), type=code_type)
        wanted_keys = pa.array([int(code) * (1 << 32) + (date.fromisoformat(str(day)) - date(1970, 1, 1)).days
                                for code, day in keys], type=pa.int64())
        for batch in source.iter_batches(batch_size=65536, columns=['stock_code', 'datetime'], use_threads=False):
            checkpoint()
            selected = batch.filter(pc.is_in(batch.column('stock_code'), value_set=wanted_codes))
            if not len(selected):
                continue
            if selected.column('datetime').null_count:
                return True
            days = pc.cast(selected.column('datetime'), pa.date32()).view(pa.int32())
            codes = pc.cast(selected.column('stock_code'), pa.int64())
            combined = pc.add(pc.multiply(codes, 1 << 32), days)
            if pc.any(pc.is_in(combined, value_set=wanted_keys)).as_py():
                return True
    except (OSError, ValueError, TypeError, pa.ArrowException):
        return True  # A failed proof cannot authorize skipping historical data.
    return False


def select_files(paths, *, bounds=None, keys=None, presence_keys=None,
                 normalize_legacy=False, checkpoint=lambda: None):
    """Select possibly overlapping files, retaining uncertain files conservatively.

    ``keys`` uses whole stock/day intervals, suitable for repairs and archives.
    ``bounds`` uses incoming timestamp ranges, suitable for ordinary appends.
    ``presence_keys`` only refines those timestamp bounds; it never expands them
    to whole days and must never authorize deleting existing day observations.
    Exact keys additionally scan only code/time columns when wide footer ranges
    cannot establish absence. Legacy schemas remain conservative. Returned row
    counts include all original files; callers need not change their API usage.
    """
    if keys is not None:
        keys = tuple(keys)
        bounds = key_bounds(keys)
    precise = keys if keys is not None else tuple(presence_keys) if presence_keys is not None else None
    if bounds is None:
        raise ValueError("Minute selection requires bounds or keys")
    affected, untouched, before, retained = [], [], 0, 0
    for path in sorted(Path(path) for path in paths):
        checkpoint()
        with pq.ParquetFile(path) as source:
            rows = source.metadata.num_rows
            before += rows
            overlap = (normalize_legacy and not _canonical_schema(source)) or any(
                _could_overlap(source.metadata.row_group(i), source.schema_arrow.names, bounds)
                for i in range(source.metadata.num_row_groups))
            if overlap and precise is not None and _canonical_schema(source):
                overlap = _contains_keys(source, precise, checkpoint)
        if overlap:
            affected.append(path)
        else:
            untouched.append(path)
            retained += rows
    return Selection(affected, untouched, before, retained)


def retain_file(source, target):
    """Keep immutable bytes without rewriting history; copy only if links fail."""
    try:
        os.link(source, target)
    except OSError:
        # Some removable/network filesystems do not support links. Atomic year
        # installation is still valid; only this fallback loses the IO benefit.
        shutil.copy2(source, target)
