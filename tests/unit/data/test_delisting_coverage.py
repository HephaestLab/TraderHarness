import hashlib
import json
from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

from traderharness.data.daily_membership import known_daily_members
from traderharness.data.historical_universe import FIELDS, _digest
from traderharness.data.listing_coverage import listing_sessions


def evidence(root, *, code="601059", effective="2026-10-19", text=None,
             source="https://www.sse.com.cn/disclosure/delisting.html"):
    folder = root / ".daily_shards/delistings"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{code}-{effective}.html"
    path.write_text(text or f"证券代码：{code}。本所决定，公司股票自{effective}日起终止上市。", encoding="utf-8")
    return dict(stock_code=code, effective_date=effective, published_date="2026-10-16", status="delisted",
                documents=[dict(url=source, path=path.name, sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                                published_date="2026-10-16", capture_kind="official_html", locator="decision paragraph",
                                verified_at="2026-11-03T10:00:00+08:00")])


def manifest(root, records):
    path = root / ".daily_shards/delistings/confirmed.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(dict(version=1, records=records), ensure_ascii=False), encoding="utf-8")
    return path


def registry(root):
    payload = dict(fields=FIELDS, rows=[
        ["sh.601059", "delisting", "2023-01-01", "2026-10-19", "1", "0"],
        ["sh.600896", "legacy inclusive", "1996-01-01", "2026-10-19", "1", "0"],
        ["sz.000001", "still listed", "1991-04-03", "", "1", "1"],
    ])
    record = dict(version=1, endpoint="query_stock_basic", payload=payload, sha256=_digest(payload),
                  saved_at=datetime(2026, 11, 3, 12, tzinfo=ZoneInfo("Asia/Shanghai")).timestamp(),
                  complete=True, last_page=1, per_page_count=100, last_page_rows=3)
    path = root / ".daily_shards/baostock_stock_basic.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record), encoding="utf-8")


def test_verified_effective_delisting_excludes_boundary_but_legacy_outdate_stays_inclusive(tmp_path):
    registry(tmp_path)
    manifest(tmp_path, [evidence(tmp_path)])
    result = listing_sessions(tmp_path, "2026-10-16", "2026-10-20", ["601059", "600896", "000001"])
    assert result["601059"] == {date(2026, 10, 16)}
    assert result["600896"] == {date(2026, 10, 16), date(2026, 10, 19)}
    assert result["000001"] == {date(2026, 10, 16), date(2026, 10, 19), date(2026, 10, 20)}


def test_daily_members_respect_effective_date_even_if_quote_list_contains_stale_code(tmp_path):
    registry(tmp_path)
    manifest(tmp_path, [evidence(tmp_path)])
    before, _ = known_daily_members(tmp_path, date(2026, 10, 16))
    after, proof = known_daily_members(tmp_path, date(2026, 10, 19), ["601059"])
    assert "601059" in before
    assert "601059" not in after
    assert "600896" in after
    assert proof["official_delisting_exclusions"] == {"601059": "2026-10-19"}


def test_delisting_alone_never_invents_an_ipo_boundary(tmp_path):
    manifest(tmp_path, [evidence(tmp_path)])
    assert listing_sessions(tmp_path, "2026-10-16", "2026-10-20", ["601059"]) == {
        "601059": {date(2026, 10, 16)}
    }


@pytest.mark.parametrize("statement", [
    "本所决定自2026年10月19日起终止其股票在本所上市交易。",
    "东兴证券A股股票终止上市暨摘牌日为2026年10月19日。",
    "摘牌日期：2026 年10 月19 日。",
    "公司股票将在2026年10月19日摘牌。",
    "摘牌日期：2026年10月19日\n二、主要内容\n公司提交了申请。",
])
def test_exchange_effective_date_wordings(tmp_path, statement):
    from traderharness.data.delisting_coverage import confirmed_delistings

    manifest(tmp_path, [evidence(tmp_path, text="证券代码601059。" + statement)])
    assert confirmed_delistings(tmp_path) == {"601059": date(2026, 10, 19)}


@pytest.mark.parametrize("change", [
    {"url": "https://sse.com.cn.evil.example/fake"},
    {"url": "http://www.sse.com.cn/fake"},
    {"url": "https://user@www.sse.com.cn/fake"},
    {"url": "https://www.sse.com.cn:444/fake"},
    {"path": "../outside.txt"},
    {"sha256": "0" * 64},
    {"published_date": "2026-10-20"},
    {"verified_at": "2026-11-03T10:00:00"},
    {"verified_at": "2099-01-01T00:00:00+08:00"},
    {"capture_kind": "user_summary"},
    {"locator": ""},
])
def test_bad_evidence_never_grants_a_coverage_exemption(tmp_path, change):
    from traderharness.data.delisting_coverage import confirmed_delistings

    row = evidence(tmp_path)
    row["documents"][0].update(change)
    manifest(tmp_path, [row])
    assert confirmed_delistings(tmp_path) == {}


