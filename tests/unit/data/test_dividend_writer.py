from datetime import date
from decimal import Decimal

import pandas as pd
import pytest


def action(**values):
    return (
        dict(
            stock_code="000001",
            ann_date="2026-08-15",
            ex_date="2026-09-24",
            record_date="2026-09-23",
            bonus_shares=0.0,
            transfer_shares=0.0,
            cash_dividend=2.49,
            progress="实施",
            report_date="2026-06-30",
        )
        | values
    )


def test_same_action_new_notice_is_not_inserted_twice_or_earliest_row_rewritten(tmp_path):
    from traderharness.core.portfolio import Portfolio
    from traderharness.data.dividend_manager import DividendManager
    from traderharness.data.dividend_writer import DividendsWriter

    path = tmp_path / "dividends.parquet"
    pd.DataFrame([action()]).to_parquet(path, index=False)
    writer = DividendsWriter(path)
    result = writer.merge(pd.DataFrame([action(ann_date=pd.Timestamp("2026-09-18"), source="eastmoney_sharebonus")]))
    saved = pd.read_parquet(path)
    assert result.rows_added == 0 and len(saved) == 1
    assert str(saved.iloc[0].ann_date)[:10] == "2026-08-15"
    assert str(saved.iloc[0].implemented_available_at)[:10] == "2026-09-18"
    assert writer.last_report["duplicates_ignored"] == 1
    manager = DividendManager(tmp_path)
    manager.load()
    portfolio = Portfolio(Decimal("100000"))
    portfolio.buy("000001", "stock", Decimal("10"), 1000, date(2026, 9, 1))
    before = portfolio.cash
    assert len(manager.process_day(date(2026, 9, 24), portfolio)) == 1
    assert portfolio.cash - before == Decimal("249.00")


@pytest.mark.parametrize("changes", [{"cash_dividend": 2.5}, {"bonus_shares": 1}, {"record_date": "2026-09-22"}])
def test_conflicting_economic_revision_rejected_without_mutating_canonical(tmp_path, changes):
    from traderharness.data.dividend_writer import DividendsWriter

    path = tmp_path / "dividends.parquet"
    pd.DataFrame([action()]).to_parquet(path, index=False)
    original = path.read_bytes()
    writer = DividendsWriter(path)
    with pytest.raises(ValueError, match="冲突"):
        writer.merge(pd.DataFrame([action(ann_date="2026-09-18", **changes)]))
    assert path.read_bytes() == original
    assert writer.last_report["conflicts"][0]["stock_code"] == "000001"


def test_new_batch_aliases_deduplicate_but_proposal_and_distinct_actions_remain(tmp_path):
    from traderharness.data.dividend_writer import DividendsWriter

    path = tmp_path / "dividends.parquet"
    writer = DividendsWriter(path)
    first = action(ann_date="2026-09-18", source="eastmoney_sharebonus")
    proposal = action(progress="预案", ex_date=None, record_date=None)
    writer.merge(pd.DataFrame([first, first, proposal, action(ex_date="2026-10-24", record_date="2026-10-23")]))
    assert len(pd.read_parquet(path)) == 3
    assert writer.last_report["duplicates_ignored"] == 1


def test_late_new_notice_cannot_be_written_as_known_before_execution(tmp_path):
    from traderharness.data.dividend_writer import DividendsWriter

    with pytest.raises(ValueError, match="公告"):
        DividendsWriter(tmp_path / "dividends.parquet").merge(pd.DataFrame([action(ann_date="2026-09-25")]))


@pytest.mark.parametrize("second_cash", [2.49, 1.4])
def test_distinct_report_periods_on_same_ex_date_are_independent_actions(tmp_path, second_cash):
    from traderharness.data.dividend_writer import DividendsWriter

    writer = DividendsWriter(tmp_path / "dividends.parquet")
    writer.merge(
        pd.DataFrame(
            [
                action(report_date="2025-12-31"),
                action(report_date="2026-03-31", cash_dividend=second_cash),
            ]
        )
    )
    assert len(pd.read_parquet(writer.path)) == 2


def test_legacy_unknown_identity_is_enriched_only_by_matching_explicit_source_event(tmp_path):
    from traderharness.data.dividend_writer import DividendsWriter

    writer = DividendsWriter(tmp_path / "dividends.parquet")
    writer.merge(pd.DataFrame([action(report_date=None)]))
    delta = pd.DataFrame([action(report_date="2026-06-30", source="eastmoney_sharebonus")])
    delta.attrs["query_receipt"] = dict(
        complete=True,
        quality_complete=True,
        source="eastmoney_sharebonus",
        start_date="2026-09-01",
        end_date="2026-09-28",
        queries=[dict(field="EX_DIVIDEND_DATE")],
    )
    writer.merge(delta)
    saved = pd.read_parquet(writer.path)
    assert len(saved) == 1
    assert str(saved.iloc[0].report_date)[:10] == "2026-06-30"


@pytest.mark.parametrize("periods", [["2026-06-30"], ["2025-12-31", "2026-06-30"]])
def test_unknown_identity_not_guessed_from_equal_amount_or_incomplete_query(tmp_path, periods):
    from traderharness.data.dividend_writer import DividendsWriter

    writer = DividendsWriter(tmp_path / "dividends.parquet")
    writer.merge(pd.DataFrame([action(report_date=None)]))
    delta = pd.DataFrame([action(report_date=p, source="eastmoney_sharebonus") for p in periods])
    if len(periods) > 1:
        delta.attrs["query_receipt"] = dict(
            complete=True,
            quality_complete=True,
            source="eastmoney_sharebonus",
            start_date="2026-09-01",
            end_date="2026-09-28",
            queries=[dict(field="EX_DIVIDEND_DATE")],
        )
    original = writer.path.read_bytes()
    with pytest.raises(ValueError, match="冲突"):
        writer.merge(delta)
    assert writer.path.read_bytes() == original


def test_legacy_multiple_unknown_rows_are_not_silently_collapsed(tmp_path):
    from traderharness.data.dividend_writer import DividendsWriter

    writer = DividendsWriter(tmp_path / "dividends.parquet")
    pd.DataFrame([action(report_date=None), action(report_date=None)]).to_parquet(writer.path, index=False)
    writer.merge(pd.DataFrame([action(stock_code="000002")]))
    assert len(pd.read_parquet(writer.path)) == 3
