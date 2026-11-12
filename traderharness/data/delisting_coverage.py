"""Retained official effective delisting facts for retrospective coverage only.

Quote absence and a supplier's inclusive ``outDate`` cannot establish an
exclusive boundary. Only a validated official decision can exclude that date.
These administrative facts must never become historical Agent features.
"""

from __future__ import annotations

import hashlib
import html
import json
import re
from datetime import date, datetime
from pathlib import Path
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

from traderharness.core.checkpoint import atomic_write, read_state_text
from traderharness.core.lease import FileLease
from traderharness.data.stock_registry_loader import is_a_share_stock_code

OFFICIAL_HOSTS = ("sse.com.cn", "szse.cn", "cninfo.com.cn", "bse.cn")
MARKET_TIMEZONE = ZoneInfo("Asia/Shanghai")


def _today():
    return datetime.now(MARKET_TIMEZONE).date()


def _effective_date_in_text(text, day):
    compact = "".join(html.unescape(re.sub(r"<[^>]+>", "", text)).split())
    forms = {day.isoformat(), f"{day.year}年{day.month}月{day.day}日", day.strftime("%Y年%m月%d日"),
             day.strftime("%Y/%m/%d"), day.strftime("%Y.%m.%d")}
    dates = "(?:" + "|".join(re.escape(value) for value in forms) + ")"
    action = r"(?:终止上市|终止(?:其|该公司|本公司)?股票(?:在[^。；;]{1,20})?上市(?:交易)?|摘牌)"
    pattern = (action + r"(?:暨摘牌)?(?:的)?(?:日期|时间|日)[：:为是]*(?:确定为)?" + dates
               + r"|(?:将于|定于|将在|于|自|在)" + dates + r"(?:日起|起)?[^。；;\d]{0,60}" + action)
    for sentence in re.split(r"[。；;!?！？]", compact):
        # A planned or contingent date is not a completed legal boundary. A
        # definite "will be delisted on" exchange decision is acceptable.
        for match in re.finditer(pattern, sentence):
            context = sentence[:match.end()]
            if re.search(r"预计|拟(?:于|自|在|将|定|终止)|可能|若|如果|如获|如经|尚需|风险"
                         r"|申请|计划|建议|提议|预期|有望"
                         r"|不会|尚未|未(?:于|自|在|终止|摘牌)|不予|不(?:于|自|在)|取消|撤销", context):
                continue
            if re.match(r"(?:的)?(?:申请|计划|建议|提议|预期|风险)", sentence[match.end():]):
                continue
            return True
    return False


def _retained_original_pdf(folder, document, published, verified):
    """Bind retained original bytes to their successful exact-URL GET receipt.

    The extraction keeps its own digest and human-reviewed locator. A PDF
    signature or successful download alone never proves the effective date.
    """
    def bound_bytes(path_key, digest_key, suffix, limit):
        relative = Path(document[path_key])
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError("path escaped the retained folder")
        path = (folder / relative).resolve()
        if not path.is_relative_to(folder) or path.suffix.lower() != suffix:
            raise ValueError("path is not a retained evidence file")
        if path.stat().st_size > limit:
            raise ValueError("retained evidence file is unreasonably large")
        expected = document[digest_key]
        raw = path.read_bytes()
        if (not isinstance(expected, str) or not re.fullmatch(r"[0-9a-f]{64}", expected)
                or hashlib.sha256(raw).hexdigest() != expected):
            raise ValueError("retained evidence digest mismatch")
        return raw

    try:
        raw = bound_bytes("original_pdf_path", "original_pdf_sha256", ".pdf", 32 * 1024 * 1024)
        receipt = json.loads(bound_bytes("original_pdf_request_receipt_path",
                                         "original_pdf_request_receipt_sha256", ".json", 1024 * 1024))
        if not isinstance(receipt, dict):
            raise ValueError("request receipt must be an object")
        observed = datetime.fromisoformat(receipt["observed_at"])
        content_type = receipt.get("content_type")
        if (not raw.startswith(b"%PDF-") or receipt.get("method") != "GET"
                or receipt.get("status") != 200 or receipt.get("url") != document["url"]
                or receipt.get("sha256") != document["original_pdf_sha256"]
                or receipt.get("bytes") != len(raw)
                or not isinstance(content_type, str)
                or content_type.split(";", 1)[0].strip().lower() != "application/pdf"
                or receipt["observed_at"] != document["original_pdf_observed_at"]
                or observed.tzinfo is None or observed > verified
                or observed.astimezone(MARKET_TIMEZONE).date() < published):
            raise ValueError("request does not bind the original bytes, URL, or observation time")
    except (KeyError, TypeError, OSError, ValueError, OverflowError, UnicodeDecodeError) as exc:
        raise ValueError(f"original PDF evidence cannot be verified: {exc}") from exc


