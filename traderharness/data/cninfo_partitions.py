"""Auditable SH/SZ/BJ announcement queries, distinct from CNINFO's global index."""

from __future__ import annotations

import hashlib
import io
import json
import re
from collections import OrderedDict
from datetime import date, datetime, timedelta
from pathlib import Path
from threading import RLock

import pandas as pd

from traderharness.data.live_minutes import MARKET_TIMEZONE

SCOPE = "ashare_sh_sz_bj"
CONTRACT = "cninfo-ashare-markets-v1"
PAGE_SIZE = 30
MARKETS = {
    "szse": ("sz", frozenset({"SZZB", "SZCY"})),
    "sse": ("sh", frozenset({"SHZB", "SHKCB"})),
    "bse": ("bj", frozenset({"BJS"})),
}
COLUMN_PREFIXES = {
    "SZZB": ("00", "20"), "SZCY": ("30",), "SHZB": ("60", "90"),
    "SHKCB": ("688", "689"), "BJS": ("4", "8", "92"),
}
SCOPE_DETAIL = "已遍历巨潮沪、深、北三个股票市场的检索结果，并仅保留A股；不代表港股、基金、债券或全站公告。"
_PROOF_CACHE = OrderedDict()
_CANONICAL_CACHE = OrderedDict()
_PROOF_LOCK = RLock()


def _content_digest(path):
    """Hash actual bytes even when size and modification time are unchanged."""
    before = path.stat()
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    after = path.stat()
    if (before.st_size, before.st_mtime_ns, before.st_ctime_ns, before.st_ino) != (
            after.st_size, after.st_mtime_ns, after.st_ctime_ns, after.st_ino):
        raise ValueError("Disclosure proof changed during verification")
    return digest


def _proof_binding(root, receipt):
    from traderharness.data.disclosure_checkpoints import _encoded

    folder = Path(receipt["checkpoint_path"]).resolve()
    if not folder.is_relative_to((Path(root) / ".management/disclosures").resolve()):
        raise ValueError("Disclosure proof belongs to a different dataset")
    # Derive filenames from canonical page keys, never from an unverified path
    # supplied in a receipt. Structural and identity checks still run on misses.
    inputs = [folder / "collection.json"]
    for part in receipt["partitions"]:
        for number, _ in enumerate(part["page_manifests"], 1):
            stem = hashlib.sha256(_encoded(_key(part["date"], part["market"], number))).hexdigest()
            inputs.extend(folder / (stem + suffix) for suffix in (".page.json", ".raw.json", ".parquet"))
    body = {key: value for key, value in receipt.items() if key != "committed"}
    fingerprint = [str(folder), body, [[str(path), _content_digest(path)] for path in inputs]]
    return hashlib.sha256(_encoded(fingerprint)).hexdigest()


def _remember(cache, key, value, limit):
    with _PROOF_LOCK:
        cache[key] = value
        cache.move_to_end(key)
        while len(cache) > limit or (cache is _PROOF_CACHE and sum(
                int(frame.memory_usage(index=True, deep=True).sum()) for frame in cache.values()
        ) > 128 * 1024 * 1024):
            cache.popitem(last=False)


def _key(day, market, page):
    return [CONTRACT, SCOPE, str(day), market, MARKETS[market][0], page, PAGE_SIZE]


def _total(payload):
    value = payload.get("totalAnnouncement") if isinstance(payload, dict) else None
    if isinstance(value, bool) or not (isinstance(value, int) or isinstance(value, str) and value.isdigit()):
        raise ValueError("巨潮分区缺少有效公告总数")
    if int(value) < 0:
        raise ValueError("巨潮分区公告总数不能为负")
    return int(value)


def _check_page(payload, day, market, page, expected, seen, union):
    total = _total(payload)
    if expected is not None and total != expected:
        raise ValueError(f"巨潮分区公告总数在分页中变化：date={day} market={market} page={page} "
                         f"expected={expected} actual={total}；旧分页总数已变化，需新任务刷新该分区，"
                         "已验分页和拒绝原文保留，未声明完整；当日公告仅为尚未封闭的快照。")
    items = payload.get("announcements")
    if items is None and total == 0:
        items = []
    if not isinstance(items, list) or len(items) != min(PAGE_SIZE, max(0, total - (page - 1) * PAGE_SIZE)):
        raise ValueError("巨潮分区分页提前结束或缺行")
    for item in items:
        code, identifier = str(item.get("secCode", "")), str(item.get("announcementId", ""))
        identity = (code, identifier)
        if not re.fullmatch(r"\d{6}", code) or not identifier or identifier == "None":
            raise ValueError("巨潮分区公告缺少证券或公告标识")
        if item.get("pageColumn") not in MARKETS[market][1]:
            raise ValueError("巨潮公告市场/板块不匹配或尚未经验证")
        if not code.startswith(COLUMN_PREFIXES[item["pageColumn"]]):
            raise ValueError("巨潮公告证券代码与市场/板块不匹配")
        stamp = datetime.fromtimestamp(item["announcementTime"] / 1000, MARKET_TIMEZONE)
        if stamp.date() != day:
            raise ValueError("巨潮分区公告日期越出所选范围")
        if identity in seen or identity in union:
            raise ValueError("巨潮分区内或分区间公告标识重复")
        seen.add(identity)
        union.add(identity)
    return total, items


