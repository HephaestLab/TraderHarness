from datetime import date

import pandas as pd
import pytest


def source_row(code="000001", **values):
    return dict(
        SECURITY_CODE=code,
        SECUCODE=f"{code}.SZ",
        SECURITY_TYPE_CODE="058001001",
        REPORTDATE="2026-06-30 00:00:00",
        NOTICE_DATE="2026-08-28 00:00:00",
        UPDATE_DATE="2026-09-18 00:00:00",
        EITIME="2026-08-27 18:34:11",
        TOTAL_OPERATE_INCOME=140035343.44,
        PARENT_NETPROFIT=-41121390.67,
        WEIGHTAVG_ROE=-9.28,
        XSMLL=18.84,
        SJLTZ=-59.33,
        BASIC_EPS=-0.26,
        **values,
    )


def test_parser_preserves_report_semantics_and_delays_current_revision():
    from traderharness.data.eastmoney_fundamentals import parse_cpd

    row = parse_cpd(source_row())
    assert row["pub_date"] == pd.Timestamp("2026-09-19")
    assert row["stat_date"] == pd.Timestamp("2026-06-30")
    assert row["net_profit"] is None
    assert row["eps_ttm"] is None
    assert row["parent_net_profit"] == -41121390.67
    assert row["total_operating_revenue"] == 140035343.44
    assert row["roe"] == pytest.approx(-0.0928)
    assert row["yoy_pni"] == pytest.approx(-0.5933)


def test_pages_are_raw_checkpointed_and_duplicate_queries_do_not_duplicate_rows(tmp_path, monkeypatch):
    from traderharness.data.eastmoney_fundamentals import EastmoneyFundamentalsProvider

    calls = []
    provider = EastmoneyFundamentalsProvider(page_size=1)
    rows = [
        dict(source_row(code), NOTICE_DATE="2026-09-18", EITIME="2026-09-18 12:00:00") for code in ("000001", "000002")
    ]

    def page(params, **kw):
        calls.append(dict(params))
        return dict(success=True, result=dict(count=2, pages=2, data=[rows[int(params["pageNumber"]) - 1]]))

    monkeypatch.setattr(provider, "_page", page)
    frame = provider.fetch([], date(2026, 9, 19), date(2026, 9, 19), checkpoint_root=tmp_path, resume_key="job")
    assert len(frame) == 2
    assert len(calls) == 6
    assert frame.attrs["query_receipt"]["complete"] is True
    assert frame.attrs["query_receipt"]["unique_source_records"] == 2
    assert len(list(tmp_path.rglob("*.raw.json"))) == 6
    again = provider.fetch([], date(2026, 9, 19), date(2026, 9, 19), checkpoint_root=tmp_path, resume_key="job")
    assert len(again) == 2
    assert len(calls) == 6


@pytest.mark.parametrize("defect", ["count", "duplicate", "short"])
def test_inconsistent_page_never_emits_complete_receipt(tmp_path, monkeypatch, defect):
    from traderharness.data.eastmoney_fundamentals import EastmoneyFundamentalsProvider

    provider = EastmoneyFundamentalsProvider(page_size=1)

    def page(params, **kw):
        second = params["pageNumber"] == "2"
        return dict(
            success=True,
            result=dict(
                count=3 if second and defect == "count" else 2,
                pages=2,
                data=[]
                if second and defect == "short"
                else [
                    dict(
                        source_row("000001" if not second or defect == "duplicate" else "000002"),
                        NOTICE_DATE="2026-09-18",
                        EITIME="2026-09-18 12:00:00",
                    )
                ],
            ),
        )

    monkeypatch.setattr(provider, "_page", page)
    with pytest.raises(ValueError):
        provider.fetch([], date(2026, 9, 19), date(2026, 9, 19), checkpoint_root=tmp_path, resume_key="job")
    import json

    receipts = [json.loads(path.read_text(encoding="utf-8")) for path in tmp_path.rglob("collection.json")]
    assert receipts and not any(item["complete"] for item in receipts)


def test_selected_codes_are_filtered_after_one_bulk_query_and_old_revisions_not_backfilled(tmp_path, monkeypatch):
    from traderharness.data.eastmoney_fundamentals import EastmoneyFundamentalsProvider

    provider = EastmoneyFundamentalsProvider()
    payload = dict(success=True, result=dict(count=1, pages=1, data=[source_row()]))

    def page(params, **kw):
        if "(NOTICE_DATE>=" in params["filter"]:
            return payload
        return dict(success=False, code=9201, message="返回数据为空", result=None)

    monkeypatch.setattr(provider, "_page", page)
    # This was nominally announced in August, but the visible response was revised
    # in September. It must not leak into the August historical window.
    frame = provider.fetch(["000001"], date(2026, 8, 29), date(2026, 8, 29), checkpoint_root=tmp_path)
    assert frame.empty
    assert frame.attrs["query_receipt"]["complete"] is True
    assert frame.attrs["query_receipt"]["source_scope"] == "current_financial_summary_index"


def test_unknown_empty_error_is_not_a_complete_zero_query(tmp_path, monkeypatch):
    from traderharness.data.eastmoney_fundamentals import EastmoneyFundamentalsProvider

    provider = EastmoneyFundamentalsProvider()
    monkeypatch.setattr(provider, "_page", lambda *a, **kw: dict(success=False, code=9501, message="字段不存在"))
    with pytest.raises(ValueError, match="字段不存在"):
        provider.fetch([], date(2026, 8, 29), date(2026, 8, 29), checkpoint_root=tmp_path)
