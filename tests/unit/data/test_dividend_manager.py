"""TDD tests for DividendManager — corporate actions processing."""

from datetime import date
from decimal import Decimal
from pathlib import Path

import pandas as pd
import pytest

from traderharness.core.portfolio import Portfolio
from traderharness.data.dividend_manager import DividendManager


@pytest.fixture
def sample_dividends(tmp_path: Path) -> Path:
    df = pd.DataFrame(
        {
            "stock_code": ["000001", "000001", "600519", "300750"],
            "ann_date": ["2024-03-01", "2024-06-01", "2024-05-01", "2024-05-01"],
            "bonus_shares": [0.0, 2.0, 0.0, 5.0],
            "transfer_shares": [0.0, 3.0, 0.0, 0.0],
            "cash_dividend": [2.28, 1.5, 27.99, 0.0],
            "ex_date": ["2024-03-15", "2024-06-15", "2024-05-20", "2024-05-20"],
            "record_date": ["2024-03-14", "2024-06-14", "2024-05-19", "2024-05-19"],
            "progress": ["实施", "实施", "实施", "实施"],
        }
    )
    path = tmp_path / "dividends.parquet"
    df.to_parquet(path, index=False)
    return tmp_path


class TestDividendManagerLoad:
    def test_loads_data(self, sample_dividends):
        mgr = DividendManager(dataset_dir=sample_dividends)
        mgr.load()
        assert mgr._dividends is not None
        assert len(mgr._dividends) == 4

    def test_missing_file_no_crash(self, tmp_path):
        mgr = DividendManager(dataset_dir=tmp_path)
        mgr.load()
        assert mgr._dividends.empty

    def test_mixed_iso_date_precision_loads(self, tmp_path):
        rows = [_versioned_action(), _versioned_action("000002")]
        for field in ("ex_date", "ann_date", "record_date", "report_date"):
            rows[1][field] += " 00:00:00"
        pd.DataFrame(rows).to_parquet(tmp_path / "dividends.parquet", index=False)
        manager = DividendManager(tmp_path)
        manager.load()
        assert manager._dividends.ex_date.tolist() == [date(2026, 5, 28)] * 2

    @pytest.mark.parametrize("field", ["ex_date", "ann_date", "record_date", "report_date"])
    def test_invalid_date_is_not_silently_coerced(self, tmp_path, field):
        pd.DataFrame([_versioned_action(**{field: "broken-date"})]).to_parquet(
            tmp_path / "dividends.parquet", index=False
        )
        with pytest.raises(ValueError, match="分红"):
            DividendManager(tmp_path).load()


class TestCashDividend:
    def test_cash_dividend_adds_to_portfolio(self, sample_dividends):
        mgr = DividendManager(dataset_dir=sample_dividends)
        mgr.load()

        portfolio = Portfolio(Decimal("500000"))
        portfolio.buy("000001", "平安银行", Decimal("15.00"), 1000, date(2024, 3, 10))
        cash_before = portfolio.cash

        actions = mgr.process_day(date(2024, 3, 15), portfolio)

        assert len(actions) == 1
        assert actions[0]["stock_code"] == "000001"
        # cash_dividend = 2.28 per 10 shares, holding 1000 shares
        expected_dividend = Decimal("228.00")  # 2.28/10 * 1000
        assert portfolio.cash == cash_before + expected_dividend

    def test_no_action_if_not_holding(self, sample_dividends):
        mgr = DividendManager(dataset_dir=sample_dividends)
        mgr.load()

        portfolio = Portfolio(Decimal("500000"))
        # Not holding 000001
        actions = mgr.process_day(date(2024, 3, 15), portfolio)
        assert len(actions) == 0


class TestBonusShares:
    def test_bonus_and_transfer_increase_quantity(self, sample_dividends):
        mgr = DividendManager(dataset_dir=sample_dividends)
        mgr.load()

        portfolio = Portfolio(Decimal("500000"))
        portfolio.buy("000001", "平安银行", Decimal("15.00"), 1000, date(2024, 6, 1))

        actions = mgr.process_day(date(2024, 6, 15), portfolio)

        assert len(actions) == 1
        # bonus=2, transfer=3 per 10 shares → ratio = 0.5
        # new shares = 1000 * 0.5 = 500
        pos = portfolio.positions["000001"]
        assert pos.quantity == 1500

    def test_avg_cost_adjusted_after_bonus(self, sample_dividends):
        mgr = DividendManager(dataset_dir=sample_dividends)
        mgr.load()

        portfolio = Portfolio(Decimal("500000"))
        portfolio.buy("000001", "平安银行", Decimal("15.00"), 1000, date(2024, 6, 1))

        mgr.process_day(date(2024, 6, 15), portfolio)

        pos = portfolio.positions["000001"]
        # avg_cost should be adjusted: 15000 / 1500 = 10.00
        assert pos.avg_cost == Decimal("10.00")

    def test_pure_bonus_no_cash(self, sample_dividends):
        mgr = DividendManager(dataset_dir=sample_dividends)
        mgr.load()

        portfolio = Portfolio(Decimal("500000"))
        portfolio.buy("300750", "宁德时代", Decimal("200.00"), 500, date(2024, 5, 1))
        cash_before = portfolio.cash

        mgr.process_day(date(2024, 5, 20), portfolio)

        # 300750: bonus=5, transfer=0, cash=0
        pos = portfolio.positions["300750"]
        assert pos.quantity == 750  # 500 * (1 + 5/10) = 750
        assert portfolio.cash == cash_before  # no cash dividend