def collect_cninfo_ashare(fetch, parse, start, end, **options):
    from traderharness.data.disclosure_checkpoints import DisclosureJournal, _encoded

    journal = DisclosureJournal("announcements", "cninfo", start, end, source_scope=SCOPE,
                                partition_contract=CONTRACT, **options)
    journal.receipt.update(scope_detail=SCOPE_DETAIL, partitions=[], raw_received_items=0)
    frames, union = [], set()
    current = start
    while current <= end:
        for market, (plate, _) in MARKETS.items():
            partition = dict(date=str(current), market=market, plate=plate, complete=False, page_manifests=[])
            journal.receipt["partitions"].append(partition)
            expected, seen, page = None, set(), 1
            while True:
                def normalize(payload):
                    nonlocal expected
                    expected, items = _check_page(payload, current, market, page, expected, seen, union)
                    return pd.DataFrame(parse(items))

                key = _key(current, market, page)
                _, frame = journal.page(key, lambda: fetch(f"{current}~{current}", page, market, plate), normalize)
                frames.append(frame)
                manifest = journal.folder / (hashlib.sha256(_encoded(key)).hexdigest() + ".page.json")
                partition["page_manifests"].append(dict(
                    name=manifest.name, sha256=hashlib.sha256(manifest.read_bytes()).hexdigest()))
                partition.update(total=expected, raw_items=len(seen),
                                 total_pages=max(1, (expected + PAGE_SIZE - 1) // PAGE_SIZE))
                journal.receipt["raw_received_items"] = len(union)
                journal._save_receipt()
                if partition["total_pages"] > 100:
                    raise ValueError("巨潮单市场分区超过100页，需进一步验证细分范围；已接受分页保留但未声明完整")
                if page >= partition["total_pages"]:
                    break
                page += 1
            if len(seen) != expected:
                raise ValueError("巨潮分区公告总数与去重后条数不一致")
            partition["complete"] = True
            journal._save_receipt()
        current += timedelta(days=1)
    result = journal.finish(frames)
    validate_cninfo_receipt(journal.folder.parents[2], result.attrs["collection_receipt"], result)
    return result


def validate_cninfo_receipt(root, receipt, frame=None, *, canonical=False):
    """Bind a new full A-share scope to every actual accepted raw/parsed page."""
    binding = _proof_binding(root, receipt)
    with _PROOF_LOCK:
        expected_frame = _PROOF_CACHE.get(binding)
    if expected_frame is None:
        expected_frame = _validated_cninfo_frame(root, receipt)
        # Only derived in-memory proofs are reused. Every call above rehashes
        # all originals and normalized pages; a restored mtime cannot hide an
        # edit. Retain a bounded number of receipts, never a persistent truth.
        _remember(_PROOF_CACHE, binding, expected_frame, 8)
    if frame is not None and not frame.reset_index(drop=True).equals(expected_frame):
        raise ValueError("待写入公告与已核验分页不一致")
    if canonical and not expected_frame.empty:
        from traderharness.data.announcement_writer import missing_announcement_identities

        path = Path(root) / "announcements.parquet"
        if not path.is_file():
            raise ValueError("完整公告尚未落库，不能发布覆盖凭据")
        canonical_binding = (binding, str(path.resolve()), _content_digest(path))
        with _PROOF_LOCK:
            known = canonical_binding in _CANONICAL_CACHE
        if not known:
            missing = missing_announcement_identities(path, expected_frame)
            if missing:
                raise ValueError(f"{len(missing)} 条已采集公告身份尚未完整落库，不能发布覆盖凭据")
            if canonical_binding[2] != _content_digest(path):
                raise ValueError("Canonical announcements changed during verification")
            _remember(_CANONICAL_CACHE, canonical_binding, True, 32)
    return True


def _validated_cninfo_frame(root, receipt):
    from traderharness.data.disclosure_checkpoints import _encoded
    from traderharness.data.update_providers import CninfoAnnouncementsProvider

    if not (receipt.get("version") == 1 and receipt.get("dataset") == "announcements"
            and receipt.get("source") == "cninfo" and receipt.get("source_scope") == SCOPE
            and receipt.get("partition_contract") == CONTRACT and receipt.get("complete") is True
            and receipt.get("observation_contract") == "disclosure-page-observation-v1"):
        raise ValueError("巨潮A股覆盖凭据合同无效")
    start, end = date.fromisoformat(receipt["start_date"]), date.fromisoformat(receipt["end_date"])
    if start > end or (end - start).days > 3660:
        raise ValueError("巨潮A股覆盖凭据日期无效")
    folder = Path(receipt["checkpoint_path"]).resolve()
    if not folder.is_relative_to((Path(root) / ".management/disclosures").resolve()):
        raise ValueError("巨潮A股凭据不属于当前数据目录")
    identity = receipt["query_identity"]
    if identity[:5] != [2, "announcements", "cninfo", SCOPE, CONTRACT] or identity[5:7] != [str(start), str(end)]:
        raise ValueError("巨潮A股分页命名空间无效")
    if folder.name != hashlib.sha256(_encoded(identity)).hexdigest():
        raise ValueError("巨潮A股分页目录身份不符")
    saved = json.loads((folder / "collection.json").read_text(encoding="utf-8"))
    for key in ("source_scope", "partition_contract", "complete", "start_date", "end_date", "partitions",
                "query_identity", "raw_received_items", "pages", "received_items", "coverage_observed_at"):
        if receipt.get(key) != saved.get(key):
            raise ValueError("巨潮A股覆盖凭据与已记录采集结果不一致")
    partitions = receipt["partitions"]
    expected_keys = {(str(start + timedelta(days=n)), market)
                     for n in range((end - start).days + 1) for market in MARKETS}
    actual_keys = [(part["date"], part["market"]) for part in partitions]
    if len(actual_keys) != len(expected_keys) or set(actual_keys) != expected_keys:
        raise ValueError("巨潮A股凭据未覆盖每日三个市场")
    union, frames, observed, pages = set(), [], [], 0
    for part in partitions:
        day, market, total, seen = date.fromisoformat(part["date"]), part["market"], part["total"], set()
        page_count = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
        if (isinstance(total, bool) or not isinstance(total, int) or total < 0 or page_count > 100
                or part.get("complete") is not True or part.get("plate") != MARKETS[market][0]
                or part.get("total_pages") != page_count or len(part["page_manifests"]) != page_count):
            raise ValueError("巨潮分区分页证明不完整")
        for number, proof in enumerate(part["page_manifests"], 1):
            key = _key(day, market, number)
            stem = hashlib.sha256(_encoded(key)).hexdigest()
            if proof["name"] != stem + ".page.json":
                raise ValueError("巨潮分区分页身份不符")
            raw_manifest = (folder / proof["name"]).read_bytes()
            if hashlib.sha256(raw_manifest).hexdigest() != proof["sha256"]:
                raise ValueError("巨潮分页凭据摘要不符")
            manifest = json.loads(raw_manifest)
            raw, normalized = (folder / (stem + ".raw.json")).read_bytes(), (folder / (stem + ".parquet")).read_bytes()
            if (manifest["key"] != key or manifest["raw_sha256"] != hashlib.sha256(raw).hexdigest()
                    or manifest["normalized_sha256"] != hashlib.sha256(normalized).hexdigest()):
                raise ValueError("巨潮公告原文或规范化分页摘要不符")
            _, items = _check_page(json.loads(raw), day, market, number, total, seen, union)
            expected_frame = pd.DataFrame(CninfoAnnouncementsProvider._parse_items(items))
            actual_frame = pd.read_parquet(io.BytesIO(normalized))
            if not actual_frame.equals(expected_frame):
                raise ValueError("巨潮规范化分页与真实原文不一致")
            fetched = datetime.fromisoformat(manifest["fetched_at"].replace("Z", "+00:00"))
            if (fetched.tzinfo is None or fetched > datetime.now(MARKET_TIMEZONE)
                    or fetched.astimezone(MARKET_TIMEZONE).date() < day):
                raise ValueError("巨潮公告分页观测时间无效")
            observed.append(fetched)
            frames.append(actual_frame)
            pages += 1
        if len(seen) != total or part.get("raw_items") != total:
            raise ValueError("巨潮分区去重条数与总数不一致")
    expected_frame = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    if (receipt.get("raw_received_items") != len(union) or receipt.get("pages") != pages
            or receipt.get("received_items") != len(expected_frame)
            or receipt.get("coverage_observed_at") != min(observed).isoformat()):
        raise ValueError("巨潮A股全局分页或观测计数不符")
    return expected_frame
