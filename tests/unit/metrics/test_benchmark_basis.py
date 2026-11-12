from datetime import date
from decimal import Decimal

import pandas as pd

from traderharness.metrics.benchmark import load_csi300_curve


def test_current_benchmark_includes_first_session_return_without_future_base(tmp_path):
    pd.DataFrame({"date": ["2024-03-13", "2024-03-14", "2024-03-15"], "close": [100, 90, 99]}).to_parquet(
        tmp_path / "index_300.parquet"
    )
    curve = load_csi300_curve(date(2024, 3, 14), date(2024, 3, 15), Decimal("1000"), tmp_path, contract_version=2)
    assert [value for _, value in curve] == [Decimal("900"), Decimal("990")]
    legacy = load_csi300_curve(date(2024, 3, 14), date(2024, 3, 15), Decimal("1000"), tmp_path, contract_version=1)
    assert [value for _, value in legacy] == [Decimal("1000"), Decimal("1100")]


def test_current_benchmark_missing_preperiod_close_is_omitted(tmp_path):
    pd.DataFrame({"date": ["2024-03-14"], "close": [90]}).to_parquet(tmp_path / "index_300.parquet")
    assert load_csi300_curve(date(2024, 3, 14), date(2024, 3, 14), Decimal("1000"), tmp_path, contract_version=2) == []