def _validate_record(root, row):
    from traderharness.data.listing_coverage import _document_text

    if not isinstance(row, dict):
        raise ValueError("delisting evidence record must be an object")
    code = row["stock_code"]
    effective = date.fromisoformat(row["effective_date"])
    published = date.fromisoformat(row["published_date"])
    if (not isinstance(code, str) or not is_a_share_stock_code(code)
            or effective > _today() or published > effective or row.get("status") != "delisted"):
        raise ValueError("delisting requires a past effective date and dated official decision")
    documents = row["documents"]
    if not isinstance(documents, list) or not documents:
        raise ValueError("delisting evidence requires retained official documents")
    folder = (Path(root) / ".daily_shards/delistings").resolve()
    units = []
    for document in documents:
        if not isinstance(document, dict):
            raise ValueError("delisting document must be an object")
        parsed = urlparse(document["url"])
        host = parsed.hostname or ""
        if (parsed.scheme != "https" or parsed.username or parsed.password or parsed.port not in (None, 443)
                or not any(host == allowed or host.endswith("." + allowed) for allowed in OFFICIAL_HOSTS)):
            raise ValueError("delisting evidence requires an exact official HTTPS host")
        doc_published = date.fromisoformat(document["published_date"])
        if doc_published > effective:
            raise ValueError("delisting decision was not public by its effective date")
        stamp = document["verified_at"]
        if not isinstance(stamp, str):
            raise ValueError("delisting evidence requires a dated verification")
        verified = datetime.fromisoformat(stamp[:-1] + "+00:00" if stamp.endswith("Z") else stamp)
        if verified.tzinfo is None:
            raise ValueError("delisting evidence verification requires a timezone")
        verified_day = verified.astimezone(MARKET_TIMEZONE).date()
        if verified_day > _today() or verified_day < max(published, doc_published):
            raise ValueError("delisting evidence verification date is invalid")
        if (document["capture_kind"] not in {"official_pdf_text_extraction", "official_html"}
                or not isinstance(document.get("locator"), str) or not document["locator"].strip()):
            raise ValueError("delisting evidence requires identified retained source text")
        original = document.get("original_pdf_bytes_available")
        if document["capture_kind"] == "official_pdf_text_extraction":
            if original is not False and original is not True:
                raise ValueError("PDF extraction must identify whether original bytes were retained")
            if original is True:
                _retained_original_pdf(folder, document, max(published, doc_published), verified)
        elif original is True:
            raise ValueError("original PDF evidence requires a PDF text extraction")
        relative = Path(document["path"])
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError("delisting evidence path must remain in its retained folder")
        path = (folder / relative).resolve()
        if not path.is_relative_to(folder) or path.suffix.lower() not in {".txt", ".html", ".json"}:
            raise ValueError("delisting evidence path escaped its retained folder")
        if path.stat().st_size > 8 * 1024 * 1024:
            raise ValueError("delisting source text is unreasonably large")
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != document["sha256"]:
            raise ValueError("delisting evidence digest mismatch")
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            text = raw.decode("gb18030")
        units.extend(_document_text(text, path.suffix.lower(), document["url"]))
    if not any(re.search(r"(?<!\d)" + re.escape(code) + r"(?!\d)", unit)
               and _effective_date_in_text(unit, effective) for unit in units):
        raise ValueError("actual delisting security/effective date is absent from the retained official statement")
    return code, effective


def _read_records(root):
    path = Path(root) / ".daily_shards/delistings/confirmed.json"
    value = json.loads(read_state_text(path))
    if not isinstance(value, dict) or value.get("version") != 1 or not isinstance(value.get("records"), list):
        raise ValueError("invalid delisting evidence manifest")
    return value["records"]


def confirmed_delistings(root):
    """Read-only map of verified effective dates; invalid/conflicting facts give no exemption."""
    try:
        records = _read_records(root)
    except (OSError, ValueError, TypeError):
        return {}
    confirmed, conflicts = {}, set()
    for row in records:
        try:
            code, effective = _validate_record(root, row)
            if code in confirmed and confirmed[code] != effective:
                conflicts.add(code)
            confirmed[code] = effective
        except (OSError, ValueError, KeyError, TypeError, OverflowError, UnicodeDecodeError):
            continue
    return {code: day for code, day in confirmed.items() if code not in conflicts}


def record_confirmed_delistings(root, records):
    """Validate the entire addition and existing manifest, then publish one atomic merge.

    Raw documents must already be retained in ``.daily_shards/delistings``.
    Existing invalid or conflicting evidence is never silently repaired or
    discarded by this API. Identical submissions are idempotent.
    """
    if not isinstance(records, list) or not records:
        raise ValueError("delisting records must be a nonempty list")
    # Copy JSON inputs before validating; callers cannot mutate the committed
    # object after its verification, and unsupported values fail before writing.
    incoming = json.loads(json.dumps(records, ensure_ascii=False, allow_nan=False))
    for row in incoming:
        _validate_record(root, row)
    folder = Path(root) / ".daily_shards/delistings"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "confirmed.json"
    owner = FileLease(folder / "control.lock")
    owner.acquire()
    try:
        existing = _read_records(root) if path.exists() else []
        combined, seen, dates = [], set(), {}
        for row in [*existing, *incoming]:
            code, day = _validate_record(root, row)
            if code in dates and dates[code] != day:
                raise ValueError(f"conflicting delisting effective dates for {code}")
            dates[code] = day
            key = json.dumps(row, ensure_ascii=False, sort_keys=True, allow_nan=False)
            if key not in seen:
                seen.add(key)
                combined.append(row)
        value = dict(version=1, records=combined)
        atomic_write(path, json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2).encode("utf-8"))
        return dates
    finally:
        owner.release()
