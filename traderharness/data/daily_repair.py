"""Repair invalid existing daily rows from a verified bulk historical source.

Snapshot membership is never a historical universe. This prepass does not add
securities or dates, infer suspension, clear gaps, or mutate the canonical file.
The normal full-market discovery and canonical writer follow afterwards.
"""

import hashlib
import tempfile
import time
from pathlib import Path

import duckdb
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from traderharness.data.errors import CancelledError
from traderharness.data.governance import atomic_json
from traderharness.data.minute_pipeline import MinuteCollection


def prefill_existing(pipeline, codes, start, end, *, checkpoint, progress, allow_full_market_archive=True):
    from traderharness.data.daily_pipeline import valid_daily_rows

    result = MinuteCollection()
    providers = [(name, p) for name, p in pipeline.providers.items()
                 if getattr(p, "historical_prefill", False)
                 and (allow_full_market_archive or not getattr(p, "full_market_archive", False))]
    canonical = pipeline.root / "daily.parquet"
    if not providers or not canonical.exists():
        return result
    checkpoint()
    progress(phase="repairing_daily", completed_units=0, total_units=None)
    # A historical range can contain millions of invalid rows. Keep only one
    # Arrow batch and then one security in memory, not the full canonical frame.
    with tempfile.TemporaryDirectory(prefix=".repair-scan-", dir=pipeline.cache) as directory:
        invalid_path = Path(directory) / "invalid.parquet"
        writer = None
        try:
            with duckdb.connect(config={"memory_limit": "512MB", "threads": 2}) as con:
                query = "SELECT * FROM read_parquet(?) WHERE CAST(date AS DATE) BETWEEN ? AND ?"
                args = [str(canonical), start, end]
                if codes:
                    query += " AND stock_code IN (SELECT unnest(?))"
                    args.append(codes)
                for batch in con.execute(query, args).to_arrow_reader(100_000):
                    checkpoint()
                    mask = ~valid_daily_rows(batch.to_pandas())
                    if mask.any():
                        table = pa.Table.from_batches([batch]).filter(pa.array(mask))
                        if writer is None:
                            writer = pq.ParquetWriter(invalid_path, table.schema, compression="zstd")
                        writer.write_table(table)
        finally:
            if writer is not None:
                writer.close()
        if not invalid_path.exists():
            return result
        with duckdb.connect(config={"memory_limit": "512MB", "threads": 2}) as con:
            con.read_parquet(str(invalid_path)).create_view("invalid")
            unresolved = dict(con.execute("SELECT stock_code, count(*) FROM invalid GROUP BY stock_code").fetchall())
            return _repair_invalid(pipeline, providers[0], unresolved, con, start, end, checkpoint, progress)


def _repair_invalid(pipeline, source, unresolved, con, start, end, checkpoint, progress):
    from traderharness.data.daily_pipeline import DAILY_COLUMNS, valid_daily_rows, validate_daily

    result = MinuteCollection()
    total, completed = len(unresolved), 0
    provider_name, provider = source
    provider.checkpoint = checkpoint
    folder = pipeline.cache / "known_row_repairs"
    folder.mkdir(parents=True, exist_ok=True)
    seen = set()
    try:
        for code, frame, error in provider.iter_frames(sorted(unresolved), start, end):
            checkpoint()
            if code not in unresolved:
                raise ValueError("历史整包返回请求范围外证券")
            if code in seen:
                result.failures.append(dict(code=code, error="历史整包重复返回同一证券，未重复写入"))
                continue
            seen.add(code)
            completed += 1
            try:
                if error or frame.empty:
                    raise ValueError(error or "当前整包无此区间，保留未修复状态")
                frame = frame[valid_daily_rows(frame)].copy()
                incoming = validate_daily(frame, code, start, end).set_index("date")
                older = con.execute("SELECT * FROM invalid WHERE stock_code = ?", [code]).df()
                older["date"] = pd.to_datetime(older.date).dt.normalize()
                older = older.set_index("date")
                dates = older.index.intersection(incoming.index)
                if len(dates):
                    # Keep existing names and supplemental fields. Replace the
                    # invalid candle as one provider observation, never splice
                    # arbitrary price/volume fields from several providers.
                    repaired = older.loc[dates].copy()
                    repaired[DAILY_COLUMNS[2:]] = incoming.loc[dates, DAILY_COLUMNS[2:]]
                    if "tradestatus" in repaired:
                        repaired["tradestatus"] = incoming.reindex(columns=["tradestatus"]).loc[dates, "tradestatus"]
                    repaired = repaired.reset_index()
                    validate_daily(repaired, code, start, end)
                    path = folder / f"{code}_{start}_{end}.parquet"
                    temporary = path.with_suffix(".tmp")
                    repaired.to_parquet(temporary, index=False, compression="zstd")
                    temporary.replace(path)
                    atomic_json(path.with_suffix(".json"), dict(
                        version=1, source=provider_name, rows=len(repaired),
                        sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                        scope="invalid_existing_rows_only", historical_universe_verified=False,
                        raw_response=frame.attrs.get("raw_response"), saved_at=time.time(),
                    ))
                    result.paths.append(path)
                    result.rows += len(repaired)
                    unresolved[code] -= len(repaired)
            except (ValueError, KeyError) as exc:
                error = str(exc)
            if unresolved[code]:
                result.failures.append(dict(code=code, unresolved_rows=unresolved[code], error=error or "整包仍有缺口"))
            if completed % 25 == 0 or completed == total:
                progress(phase="repairing_daily", supplier=provider_name, completed_units=completed, total_units=total,
                         validated_rows=result.rows, failed_shards=len(result.failures))
    except CancelledError:
        raise
    except Exception as exc:
        # A failed archive must not disable the independently governed sources.
        result.failures.append(dict(code="__archive__", error=str(exc)))
    for code in sorted(set(unresolved) - seen):
        result.failures.append(dict(code=code, unresolved_rows=unresolved[code],
                                    error="历史整包未返回此证券，不能据此排除历史覆盖"))
    return result
