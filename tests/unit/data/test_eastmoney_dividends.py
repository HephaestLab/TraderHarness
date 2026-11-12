from datetime import date

import pandas as pd
import pytest


def row(code="000001", **values):
    result = dict(
        SECURITY_CODE=code,
        SECUCODE=code + ".SZ",
        REPORT_DATE="2026-06-30",
        PLAN_NOTICE_DATE="2026-08-15",
        NOTICE_DATE="2026-09-18",
        EQUITY_RECORD_DATE="2026-09-23",
        EX_DIVIDEND_DATE="2026-09-24",
        ASSIGN_PROGRESS="实施分配",
        IMPL_PLAN_PROFILE="10送1转增2派2.49元(含税)",
        BONUS_RATIO=1,
        IT_RATIO=2,
        BONUS_IT_RATIO=3,
        PRETAX_BONUS_RMB=2.49,
    )
    return result | values


def test_dividend_units_are_per_ten_and_final_plan_not_visible_at_proposal_date():
    from traderharness.data.eastmoney_dividends import parse_sharebonus

    result = parse_sharebonus(row())
    assert (result["bonus_shares"], result["transfer_shares"], result["cash_dividend"]) == (1, 2, 2.49)
    assert result["ann_date"] == pd.Timestamp("2026-09-19")
    assert result["raw_plan_notice_date"] == pd.Timestamp("2026-08-15")
    assert result["raw_latest_notice_date"] == pd.Timestamp("2026-09-18")
    assert result["progress"] == "实施"


@pytest.mark.parametrize(
    "change",
    [
        {"ASSIGN_PROGRESS": "董事会预案"},
        {"NOTICE_DATE": "2026-09-25"},
        {"PRETAX_BONUS_RMB": float("nan")},
        {"PRETAX_BONUS_RMB": 0.249},
        {"BONUS_IT_RATIO": 8},
        {"EQUITY_RECORD_DATE": None},
    ],
)
def test_ambiguous_proposed_or_late_corrected_actions_are_rejected(change):
    from traderharness.data.eastmoney_dividends import parse_sharebonus

    with pytest.raises(ValueError):
        parse_sharebonus(row(**change))


def test_bulk_pages_checkpoint_deduplicate_indexes_and_respect_selected_codes(tmp_path, monkeypatch):
    from traderharness.data.eastmoney_dividends import EastmoneyDividendsProvider

    provider = EastmoneyDividendsProvider(page_size=1)
    calls = []

    def page(params, **kw):
        calls.append(params)
        return {"success": True, "result": {"count": 2, "pages": 2, "data": [row(f"00000{params['pageNumber']}")]}}

    monkeypatch.setattr(provider, "_page", page)
    frame = provider.fetch(["000001"], date(2026, 9, 18), date(2026, 9, 24), checkpoint_root=tmp_path, resume_key="job")
    assert list(frame.stock_code) == ["000001"]
    assert len(calls) == 4
    assert frame.attrs["query_receipt"]["quality_complete"] is True
    assert frame.attrs["query_receipt"]["unique_source_records"] == 2
    again = provider.fetch(["000001"], date(2026, 9, 18), date(2026, 9, 24), checkpoint_root=tmp_path, resume_key="job")
    assert len(again) == 1 and len(calls) == 4


@pytest.mark.parametrize("defect", ["duplicate", "short", "total"])
def test_incomplete_pagination_never_claims_completion(tmp_path, monkeypatch, defect):
    import json

    from traderharness.data.eastmoney_dividends import EastmoneyDividendsProvider

    provider = EastmoneyDividendsProvider(page_size=1)

    def page(params, **kw):
        second = params["pageNumber"] == "2"
        return {
            "success": True,
            "result": {
                "count": 3 if second and defect == "total" else 2,
                "pages": 2,
                "data": []
                if second and defect == "short"
                else [row("000001" if not second or defect == "duplicate" else "000002")],
            },
        }

    monkeypatch.setattr(provider, "_page", page)
    with pytest.raises(ValueError):
        provider.fetch([], date(2026, 9, 18), date(2026, 9, 24), checkpoint_root=tmp_path)
    receipts = [json.loads(p.read_text(encoding="utf-8")) for p in tmp_path.rglob("collection.json")]
    assert receipts and not any(r["complete"] for r in receipts)


def test_rejected_action_is_retained_and_explicitly_requires_selected_fallback(tmp_path, monkeypatch):
    from traderharness.data.eastmoney_dividends import EastmoneyDividendsProvider

    provider = EastmoneyDividendsProvider()
    monkeypatch.setattr(
        provider,
        "_page",
        lambda *a, **kw: {
            "success": True,
            "result": {
                "count": 2,
                "pages": 1,
                "data": [row(), row("000002", NOTICE_DATE="2026-09-24")],
            },
        },
    )
    frame = provider.fetch([], date(2026, 9, 18), date(2026, 9, 24), checkpoint_root=tmp_path)
    assert list(frame.stock_code) == ["000001"]
    assert provider.last_failed == ["000002"]
    receipt = frame.attrs["query_receipt"]
    assert receipt["complete"] is True and receipt["quality_complete"] is False
    assert receipt["rejected_records"][0]["stock_code"] == "000002"
    assert len(list(tmp_path.rglob("*.raw.json"))) == 2


def test_unknown_error_is_not_empty_success(tmp_path, monkeypatch):
    from traderharness.data.eastmoney_dividends import EastmoneyDividendsProvider

    provider = EastmoneyDividendsProvider()
    monkeypatch.setattr(provider, "_page", lambda *a, **kw: {"success": False, "code": 9501, "message": "字段不存在"})
    with pytest.raises(ValueError, match="字段不存在"):
        provider.fetch([], date(2026, 9, 18), date(2026, 9, 24), checkpoint_root=tmp_path)


def test_explicit_unsupported_market_is_not_reported_as_filled(tmp_path, monkeypatch):
    from traderharness.data.eastmoney_dividends import EastmoneyDividendsProvider

    provider = EastmoneyDividendsProvider()
    monkeypatch.setattr(
        provider,
        "_page",
        lambda *a, **kw: {
            "success": False,
            "code": 9201,
            "message": "返回数据为空",
            "result": None,
        },
    )
    frame = provider.fetch(["920000"], date(2026, 9, 18), date(2026, 9, 24), checkpoint_root=tmp_path)
    assert provider.last_failed == ["920000"]
    assert frame.attrs["query_receipt"]["quality_complete"] is False
