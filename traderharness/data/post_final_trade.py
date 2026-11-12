"""Retrospective non-trading intervals after an officially recorded final trade.

An issuer's suspension notice alone has no implied end. A complete exchange
yearbook supplies the actual final trade, and an independently confirmed
delisting decision supplies the exclusive end. None of this is Agent PIT data.
"""

import hashlib
import re
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse

from traderharness.data.delisting_coverage import (
    MARKET_TIMEZONE,
    OFFICIAL_HOSTS,
    _retained_original_pdf,
    confirmed_delistings,
)
from traderharness.data.stock_registry_loader import is_a_share_stock_code

STATUS = "post_final_trade_pre_delisting"
YEARBOOK = "official_yearbook_last_trading_date"
INITIAL = "official_initial_suspension"


def _document(folder, doc, reviewed):
    """Read identified text only after binding its original PDF and GET receipt."""
    parsed = urlparse(doc["url"])
    host = parsed.hostname or ""
    if (parsed.scheme != "https" or parsed.username or parsed.password or parsed.port not in (None, 443)
            or not any(host == domain or host.endswith("." + domain) for domain in OFFICIAL_HOSTS)
            or doc.get("capture_kind") != "official_pdf_text_extraction"
            or doc.get("original_pdf_bytes_available") is not True
            or not isinstance(doc.get("locator"), str) or not doc["locator"].strip()):
        raise ValueError("post-final-trade evidence requires identified original official PDFs")
    published = date.fromisoformat(doc["published_date"])
    verified = datetime.fromisoformat(doc["verified_at"])
    if (verified.tzinfo is None or verified > reviewed
            or published > verified.astimezone(MARKET_TIMEZONE).date()):
        raise ValueError("post-final-trade document verification date is invalid")
    _retained_original_pdf(folder, doc, published, verified)
    relative = Path(doc["path"])
    path = (folder / relative).resolve()
    if (relative.is_absolute() or ".." in relative.parts or not path.is_relative_to(folder)
            or path.suffix.lower() != ".txt" or path.stat().st_size > 32 * 1024 * 1024):
        raise ValueError("post-final-trade extraction must remain in its retained folder")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != doc["sha256"]:
        raise ValueError("post-final-trade extraction digest mismatch")
    return raw.decode("utf-8"), published


def _yearbook_final_trade(text, code, year):
    """Parse full-year scope and the exact row beneath the bilingual table header.

    The supported SZSE table explicitly uses MM/DD/YYYY. Never treat the nearby
    listing-date column, year-end quote table, or a reviewer's prose as this fact.
    """
    compact = "".join(text.split())
    if ("深圳证券交易所市场统计年鉴" not in compact
            or "SHENZHENSTOCKEXCHANGEFACTBOOK" + str(year) not in compact):
        raise ValueError("official SZSE yearbook title/year is absent")
    scope = re.findall(
        r"(?m)^\s*(?:\d+\.\s*)?统计时期\s*[:：]\s*(\d{4})\s*年\s*1\s*月\s*1\s*日\s*至\s*"
        r"(\d{4})\s*年\s*12\s*月\s*31\s*日[。.]", text)
    if scope != [(str(year), str(year))]:
        raise ValueError("official yearbook must explicitly cover one complete calendar year")
    rows = []
    for page in text.split("\f"):
        compact = "".join(page.split())
        if ("代码证券简称除牌原因上市日期最后买卖日期" not in compact
                or "CodeSecurityReasonListingDateLastTradingDate" not in compact):
            continue
        for line in page.splitlines():
            if re.match(r"\s*" + re.escape(code) + r"(?:\s|$)", line):
                match = re.fullmatch(
                    r"\s*" + re.escape(code) + r"\s+\S+(?:\s+\S+)*?\s+退市\s+"
                    r"(\d{2}/\d{2}/\d{4})\s+(\d{2}/\d{2}/\d{4})\s*", line)
                if not match:
                    raise ValueError("exact yearbook security row is ambiguous or malformed")
                listed, final = (datetime.strptime(value, "%m/%d/%Y").date() for value in match.groups())
                if listed > final or final.year != year:
                    raise ValueError("yearbook final-trade date is outside the verified annual scope")
                rows.append(final)
    if len(rows) != 1:
        raise ValueError("yearbook requires exactly one final-trade row for the requested security")
    return rows[0]