class TestMultipleActionsOneDay:
    def test_multiple_stocks_same_ex_date(self, sample_dividends):
        mgr = DividendManager(dataset_dir=sample_dividends)
        mgr.load()

        portfolio = Portfolio(Decimal("1000000"))
        portfolio.buy("600519", "贵州茅台", Decimal("1800.00"), 100, date(2024, 5, 1))
        portfolio.buy("300750", "宁德时代", Decimal("200.00"), 500, date(2024, 5, 1))

        actions = mgr.process_day(date(2024, 5, 20), portfolio)

        assert len(actions) == 2
        codes = {a["stock_code"] for a in actions}
        assert codes == {"600519", "300750"}


class TestNonExDate:
    def test_no_actions_on_regular_day(self, sample_dividends):
        mgr = DividendManager(dataset_dir=sample_dividends)
        mgr.load()

        portfolio = Portfolio(Decimal("500000"))
        portfolio.buy("000001", "平安银行", Decimal("15.00"), 1000, date(2024, 3, 10))

        actions = mgr.process_day(date(2024, 3, 14), portfolio)
        assert len(actions) == 0


def _versioned_action(code="000001", period="2025-12-31", **values):
    return (
        dict(
            stock_code=code,
            report_date=period,
            ann_date="2026-05-15",
            ex_date="2026-05-28",
            record_date="2026-05-27",
            progress="实施",
            bonus_shares=0.0,
            transfer_shares=0.0,
            cash_dividend=3.1,
        )
        | values
    )


def _manager_portfolio(tmp_path, rows):
    pd.DataFrame(rows).to_parquet(tmp_path / "dividends.parquet", index=False)
    manager = DividendManager(tmp_path)
    manager.load()
    portfolio = Portfolio(Decimal("100000"))
    portfolio.buy("000001", "stock", Decimal("10"), 1000, date(2026, 5, 1))
    return manager, portfolio


def test_same_identified_event_alias_is_executed_once(tmp_path):
    manager, portfolio = _manager_portfolio(tmp_path, [_versioned_action(), _versioned_action(ann_date="2026-05-20")])
    before = portfolio.cash
    assert len(manager.process_day(date(2026, 5, 28), portfolio)) == 1
    assert portfolio.cash - before == Decimal("310.00")


@pytest.mark.parametrize("second_cash", [3.1, 12.5])
def test_two_report_period_actions_use_same_original_holding(tmp_path, second_cash):
    manager, portfolio = _manager_portfolio(
        tmp_path,
        [
            _versioned_action(transfer_shares=1),
            _versioned_action(period="2026-03-31", cash_dividend=second_cash, transfer_shares=2),
        ],
    )
    before = portfolio.cash
    actions = manager.process_day(date(2026, 5, 28), portfolio)
    assert len(actions) == 2
    assert [a["original_quantity"] for a in actions] == [1000, 1000]
    assert portfolio.cash - before == Decimal(str((3.1 + second_cash) * 100)).quantize(Decimal(".01"))
    assert portfolio.positions["000001"].quantity == 1300
    assert portfolio.positions["000001"].avg_cost == Decimal("7.69")


@pytest.mark.parametrize(
    "second",
    [
        _versioned_action("000002", cash_dividend=4),
        _versioned_action("000002", period=None),
    ],
)
def test_conflicting_or_unknown_duplicates_block_all_mutation(tmp_path, second):
    manager, portfolio = _manager_portfolio(
        tmp_path,
        [
            _versioned_action(),
            _versioned_action("000002", period=second["report_date"]),
            second,
        ],
    )
    portfolio.buy("000002", "other", Decimal("10"), 1000, date(2026, 5, 1))
    before = portfolio.cash
    with pytest.raises(ValueError, match="分红"):
        manager.process_day(date(2026, 5, 28), portfolio)
    assert portfolio.cash == before
    assert portfolio.positions["000001"].quantity == 1000
    assert portfolio.positions["000002"].quantity == 1000


def test_unknown_events_for_unheld_stock_do_not_block_valid_held_actions(tmp_path):
    manager, portfolio = _manager_portfolio(
        tmp_path,
        [
            _versioned_action(),
            _versioned_action("000002", period=None),
            _versioned_action("000002", period=None, cash_dividend=4),
        ],
    )
    before = portfolio.cash
    actions = manager.process_day(date(2026, 5, 28), portfolio)
    assert len(actions) == 1 and actions[0]["stock_code"] == "000001"
    assert portfolio.cash - before == Decimal("310.00")
