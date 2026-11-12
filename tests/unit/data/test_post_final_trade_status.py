"""No candles are expected only after three independent official facts agree."""

import hashlib
import json
from datetime import date, datetime, timedelta, timezone

import pytest

from traderharness.data.daily_status import confirmed_nontrading_days, record_confirmed_suspensions
from traderharness.data.delisting_coverage import record_confirmed_delistings

YEARBOOK = """深圳证券交易所市场统计年鉴
SHENZHEN STOCK EXCHANGE FACT BOOK
2024
统计时期：2024 年 1 月 1 日至 2024 年 12 月 31 日。
\f代码 证券简称 除牌原因 上市日期 最后买卖日期
Code Security Reason Listing Date Last Trading Date
300495 *ST美尚 退市 12/22/2015 05/08/2024
300742 越博退 退市 05/08/2018 07/19/2024
"""
INITIAL = "证券代码：300495\n公司股票已自2024年5月9日（周四）开市起停牌。"
OBSERVED = "2026-11-03T09:00:00+08:00"


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def proof(root, *, yearbook=YEARBOOK, initial=INITIAL):
    folder = root / ".daily_shards/status"
    folder.mkdir(parents=True, exist_ok=True)
    docs = []
    for role, text, published, url in [
        ("official_yearbook_last_trading_date", yearbook, "2026-11-03",
         "https://docs.static.szse.cn/www/market/periodical/year/yearbook.pdf"),
        ("official_initial_suspension", initial, "2024-05-09",
         "https://disc.static.szse.cn/disc/finalpage/2024-05-09/notice.PDF"),
    ]:
        path, pdf, receipt = (folder / (role + suffix) for suffix in (".txt", ".pdf", ".json"))
        path.write_text(text, encoding="utf-8")
        pdf.write_bytes(b"%PDF-1.7\nfixture retained source\n%%EOF\n")
        receipt.write_text(json.dumps(dict(url=url, method="GET", status=200, observed_at=OBSERVED,
                                           content_type="application/pdf", bytes=pdf.stat().st_size,
                                           sha256=digest(pdf))), encoding="utf-8")
        docs.append(dict(role=role, url=url, published_date=published, path=path.name, sha256=digest(path),
                         capture_kind="official_pdf_text_extraction", original_pdf_bytes_available=True,
                         locator="full extraction, annual scope and delisted-securities table" if "yearbook" in role
                         else "security identifier and opening suspension statement",
                         verified_at="2026-11-03T10:00:00+08:00", original_pdf_path=pdf.name,
                         original_pdf_sha256=digest(pdf), original_pdf_request_receipt_path=receipt.name,
                         original_pdf_request_receipt_sha256=digest(receipt), original_pdf_observed_at=OBSERVED))
        if "yearbook" in role:
            docs[-1]["publication_date_basis"] = "retrieval_date_upper_bound"
    delist = root / ".daily_shards/delistings"
    delist.mkdir(parents=True, exist_ok=True)
    notice = delist / "effective.html"
    notice.write_text("证券代码300495。公司股票将在2024年9月20日摘牌。", encoding="utf-8")
    record_confirmed_delistings(root, [dict(stock_code="300495", effective_date="2024-09-20",
        published_date="2024-09-19", status="delisted", documents=[dict(
            url="https://www.szse.cn/disclosure/decision.html", published_date="2024-09-19",
            path=notice.name, sha256=digest(notice), capture_kind="official_html",
            locator="effective delisting decision", verified_at="2026-11-03T10:00:00+08:00")])])
    return dict(stock_code="300495", status="post_final_trade_pre_delisting", start_date="2024-05-09",
                end_date="2024-09-19", last_trading_date="2024-05-08", effective_delisting_date="2024-09-20",
                yearbook_year=2024, published_date="2026-11-03", usage="coverage_only_retrospective_fact",
                original_publication_date_unknown=True,
                reviewed_at="2026-11-03T11:00:00+08:00", reason="Three bound official sources agree.",
                documents=docs)


def test_three_official_facts_cover_june_only_through_explicit_retrospective_path(tmp_path):
    row = proof(tmp_path)
    record_confirmed_suspensions(tmp_path, [row])
    assert confirmed_nontrading_days(tmp_path, "2024-06-01", "2024-06-30") == {}
    covered = confirmed_nontrading_days(tmp_path, "2024-06-01", "2024-06-30", include_retrospective=True)
    assert covered == {"300495": {date(2024, 6, day) for day in
                                  (3, 4, 5, 6, 7, 11, 12, 13, 14, 17, 18, 19, 20, 21, 24, 25, 26, 27, 28)}}
    all_days = confirmed_nontrading_days(tmp_path, "2024-05-08", "2024-09-20", include_retrospective=True)["300495"]
    assert min(all_days) == date(2024, 5, 9)
    assert max(all_days) == date(2024, 9, 19)
    assert date(2024, 5, 8) not in all_days and date(2024, 9, 20) not in all_days


@pytest.mark.parametrize("text", [
    YEARBOOK.replace("300495", "300494"),
    YEARBOOK.replace("05/08/2024", "08/05/2024"),
    YEARBOOK.replace("12 月 31 日", "6 月 30 日"),
    YEARBOOK.replace("统计时期", "说明人声称统计时期不明"),
    YEARBOOK.replace("最后买卖日期", "上市日期"),
    YEARBOOK.replace("Listing Date Last Trading Date", "Last Trading Date Listing Date"),
    YEARBOOK.replace("*ST美尚 退市", "*ST美尚 停牌"),
    YEARBOOK + "300495 *ST美尚 退市 12/22/2015 05/09/2024\n",
    YEARBOOK.replace("300495 *ST美尚 退市 12/22/2015 05/08/2024", "人工备注300495最后交易2024-05-08"),
])
def test_actual_annual_scope_and_exact_table_row_are_required(tmp_path, text):
    row = proof(tmp_path, yearbook=text)
    with pytest.raises(ValueError):
        record_confirmed_suspensions(tmp_path, [row])
    assert not (tmp_path / ".daily_shards/status/confirmed.json").exists()


