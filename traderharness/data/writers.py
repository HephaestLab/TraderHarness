"""Idempotent atomic writers for canonical market datasets."""

from __future__ import annotations

import shutil
import tempfile
import uuid
from collections.abc import Iterable
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import duckdb
import pandas as pd

from traderharness.data.min5_clean import MIN5_COLUMNS, clean_min5


@dataclass(frozen=True)
class WriteResult:
    rows_before: int
    rows_after: int

    @property
    def rows_added(self) -> int:
        return self.rows_after - self.rows_before


class TableWriter:
    """Atomic read/merge/deduplicate/write for a single parquet table."""

    def __init__(self, path: str | Path, dedup_keys: Iterable[str]) -> None:
        self.path = Path(path)
        self.dedup_keys = list(dedup_keys)

    def merge(self, delta: pd.DataFrame) -> WriteResult:
        existing = pd.read_parquet(self.path) if self.path.exists() else pd.DataFrame()
        rows_before = len(existing)
        if not existing.empty and not delta.empty:
            delta = self._align_delta_schema(existing, delta)
        combined = pd.concat([existing, delta], ignore_index=True)
        if not combined.empty:
            combined = combined.drop_duplicates(self.dedup_keys, keep="last")
            combined = combined.sort_values(self.dedup_keys).reset_index(drop=True)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(self.path.suffix + ".tmp")
        combined.to_parquet(temporary, index=False, compression="zstd")
        temporary.replace(self.path)
        return WriteResult(rows_before, len(combined))

    @staticmethod
    def _align_delta_schema(existing: pd.DataFrame, delta: pd.DataFrame) -> pd.DataFrame:
        """Coerce provider drift to the installed canonical table schema."""
        aligned = delta.copy()
        for column in existing.columns.intersection(aligned.columns):
            target = existing[column].dtype
            if pd.api.types.is_datetime64_any_dtype(target):
                aligned[column] = pd.to_datetime(aligned[column], errors="coerce")
            elif pd.api.types.is_integer_dtype(target):
                numeric = pd.to_numeric(aligned[column], errors="coerce")
                if numeric.notna().all():
                    aligned[column] = numeric.astype(target)
            elif pd.api.types.is_float_dtype(target):
                aligned[column] = pd.to_numeric(aligned[column], errors="coerce").astype(target)
            elif pd.api.types.is_bool_dtype(target):
                # NumPy bool maps None to False and NaN to True. Retain unknown
                # flags as nulls, including when the installed schema is bool.
                dtype = "boolean" if aligned[column].isna().any() else target
                aligned[column] = aligned[column].astype(dtype)
            elif existing[column].dropna().map(lambda value: isinstance(value, str)).all():
                aligned[column] = aligned[column].map(lambda value: str(value) if pd.notna(value) else value)
        return aligned


