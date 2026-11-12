"""Retry-scoped, auditable pagination for sparse historical disclosures.

Completion certifies traversal of one upstream's query, not that the publisher
has disclosed every possible event. Only a canonical commit publishes coverage.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
from datetime import date, datetime, time, timedelta
from pathlib import Path
from uuid import uuid4

import pandas as pd

from traderharness.core.checkpoint import atomic_write
from traderharness.data.live_minutes import MARKET_TIMEZONE


def _encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True).encode("utf-8")


def cached_disclosure_query(root, key, fetch):
    """Persist only a successfully exhausted SDK query, scoped to one job retry."""
    if root is None:
        return fetch()
    path = Path(root) / (hashlib.sha256(_encoded([1, *key])).hexdigest() + ".json")
    if path.is_file():
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
            records = saved["records"]
            if saved["key"] == key and saved["sha256"] == hashlib.sha256(_encoded(records)).hexdigest():
                return records
        except (OSError, ValueError, KeyError):
            pass
    records = fetch()
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(path, _encoded(dict(key=key, records=records, sha256=hashlib.sha256(_encoded(records)).hexdigest())))
    return records


class DisclosureJournal:
    def __init__(
        self, dataset, source, start, end, *, root=None, resume_key=None, max_pages=5000, checkpoint=None,
        progress=None,
        source_scope="source_wide", partition_contract=None,
    ):
        if start > end:
            raise ValueError("披露查询日期无效")
        root = Path(root or Path(os.getenv("TRADERHARNESS_HOME", Path.home() / ".traderharness")) / "dataset")
        identity = [1, dataset, source, str(start), str(end), resume_key or uuid4().hex]
        if source_scope != "source_wide" or partition_contract:
            identity = [2, dataset, source, source_scope, partition_contract, *identity[3:]]
        key = hashlib.sha256(_encoded(identity)).hexdigest()
        self.folder = root / ".management" / "disclosures" / key
        self.folder.mkdir(parents=True, exist_ok=True)
        self.checkpoint = checkpoint or (lambda: None)
        self.progress = progress or (lambda **kw: None)
        self.max_pages = max_pages
        self.fresh = self.reused = self.pages = self.received = 0
        self._observed = []
        self.receipt = dict(
            version=1,
            dataset=dataset,
            source=source,
            source_scope=source_scope,
            start_date=str(start),
            end_date=str(end),
            complete=False,
            checkpoint_path=str(self.folder),
            observation_contract="disclosure-page-observation-v1",
        )
        if partition_contract:
            self.receipt.update(partition_contract=partition_contract, query_identity=identity)
        self._save_receipt()

    def _save_receipt(self):
        self.receipt.update(
            pages=self.pages, received_items=self.received, as_of=datetime.now(MARKET_TIMEZONE).isoformat()
        )
        if self._observed:
            self.receipt["coverage_observed_at"] = min(self._observed).isoformat()
        atomic_write(self.folder / "collection.json", _encoded(self.receipt))

    def page(self, key, fetch, normalize):
        """Validate before accepting; damaged cache is fetched again, never trusted."""
        self.checkpoint()
        stem = self.folder / hashlib.sha256(_encoded(key)).hexdigest()
        raw_path, parsed_path, manifest = (Path(f"{stem}.{suffix}") for suffix in ("raw.json", "parquet", "page.json"))
        payload = None
        fetched_at = None
        if manifest.is_file():
            try:
                saved = json.loads(manifest.read_text(encoding="utf-8"))
                raw, normalized = raw_path.read_bytes(), parsed_path.read_bytes()
                if (
                    saved["key"] == key
                    and saved["raw_sha256"] == hashlib.sha256(raw).hexdigest()
                    and saved["normalized_sha256"] == hashlib.sha256(normalized).hexdigest()
                ):
                    stamp = saved["fetched_at"]
                    if not isinstance(stamp, str):
                        raise ValueError("Disclosure cache observation timestamp is unknown")
                    observed = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
                    if observed.tzinfo is not None and observed <= datetime.now(MARKET_TIMEZONE):
                        payload, fetched_at = json.loads(raw), observed
            except (OSError, ValueError, KeyError):
                pass
        reused = payload is not None
        if not reused:
            if self.fresh >= self.max_pages:
                raise ValueError("披露分页预算已用完；已保存断点，重试将自动继续剩余页面。")
            payload = fetch()
            fetched_at = datetime.now(MARKET_TIMEZONE)
            self.fresh += 1
            # Retain even a rejected JSON response for diagnosis. It becomes a
            # reusable checkpoint only after validation and manifest commit.
            atomic_write(raw_path, _encoded(payload))
        frame = normalize(payload)
        if not reused:
            raw = _encoded(payload)
            normalized = io.BytesIO()
            frame.to_parquet(normalized, index=False)
            body = normalized.getvalue()
            atomic_write(raw_path, raw)
            atomic_write(parsed_path, body)
            atomic_write(
                manifest,
                _encoded(
                    dict(
                        key=key,
                        raw_sha256=hashlib.sha256(raw).hexdigest(),
                        normalized_sha256=hashlib.sha256(body).hexdigest(),
                        fetched_at=fetched_at.isoformat(),
                    )
                ),
            )
        self.reused += int(reused)
        self.pages += 1
        self.received += len(frame)
        self._observed.append(fetched_at)
        self._save_receipt()
        self.progress(
            completed_units=self.pages,
            checkpointed_units=self.pages,
            reused_units=self.reused,
            unit="page",
            detail=f"已检查 {self.pages} 页，复用 {self.reused} 页断点",
        )
        return payload, frame

    def finish(self, frames):
        self.checkpoint()
        frame = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
        self.receipt.update(complete=True, reason="upstream_query_traversed")
        self._save_receipt()
        frame.attrs["collection_receipt"] = dict(self.receipt)
        return frame


def collect_cninfo(fetch, parse, start, end, **options):
    journal = DisclosureJournal("announcements", "cninfo", start, end, **options)
    frames = []
    current = start
    while current <= end:
        expected_total, seen = None, set()
        page = 1
        while True:

            def normalize(payload):
                nonlocal expected_total
                if not isinstance(payload, dict) or "totalAnnouncement" not in payload:
                    raise ValueError("巨潮响应缺少公告总数，不能证明查询完整。")
                total = int(payload["totalAnnouncement"])
                items = payload.get("announcements")
                if items is None and total == 0:
                    items = []
                if total < 0 or not isinstance(items, list):
                    raise ValueError("巨潮公告分页结构无效。")
                if expected_total is not None and total != expected_total:
                    raise ValueError("巨潮公告总数在分页中变化，请重新创建补数任务。")
                expected_total = total
                expected = min(30, max(0, total - (page - 1) * 30))
                if len(items) != expected:
                    raise ValueError("巨潮公告分页提前结束或缺行，已保留此前断点。")
                for item in items:
                    identifier = (str(item.get("secCode", "")), str(item.get("announcementId", "")))
                    if not all(identifier) or identifier in seen:
                        raise ValueError("巨潮公告分页包含重复记录或缺少标识，不能证明完整。")
                    timestamp = datetime.fromtimestamp(item["announcementTime"] / 1000, MARKET_TIMEZONE)
                    if timestamp.date() != current:
                        raise ValueError("巨潮公告日期越出所选范围，已拒绝写入。")
                    seen.add(identifier)
                return pd.DataFrame(parse(items))

            _, frame = journal.page([str(current), page], lambda: fetch(f"{current}~{current}", page), normalize)
            frames.append(frame)
            if page * 30 >= expected_total:
                break
            if page >= 100:
                # Observed live: page 101 wraps to page 1 byte for byte. Do not
                # spend quota refetching it or certify an incomplete interval.
                raise ValueError(f'巨潮单日查询超过已验证的100页窗口（{expected_total}条）；'
                                 '需按已验证的市场或证券范围拆分，已接受分页保留但区间仍不完整。')
            page += 1
        if len(seen) != expected_total:
            raise ValueError("巨潮公告总数与去重后条数不一致。")
        current += timedelta(days=1)
    return journal.finish(frames)


def validated_disclosure_partial(root, folder, *, error):
    """Recover accepted pages without declaring any queried date complete."""
    folder = Path(folder).resolve()
    if not folder.is_relative_to((Path(root) / '.management/disclosures').resolve()):
        raise ValueError('披露部分分页不属于当前数据根目录')
    receipt = json.loads((folder / 'collection.json').read_text(encoding='utf-8'))
    if receipt.get('dataset') != 'announcements' or receipt.get('source') not in {'cninfo', 'eastmoney'}:
        raise ValueError('仅支持核验巨潮或东方财富已接受的公告分页')
    frames, proofs = [], []
    for path in sorted(folder.glob('*.page.json')):
        manifest = json.loads(path.read_text(encoding='utf-8'))
        stem = path.name.removesuffix('.page.json')
        raw = (folder / (stem + '.raw.json')).read_bytes()
        normalized = (folder / (stem + '.parquet')).read_bytes()
        if (manifest['raw_sha256'] != hashlib.sha256(raw).hexdigest()
                or manifest['normalized_sha256'] != hashlib.sha256(normalized).hexdigest()
                or hashlib.sha256(_encoded(manifest['key'])).hexdigest() != stem):
            raise ValueError('披露部分分页原文或规范化记录摘要不符')
        frames.append(pd.read_parquet(io.BytesIO(normalized)))
        proofs.append(dict(path=str(path), sha256=hashlib.sha256(path.read_bytes()).hexdigest()))
    if not proofs:
        raise ValueError('没有可验证的已接受分页')
    frame = pd.concat(frames, ignore_index=True)
    receipt.update(complete=False, source_scope='validated_pages', failure=str(error),
                   verified_page_manifests=proofs, received_items=len(frame), pages=len(proofs),
                   limitation='仅保存已通过原文与规范化记录摘要核验的分页；后续分页失败，未证明任何所选日期采集完整。')
    frame.attrs['collection_receipt'] = receipt
    return frame


def validate_disclosure_partial(root, receipt, frame):
    expected = validated_disclosure_partial(root, receipt['checkpoint_path'], error=receipt['failure'])
    proofs = expected.attrs['collection_receipt']['verified_page_manifests']
    if receipt.get('verified_page_manifests') != proofs or not frame.reset_index(drop=True).equals(expected):
        raise ValueError('披露部分分页凭据与已核验原始分页不符')


def find_disclosure_partial(root, source, start, end, *, error, source_scope=None, partition_contract=None):
    paths = sorted((Path(root) / '.management/disclosures').glob('*/collection.json'),
                   key=lambda path: path.stat().st_mtime, reverse=True)
    for path in paths:
        receipt = json.loads(path.read_text(encoding='utf-8'))
        if (receipt.get('source') == source and receipt.get('dataset') == 'announcements'
                and receipt.get('start_date') == str(start) and receipt.get('end_date') == str(end)
                and (source_scope is None or receipt.get('source_scope') == source_scope)
                and (partition_contract is None or receipt.get('partition_contract') == partition_contract)
                and next(path.parent.glob('*.page.json'), None)):
            return validated_disclosure_partial(root, path.parent, error=error)
    raise ValueError('当前查询没有已验证的公告部分分页')


def collect_cls(fetch, start, end, **options):
    journal = DisclosureJournal("news", "cls", start, end, **options)
    lower = int(datetime.combine(start, time.min, tzinfo=MARKET_TIMEZONE).timestamp())
    upper = int(datetime.combine(end + timedelta(days=1), time.min, tzinfo=MARKET_TIMEZONE).timestamp())
    cursor, frames, seen = upper, [], set()
    while cursor >= lower:
        next_cursor = None

        def normalize(payload):
            nonlocal next_cursor
            items = payload.get("data", {}).get("roll_data") if isinstance(payload, dict) else None
            if not isinstance(items, list) or not items:
                raise ValueError("财联社历史新闻返回空页或无效页，尚未越过起始日期，不能标记完整。")
            times = [int(item.get("ctime", 0)) for item in items]
            if min(times) <= 0 or max(times) > cursor or min(times) >= cursor:
                raise ValueError("财联社新闻游标未前进或时间无效，不能标记完整。")
            next_cursor = min(times)
            records = []
            for item, stamp in zip(items, times, strict=True):
                identifier = str(item.get("id", ""))
                if not identifier:
                    raise ValueError("财联社新闻缺少记录标识。")
                if identifier in seen:
                    continue  # Cursor endpoint may include its boundary item again.
                seen.add(identifier)
                if not lower <= stamp < upper:
                    continue
                records.append(
                    dict(
                        id=item["id"],
                        title=item.get("title", ""),
                        content=item.get("content", ""),
                        ctime=stamp,
                        display_time=datetime.fromtimestamp(stamp, MARKET_TIMEZONE).replace(tzinfo=None),
                        level=item.get("level", ""),
                        tags=",".join(x.get("name", "") for x in item.get("tags", []) if isinstance(x, dict)),
                        stock_list=",".join(
                            x.get("name", "") for x in item.get("stock_list", []) if isinstance(x, dict)
                        ),
                    )
                )
            return pd.DataFrame(records)

        _, frame = journal.page([cursor], lambda: fetch(cursor), normalize)
        frames.append(frame)
        cursor = next_cursor
    return journal.finish(frames)


def commit_disclosure_receipt(root, job_id, receipt):
    if receipt.get("version") != 1 or receipt.get("complete") is not True:
        raise ValueError("披露采集尚未完整，不能发布覆盖凭据。")
    if receipt.get("dataset") == "announcements":
        from traderharness.data.announcement_writer import announcement_conflict_report

        report = announcement_conflict_report(root, receipt["start_date"], receipt["end_date"])
        if report["unresolved_identity_conflicts"]:
            raise ValueError("公告身份冲突尚未解决，不能发布覆盖凭据。")
    from traderharness.data.cninfo_partitions import SCOPE, validate_cninfo_receipt

    if receipt.get("source_scope") == SCOPE:
        validate_cninfo_receipt(root, receipt, canonical=True)
    folder = Path(root) / ".disclosure_coverage"
    folder.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(_encoded([job_id, receipt["dataset"]])).hexdigest()
    atomic_write(folder / f"{key}.json", _encoded(dict(receipt, committed=True)))


def complete_disclosure_scope(root, receipt, frame=None, *, canonical=False):
    """Recognize complete supported scopes; a new A-share claim needs real proof."""
    if receipt.get("complete") is not True:
        return False
    if receipt.get("source_scope") == "source_wide":
        return True
    from traderharness.data.cninfo_partitions import SCOPE, validate_cninfo_receipt

    if receipt.get("source_scope") == SCOPE:
        return validate_cninfo_receipt(root, receipt, frame, canonical=canonical)
    return False


def disclosure_tracking_start(root, name, end):
    """First locally tracked demand, including uncommitted/partial queries.

    Legacy archives predate collection receipts. Preserve that distinction,
    while never using their last row to excuse a known failed acquisition.
    A later committed receipt can satisfy an earlier incomplete demand.
    """
    root = Path(root)
    first = None
    paths = list((root / ".disclosure_coverage").glob("*.json"))
    paths.extend((root / ".management/disclosures").glob("*/collection.json"))
    for path in paths:
        entry = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(entry, dict):
            raise ValueError("Disclosure collection record must be an object")
        if entry.get("version") != 1 or entry.get("dataset") != name:
            continue
        lo, hi = date.fromisoformat(entry["start_date"]), date.fromisoformat(entry["end_date"])
        if lo > hi:
            raise ValueError("Disclosure collection demand has an invalid date range")
        if lo <= end:
            first = min(first or lo, lo)
    return first


def read_disclosure_coverage(root, name, start, end):
    start, end = date.fromisoformat(str(start)), date.fromisoformat(str(end))
    covered, receipts, as_of, scopes = set(), 0, None, set()
    empty_covered = set()
    for path in (Path(root) / ".disclosure_coverage").glob("*.json"):
        try:
            entry = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(entry, dict):
                continue
            if not (
                entry.get("version") == 1
                and entry.get("dataset") == name
                and entry.get("complete") is True
                and entry.get("committed") is True
            ):
                continue
            lo, hi = date.fromisoformat(entry["start_date"]), date.fromisoformat(entry["end_date"])
            # Today's traversal can become stale later today; never certify future coverage.
            observation = entry["as_of"]
            if entry.get("observation_contract") == "disclosure-page-observation-v1":
                observation = entry["coverage_observed_at"]
            if not isinstance(observation, str):
                raise ValueError("披露分页观测时间未知")
            stamp = datetime.fromisoformat(observation.replace("Z", "+00:00"))
            if stamp.tzinfo is None:
                raise ValueError("披露分页观测时间缺少时区")
            observed = stamp.astimezone(MARKET_TIMEZONE).date()
            lo, hi = max(lo, start), min(hi, end, observed - timedelta(days=1))
            if lo > hi:
                continue
            # Expensive raw/parsed page verification is needed only for a
            # receipt that can actually cover the requested closed dates.
            if not complete_disclosure_scope(root, entry, canonical=True):
                continue
            receipts += 1
            scopes.add(entry["source_scope"])
            as_of = max(as_of or "", entry["as_of"])
            days = {lo + timedelta(days=i) for i in range((hi - lo).days + 1)}
            covered.update(days)
            if type(entry.get("received_items")) is int and entry["received_items"] == 0:
                empty_covered.update(days)
        except (OSError, ValueError, TypeError, KeyError):
            continue
    missing = [
        str(start + timedelta(days=i))
        for i in range((end - start).days + 1)
        if start + timedelta(days=i) not in covered
    ]
    result = dict(
        collection_complete=not missing,
        empty_collection_complete=all(
            start + timedelta(days=i) in empty_covered for i in range((end - start).days + 1)
        ),
        missing_collection_dates=missing,
        source_scope=(next(iter(scopes)) if len(scopes) == 1 else
                      "combined_disclosure_scopes" if scopes else "source_wide"),
        source_scopes=sorted(scopes),
        receipts=receipts,
        as_of=as_of,
    )
    if name == "announcements":
        from traderharness.data.announcement_writer import announcement_conflict_report

        try:
            conflicts = announcement_conflict_report(root, start, end)
            result.update(conflicts)
            if conflicts["unresolved_identity_conflicts"]:
                result.update(collection_complete=False, empty_collection_complete=False)
        except ValueError as exc:
            result.update(collection_complete=False, empty_collection_complete=False, conflict_evidence_error=str(exc))
    return result
