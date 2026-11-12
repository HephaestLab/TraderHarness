"""Bounded canonical daily inventory, independent of source coverage claims."""

from pathlib import Path

import duckdb
import pyarrow.parquet as pq


def daily_metadata_summary(root):
    """Read whole-table counts/bounds while the caller holds its writer lease.

    Only the code and date columns are scanned. Inventory does not certify the
    required stock/day scope or economic quality; those use separate checks.
    """
    path = Path(root) / 'daily.parquet'
    if not path.is_file():
        return None
    before = path.stat()
    parquet = pq.ParquetFile(path)
    if not {'stock_code', 'date'} <= set(parquet.schema.names):
        raise ValueError('日线库存缺少 stock_code/date 字段')
    with duckdb.connect(config={'memory_limit': '512MB', 'threads': 2}) as con:
        rows, stocks, first, last = con.execute('''SELECT count(*),count(DISTINCT stock_code),
            min(CAST(date AS DATE)),max(CAST(date AS DATE)) FROM read_parquet(?)''', [str(path)]).fetchone()
    after = path.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise RuntimeError('日线在库存统计期间发生变化，未写入过期元数据')
    return dict(total_rows=rows, stock_count=stocks,
                date_range=[str(first), str(last)] if first is not None else [])