@pytest.mark.parametrize("text", [
    "证券代码601059。发布时间2026-10-19。公司股票终止上市。",
    "证券代码601059。预计于2026-10-19终止上市。",
    "证券代码601059。拟于2026-10-19终止上市。",
    "证券代码601059。若申请通过，将于2026-10-19终止上市。",
    "证券代码601059。公司申请于2026-10-19终止上市。",
    "证券代码601059。公司计划于2026-10-19终止上市。",
    "证券代码601059。公司股票未于2026-10-19终止上市。",
    "证券代码601059。本所撤销自2026-10-19起终止上市的决定。",
    "证券代码601059。股票自2026-10-19起暂停上市。",
    "证券代码601198。股票自2026-10-19起终止上市。",
])
def test_publication_plans_suspension_and_other_code_are_not_effective_delisting(tmp_path, text):
    from traderharness.data.delisting_coverage import confirmed_delistings

    manifest(tmp_path, [evidence(tmp_path, text=text)])
    assert confirmed_delistings(tmp_path) == {}


def test_conflicting_valid_records_fail_closed_and_atomic_writer_preserves_old_manifest(tmp_path):
    from traderharness.data.delisting_coverage import confirmed_delistings, record_confirmed_delistings

    first = evidence(tmp_path)
    second = evidence(tmp_path, effective="2026-10-20")
    path = manifest(tmp_path, [first, second])
    assert confirmed_delistings(tmp_path) == {}
    manifest(tmp_path, [first])
    original = path.read_bytes()
    with pytest.raises(ValueError, match="conflict"):
        record_confirmed_delistings(tmp_path, [second])
    assert path.read_bytes() == original


def test_writer_validates_whole_batch_before_publishing_and_is_idempotent(tmp_path):
    from traderharness.data.delisting_coverage import confirmed_delistings, record_confirmed_delistings

    first = evidence(tmp_path)
    path = manifest(tmp_path, [first])
    original = path.read_bytes()
    second = evidence(tmp_path, code="601198")
    invalid = evidence(tmp_path, code="000016")
    invalid["documents"][0]["sha256"] = "0" * 64
    with pytest.raises(ValueError):
        record_confirmed_delistings(tmp_path, [second, invalid])
    assert path.read_bytes() == original
    record_confirmed_delistings(tmp_path, [first, second])
    record_confirmed_delistings(tmp_path, [first, second])
    assert confirmed_delistings(tmp_path) == {"601059": date(2026, 10, 19), "601198": date(2026, 10, 19)}
    assert len(json.loads(path.read_text(encoding="utf-8"))["records"]) == 2


def test_pdf_extraction_is_bound_to_one_exact_document_and_original_pdf_is_not_claimed(tmp_path):
    from traderharness.data.delisting_coverage import confirmed_delistings

    row = evidence(tmp_path)
    folder = tmp_path / ".daily_shards/delistings"
    source = row["documents"][0]["url"]
    path = folder / "extraction.json"
    path.write_text(json.dumps({"result": f" ({source})\nL0@P0: 证券代码601059\n"
                               "L1@P0: 公司股票自2026年10\nL2@P0: 月19日起终止上市。\n"
                               " (https://www.sse.com.cn/another.pdf)\n股票自2026年10月20日起终止上市。"},
                              ensure_ascii=False), encoding="utf-8")
    row["documents"][0].update(path=path.name, sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                                capture_kind="official_pdf_text_extraction", original_pdf_bytes_available=False)
    manifest(tmp_path, [row])
    assert confirmed_delistings(tmp_path) == {"601059": date(2026, 10, 19)}
    row["effective_date"] = "2026-10-20"
    manifest(tmp_path, [row])
    assert confirmed_delistings(tmp_path) == {}


def test_announcement_date_in_same_sentence_cannot_replace_effective_date(tmp_path):
    from traderharness.data.delisting_coverage import confirmed_delistings

    manifest(tmp_path, [evidence(tmp_path, effective="2026-10-16",
                                 text="证券代码601059。公司于2026年10月16日公告，将于2026年10月19日终止上市。")])
    assert confirmed_delistings(tmp_path) == {}