class DailyWriter(TableWriter):
    def __init__(self, path: str | Path) -> None:
        super().__init__(path, ["stock_code", "date"])

    def merge_files(self, paths: list[Path], *, checkpoint=lambda: None) -> WriteResult:
        """Atomically merge validated shards without materializing them in pandas.

        Missing supplemental columns retain their previous values. Supplied
        columns replace the observation, including explicit nulls. The caller
        holds the canonical writer lease and validates source/scope beforehand.
        """
        if not paths:
            return WriteResult(0, 0)
        checkpoint()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.parent / f".daily-merge-{uuid.uuid4().hex}.parquet"

        def quote(column):
            return '"' + column.replace('"', '""') + '"'

        try:
            with tempfile.TemporaryDirectory(prefix=".daily-merge-", dir=self.path.parent) as spill:
                with duckdb.connect(config={"memory_limit": "512MB", "threads": 2,
                                            "temp_directory": spill, "preserve_insertion_order": False}) as con:
                    incoming = con.read_parquet([str(p.resolve()) for p in paths],
                                                union_by_name=True, hive_partitioning=False)
                    incoming_columns = incoming.columns
                    if not set(self.dedup_keys) <= set(incoming_columns):
                        raise ValueError("日线分片缺少主键")
                    incoming.create_view("incoming")
                    if con.execute(
                        "SELECT 1 FROM incoming WHERE stock_code IS NULL OR date IS NULL LIMIT 1"
                    ).fetchone():
                        raise ValueError("日线分片主键为空")
                    if con.execute(
                        "SELECT 1 FROM incoming GROUP BY stock_code, date HAVING count(*) > 1 LIMIT 1"
                    ).fetchone():
                        raise ValueError("日线分片主键重复，拒绝不确定覆盖")
                    before = 0
                    if self.path.exists():
                        existing = con.read_parquet(str(self.path), hive_partitioning=False)
                        existing_columns = existing.columns
                        existing.create_view("existing")
                        before = con.execute("SELECT count(*) FROM existing").fetchone()[0]
                        columns = list(dict.fromkeys(existing_columns + incoming_columns))
                        old = ", ".join(f"o.{quote(c)}" if c in existing_columns else f"NULL AS {quote(c)}"
                                        for c in columns)
                        new = ", ".join(f"{'d' if c in incoming_columns else 'o'}.{quote(c)} AS {quote(c)}"
                                        for c in columns)
                        query = (f"SELECT {old} FROM existing o ANTI JOIN incoming d USING (stock_code, date) "
                                 f"UNION ALL SELECT {new} FROM incoming d "
                                 "LEFT JOIN existing o USING (stock_code, date)")
                    else:
                        query = "SELECT * FROM incoming"
                    checkpoint()
                    output = temporary.resolve().as_posix().replace("'", "''")
                    con.execute(f"COPY ({query} ORDER BY stock_code, date) "
                                f"TO '{output}' (FORMAT parquet, COMPRESSION zstd)")
                    after = con.execute("SELECT count(*) FROM read_parquet(?)", [str(temporary)]).fetchone()[0]
                # Close all DuckDB handles before replacing the file on Windows.
                checkpoint()
                temporary.replace(self.path)
            return WriteResult(int(before), int(after))
        finally:
            temporary.unlink(missing_ok=True)


