"""Bounded, streaming inputs for a minute-year rebuild.

The on-disk canonical format stays year-partitioned. Securities are routed to
small temporary work buckets before SQL deduplication, so a large existing year
never enters one window operator or an unbounded spill operation.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from traderharness.data.min5_clean import MIN5_COLUMNS


def partition_year(existing, incoming, year, folder, *, buckets, checkpoint, progress=lambda **kw: None,
                   replacement_keys=None, preserve_replacement_rows=False):
    """Read every source once, preserving old rows and positive incoming rows.

    Buffers hold at most ``buckets * 32768`` rows plus one input batch. This is
    independent of the year's size. Each security always uses the same bucket,
    including its duplicates and observations from different input files.
    """
    if buckets <= 0 or buckets & (buckets - 1):
        raise ValueError("Minute merge bucket count must be a power of two")
    folder = Path(folder)
    schema = pa.schema([
        ("stock_code", pa.string()), ("date", pa.timestamp("ns")),
        ("datetime", pa.timestamp("ns")),
        *[(name, pa.float64()) for name in ("open", "high", "low", "close", "volume", "amount")],
        ("data_source", pa.string()), ("quality_version", pa.int32()), ("_priority", pa.int8()),
    ])
    writers, pending, sizes = {}, {}, {}
    # A six-digit code and signed date32 fit losslessly in one int64 key.
    # Formatting tens of millions of timestamps into date strings made a
    # three-day repair much slower than the original full-year merge.
    replacement_values = pa.array([
        int(code) * (1 << 32) + (date.fromisoformat(day) - date(1970, 1, 1)).days
        for code, day in sorted(replacement_keys or ())
    ], type=pa.int64())
    rows_before = 0
    rows_processed, last_report = 0, 0
    total_rows = sum(pq.ParquetFile(path).metadata.num_rows for path in [*existing, incoming])
    progress(phase="merging", merge_stage="partitioning", merge_year=year,
             merge_rows_processed=0, merge_rows_total=total_rows,
             detail=f"正在按证券分桶整理 {year} 年分钟数据")

    def flush(bucket):
        if bucket not in writers:
            writers[bucket] = pq.ParquetWriter(folder / f"bucket-{bucket:03d}.parquet", schema,
                                               compression="zstd")
        table = pa.Table.from_batches(pending.pop(bucket), schema=schema).combine_chunks()
        writers[bucket].write_table(table, row_group_size=32768)
        sizes[bucket] = 0

    try:
        for path, priority in [*((path, 0) for path in existing), (incoming, 1)]:
            checkpoint()
            with pq.ParquetFile(path) as source:
                columns = [name for name in schema.names if name in source.schema_arrow.names
                           and name != "_priority"]
                if set(MIN5_COLUMNS) - set(columns):
                    raise ValueError(f"分钟数据缺少字段：{path}")
                for raw in source.iter_batches(batch_size=131072, columns=columns):
                    checkpoint()
                    rows_processed += len(raw)
                    arrays = []
                    for field in schema:
                        if field.name == "_priority":
                            array = pa.repeat(priority, len(raw)).cast(field.type)
                        elif field.name in raw.schema.names:
                            array = pc.cast(raw.column(field.name), field.type)
                            if field.name in {"data_source", "quality_version"}:
                                array = pc.fill_null(array, "unknown" if field.name == "data_source" else 0)
                        else:
                            default = "unknown" if field.name == "data_source" else 0
                            array = pa.repeat(default, len(raw)).cast(field.type)
                        arrays.append(array)
                    batch = pa.RecordBatch.from_arrays(arrays, schema=schema)
                    if priority:
                        keep = pc.equal(pc.year(batch.column("datetime")), year)
                        if not preserve_replacement_rows:
                            keep = pc.and_(keep, pc.greater(batch.column("volume"), 0))
                        batch = batch.filter(keep)
                    else:
                        rows_before += len(batch)
                        if replacement_keys:
                            days = pc.cast(batch.column("datetime"), pa.date32()).view(pa.int32())
                            codes = pc.cast(batch.column("stock_code"), pa.int64())
                            keys = pc.add(pc.multiply(codes, 1 << 32), days)
                            batch = batch.filter(pc.invert(pc.is_in(keys, value_set=replacement_values)))
                    if not len(batch):
                        continue
                    codes = pc.cast(batch.column("stock_code"), pa.int64()).to_numpy()
                    routing = np.bitwise_and(codes, buckets - 1)
                    for bucket in np.unique(routing):
                        bucket = int(bucket)
                        piece = batch.take(pa.array(np.flatnonzero(routing == bucket)))
                        pending.setdefault(bucket, []).append(piece)
                        sizes[bucket] = sizes.get(bucket, 0) + len(piece)
                        if sizes[bucket] >= 32768:
                            flush(bucket)
                    if rows_processed - last_report >= 1_000_000 or rows_processed == total_rows:
                        progress(phase="merging", merge_stage="partitioning", merge_year=year,
                                 merge_rows_processed=rows_processed, merge_rows_total=total_rows,
                                 detail=f"{year} 年分钟数据已分桶 {rows_processed:,}/{total_rows:,} 行")
                        last_report = rows_processed
        for bucket in list(pending):
            checkpoint()
            flush(bucket)
    finally:
        for writer in writers.values():
            writer.close()
    checkpoint()
    return rows_before, sorted(folder.glob("bucket-*.parquet"))
