"""Evidence-bound replacement of invalid whole security-days.

Ordinary conflicting valid observations remain quarantined. This path only
repairs a recorded bad canonical day, archives both versions before writing,
and revalidates against the current daily anchor while holding the writer lease.
"""

from __future__ import annotations

import hashlib
import inspect
import json
import re
import tempfile
import time
import uuid
from pathlib import Path

import duckdb
import pandas as pd

from traderharness.data.governance import atomic_json
from traderharness.data.minute_conflicts import read_conflicts
from traderharness.data.minute_gaps import clear_minute_gaps, proven_quality_gap_keys, update_minute_gaps
from traderharness.data.minute_quality import QUALITY_VERSION, validate_minute_shard

# These cap materialized frames and per-revision fingerprints, not total RSS:
# source/key metadata, Python objects and writer buffers also consume memory.
MAX_REPAIR_DAYS = 4096
MAX_REPAIR_ROWS = 262144


def _sha(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for part in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(part)
    return digest.hexdigest()


def _days(root, keys, *, daily=False):
    paths = [Path(root) / "daily.parquet"] if daily else []
    if not daily:
        from traderharness.data.minute_storage import canonical_files, select_files

        paths = select_files(canonical_files(Path(root) / "5min_clean"), keys=keys).affected
    if not paths:
        return pd.DataFrame()
    field = "date" if daily else "datetime"
    first, last = min(day for _, day in keys), max(day for _, day in keys)
    with duckdb.connect(config={"memory_limit": "256MB", "threads": 2}) as con:
        con.read_parquet([str(path) for path in paths], hive_partitioning=False,
                         union_by_name=True).create_view("observations")
        con.register("scope", pd.DataFrame(sorted(keys), columns=["code", "day"]))
        # Explicit bounds enable row-group pruning in addition to the key join.
        query = (f"FROM observations o JOIN scope s "
                 f"ON o.stock_code=s.code AND CAST(o.{field} AS DATE)=CAST(s.day AS DATE) "
                 f"WHERE o.{field}>=CAST(? AS DATE) AND o.{field}<CAST(? AS DATE)+INTERVAL 1 DAY")
        if con.execute("SELECT count(*) " + query, [first, last]).fetchone()[0] > MAX_REPAIR_ROWS:
            raise ValueError("Minute repair materialization exceeds row limit; evidence retained")
        return con.execute("SELECT o.* " + query, [first, last]).df()


def _fingerprint(frame):
    if len(frame) > MAX_REPAIR_ROWS:
        raise ValueError("Minute repair fingerprint exceeds row limit; evidence retained")
    columns = ["stock_code", "date", "datetime", "open", "high", "low", "close", "volume", "amount",
               "data_source", "quality_version"]
    value = frame.copy()
    for name in ("data_source", "quality_version"):
        if name not in value:
            value[name] = "unknown" if name == "data_source" else 0
        value[name] = value[name].fillna("unknown" if name == "data_source" else 0)
    for name in ("date", "datetime"):
        value[name] = pd.to_datetime(value[name])
    for name in ("open", "high", "low", "close", "volume", "amount"):
        value[name] = value[name].astype(float)
    value["quality_version"] = value["quality_version"].astype(int)
    value = value[columns].sort_values(columns, kind="stable").reset_index(drop=True)
    return hashlib.sha256(value.to_json(orient="split", date_format="iso", date_unit="ns").encode()).hexdigest()


def _clear_resolved(root, keys):
    # Caller holds the canonical lease, also used by all conflict writers.
    known = read_conflicts(root)
    for code, day in keys:
        known.pop(f"{code}_{day}", None)
    atomic_json(Path(root) / ".minute_shards/conflicts.json", known)
    clear_minute_gaps(root, keys)


def _verify_archive(folder, manifest):
    for name in ("old", "new", "anchor"):
        path = folder / f"{name}.parquet"
        if not path.is_file() or _sha(path) != manifest[f"{name}_sha256"]:
            raise ValueError(f"Minute revision {name} hash mismatch; original evidence retained")


def recover_revisions(root):
    """Finish ledger bookkeeping after a committed write interrupted the caller."""
    for path in sorted((Path(root) / ".minute_revisions").glob("*/manifest.json")):
        manifest = json.loads(path.read_text(encoding="utf-8"))
        status = manifest.get("status")
        if status not in {"prepared", "restore_prepared"}:
            continue
        _verify_archive(path.parent, manifest)
        keys = {tuple(key) for key in manifest["keys"]}
        current = _days(root, keys)
        actual = _fingerprint(current) if not current.empty else None
        if status == "restore_prepared":
            if actual == manifest["old_fingerprint"]:
                manifest.update(status="restored", recovered_at=time.time())
                atomic_json(path, manifest)
            elif actual != manifest["new_fingerprint"]:
                raise ValueError("Interrupted minute restore conflicts with current data; revision retained")
            continue
        if actual == manifest["new_fingerprint"]:
            anchor = _days(root, keys, daily=True)
            for (code, day), group in current.groupby(["stock_code", pd.to_datetime(current.datetime).dt.date]):
                validate_minute_shard(group, anchor, code, day, day)
            _clear_resolved(root, keys)
            manifest.update(status="committed", recovered_at=time.time())
            atomic_json(path, manifest)
        elif actual == manifest["old_fingerprint"]:
            manifest.update(status="not_applied", recovered_at=time.time())
            atomic_json(path, manifest)
        else:
            raise ValueError("Interrupted minute repair conflicts with current data; revision retained")


def _plan_batches(root, con, checkpoint):
    """Read narrow key counts; never fetch an entire month's candle frame."""
    from traderharness.data.minute_storage import canonical_files, select_files

    counts = con.execute("SELECT stock_code,trade_day,new_rows FROM candidate_keys").fetchall()
    keys = {(code, str(day)) for code, day, _ in counts}
    if not keys:
        return []
    selection = dict(keys=keys)
    # A worker already collecting under the previous writer may late-import
    # this module while retaining the previous storage function in memory.
    if "checkpoint" in inspect.signature(select_files).parameters:
        selection["checkpoint"] = checkpoint
    checkpoint()
    paths = select_files(canonical_files(root / "5min_clean"), **selection).affected
    checkpoint()
    old_counts = {}
    if paths:
        con.read_parquet([str(path) for path in paths], hive_partitioning=False,
                         union_by_name=True, filename=True).create_view("old_for_plan")
        join = ("FROM old_for_plan o JOIN candidate_keys k ON o.stock_code=k.stock_code "
                "AND CAST(o.datetime AS DATE)=k.trade_day")
        locations = con.execute("SELECT DISTINCT filename,year(datetime) " + join).fetchall()
        if any(Path(path).parent.resolve() != (root / "5min_clean" / f"year={year}").resolve()
               for path, year in locations):
            raise ValueError("Minute repair found a misplaced canonical day; retained for reviewed migration")
        old_counts = {(code, day): (rows, path) for code, day, rows, path in con.execute(
            "SELECT o.stock_code,k.trade_day,count(*),min(filename) " + join + " GROUP BY 1,2").fetchall()}
    ordered = []
    for code, day, new_rows in counts:
        old_rows, first_path = old_counts.get((code, day), (0, ""))
        if max(new_rows, old_rows) > MAX_REPAIR_ROWS:
            raise ValueError(f"Minute repair {code}/{day} exceeds single-day row limit; evidence retained")
        ordered.append((first_path, code, str(day), new_rows, old_rows))
    # Only ordering uses the first old file. A cross-file key still loads and
    # replaces every actual observation, including duplicates in other files.
    ordered.sort()
    batches, batch, incoming_rows, old_rows = [], [], 0, 0
    for _, code, day, new_count, old_count in ordered:
        checkpoint()
        if batch and (len(batch) >= MAX_REPAIR_DAYS or incoming_rows + new_count > MAX_REPAIR_ROWS
                      or old_rows + old_count > MAX_REPAIR_ROWS):
            batches.append(batch)
            batch, incoming_rows, old_rows = [], 0, 0
        batch.append((code, day))
        incoming_rows += new_count
        old_rows += old_count
    if batch:
        batches.append(batch)
    return batches


def _repair_batch(root, writer, incoming, result, year_rows, input_hashes, *, checkpoint, progress):
    keys = set(zip(incoming.stock_code, pd.to_datetime(incoming.datetime).dt.date.astype(str), strict=True))
    paths = sorted(set(incoming.pop("filename")))
    old, anchor = _days(root, keys), _days(root, keys, daily=True)
    old_groups = dict(iter(old.groupby(["stock_code", pd.to_datetime(old.datetime).dt.date]))) if not old.empty else {}
    anchor_groups = dict(iter(anchor.groupby("stock_code"))) if not anchor.empty else {}
    replacements, originals, reasons = [], [], {}
    for (code, day), group in incoming.groupby(["stock_code", pd.to_datetime(incoming.datetime).dt.date]):
        checkpoint()
        prior = old_groups.get((code, day))
        if prior is None:
            continue
        selected_anchor = anchor_groups.get(code, anchor.iloc[:0])
        validated, _ = validate_minute_shard(group, selected_anchor, code, day, day)
        try:
            validate_minute_shard(prior, selected_anchor, code, day, day)
        except ValueError as exc:
            replacements.append(validated)
            originals.append(prior)
            reasons[f"{code}|{day}"] = str(exc)
    if not replacements:
        return set()
    replacement, original = pd.concat(replacements, ignore_index=True), pd.concat(originals, ignore_index=True)
    repaired_keys = set()
    # Each revision has one atomic storage transaction. Never mark a multi-year
    # partially installed replacement as a single complete revision.
    for year, new_year in replacement.groupby(replacement.datetime.dt.year):
        checkpoint()
        old_year = original[pd.to_datetime(original.datetime).dt.year.eq(year)]
        keys = set(zip(new_year.stock_code, new_year.datetime.dt.date.astype(str), strict=True))
        revision = uuid.uuid4().hex
        folder = root / ".minute_revisions" / revision
        folder.mkdir(parents=True)
        old_year.to_parquet(folder / "old.parquet", index=False, compression="zstd")
        new_year.to_parquet(folder / "new.parquet", index=False, compression="zstd")
        _days(root, keys, daily=True).to_parquet(folder / "anchor.parquet", index=False, compression="zstd")
        for path in paths:
            if path not in input_hashes:
                input_hashes[path] = _sha(path)
        manifest = dict(version=1, id=revision, status="prepared", created_at=time.time(), keys=sorted(keys),
                        reason={f"{c}|{d}": reasons[f"{c}|{d}"] for c, d in keys}, quality_version=QUALITY_VERSION,
                        batch_limits=dict(security_days=MAX_REPAIR_DAYS, rows=MAX_REPAIR_ROWS),
                        old_fingerprint=_fingerprint(old_year), new_fingerprint=_fingerprint(new_year),
                        input_evidence=[dict(path=str(Path(p).resolve()), sha256=input_hashes[p]) for p in paths],
                        **{f"{name}_sha256": _sha(folder / f"{name}.parquet") for name in ("old", "new", "anchor")})
        atomic_json(folder / "manifest.json", manifest)
        progress(phase="repairing", repair_days=len(keys), repair_revision=revision)
        merged = writer.replace_days([folder / "new.parquet"], keys, checkpoint=checkpoint, progress=progress)
        # Physical replacement has happened even if the subsequent read/hash
        # check fails. Keep it distinct from a verified repair: the prepared
        # revision and all gap ledgers remain until verification succeeds.
        progress(committed_rows=result["rows_repaired"] + len(new_year),
                 committed_rows_added=result["rows_added"] + merged.rows_added,
                 repair_revisions=[*result["revisions"], revision], repair_verification_pending=True)
        current = _days(root, keys)
        if _fingerprint(current) != manifest["new_fingerprint"]:
            raise ValueError("Minute repair post-write fingerprint mismatch; revision retained")
        # The replacement is already canonical. Publish that fact before
        # bookkeeping that may fail; a negative net row count is still progress.
        result["repaired_days"] += len(keys)
        result["rows_repaired"] += len(new_year)
        result["revisions"].append(revision)
        result["rows_added"] += merged.rows_added
        year_rows[int(year)] = merged.rows_after
        result["rows_after"] = sum(year_rows.values())
        progress(committed_rows=result["rows_repaired"], committed_rows_added=result["rows_added"],
                 rows_repaired=result["rows_repaired"], repaired_days=result["repaired_days"],
                 repair_revisions=list(result["revisions"]), repair_verification_pending=False)
        _clear_resolved(root, keys)
        manifest.update(status="committed", committed_at=time.time())
        atomic_json(folder / "manifest.json", manifest)
        repaired_keys.update(keys)
    return repaired_keys


def repair_invalid_days(root, writer, paths, *, checkpoint=lambda: None, progress=lambda **kw: None):
    """Bounded whole-day revisions; caller owns the canonical writer lease."""
    root = Path(root)
    if MAX_REPAIR_DAYS < 1 or MAX_REPAIR_ROWS < 1:
        raise ValueError("Minute repair batch limits must be positive")
    writer._recover_transactions()
    recover_revisions(root)
    tracked = proven_quality_gap_keys(root) | {
        (row["code"], row["date"]) for row in read_conflicts(root).values()
    }
    result = dict(repaired_days=0, rows_repaired=0, revisions=[], rows_added=0,
                  rows_after=0, committed_input_paths=[])
    if not tracked or not paths:
        return result
    with tempfile.TemporaryDirectory(prefix=".minute-repair-input-", dir=root) as temporary:
        with duckdb.connect(config={"memory_limit": "256MB", "threads": 1, "temp_directory": temporary,
                                    "preserve_insertion_order": False}) as con:
            con.read_parquet([str(p) for p in paths], hive_partitioning=False,
                             union_by_name=True, filename=True).create_view("incoming_files")
            con.register("tracked", pd.DataFrame(sorted(tracked), columns=["code", "day"]))
            con.execute("CREATE TEMP TABLE candidate_keys AS SELECT i.stock_code,CAST(i.datetime AS DATE) "
                        "AS trade_day,count(*) AS new_rows FROM incoming_files i JOIN tracked t "
                        "ON i.stock_code=t.code AND CAST(i.datetime AS DATE)=CAST(t.day AS DATE) GROUP BY 1,2")
            batches = _plan_batches(root, con, checkpoint)
            if not batches:
                return result
            checkpoint()
            staging = Path(temporary) / "incoming.parquet"
            escaped = staging.as_posix().replace("'", "''")
            con.execute("COPY (SELECT i.* FROM incoming_files i JOIN candidate_keys k "
                        "ON i.stock_code=k.stock_code AND CAST(i.datetime AS DATE)=k.trade_day "
                        f"ORDER BY i.stock_code,i.datetime) TO '{escaped}' "
                        "(FORMAT PARQUET, COMPRESSION ZSTD, ROW_GROUP_SIZE 4096)")
            repaired_keys, year_rows, input_hashes = set(), {}, {}
            for index, batch in enumerate(batches):
                checkpoint()
                progress(phase="repairing", repair_batch=index+1, repair_batches=len(batches))
                con.register("batch_keys", pd.DataFrame(batch, columns=["code", "day"]))
                incoming = con.execute("SELECT i.* FROM read_parquet(?) i JOIN batch_keys b "
                                       "ON i.stock_code=b.code AND CAST(i.datetime AS DATE)=CAST(b.day AS DATE)",
                                       [str(staging)]).df()
                if len(incoming) > MAX_REPAIR_ROWS:
                    raise ValueError("Minute repair staged rows exceed batch limit")
                repaired_keys.update(_repair_batch(root, writer, incoming, result, year_rows, input_hashes,
                                                   checkpoint=checkpoint, progress=progress))
                del incoming
            if repaired_keys:
                con.register("repaired_keys", pd.DataFrame(sorted(repaired_keys), columns=["code", "day"]))
                # Include every input day, not only tracked candidates. A mixed
                # file stays eligible for the subsequent normal merge.
                committed = con.execute("SELECT filename FROM incoming_files i LEFT JOIN repaired_keys r "
                                        "ON i.stock_code=r.code AND CAST(i.datetime AS DATE)=CAST(r.day AS DATE) "
                                        "GROUP BY filename HAVING count(*)>0 "
                                        "AND count(*) FILTER(WHERE r.code IS NULL)=0").fetchall()
                result["committed_input_paths"] = sorted(str(Path(path).resolve()) for (path,) in committed)
    return result


def restore_revision(root, revision, *, checkpoint=lambda: None):
    """Explicit local rollback; restore old failures as failures, never as ready."""
    from traderharness.data.write_lock import CanonicalWriteLock
    from traderharness.data.writers import Min5PartitionWriter

    if not re.fullmatch("[0-9a-f]{32}", revision):
        raise ValueError("Invalid minute revision id")
    root = Path(root)
    with CanonicalWriteLock(root, checkpoint):
        writer = Min5PartitionWriter(root / "5min_clean")
        writer._recover_transactions()
        recover_revisions(root)
        folder = root / ".minute_revisions" / revision
        manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
        _verify_archive(folder, manifest)
        if manifest.get("status") not in {"committed", "restore_prepared"}:
            raise ValueError("Only a committed revision can be restored")
        keys = {tuple(key) for key in manifest["keys"]}
        if _fingerprint(_days(root, keys)) != manifest["new_fingerprint"]:
            raise ValueError("Canonical day changed since this revision; refusing stale rollback")
        manifest.update(status="restore_prepared", restore_started_at=time.time())
        atomic_json(folder / "manifest.json", manifest)
        update_minute_gaps(root, [dict(code=c, date=d, status="quality_failed",
                                      error=manifest["reason"][f"{c}|{d}"], revision=revision) for c, d in keys])
        writer.replace_days([folder / "old.parquet"], keys, checkpoint=checkpoint,
                            preserve_replacement_rows=True)
        if _fingerprint(_days(root, keys)) != manifest["old_fingerprint"]:
            raise ValueError("Restored day fingerprint mismatch; revision retained")
        manifest.update(status="restored", restored_at=time.time())
        atomic_json(folder / "manifest.json", manifest)
        return manifest
