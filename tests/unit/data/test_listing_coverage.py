import hashlib
import json
from datetime import date, datetime

import pandas as pd

from traderharness.data.historical_universe import FIELDS, _digest
from traderharness.data.listing_coverage import listing_sessions


def _basic(root, rows):
    payload = {"fields": FIELDS, "rows": rows}
    record = dict(version=1, endpoint="query_stock_basic", payload=payload, sha256=_digest(payload),
                  saved_at=1792022400.0, complete=True, last_page=1, per_page_count=1000, last_page_rows=len(rows))
    path = root / ".daily_shards/baostock_stock_basic.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record), encoding="utf-8")
    return path


def _official(root, *, listing="2026-10-15", source="https://www.szse.cn/disclosure/test.pdf"):
    folder = root / ".daily_shards/listings"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "evidence.txt"
    path.write_text(f"证券代码：001246\n上市日期：{listing}\n股票于该日期上市。", encoding="utf-8")
    value = {"version": 1, "records": [{
        "stock_code": "001246", "listing_date": listing, "published_date": "2026-10-14",
        "documents": [{"url": source, "path": "evidence.txt", "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                       "published_date": "2026-10-14", "capture_kind": "official_pdf_text_extraction",
                       "original_pdf_bytes_available": False, "locator": "page 1",
                       "verified_at": "2026-10-15T09:00:00+08:00"}],
    }]}
    (folder / "confirmed.json").write_text(json.dumps(value), encoding="utf-8")
    return folder, value


def test_verified_basic_excludes_pre_ipo_but_requires_listing_session(tmp_path):
    _basic(tmp_path, [["sh.603999", "新股", "2026-10-15", "", "1", "1"]])
    assert listing_sessions(tmp_path, date(2026, 10, 13), date(2026, 10, 15), ["603999"]) == {
        "603999": {date(2026, 10, 15)},
    }


def test_delisting_day_is_inclusive_and_unknown_code_is_not_exempt(tmp_path):
    _basic(tmp_path, [["sh.600896", "退市", "1996-01-01", "2026-10-14", "1", "0"]])
    assert listing_sessions(tmp_path, "2026-10-13", "2026-10-15", ["600896", "600000"]) == {
        "600896": {date(2026, 10, 13), date(2026, 10, 14)},
    }


def test_basic_payload_tamper_is_not_a_listing_exemption(tmp_path):
    path = _basic(tmp_path, [["sh.603999", "新股", "2026-10-15", "", "1", "1"]])
    record = json.loads(path.read_text())
    record["payload"]["rows"][0][2] = "2026-10-16"
    path.write_text(json.dumps(record))
    assert listing_sessions(tmp_path, "2026-10-13", "2026-10-15", ["603999"]) == {}


def test_official_extraction_proves_ipo_without_fabricating_raw_pdf(tmp_path):
    _official(tmp_path)
    assert listing_sessions(tmp_path, "2026-10-13", "2026-10-15", ["001246"]) == {
        "001246": {date(2026, 10, 15)},
    }


def test_official_tamper_or_unapproved_url_is_not_an_exemption(tmp_path):
    folder, _ = _official(tmp_path)
    (folder / "evidence.txt").write_text("tampered", encoding="utf-8")
    assert listing_sessions(tmp_path, "2026-10-13", "2026-10-15", ["001246"]) == {}
    _official(tmp_path, source="https://szse.cn.evil.example/test.pdf")
    assert listing_sessions(tmp_path, "2026-10-13", "2026-10-15", ["001246"]) == {}


def test_official_source_must_contain_actual_listing_date_and_stay_inside_evidence_folder(tmp_path):
    folder, value = _official(tmp_path)
    value["records"][0]["listing_date"] = "2026-10-14"
    (folder / "confirmed.json").write_text(json.dumps(value), encoding="utf-8")
    assert listing_sessions(tmp_path, "2026-10-13", "2026-10-15", ["001246"]) == {}
    value["records"][0]["documents"][0]["path"] = "../other.txt"
    (folder / "confirmed.json").write_text(json.dumps(value), encoding="utf-8")
    assert listing_sessions(tmp_path, "2026-10-13", "2026-10-15", ["001246"]) == {}


