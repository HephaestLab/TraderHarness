from datetime import date

import pandas as pd
import pytest

from traderharness.data.preflight import business_period_check, inspect_backtest_data


def test_business_checks_the_middle_of_the_period_not_just_endpoints():
    rows = pd.DataFrame(
        [
            {
                "stock_code": "600001",
                "report_date": report,
                "pub_date": published,
                "segment_name": name,
                "revenue_pct": None,
            }
            for report, published, name in [
                ("2023-12-31", "2024-03-01", "主营甲"),
                ("2024-03-31", "2024-03-05", ""),
                ("2024-03-31", "2024-03-06", "主营乙"),
            ]
        ]
    )
    check = business_period_check(rows, [date(2024, 3, d) for d in [4, 5, 6]])
    assert not check["ready"]
    assert check["missing_dates"] == ["2024-03-05"]


def test_unreported_ratio_is_not_treated_as_a_missing_dataset():
    rows = pd.DataFrame(
        [
            {
                "stock_code": "600001",
                "report_date": "2023-12-31",
                "pub_date": "2024-03-01",
                "segment_name": "主营甲",
                "revenue_pct": None,
            }
        ]
    )
    check = business_period_check(rows, [date(2024, 3, 4)])
    assert check["ready"]
    assert check["partial_disclosure"]


def test_missing_files_block_without_creating_or_fetching_data(tmp_path):
    report = inspect_backtest_data(
        tmp_path, date(2024, 3, 4), date(2024, 3, 5), [{"allowed_tools": ["get_business_segments"]}]
    )
    assert not report["ready"]
    assert "business_segments" in {check["dataset"] for check in report["checks"] if not check["ready"]}
    assert not list(tmp_path.iterdir())


def test_minute_hole_is_detected_even_when_last_date_is_present(tmp_path):
    from traderharness.data.preflight import session_check

    folder = tmp_path / "5min_clean"
    folder.mkdir()
    pd.DataFrame(
        {
            "stock_code": ["600001"] * 2,
            "datetime": pd.to_datetime(["2024-03-04 09:35", "2024-03-06 09:35"]),
            "open": [10.0] * 2,
            "high": [10.0] * 2,
            "low": [10.0] * 2,
            "close": [10.0] * 2,
            "volume": [100] * 2,
        }
    ).to_parquet(folder / "bars.parquet")
    check = session_check(tmp_path, "5min", [date(2024, 3, d) for d in [4, 5, 6]])
    assert not check["ready"]
    assert check["missing_dates"] == ["2024-03-05"]


def test_date_only_file_cannot_pass_as_market_prices(tmp_path):
    from traderharness.data.preflight import session_check

    pd.DataFrame({"date": ["2024-03-04"]}).to_parquet(tmp_path / "daily.parquet")
    assert not session_check(tmp_path, "daily", [date(2024, 3, 4)])["ready"]


@pytest.mark.parametrize('field,value', [('volume', float('nan')), ('amount', float('inf')), ('amount', 1e9)])
def test_daily_preflight_rejects_nonfinite_or_incompatible_turnover(tmp_path, field, value):
    from traderharness.data.preflight import session_check

    frame = pd.DataFrame([dict(stock_code='600001', date='2024-03-04', open=10., high=11.,
                               low=9., close=10., volume=100., amount=1000.)])
    frame[field] = value
    frame.to_parquet(tmp_path / 'daily.parquet')
    check = session_check(tmp_path, 'daily', [date(2024, 3, 4)])
    assert not check['ready'], 'Finite prices alone cannot certify unusable trading volume or amount'
    assert check['invalid_daily_rows'] == 1


def test_no_news_on_last_day_is_valid_when_collection_is_current(tmp_path):
    import json

    from traderharness.data.preflight import _disclosure_check

    pd.DataFrame({"ctime": [1709251200], "content": ["新闻正文"], "title": ["标题"]}).to_parquet(
        tmp_path / "news_cls.parquet"
    )
    (tmp_path / "metadata.json").write_text(json.dumps({"watermarks": {"news": "2024-03-05"}}))
    assert _disclosure_check(tmp_path, "news", date(2024, 3, 4), date(2024, 3, 5))["ready"]


def test_missing_minute_stock_day_is_distinguished_from_no_trading(tmp_path):
    from traderharness.data.preflight import minute_stock_check

    pd.DataFrame(
        {"date": ["2024-03-04"] * 3, "stock_code": ["600001", "600002", "600003"], "volume": [100, 100, 0]}
    ).to_parquet(tmp_path / "daily.parquet")
    (tmp_path / "5min_clean").mkdir()
    pd.DataFrame({"datetime": ["2024-03-04 09:35"], "stock_code": ["600001"]}).to_parquet(
        tmp_path / "5min_clean" / "bars.parquet"
    )
    check = minute_stock_check(tmp_path, date(2024, 3, 4), date(2024, 3, 4))
    assert not check["ready"]
    assert check["missing_stock_days"] == 1
    assert check["missing_examples"] == [{"date": "2024-03-04", "stock_code": "600002"}]
