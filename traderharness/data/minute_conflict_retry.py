"""Read unresolved two-source disagreements without weakening missing evidence."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
from datetime import date
from pathlib import Path

import pandas as pd
import pyarrow.parquet as pq

from traderharness.data.minute_gaps import _read_minute_gaps
from traderharness.data.minute_quality import FIELDS, QUALITY_VERSION, source_id


def _stamp(path):
    from traderharness.data.minute_integrity import _change_token

    with path.open("rb") as stream:
        stat = os.fstat(stream.fileno())
        changed = _change_token(stream, stat)
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, changed


def legacy_rejection_unchanged(item):
    """A replayed correction is usable only while its original records remain unchanged."""
    stamps = item.get("_recovery_stamps", {})
    try:
        if not stamps or not all(_stamp(Path(path)) == tuple(before) for path, before in stamps.items()):
            return False
        for value, expected in item.get("_candidate_digests", {}).items():
            path = Path(value)
            before = _stamp(path)
            digest = hashlib.sha256()
            with path.open("rb") as stream:
                for block in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(block)
            if digest.hexdigest() != expected or _stamp(path) != before:
                return False
        recovery = item["recovery"]
        ledger = Path(recovery["original_ledger"]["record"])
        before = _stamp(ledger)
        current = [row for row in _read_minute_gaps(ledger.parent.parent)
                   if row["code"] == recovery["code"] and row["date"] == recovery["date"]]
        # Other days may legitimately progress while this candidate is fetched.
        # Verify the exact original target row, not a permanently frozen ledger.
        return current == [recovery["original_gap"]] and _stamp(ledger) == before
    except (OSError, ValueError, TypeError, KeyError):
        return False


def _legacy_provider_rejection(folder, row, observation):
    """Prove one historical adapter rejection, never infer a missing source pair.

    The narrow migration is specific to retained ZZshare HTTP-200 VWAP failures.
    Neither a diagnostic string alone nor a damaged comparison proof authorizes
    recovery. Replaying the parser performs no request, cache or budget action.
    """
    from traderharness.data.zzshare_minute import ZzshareMinuteSource
    from traderharness.data.zzshare_source import CONTRACT_COMMIT

    prior = row.get("last_quality_failure") or {}
    if (observation.get("evidence") is not None or row.get("evidence") is not None
            or prior.get("evidence") is not None or observation.get("quality_version") != QUALITY_VERSION):
        raise ValueError("legacy correction cannot replace an existing comparison proof")
    code, day = row["code"], row["date"]
    key = f"{code}_{day}_{day}"
    stamps = {}

    def read(path, limit=4 * 1024 * 1024):
        path = path.resolve()
        if not path.is_relative_to(folder) or path.suffix != ".json":
            raise ValueError("legacy evidence escaped its folder")
        before = _stamp(path)
        if before[2] > limit:
            raise ValueError("legacy evidence exceeds bounded replay size")
        raw = path.read_bytes()
        if _stamp(path) != before:
            raise ValueError("legacy evidence changed during replay")
        value = json.loads(raw)
        if not isinstance(value, dict):
            raise ValueError("legacy evidence is not an object")
        stamps[path] = before
        return value, dict(record=str(path), sha256=hashlib.sha256(raw).hexdigest())

    conflict, conflict_proof = read(folder / f"{key}.conflict.json")
    error = conflict.get("error")
    if (conflict.get("code") != code or conflict.get("start") != day or conflict.get("end") != day
            or conflict.get("status") != "source_conflict" or conflict.get("evidence") is not None
            or error != observation.get("error") or not isinstance(error, str)
            or not error.startswith(day + " ")
            or not error.endswith("分钟量额与高低价不相容（VWAP），拒绝猜测成交量或补造价格")):
        raise ValueError("legacy conflict scope or original rejection is not bound")
    # Capture the exact original ledger row as well as the containing file hash.
    # A correction receipt later retains these values before any normal commit.
    ledger, ledger_proof = read(folder / "gaps.json", limit=64 * 1024 * 1024)
    matches = [item for item in ledger.get("items", []) if item.get("code") == code and item.get("date") == day]
    if ledger.get("version") != 1 or matches != [row]:
        raise ValueError("legacy ledger changed during replay")
    matching = []
    for path in (folder / "rejected").glob(f"{key}.*.json"):
        rejected, rejected_proof = read(path)
        if (rejected.get("source") in {"自在量化分钟", "zzshare"}
                and rejected.get("status") == "provider_error" and rejected.get("error") == error
                and isinstance(rejected.get("saved_at"), (int, float))
                and isinstance(observation.get("updated_at"), (int, float))
                and 0 <= observation["updated_at"] - rejected["saved_at"] <= 5):
            matching.append((rejected, rejected_proof))
            if len(matching) > 1:
                raise ValueError("ambiguous original provider rejection")
    if len(matching) != 1:
        raise ValueError("one retained original provider rejection is required")
    rejected, rejected_proof = matching[0]
    original = json.loads(rejected["raw_response"])
    current_day = date.fromisoformat(day)
    request = dict(
        url=f"https://api.zizizaizai.com/v3/market/kline/minute/{code}" + (".SH" if code.startswith("6") else ".SZ"),
        params=dict(freq="5min", start_time=current_day.strftime("%Y%m%d") + " 09:30:00",
                    end_time=current_day.strftime("%Y%m%d") + " 15:00:00", count=500, candle_mode=0),
    )
    if (original.get("request") != request or original.get("endpoint") != request["url"]
            or original.get("contract_commit") != CONTRACT_COMMIT or original.get("adjustment") != "unadjusted"
            or original.get("volume_unit") != "shares" or original.get("amount_unit") != "CNY"
            or original.get("interval_contract") != ZzshareMinuteSource.interval_contract):
        raise ValueError("legacy raw request or source contract mismatch")
    raw_path = Path(original["record"]).resolve()
    raw_digest = original.get("raw_sha256")
    request_digest = hashlib.sha256(json.dumps(request, sort_keys=True).encode()).hexdigest()
    if (not isinstance(raw_digest, str) or not re.fullmatch(r"[0-9a-f]{64}", raw_digest)
            or raw_path.parent != (folder / "zzshare/raw").resolve()
            or raw_path.name != f"{request_digest}-{raw_digest}.json"):
        raise ValueError("legacy raw content address or folder mismatch")
    receipt, raw_proof = read(raw_path)
    if (receipt.get("version") != 1 or receipt.get("request") != request or receipt.get("status") != 200
            or receipt.get("raw_sha256") != raw_digest
            or not isinstance(receipt.get("acquired_at"), (int, float))
            or not 0 < receipt["acquired_at"] <= rejected["saved_at"]):
        raise ValueError("legacy HTTP receipt does not bind its request and response")
    raw = base64.b64decode(receipt["raw_base64"], validate=True)
    if len(raw) > 2 * 1024 * 1024 or hashlib.sha256(raw).hexdigest() != raw_digest:
        raise ValueError("legacy original response digest changed")
    payload = json.loads(raw)
    if not isinstance(payload, dict) or payload.get("code") != 200:
        raise ValueError("legacy response is not a successful source observation")
    try:
        ZzshareMinuteSource._parse(object.__new__(ZzshareMinuteSource), raw, code, current_day, current_day)
    except ValueError as exc:
        if str(exc) != error:
            raise ValueError("legacy source parser did not reproduce the original rejection") from exc
    else:
        raise ValueError("legacy source parser no longer rejects the original observation")
    proof = dict(
        kind="legacy_provider_rejection", version=1, quality_version=QUALITY_VERSION,
        code=code, date=day, rejected_source="zzshare", reproduced_error=error,
        original_gap=row,
        original_gap_sha256=hashlib.sha256(json.dumps(row, sort_keys=True, ensure_ascii=False).encode()).hexdigest(),
        original_ledger=ledger_proof,
        original_conflict=dict(conflict_proof, content=conflict),
        original_rejection=dict(rejected_proof, content=rejected),
        provider_raw=dict(raw_proof, raw_sha256=raw_digest, request=request),
    )
    return proof, stamps


def unresolved_source_conflicts(root, start, end, codes=None):
    """Return active conflicts; unusable proof retains the key with no allowed sources.

    A retained sidecar is consulted only for a still-active gap. Consequently a
    historical conflict file cannot reopen a day whose resolution was committed.
    All caches are call-local and verify unchanged file identity before return.
    """
    folder = (Path(root) / ".minute_shards").resolve()
    selected = set(codes or [])
    verified, stamps, records, scopes = {}, {}, {}, {}
    found, dependencies = {}, {}

    def verify(path_value, expected, suffix):
        if not isinstance(expected, str) or not re.fullmatch(r"[0-9a-f]{64}", expected):
            raise ValueError("missing retained source digest")
        path = Path(path_value).resolve()
        if not path.is_relative_to(folder) or path.suffix.lower() != suffix:
            raise ValueError("retained conflict source escaped its evidence folder")
        key = path, expected
        if key not in verified:
            before = _stamp(path)
            digest = hashlib.sha256()
            with path.open("rb") as handle:
                for block in iter(lambda: handle.read(1024 * 1024), b""):
                    digest.update(block)
            if digest.hexdigest() != expected or _stamp(path) != before:
                raise ValueError("retained conflict source digest changed")
            verified[key] = True
            stamps[path] = before
        return path

    def source_pair(proof, code, day, used):
        if (not isinstance(proof, dict) or proof.get("kind") != "source_comparison"
                or proof.get("version") != 1 or proof.get("quality_version") != QUALITY_VERSION
                or proof.get("code") != code or proof.get("start") != day or proof.get("end") != day
                or not re.fullmatch(r"[0-9a-f]{64}", str(proof.get("anchor_signature", "")))):
            raise ValueError("missing or mismatched original comparison scope")
        observations = proof.get("sources")
        if not isinstance(observations, list) or len(observations) != 2:
            raise ValueError("two retained original source observations are required")
        origins = []
        for item in observations:
            if not isinstance(item, dict):
                raise ValueError("invalid original source observation")
            origin = source_id(item.get("quality_source"))
            if origin == "unknown" or not origin.strip() or origin in origins:
                raise ValueError("original sources must have two distinct known identities")
            record_path = verify(item["record"], item["sha256"], ".json")
            raw_path = verify(item["raw"], item["raw_sha256"], ".parquet")
            used.update((record_path, raw_path))
            if record_path not in records:
                records[record_path] = json.loads(record_path.read_text(encoding="utf-8"))
            record = records[record_path]
            if (not isinstance(record, dict) or not isinstance(item.get("source"), str) or not item["source"]
                    or record.get("source") != item["source"]
                    or record.get("parquet") != raw_path.name or raw_path.parent != record_path.parent):
                raise ValueError("original source manifest does not bind its raw observation")
            if raw_path not in scopes:
                with pq.ParquetFile(raw_path) as raw:
                    if set(FIELDS) - set(raw.schema_arrow.names):
                        raise ValueError("retained conflict observation lacks required candle fields")
                    frame = raw.read(columns=["stock_code", "datetime"]).to_pandas()
                dates = pd.to_datetime(frame.datetime, errors="coerce").dt.date.astype(str)
                scopes[raw_path] = set(zip(frame.stock_code.astype(str).str.zfill(6), dates, strict=True))
            if (code, day) not in scopes[raw_path]:
                raise ValueError("retained source observation does not contain this security-day")
            origins.append(origin)
        return tuple(origins)

    for row in _read_minute_gaps(root):
        code, day = row["code"], row["date"]
        if not str(start) <= day <= str(end) or (selected and code not in selected):
            continue
        key = f"{code}_{day}_{day}"
        prior = row.get("last_quality_failure", {})
        prior = prior if isinstance(prior, dict) else {}
        observation = row if row["status"] == "source_conflict" else (
            prior if prior.get("status") == "source_conflict" else None
        )
        if observation is None:
            # Old canonical failures took precedence in the gap ledger even
            # when two later replacement candidates disagreed. Recover that
            # exact active day's sidecar, without globbing historical evidence.
            sidecar = folder / f"{key}.conflict.json"
            if not sidecar.exists():
                continue
            try:
                observation = json.loads(sidecar.read_text(encoding="utf-8"))
                if (not isinstance(observation, dict) or observation.get("status") != "source_conflict"
                        or observation.get("code") != code
                        or observation.get("start") != day or observation.get("end") != day):
                    raise ValueError("invalid active conflict sidecar")
            except (OSError, ValueError, TypeError):
                observation = dict(error="active conflict sidecar cannot be verified")
        proof = observation.get("evidence")
        item = dict(evidence=proof, sources=(), error=observation.get("error") or "unresolved source comparison")
        used = set()
        try:
            item["sources"] = source_pair(proof, code, day, used)
        except (OSError, ValueError, TypeError, KeyError, OverflowError, AttributeError) as exc:
            item["error"] = f"{item['error']}; original comparison evidence unavailable: {exc}"
            if proof is None:
                try:
                    recovery, recovery_stamps = _legacy_provider_rejection(folder, row, observation)
                    item.update(recovery=recovery, _recovery_stamps={
                        str(path): stamp for path, stamp in recovery_stamps.items()
                        if str(path) != recovery["original_ledger"]["record"]
                    })
                    stamps.update(recovery_stamps)
                    used.update(recovery_stamps)
                except (OSError, ValueError, TypeError, KeyError, OverflowError, AttributeError):
                    pass
        found[key], dependencies[key] = item, used

    changed = set()
    for path, before in stamps.items():
        try:
            if _stamp(path) != before:
                changed.add(path)
        except OSError:
            changed.add(path)
    for key, used in dependencies.items():
        if used & changed:
            found[key].update(sources=(), error="original comparison evidence changed during verification")
            found[key].pop("recovery", None)
            found[key].pop("_recovery_stamps", None)
    return found