def test_publication_date_cannot_be_mistaken_for_the_actual_listing_date(tmp_path):
    folder, value = _official(tmp_path)
    raw = "发布时间：2026-10-14\n证券代码：001246\n本公司股票将于2026 年 10 月 15 日在深交所上市。"
    path = folder / "evidence.txt"
    path.write_text(raw, encoding="utf-8")
    value["records"][0]["documents"][0]["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    (folder / "confirmed.json").write_text(json.dumps(value), encoding="utf-8")
    assert listing_sessions(tmp_path, "2026-10-13", "2026-10-15", ["001246"])["001246"] == {date(2026, 10, 15)}
    value["records"][0]["listing_date"] = "2026-10-14"
    (folder / "confirmed.json").write_text(json.dumps(value), encoding="utf-8")
    assert listing_sessions(tmp_path, "2026-10-13", "2026-10-15", ["001246"]) == {}


def test_malformed_cache_does_not_turn_into_a_missing_price_exemption(tmp_path):
    basic = _basic(tmp_path, [["sh.603999", "新股", "2026-10-15", "", "1", "1"]])
    basic.write_text("[]", encoding="utf-8")
    folder = tmp_path / ".daily_shards/listings"
    folder.mkdir(parents=True)
    (folder / "confirmed.json").write_text("[]", encoding="utf-8")
    assert listing_sessions(tmp_path, "2026-10-13", "2026-10-15", ["603999"]) == {}


def test_canonical_avic_identity_does_not_hide_historical_ipo_gap(tmp_path):
    _basic(tmp_path, [
        ["sz.300114", "旧代码", "2010-08-27", "2025-02-14", "1", "0"],
        ["sz.302132", "新代码", "2025-02-17", "", "1", "1"],
    ])
    assert listing_sessions(tmp_path, "2022-01-04", "2022-01-04", ["302132"]) == {
        "302132": {date(2022, 1, 4)},
    }


def test_daily_integrity_only_exempts_proven_nonlisted_selected_sessions(tmp_path):
    from traderharness.data.daily_coverage import daily_integrity

    _basic(tmp_path, [["sh.603999", "新股", "2026-10-15", "", "1", "1"]])
    pd.DataFrame([dict(stock_code="600000", date=pd.Timestamp("2026-10-14"),
                       open=10.0, high=10.0, low=10.0, close=10.0, volume=100, amount=1000.0)]).to_parquet(
        tmp_path / "daily.parquet", index=False,
    )
    result = daily_integrity(tmp_path, "2026-10-13", "2026-10-15", ["603999"])
    assert result["missing_session_count"] == 1
    assert result["missing_dates"] == ["2026-10-15"]
    assert result["repair_windows"][0]["missing_session_count"] == 1
    unknown = daily_integrity(tmp_path, "2026-10-13", "2026-10-15", ["603999", "600001"])
    assert unknown["missing_session_count"] == 3


def _json_extraction(folder, value, result):
    path = folder / "extraction.json"
    path.write_text(json.dumps({"result": result}, ensure_ascii=False), encoding="utf-8")
    document = value["records"][0]["documents"][0]
    document.update(path=path.name, sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    (folder / "confirmed.json").write_text(json.dumps(value), encoding="utf-8")


def test_official_json_decodes_date_split_across_tool_lines_of_same_document(tmp_path):
    folder, value = _official(tmp_path)
    source = value["records"][0]["documents"][0]["url"]
    _json_extraction(folder, value,
                     f" ({source})\nL9@P0: 本公司股票将于2026年10\n"
                     "L10@P0: 月15日在深圳证券交易所上市。\nL20@P0: 股票代码：001246\n"
                     " (https://www.szse.cn/other.pdf)\nL0@P0: 另一公告于2026年10月14日上市。")
    assert listing_sessions(tmp_path, "2026-10-13", "2026-10-15", ["001246"]) == {
        "001246": {date(2026, 10, 15)},
    }


def test_official_json_cannot_join_a_code_and_listing_date_from_different_documents(tmp_path):
    folder, value = _official(tmp_path)
    source = value["records"][0]["documents"][0]["url"]
    _json_extraction(folder, value,
                     f" ({source})\nL0@P0: 证券代码：001246\n上市日期：2026-10-14\n"
                     " (https://www.szse.cn/other.pdf)\nL0@P0: 股票于2026年10月15日上市。")
    assert listing_sessions(tmp_path, "2026-10-13", "2026-10-15", ["001246"]) == {}


def test_verified_at_z_is_normalized_for_python_310(tmp_path, monkeypatch):
    import traderharness.data.listing_coverage as module

    class Python310Datetime(datetime):
        @classmethod
        def fromisoformat(cls, value):
            if value.endswith("Z"):
                raise ValueError("Python 3.10 does not support trailing Z")
            return super().fromisoformat(value)

    folder, value = _official(tmp_path)
    value["records"][0]["documents"][0]["verified_at"] = "2026-10-15T10:24:55.651Z"
    (folder / "confirmed.json").write_text(json.dumps(value), encoding="utf-8")
    monkeypatch.setattr(module, "datetime", Python310Datetime)
    assert listing_sessions(tmp_path, "2026-10-13", "2026-10-15", ["001246"]) == {
        "001246": {date(2026, 10, 15)},
    }