def original_pdf_evidence(root):
    row = evidence(root, source="https://static.cninfo.com.cn/finalpage/2026-10-16/1220000000.PDF")
    folder = root / ".daily_shards/delistings"
    text = folder / "original-extraction.txt"
    text.write_text("证券代码601059。公司股票自2026年10月19日起终止上市。", encoding="utf-8")
    pdf = folder / "original.pdf"
    pdf.write_bytes(b"%PDF-1.7\nretained fixture bytes\n%%EOF\n")
    observed = "2026-11-03T09:00:00+08:00"
    receipt = dict(url=row["documents"][0]["url"], method="GET", status=200,
                   observed_at=observed, content_type="application/pdf", bytes=pdf.stat().st_size,
                   sha256=hashlib.sha256(pdf.read_bytes()).hexdigest())
    receipt_path = folder / "original-request.json"
    receipt_path.write_text(json.dumps(receipt), encoding="utf-8")
    row["documents"][0].update(
        path=text.name, sha256=hashlib.sha256(text.read_bytes()).hexdigest(),
        capture_kind="official_pdf_text_extraction", original_pdf_bytes_available=True,
        original_pdf_path=pdf.name, original_pdf_sha256=receipt["sha256"],
        original_pdf_request_receipt_path=receipt_path.name,
        original_pdf_request_receipt_sha256=hashlib.sha256(receipt_path.read_bytes()).hexdigest(),
        original_pdf_observed_at=observed,
    )
    return row


def test_original_pdf_request_binding_allows_reviewed_effective_delisting(tmp_path):
    from traderharness.data.delisting_coverage import confirmed_delistings, record_confirmed_delistings

    row = original_pdf_evidence(tmp_path)
    record_confirmed_delistings(tmp_path, [row])
    assert confirmed_delistings(tmp_path) == {"601059": date(2026, 10, 19)}


@pytest.mark.parametrize("field,value", [
    ("url", "https://static.cninfo.com.cn/different.PDF"),
    ("method", "POST"),
    ("status", 403),
    ("content_type", "text/html"),
    ("bytes", 1),
    ("sha256", "0" * 64),
    ("observed_at", "2026-11-03T09:00:00"),
    ("observed_at", "2026-11-03T11:00:00+08:00"),
    ("observed_at", "2026-10-15T10:00:00+08:00"),
])
def test_original_pdf_rebound_invalid_request_cannot_grant_exemption(tmp_path, field, value):
    from traderharness.data.delisting_coverage import confirmed_delistings, record_confirmed_delistings

    row = original_pdf_evidence(tmp_path)
    folder = tmp_path / ".daily_shards/delistings"
    doc = row["documents"][0]
    path = folder / doc["original_pdf_request_receipt_path"]
    receipt = json.loads(path.read_text(encoding="utf-8"))
    receipt[field] = value
    path.write_text(json.dumps(receipt), encoding="utf-8")
    doc["original_pdf_request_receipt_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    if field == "observed_at":
        doc["original_pdf_observed_at"] = value
    with pytest.raises(ValueError, match="original PDF"):
        record_confirmed_delistings(tmp_path, [row])
    manifest(tmp_path, [row])
    assert confirmed_delistings(tmp_path) == {}


@pytest.mark.parametrize("corruption", ["missing_pdf", "changed_pdf", "changed_receipt", "html_bytes",
                                       "escaped_pdf", "escaped_receipt", "observed_mismatch"])
def test_original_pdf_bytes_and_paths_are_bound_without_altering_prior_manifest(tmp_path, corruption):
    from traderharness.data.delisting_coverage import record_confirmed_delistings

    original_manifest = manifest(tmp_path, [evidence(tmp_path)])
    before = original_manifest.read_bytes()
    row = original_pdf_evidence(tmp_path)
    doc = row["documents"][0]
    folder = tmp_path / ".daily_shards/delistings"
    pdf, receipt_path = folder / doc["original_pdf_path"], folder / doc["original_pdf_request_receipt_path"]
    if corruption == "missing_pdf":
        pdf.unlink()
    elif corruption == "changed_pdf":
        pdf.write_bytes(pdf.read_bytes() + b"modified")
    elif corruption == "changed_receipt":
        receipt_path.write_bytes(receipt_path.read_bytes() + b" ")
    elif corruption == "html_bytes":
        pdf.write_bytes(b"<html>HTTP 200 is not a PDF</html>")
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        receipt.update(sha256=hashlib.sha256(pdf.read_bytes()).hexdigest(), bytes=pdf.stat().st_size)
        receipt_path.write_text(json.dumps(receipt), encoding="utf-8")
        doc.update(original_pdf_sha256=receipt["sha256"],
                   original_pdf_request_receipt_sha256=hashlib.sha256(receipt_path.read_bytes()).hexdigest())
    elif corruption == "escaped_pdf":
        doc["original_pdf_path"] = "../original.pdf"
    elif corruption == "escaped_receipt":
        doc["original_pdf_request_receipt_path"] = "../original-request.json"
    else:
        doc["original_pdf_observed_at"] = "2026-11-03T08:00:00+08:00"
    with pytest.raises(ValueError, match="original PDF"):
        record_confirmed_delistings(tmp_path, [row])
    assert original_manifest.read_bytes() == before
