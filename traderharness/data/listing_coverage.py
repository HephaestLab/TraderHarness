"""Verified listing lifetimes for local coverage, never historical Agent input.

Missing prices and first-seen quotes cannot establish an IPO or delisting. This
helper returns entries only when independent, locally retained source evidence
proves the lifetime; callers must require every exchange session for other codes.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from datetime import date, datetime
from pathlib import Path
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import pandas as pd

from traderharness.core.calendar import TradingCalendar
from traderharness.core.checkpoint import read_state_text
from traderharness.data.historical_universe import _digest, _normalize
from traderharness.data.security_identity import AVIC_CODE_CHANGE_EFFECTIVE
from traderharness.data.stock_registry_loader import is_a_share_stock_code

OFFICIAL_HOSTS = ("sse.com.cn", "szse.cn", "cninfo.com.cn", "bse.cn")


def _today():
    return datetime.now(ZoneInfo("Asia/Shanghai")).date()


def _basic_lifetimes(root):
    path = Path(root) / ".daily_shards/baostock_stock_basic.json"
    try:
        record = json.loads(read_state_text(path))
        if (not isinstance(record, dict)
                or record.get("version") != 1 or record.get("endpoint") != "query_stock_basic"
                or record.get("sha256") != _digest(record["payload"])
                or not math.isfinite(record["saved_at"]) or record["saved_at"] <= 0):
            return {}
        observed = datetime.fromtimestamp(record["saved_at"], ZoneInfo("Asia/Shanghai")).date()
        if observed > _today():
            return {}
        frame = _normalize(record)
        result = {}
        for row in frame.itertuples(index=False):
            first = row.ipoDate.date()
            last = None if pd.isna(row.outDate) else row.outDate.date()
            if first <= observed and (last is None or last <= observed):
                result[row.code[3:]] = (first, last)
        return result
    except (OSError, ValueError, KeyError, TypeError, OverflowError):
        return {}


def _date_in_text(text, day):
    compact = "".join(re.sub(r"<[^>]+>", "", text).split())
    forms = {
        day.isoformat(), f"{day.year}年{day.month}月{day.day}日",
        day.strftime("%Y年%m月%d日"), day.strftime("%Y/%m/%d"), day.strftime("%Y.%m.%d"),
    }
    dates = "(?:" + "|".join(re.escape(value) for value in forms) + ")"
    # An announcement's publication date also appears in the same source. The
    # claimed date must be tied to the actual listing statement, not just occur
    # somewhere in a document whose title happens to contain the word 上市.
    return bool(re.search(
        r"(?:上市(?:日期|时间)|挂牌(?:交易)?(?:日期|时间))[：:为是]*(?:确定为)?" + dates
        + r"|(?:将于|定于|于|自)" + dates + r"(?:起)?[^。；;]{0,60}(?:上市|挂牌)", compact,
    ))


def _document_text(text, suffix, source_url):
    """Decode retained extraction text without mixing separate source documents."""
    if suffix == ".json":
        value = json.loads(text)
        if not isinstance(value, dict) or not isinstance(value.get("result"), str):
            raise ValueError("Unsupported official extraction JSON")
        text = value["result"]
    # A captured web-tool result can contain several PDF documents. Its header
    # URL, rather than a code or date appearing elsewhere in the file, binds the
    # following text to the exact official document in the verified manifest.
    headers = list(re.finditer(r"(?m)^[^\n]*\((https://[^\s()]+)\)[ \t]*$", text))
    if headers:
        units = [text[header.end():headers[index + 1].start() if index + 1 < len(headers) else len(text)]
                 for index, header in enumerate(headers) if header.group(1) == source_url]
    elif suffix == ".json":
        raise ValueError("Official tool extraction lacks source document headers")
    else:
        units = [text]
    # Tool line/page locators are metadata, and may split a date between lines.
    return [re.sub(r"(?m)^[ \t]*L\d+(?:@P\d+(?:-\d+)?)?:[ \t]*", "", unit) for unit in units]


def _official_lifetimes(root):
    folder = Path(root) / ".daily_shards/listings"
    try:
        value = json.loads(read_state_text(folder / "confirmed.json"))
        if not isinstance(value, dict) or value.get("version") != 1 or not isinstance(value.get("records"), list):
            return {}
    except (OSError, ValueError, TypeError):
        return {}
    result, conflicts = {}, set()
    for row in value["records"]:
        try:
            code = row["stock_code"]
            first = date.fromisoformat(row["listing_date"])
            published = date.fromisoformat(row["published_date"])
            if (not isinstance(code, str) or not is_a_share_stock_code(code) or first > _today()
                    or published > first or not row["documents"] or row.get("status", "listed") != "listed"):
                continue
            source_text = []
            for document in row["documents"]:
                url = urlparse(document["url"])
                host = url.hostname or ""
                if (url.scheme != "https" or url.username or url.password or url.port not in (None, 443)
                        or not any(host == allowed or host.endswith("." + allowed) for allowed in OFFICIAL_HOSTS)):
                    raise ValueError("IPO evidence must be an official disclosure URL")
                doc_published = date.fromisoformat(document["published_date"])
                if doc_published > first:
                    raise ValueError("IPO evidence was not public by the listing date")
                verified_at = document["verified_at"]
                if not isinstance(verified_at, str):
                    raise ValueError("IPO evidence verification timestamp must be text")
                if verified_at.endswith("Z"):
                    verified_at = verified_at[:-1] + "+00:00"  # Python 3.10 compatibility.
                verified = datetime.fromisoformat(verified_at)
                if (verified.tzinfo is None or verified.date() > _today()
                        or verified.date() < max(published, doc_published)):
                    raise ValueError("IPO evidence lacks a valid dated verification")
                if (document["capture_kind"] not in {"official_pdf_text_extraction", "official_html"}
                        or not document.get("locator")):
                    raise ValueError("IPO evidence must retain an identified real text extraction")
                if (document["capture_kind"] == "official_pdf_text_extraction"
                        and document.get("original_pdf_bytes_available") is not False):
                    raise ValueError("Extracted text must not claim its digest is the original PDF digest")
                path = (folder / document["path"]).resolve()
                if not path.is_relative_to(folder.resolve()) or path.suffix.lower() not in {".txt", ".html", ".json"}:
                    raise ValueError("IPO evidence path escaped the retained extraction folder")
                raw = path.read_bytes()
                if len(raw) > 8 * 1024 * 1024 or hashlib.sha256(raw).hexdigest() != document["sha256"]:
                    raise ValueError("IPO extraction digest mismatch or unreasonable size")
                try:
                    text = raw.decode("utf-8")
                except UnicodeDecodeError:
                    text = raw.decode("gb18030")
                source_text.extend(_document_text(text, path.suffix.lower(), document["url"]))
            if not any(re.search(r"(?<!\d)" + re.escape(code) + r"(?!\d)", text)
                       and _date_in_text(text, first) for text in source_text):
                raise ValueError("Actual IPO code/date is absent from retained source text")
            if code in result and result[code] != (first, None):
                conflicts.add(code)
            result[code] = (first, None)
        except (OSError, ValueError, KeyError, TypeError, OverflowError, UnicodeDecodeError):
            continue  # An unverified record gives no coverage exemption.
    return {code: lifetime for code, lifetime in result.items() if code not in conflicts}


def listing_sessions(root, start, end, codes):
    """Return proven listed sessions for requested codes; unknown codes are absent.

    This local coverage-only view may use retained retrospective listing facts.
    It must never be exposed as a feature to a masked historical decision Agent.
    A known outDate is inclusive unless an independently retained official
    delisting decision proves an exclusive effective date. Quote absence never
    ends a lifetime.
    """
    start, end = date.fromisoformat(str(start)), date.fromisoformat(str(end))
    if start > end:
        raise ValueError("Listing coverage start is later than its end")
    selected = {str(code) for code in codes or ()}
    if not selected:
        return {}
    basic = _basic_lifetimes(root)
    official = _official_lifetimes(root)
    from traderharness.data.delisting_coverage import confirmed_delistings

    delistings = confirmed_delistings(root)
    conflicts = {code for code in basic.keys() & official.keys() if basic[code][0] != official[code][0]}
    life = {**official, **basic}
    sessions = set(TradingCalendar(strict=True).get_trading_days(start, end))
    result = {}
    effective = AVIC_CODE_CHANGE_EFFECTIVE.date()
    for code in selected - conflicts:
        if code == "302132":
            # The established stable entity owns the old 300114 history. Its
            # new ticker's IPO field cannot erase already-existing listed days.
            if ((start < effective and "300114" not in basic)
                    or (end >= effective and code not in life)):
                continue
            days = set()
            for source, before in (("300114", True), ("302132", False)):
                if source not in life:
                    continue
                first, last = life[source]
                days.update(day for day in sessions if first <= day and (last is None or day <= last)
                            and (day < effective if before else day >= effective)
                            and (source not in delistings or day < delistings[source]))
            result[code] = days
        elif code in life:
            first, last = life[code]
            result[code] = {day for day in sessions if first <= day and (last is None or day <= last)
                            and (code not in delistings or day < delistings[code])}
        elif code in delistings:
            # The end is proven, but no IPO fact permits removing earlier days.
            result[code] = {day for day in sessions if day < delistings[code]}
    return result