@pytest.mark.parametrize("text", [
    INITIAL.replace("300495", "300494"),
    INITIAL.replace("已自", "拟于"),
    INITIAL.replace("已自", "如获批准，将自"),
    INITIAL.replace("开市起", "13:00起"),
    INITIAL.replace("停牌", "复牌"),
    INITIAL.replace("5月9日", "5月10日"),
    "证券代码300495。公告日期2024年5月9日。公司股票停牌。",
])
def test_initial_suspension_requires_security_and_actual_full_session_start(tmp_path, text):
    with pytest.raises(ValueError):
        record_confirmed_suspensions(tmp_path, [proof(tmp_path, initial=text)])


@pytest.mark.parametrize("field,value", [
    ("usage", "point_in_time_status"), ("start_date", "2024-05-08"),
    ("end_date", "2024-09-20"), ("last_trading_date", "2024-05-07"),
    ("effective_delisting_date", "2024-09-21"), ("yearbook_year", 2025),
    ("resumption_date", "2024-09-20"), ("published_date", "2024-05-09"),
    ("original_publication_date_unknown", False), ("reviewed_at", "2026-11-03T11:00:00"),
])
def test_requested_fields_cannot_expand_or_relabel_verified_interval(tmp_path, field, value):
    row = proof(tmp_path)
    row[field] = value
    with pytest.raises(ValueError):
        record_confirmed_suspensions(tmp_path, [row])


@pytest.mark.parametrize("change", [
    {"original_pdf_bytes_available": False}, {"sha256": "0" * 64},
    {"url": "https://docs.static.szse.cn.evil.example/yearbook.pdf"},
    {"original_pdf_path": "../outside.pdf"}, {"role": "official_initial_suspension"},
    {"publication_date_basis": "exact_issuer_publication"}, {"published_date": "2025-10-31"},
])
def test_source_capture_binding_is_mandatory(tmp_path, change):
    row = proof(tmp_path)
    row["documents"][0].update(change)
    with pytest.raises(ValueError):
        record_confirmed_suspensions(tmp_path, [row])


def test_bad_request_binding_and_missing_delisting_preserve_previous_manifest(tmp_path):
    row = proof(tmp_path)
    record_confirmed_suspensions(tmp_path, [row])
    status = tmp_path / ".daily_shards/status/confirmed.json"
    before = status.read_bytes()
    receipt = tmp_path / ".daily_shards/status" / row["documents"][0]["original_pdf_request_receipt_path"]
    value = json.loads(receipt.read_text())
    value["bytes"] += 1
    receipt.write_text(json.dumps(value))
    row["documents"][0]["original_pdf_request_receipt_sha256"] = digest(receipt)
    with pytest.raises(ValueError, match="original PDF"):
        record_confirmed_suspensions(tmp_path, [row])
    assert status.read_bytes() == before


def test_later_invalidated_delisting_cannot_leave_nontrading_exemption(tmp_path):
    row = proof(tmp_path)
    record_confirmed_suspensions(tmp_path, [row])
    (tmp_path / ".daily_shards/delistings/effective.html").write_text("changed source")
    with pytest.raises(ValueError, match="delisting"):
        confirmed_nontrading_days(tmp_path, "2024-06-01", "2024-06-30", include_retrospective=True)


@pytest.mark.parametrize("offset", ["+08:00", "+00:00"])
def test_final_trade_review_uses_market_today_even_when_system_date_is_previous_day(tmp_path, monkeypatch, offset):
    import traderharness.data.daily_status as daily_status
    import traderharness.data.post_final_trade as post_final_trade

    instant = datetime.fromisoformat("2026-11-03T01:00:00+08:00")

    class UtcSystemDate(date):
        @classmethod
        def today(cls):
            return instant.astimezone(timezone.utc).date()

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            assert tz is not None, "market today must request an explicit timezone"
            return instant.astimezone(tz)

    for module in (post_final_trade, daily_status):
        monkeypatch.setattr(module, "date", UtcSystemDate)
        monkeypatch.setattr(module, "datetime", FrozenDateTime)
    row = proof(tmp_path)
    zone = datetime.fromisoformat("2026-11-03T00:30:00" + offset).tzinfo
    observed = instant - timedelta(minutes=30)
    row["reviewed_at"] = instant.astimezone(zone).isoformat()
    for doc in row["documents"]:
        doc["verified_at"] = (instant - timedelta(minutes=10)).astimezone(zone).isoformat()
        doc["original_pdf_observed_at"] = observed.astimezone(zone).isoformat()
        path = tmp_path / ".daily_shards/status" / doc["original_pdf_request_receipt_path"]
        receipt = json.loads(path.read_text())
        receipt["observed_at"] = doc["original_pdf_observed_at"]
        path.write_text(json.dumps(receipt))
        doc["original_pdf_request_receipt_sha256"] = digest(path)
    record_confirmed_suspensions(tmp_path, [row])
    assert len(confirmed_nontrading_days(tmp_path, "2024-06-01", "2024-06-30",
                                       include_retrospective=True)["300495"]) == 19
    assert confirmed_nontrading_days(tmp_path, "2024-06-01", "2024-06-30") == {}
