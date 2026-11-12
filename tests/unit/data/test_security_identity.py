import pandas as pd
import pytest

from traderharness.data.security_identity import canonical_daily_symbols


def row(code, day="2022-09-05", **changes):
    return {
        "stock_code": code,
        "date": pd.Timestamp(day),
        "open": 87.0,
        "high": 90.0,
        "low": 86.0,
        "close": 89.0,
        "volume": 1000.0,
        "amount": 88000.0,
        **changes,
    }


def test_pre_effective_old_symbol_maps_to_stable_entity_without_mutating_input():
    frame = pd.DataFrame([row("300114"), row("600519")])
    frame.attrs["source"] = "baostock"
    result = canonical_daily_symbols(frame)
    assert result.stock_code.tolist() == ["302132", "600519"]
    assert frame.stock_code.tolist() == ["300114", "600519"]
    assert result.attrs["source"] == "baostock"


def test_verified_equal_old_new_rows_collapse_once_without_double_counting():
    frame = pd.DataFrame([row("300114", source="old"), row("302132", source="new"), row("000001")])
    result = canonical_daily_symbols(frame)
    assert len(result) == 2 and result.volume.sum() == 2000
    assert result[result.stock_code.eq("302132")].iloc[0].source == "new"


@pytest.mark.parametrize("field", ["open", "high", "low", "close", "volume", "amount"])
def test_conflicting_old_new_pairs_fail_closed(field):
    frame = pd.DataFrame([row("300114"), row("302132", **{field: 123.0})])
    with pytest.raises(ValueError, match="身份.*冲突"):
        canonical_daily_symbols(frame)


def test_uncertain_duplicate_turnover_cannot_be_deduplicated_as_equal():
    frame = pd.DataFrame([row("300114", amount=float("nan")), row("302132", amount=float("nan"))])
    with pytest.raises(ValueError, match="身份"):
        canonical_daily_symbols(frame)


def test_boundary_and_post_change_old_code_are_not_normalized():
    frame = pd.DataFrame(
        [
            row("300114", "2025-02-14"),
            row("300114", "2025-02-17"),
            row("302132", "2025-02-17"),
            row("300114", "2025-02-18"),
        ]
    )
    result = canonical_daily_symbols(frame)
    assert result.stock_code.tolist() == ["302132", "300114", "302132", "300114"]
    assert len(result) == 4


def test_other_security_codes_and_duplicate_indexes_are_preserved():
    frame = pd.DataFrame([row("600519"), row("300114"), row("302132"), row("600519")], index=[1, 1, 1, 1])
    result = canonical_daily_symbols(frame)
    assert result.stock_code.tolist() == ["600519", "302132", "600519"]


def test_missing_required_values_for_collision_fail_closed():
    frame = pd.DataFrame([row("300114"), row("302132")]).drop(columns="amount")
    with pytest.raises(ValueError, match="OHLCVA"):
        canonical_daily_symbols(frame)