class Min5PartitionWriter:
    """Bounded shard packing and incremental segments with atomic year commits."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)

    _MERGE_BUCKETS = 64

    _CONFLICT = """abs(a.open-b.open)>0.011
        OR abs(a.high-b.high)>0.011
        OR abs(a.low-b.low)>0.011
        OR abs(a.close-b.close)>0.011
        OR abs(a.volume-b.volume)>100+abs(a.volume)*0.001
        OR abs(a.amount-b.amount)>1+abs(a.amount)*0.005"""

    @dataclass
    class Prepared:
        path: Path
        folder: Path
        paths: list[Path]
        checkpoint: object
        conflicts_checked: bool = False
        progress: object = None

    @staticmethod
    def _connect(folder):
        spill = Path(folder) / "spill"
        spill.mkdir(parents=True, exist_ok=True)
        return duckdb.connect(config={"memory_limit": "512MB", "threads": 2,
                                      "temp_directory": str(spill), "preserve_insertion_order": False})

    def _recover_transactions(self):
        """Restore an interrupted directory swap before reading old candles.

        Only paths named in this writer's strict journal format are eligible
        for cleanup. Unrecognized hidden files remain untouched for inspection.
        The caller already holds the dataset writer lease.
        """
        import json
        import re

        for journal in self.root.glob(".year=*-commit.json"):
            match = re.fullmatch(r"\.year=(\d{4})-commit\.json", journal.name)
            if not match:
                continue
            year = int(match.group(1))
            record = json.loads(journal.read_text(encoding="utf-8"))
            if (record.get("version") != 1 or record.get("year") != year
                    or not re.fullmatch(rf"\.year={year}-[0-9a-f]{{32}}", record.get("temporary", ""))
                    or not re.fullmatch(rf"\.year={year}-backup-[0-9a-f]{{32}}", record.get("backup", ""))):
                raise ValueError(f"分钟提交恢复记录无效，已保留文件：{journal}")
            target = self.root / f"year={year}"
            temporary, backup = self.root / record["temporary"], self.root / record["backup"]
            if any(path.resolve().parent != self.root.resolve() for path in (target, temporary, backup)):
                raise ValueError(f"分钟提交恢复目录超出数据目录，已保留文件：{journal}")
            if not target.exists() and backup.exists():
                backup.rename(target)
            # If the target exists, either the new year was already installed
            # or the old year was restored. Both are complete year directories.
            if backup.exists():
                shutil.rmtree(backup)
            if temporary.exists():
                shutil.rmtree(temporary)
            journal.unlink()

    @contextmanager
    def prepared_files(self, paths, *, checkpoint=lambda: None, progress=lambda **kw: None):
        """Open each original once and pack small shards into large row groups.

        The returned file includes original paths so conflict isolation rejects
        a whole source shard. Reuse this context for isolate, merge and ledger
        clearing; none of those steps needs to reopen the original tiny files.
        """
        if isinstance(paths, self.Prepared):
            yield paths
            return
        self._recover_transactions()
        import pyarrow as pa
        import pyarrow.compute as pc
        import pyarrow.parquet as pq

        paths = list(dict.fromkeys(Path(p) for p in paths))
        self.root.parent.mkdir(parents=True, exist_ok=True)
        schema = pa.schema([
            ("stock_code", pa.string()), ("date", pa.timestamp("ns")), ("datetime", pa.timestamp("ns")),
            *[(name, pa.float64()) for name in ("open", "high", "low", "close", "volume", "amount")],
            ("data_source", pa.string()), ("quality_version", pa.int32()),
            ("year", pa.int32()), ("_source_path", pa.string()),
        ])
        with tempfile.TemporaryDirectory(prefix=".min5-prepared-", dir=self.root.parent) as directory:
            folder = Path(directory)
            packed = folder / "incoming.parquet"
            pending, count = [], 0
            progress(phase="packing_shards", merge_input_done=0, merge_input_total=len(paths))
            with pq.ParquetWriter(packed, schema, compression="zstd") as output:
                for done, path in enumerate(paths, 1):
                    checkpoint()
                    with pq.ParquetFile(path) as source:
                        names = source.schema_arrow.names
                        missing = set(MIN5_COLUMNS) - set(names)
                        if missing:
                            raise ValueError(f"分钟分片缺少字段：{path.name} {sorted(missing)}")
                        columns = [name for name in schema.names
                                   if name in names and name not in {"year", "_source_path"}]
                        for batch in source.iter_batches(batch_size=65536, columns=columns):
                            checkpoint()
                            arrays = []
                            for field in schema:
                                if field.name == "_source_path":
                                    value = pa.repeat(str(path.resolve()), len(batch))
                                elif field.name == "year":
                                    value = pc.cast(pc.year(batch.column("datetime")), pa.int32())
                                elif field.name in batch.schema.names:
                                    value = pc.cast(batch.column(field.name), field.type)
                                    if field.name in {"data_source", "quality_version"}:
                                        value = pc.fill_null(value, "unknown" if field.name == "data_source" else 0)
                                else:
                                    value = pa.repeat("unknown" if field.name == "data_source" else 0, len(batch))
                                    value = pc.cast(value, field.type)
                                arrays.append(value)
                            normalized = pa.RecordBatch.from_arrays(arrays, schema=schema)
                            # Keep zero-volume observations through conflict
                            # isolation, as the original source-file scan did.
                            # Only the final canonical projection excludes them.
                            pending.append(normalized)
                            count += len(normalized)
                            if count >= 65536:
                                output.write_table(pa.Table.from_batches(pending, schema=schema).combine_chunks(),
                                                   row_group_size=65536)
                                pending, count = [], 0
                    if done % 250 == 0 or done == len(paths):
                        progress(phase="packing_shards", merge_input_done=done, merge_input_total=len(paths))
                if pending:
                    output.write_table(pa.Table.from_batches(pending, schema=schema).combine_chunks(),
                                       row_group_size=65536)
            checkpoint()
            yield self.Prepared(packed, folder, paths, checkpoint, progress=progress)

    def _find_conflicts(self, prepared):
        from traderharness.data.minute_storage import (
            canonical_files,
            incoming_bounds,
            incoming_presence_keys,
            select_files,
        )

        conflicts = []
        with self._connect(prepared.folder) as con:
            con.read_parquet(str(prepared.path), hive_partitioning=False).create_view("incoming")
            duplicate_conflicts = con.execute(f"""SELECT a._source_path, a.stock_code,
                CAST(a.datetime AS DATE), min(a.datetime)
                FROM incoming a JOIN incoming b ON a.stock_code=b.stock_code AND a.datetime=b.datetime
                WHERE {self._CONFLICT} GROUP BY 1,2,3""").fetchall()
            for filename, code, day, timestamp in duplicate_conflicts:
                conflicts.append(dict(path=filename, code=code, date=str(day), start=str(day), end=str(day),
                    error=f"输入分钟分片互相冲突：{code} {timestamp}；已隔离所有冲突分片，需核验来源"))
            years = [r[0] for r in con.execute("SELECT DISTINCT year FROM incoming ORDER BY 1").fetchall()]
            for year in years:
                prepared.checkpoint()
                existing = select_files(canonical_files(self.root),
                    bounds=incoming_bounds(prepared.path, int(year)),
                    presence_keys=incoming_presence_keys(prepared.path, int(year), checkpoint=prepared.checkpoint),
                    checkpoint=prepared.checkpoint).affected
                if not existing:
                    continue
                con.read_parquet([str(p.resolve()) for p in existing], hive_partitioning=False,
                                 union_by_name=True, filename=True).create_view("existing", replace=True)
                misplaced = [str(path.resolve()) for path in existing
                             if path.parent.resolve() != (self.root / f"year={year}").resolve()]
                misplaced_condition = ""
                if misplaced:
                    con.register("misplaced", pd.DataFrame({"filename": misplaced}))
                    misplaced_condition = " OR b.filename IN (SELECT filename FROM misplaced)"
                rows = con.execute(f"""SELECT a._source_path, a.stock_code, CAST(a.datetime AS DATE), min(a.datetime)
                    FROM incoming a JOIN existing b ON a.stock_code=b.stock_code AND a.datetime=b.datetime
                    WHERE a.year={int(year)} AND ({self._CONFLICT}{misplaced_condition}) GROUP BY 1,2,3""").fetchall()
                for filename, code, day, timestamp in rows:
                    conflicts.append(dict(path=filename, code=code, date=str(day), start=str(day), end=str(day),
                        error=f"新旧分钟数据冲突：{code} {timestamp}；已隔离此分片并保留原文件，需核验来源"))
        return conflicts

    def isolate_conflicts(self, paths):
        """Keep unrelated validated shards usable when one security conflicts.

        The caller holds the dataset writer lease. Original canonical candles
        and all incoming evidence remain intact; unresolved conflicts block
        preflight for their dates until reviewed.
        """
        from traderharness.data.minute_conflicts import record_conflicts
        with self.prepared_files(paths) as prepared:
            conflicts = self._find_conflicts(prepared)
            if conflicts:
                record_conflicts(self.root.parent, conflicts)
                filtered = prepared.folder / f"accepted-{uuid.uuid4().hex}.parquet"
                with self._connect(prepared.folder) as con:
                    con.register("rejected", pd.DataFrame({"path": sorted({row["path"] for row in conflicts})}))
                    con.execute(f"""COPY (SELECT * FROM read_parquet('{self._sql_path(prepared.path)}')
                        WHERE _source_path NOT IN (SELECT path FROM rejected))
                        TO '{self._sql_path(filtered)}' (FORMAT parquet, COMPRESSION zstd)""")
                prepared.path = filtered
            rejected = {Path(row["path"]).resolve() for row in conflicts}
            prepared.paths = [path for path in prepared.paths if path.resolve() not in rejected]
            prepared.conflicts_checked = True
            by_path = {}
            for row in conflicts:
                if row["path"] not in by_path:
                    by_path[row["path"]] = dict(row)
                else:
                    item = by_path[row["path"]]
                    item["start"], item["end"] = min(item["start"], row["date"]), max(item["end"], row["date"])
            return prepared.paths, list(by_path.values())

    @staticmethod
    def _sql_path(path: Path) -> str:
        return path.resolve().as_posix().replace("'", "''")

    @staticmethod
    def _projection(available):
        columns = list(MIN5_COLUMNS)
        columns.append(
            "coalesce(CAST(data_source AS VARCHAR), 'unknown') AS data_source"
            if "data_source" in available
            else "'unknown' AS data_source"
        )
        columns.append(
            "coalesce(TRY_CAST(quality_version AS INTEGER), 0) AS quality_version"
            if "quality_version" in available
            else "0 AS quality_version"
        )
        return ", ".join(columns)

    def merge(self, delta: pd.DataFrame) -> WriteResult:
        cleaned = clean_min5(delta)
        if cleaned.empty:
            return WriteResult(0, 0)

        self.root.mkdir(parents=True, exist_ok=True)
        staging_file = self.root.parent / f".min5-delta-{uuid.uuid4().hex}.parquet"
        cleaned.to_parquet(staging_file, index=False, compression="zstd")

        try:
            with self.prepared_files([staging_file]) as prepared:
                # The legacy DataFrame API explicitly replaces cleaned rows.
                prepared.conflicts_checked = True
                return self.merge_files(prepared)
        finally:
            staging_file.unlink(missing_ok=True)

    def merge_files(self, paths, *, checkpoint=lambda: None) -> WriteResult:
        """Stream validated shards with DuckDB, avoiding a whole-market DataFrame.

        A conflicting existing observation requires review instead of silent
        replacement. The caller owns the canonical dataset writer lease.
        """
        self.root.mkdir(parents=True, exist_ok=True)
        with self.prepared_files(paths, checkpoint=checkpoint) as prepared:
            if not prepared.paths:
                return WriteResult(0, 0)
            if not prepared.conflicts_checked:
                conflicts = self._find_conflicts(prepared)
                if conflicts:
                    raise ValueError(f"新旧分钟数据冲突，已保留分片并停止覆盖：{conflicts[0]['error']}")
            with self._connect(prepared.folder) as con:
                years = [r[0] for r in con.execute(
                    "SELECT DISTINCT year FROM read_parquet(?) WHERE volume > 0 ORDER BY 1",
                    [str(prepared.path)]).fetchall()]
            before, after = 0, 0
            for year in years:
                prepared.checkpoint()
                old, new = self._rebuild_year(int(year), prepared.path, checkpoint=prepared.checkpoint,
                                              spill=prepared.folder, progress=prepared.progress)
                before, after = before + old, after + new
            return WriteResult(before, after)

    def replace_days(self, paths, keys, *, checkpoint=lambda: None, progress=lambda **kw: None,
                     preserve_replacement_rows=False) -> WriteResult:
        """Replace explicit complete stock/day keys after the caller's approval.

        This is the storage primitive for the governed repair/restore service.
        The caller owns validation, archived evidence and the writer lease.
        All input keys must exactly match the declared scope. Outside that
        scope even existing duplicates survive. Restore can retain original
        zero-volume rows and duplicates with ``preserve_replacement_rows``.
        """
        import re

        keys = {(str(code), str(day)) for code, day in keys}
        if not keys or any(not re.fullmatch(r"\d{6}", code)
                           or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day) for code, day in keys):
            raise ValueError("Invalid minute replacement scope")
        for _, day in keys:
            pd.Timestamp(day)
        self.root.mkdir(parents=True, exist_ok=True)
        with self.prepared_files(paths, checkpoint=checkpoint, progress=progress) as prepared:
            with self._connect(prepared.folder) as con:
                actual = con.execute("SELECT DISTINCT stock_code, CAST(datetime AS DATE) "
                                     "FROM read_parquet(?)", [str(prepared.path)]).fetchall()
                actual_keys = {(str(code), str(day)) for code, day in actual}
                if actual_keys != keys:
                    raise ValueError("Minute replacement input does not exactly match scope")
                if not preserve_replacement_rows and con.execute(
                    "SELECT 1 FROM read_parquet(?) WHERE volume IS NULL OR volume <= 0 LIMIT 1",
                    [str(prepared.path)]).fetchone():
                    raise ValueError("Minute replacement scope contains nonpositive candidate rows")
            before, after = 0, 0
            for year in sorted({int(day[:4]) for _, day in keys}):
                old, new = self._rebuild_year(year, prepared.path, checkpoint=prepared.checkpoint,
                    spill=prepared.folder, progress=prepared.progress,
                    replacement_keys={(code, day) for code, day in keys if int(day[:4]) == year},
                    preserve_replacement_rows=preserve_replacement_rows)
                before, after = before + old, after + new
            return WriteResult(before, after)

    def _rebuild_year(self, year: int, staging_file: Path, *, checkpoint=lambda: None,
                      spill=None, progress=None, replacement_keys=None,
                      preserve_replacement_rows=False) -> tuple[int, int]:
        from traderharness.data.minute_merge import partition_year
        from traderharness.data.minute_storage import (
            compact_segments,
            incoming_bounds,
            incoming_presence_keys,
            retain_file,
            select_files,
        )

        target = self.root / f"year={year}"
        temporary = self.root / f".year={year}-{uuid.uuid4().hex}"
        backup = self.root / f".year={year}-backup-{uuid.uuid4().hex}"
        journal = self.root / f".year={year}-commit.json"
        temporary.mkdir(parents=True)
        progress = progress or (lambda **kw: None)

        try:
            columns = ", ".join([*MIN5_COLUMNS, "data_source", "quality_version"])
            existing = sorted(target.glob("*.parquet"))
            selected = select_files(existing, bounds=incoming_bounds(staging_file, year),
                                    keys=replacement_keys,
                                    presence_keys=(incoming_presence_keys(staging_file, year, checkpoint=checkpoint)
                                                   if replacement_keys is None else None),
                                    normalize_legacy=True, checkpoint=checkpoint)
            for path in selected.untouched:
                checkpoint()
                retain_file(path, temporary / path.name)
            progress(phase="merging", merge_stage="selecting", merge_year=year,
                     merge_retained_files=len(selected.untouched),
                     merge_rewritten_files=len(selected.affected),
                     merge_retained_rows=selected.untouched_rows,
                     detail=f"{year} 年复用 {len(selected.untouched)} 个未变化分片")
            with tempfile.TemporaryDirectory(prefix="buckets-", dir=spill or temporary) as bucket_folder:
                _, inputs = partition_year(selected.affected, staging_file, year, bucket_folder,
                    buckets=self._MERGE_BUCKETS, checkpoint=checkpoint, progress=progress,
                    replacement_keys=replacement_keys, preserve_replacement_rows=preserve_replacement_rows)
                rows_before, rows_after = selected.rows_before, selected.untouched_rows
                generated = []
                # One security never spans work buckets. A window therefore sees
                # only a bounded fraction of the year; output files together
                # are still one year-local, atomic canonical replacement.
                with self._connect(bucket_folder) as con:
                    for done, source in enumerate(inputs, 1):
                        checkpoint()
                        output = temporary / source.name.replace("bucket-", "part-")
                        if output.exists():
                            output = temporary / f"part-{uuid.uuid4().hex}-{source.stem}.parquet"
                        relation = f"read_parquet('{self._sql_path(source)}')"
                        dedup = """QUALIFY row_number() OVER (
                                PARTITION BY stock_code, datetime
                                ORDER BY _priority DESC, volume DESC
                            ) = 1"""
                        if replacement_keys:
                            incoming = f"SELECT {columns} FROM {relation} WHERE _priority=1"
                            if not preserve_replacement_rows:
                                incoming += f" {dedup}"
                            query = f"SELECT {columns} FROM {relation} WHERE _priority=0 UNION ALL {incoming}"
                        else:
                            query = f"SELECT {columns} FROM {relation} {dedup}"
                        con.execute(f"COPY ({query}) TO '{self._sql_path(output)}' "
                                    "(FORMAT parquet, COMPRESSION zstd)")
                        generated.append(output)
                        import pyarrow.parquet as pq
                        with pq.ParquetFile(output) as result:
                            rows_after += result.metadata.num_rows
                        # No later bucket needs this temporary input.
                        source.unlink()
                        checkpoint()
                        progress(phase="merging", merge_stage="deduplicating", merge_year=year,
                                 merge_buckets_done=done, merge_buckets_total=len(inputs),
                                 detail=f"{year} 年分钟数据已合并 {done}/{len(inputs)} 个证券桶")
                # A fresh daily append should add one segment, not 64 tiny
                # files. Keep bounded buckets for overlapping legacy rebuilds.
                if not selected.affected and len(generated) > 1:
                    compact_segments(generated, temporary / f"part-delta-{uuid.uuid4().hex}.parquet",
                                     checkpoint=checkpoint)
        except BaseException:
            if temporary.exists():
                shutil.rmtree(temporary)
            raise

        try:
            checkpoint()
            from traderharness.data.governance import atomic_json
            atomic_json(journal, {"version": 1, "year": year,
                                  "temporary": temporary.name, "backup": backup.name})
            if target.exists():
                target.rename(backup)
            temporary.rename(target)
        except BaseException:
            if target.exists() and backup.exists():
                shutil.rmtree(target)
            if backup.exists():
                backup.rename(target)
            raise
        finally:
            if temporary.exists():
                shutil.rmtree(temporary)
            # Keep the recovery journal if restoring the old directory failed.
            if not backup.exists():
                journal.unlink(missing_ok=True)
        # The commit boundary has passed. Cleanup must never roll a complete
        # new year back to an old backup that might already be partly removed.
        if backup.exists():
            try:
                shutil.rmtree(backup)
            except OSError:
                import logging
                logging.getLogger(__name__).warning("分钟新年度已提交，旧备份清理待下次恢复：%s", backup)
        if not backup.exists():
            journal.unlink(missing_ok=True)
        return int(rows_before), int(rows_after)