def _initial_suspension(text, code):
    compact = "".join(text.split())
    identifiers = re.findall(r"证券代码[：:]?(\d{6})(?!\d)", compact)
    if set(identifiers) != {code}:
        raise ValueError("initial suspension notice does not identify exactly the requested security")
    found = []
    pattern = (r"公司股票(?:已|将)?自(\d{4})年(\d{1,2})月(\d{1,2})日"
               r"(?:[（(](?:周|星期)[一二三四五六日天][）)])?开市起停牌")
    for sentence in re.split(r"[。；;!?！？]", compact):
        for match in re.finditer(pattern, sentence):
            if re.search(r"若|如果|如获|如经|拟|预计|可能|尚需|申请|未|不会|取消|撤销", sentence[:match.end()]):
                continue
            found.append(date(*(int(part) for part in match.groups())))
    if len(set(found)) != 1:
        raise ValueError("initial suspension requires an unconditional dated opening suspension statement")
    return found[0]


def validate_post_final_trade(root, folder, row):
    """Return the bounded interval only when all three official sources agree."""
    folder = Path(folder).resolve()
    code = row["stock_code"]
    first, last, stated_final, effective, published = (
        date.fromisoformat(row[key]) for key in ("start_date", "end_date", "last_trading_date",
                                                "effective_delisting_date", "published_date"))
    reviewed = datetime.fromisoformat(row["reviewed_at"])
    year = row["yearbook_year"]
    today = datetime.now(MARKET_TIMEZONE).date()
    if (not isinstance(code, str) or not is_a_share_stock_code(code) or not code.startswith(("0", "3"))
            or row.get("status") != STATUS or row.get("usage") != "coverage_only_retrospective_fact"
            or not isinstance(year, int) or isinstance(year, bool) or not 1990 <= year <= today.year
            or reviewed.tzinfo is None or reviewed.astimezone(MARKET_TIMEZONE).date() > today
            or last > reviewed.astimezone(MARKET_TIMEZONE).date() or not row.get("reason")
            or "resumption_date" in row or "resume_date" in row):
        raise ValueError("post-final-trade facts require a past reviewed coverage-only interval")
    docs = row["documents"]
    if (not isinstance(docs, list) or len(docs) != 2 or any(not isinstance(doc, dict) for doc in docs)
            or {doc.get("role") for doc in docs} != {YEARBOOK, INITIAL}):
        raise ValueError("post-final-trade requires separate yearbook and initial suspension originals")
    by_role = {doc["role"]: doc for doc in docs}
    yearbook_url = urlparse(by_role[YEARBOOK]["url"])
    if ((yearbook_url.hostname or "") not in {"docs.static.szse.cn", "www.szse.cn"}
            or not yearbook_url.path.startswith("/www/market/periodical/year/")):
        raise ValueError("final-trade source must be the official SZSE annual yearbook")
    book, book_published = _document(folder, by_role[YEARBOOK], reviewed)
    notice, notice_published = _document(folder, by_role[INITIAL], reviewed)
    observed = datetime.fromisoformat(by_role[YEARBOOK]['original_pdf_observed_at'])
    if (row.get('original_publication_date_unknown') is not True
            or by_role[YEARBOOK].get('publication_date_basis') != 'retrieval_date_upper_bound'
            or book_published != observed.astimezone(MARKET_TIMEZONE).date()):
        raise ValueError('yearbook availability must conservatively use the bound actual retrieval date')
    final = _yearbook_final_trade(book, code, year)
    suspended = _initial_suspension(notice, code)
    if (book_published <= date(year, 12, 31) or published != max(book_published, notice_published)
            or notice_published > suspended or final != stated_final
            or first != suspended or first <= final or first > last
            or effective.year != year or last != effective - timedelta(days=1)):
        raise ValueError("requested interval does not match the source dates and full-year scope")
    # Revalidate the independent official decision on every read; removing or
    # invalidating it cannot leave behind an unbounded non-trading exemption.
    if confirmed_delistings(root).get(code) != effective:
        raise ValueError("matching confirmed effective delisting evidence is absent or conflicting")
    return code, first, last, published, True
