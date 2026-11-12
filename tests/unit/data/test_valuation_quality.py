from datetime import date

import pandas as pd
import pytest

from traderharness.data.catalog import check
from traderharness.data.management import DataManagement

DAY = date(2024, 6, 3)


def seed(root, *, volumes=(100.0, 100.0)):
    daily = pd.DataFrame([
        dict(stock_code=code, date=pd.Timestamp(DAY), open=10.0, high=10.0, low=10.0,
             close=10.0, volume=volume, amount=volume * 10)
        for code, volume in zip(("000001", "000002"), volumes, strict=True)
    ])
    daily.to_parquet(root / "daily.parquet", index=False)
    return pd.DataFrame([
        dict(stock_code=code, date=pd.Timestamp(DAY), turn=1.0, pe_ttm=-10.0,
             pb_mrq=2.0, ps_ttm=3.0, is_st=False)
        for code in ("000001", "000002")
    ])


def changed(frame, case):
    frame = frame.copy()
    if case == "infinite":
        frame.loc[0, "pe_ttm"] = float("inf")
    elif case == "negative_turn":
        frame.loc[0, "turn"] = -1.0
    elif case == "malformed_numeric":
        frame["pe_ttm"] = frame.pe_ttm.astype(str)
        frame.loc[0, "pe_ttm"] = "not-a-number"
    elif case == "conflicting_duplicate":
        frame = pd.concat([frame, frame.iloc[[0]].assign(pe_ttm=99.0)], ignore_index=True)
    elif case == "all_null":
        frame.loc[0, ["turn", "pe_ttm", "pb_mrq", "ps_ttm"]] = float("nan")
    elif case == "invalid_timestamp":
        frame["date"] = frame.date.astype(str)
        frame.loc[0, "date"] = "2024-06-03 99:00:00"
    elif case == "invalid_st_number":
        frame["is_st"] = frame.is_st.astype(int)
        frame.loc[0, "is_st"] = 2
    elif case == "invalid_st_string":
        frame["is_st"] = "false"
    return frame


@pytest.mark.parametrize("case", ["infinite", "negative_turn", "malformed_numeric",
                                 "conflicting_duplicate", "all_null", "invalid_timestamp",
                                 "invalid_st_number", "invalid_st_string"])
def test_catalog_cannot_certify_invalid_valuation_with_complete_stock_day_keys(tmp_path, case):
    frame = changed(seed(tmp_path), case)
    frame.to_parquet(tmp_path / "valuation.parquet", index=False)
    result = check(tmp_path, ["valuation"], str(DAY), str(DAY), [])['checks'][0]
    assert result["ready"] is False
    assert result["invalid_valuation_rows"] > 0


@pytest.mark.parametrize("case", ["infinite", "negative_turn", "malformed_numeric",
                                 "conflicting_duplicate", "all_null", "invalid_timestamp",
                                 "invalid_st_number", "invalid_st_string"])
def test_manager_rejects_invalid_valuation_before_checkpoint_or_commit(tmp_path, case):
    frame = changed(seed(tmp_path), case)

    class Provider:
        def fetch(self, codes, start, end):
            return frame.copy()

    manager = DataManagement(tmp_path, launch=False)
    job = manager.create(["valuation"], str(DAY), str(DAY), codes=["000001", "000002"])
    manager.run(job["id"], providers={"valuation": Provider()})
    result = manager.get(job["id"])
    assert result["status"] == "failed", result
    assert not (tmp_path / "valuation.parquet").exists()
    assert not list((tmp_path / ".management/checkpoints").rglob("*.parquet"))


def test_negative_ratios_and_individual_missing_indicator_remain_usable_but_disclosed(tmp_path):
    frame = seed(tmp_path)
    frame.loc[0, "ps_ttm"] = float("nan")
    frame.loc[0, "pb_mrq"] = -2.0
    frame.to_parquet(tmp_path / "valuation.parquet", index=False)
    result = check(tmp_path, ["valuation"], str(DAY), str(DAY), [])['checks'][0]
    assert result["ready"] is True
    assert result["fields_complete"] is False
    assert result["field_quality"]["rows"] == 2
    assert result["field_quality"]["missing_by_field"]["ps_ttm"] == 1
    assert result["invalid_valuation_rows"] == 0
    DataManagement._validate_delta("valuation", frame, ["000001", "000002"], DAY, DAY, root=tmp_path)
    assert pd.isna(frame.loc[0, "ps_ttm"])


def test_all_null_nontrading_and_unanchored_rows_do_not_become_traded_day_failures(tmp_path):
    frame = seed(tmp_path, volumes=(100.0, 0.0))
    frame = pd.concat([frame, frame.iloc[[1]].assign(stock_code="000003")], ignore_index=True)
    frame.loc[1:, ["turn", "pe_ttm", "pb_mrq", "ps_ttm"]] = float("nan")
    frame.to_parquet(tmp_path / "valuation.parquet", index=False)
    result = check(tmp_path, ["valuation"], str(DAY), str(DAY), [])['checks'][0]
    assert result["ready"] is True
    assert result["field_quality"]["rows"] == 1
    assert result["fields_complete"] is True
    assert result["unanchored_or_nontrading_valuation_rows"] == 2
    DataManagement._validate_delta("valuation", frame, ["000001", "000002", "000003"], DAY, DAY, root=tmp_path)


def test_missing_columns_are_reported_as_missing_indicators_not_fabricated(tmp_path):
    frame = seed(tmp_path)[["stock_code", "date", "pe_ttm"]]
    frame.to_parquet(tmp_path / "valuation.parquet", index=False)
    result = check(tmp_path, ["valuation"], str(DAY), str(DAY), [])['checks'][0]
    assert result["ready"] is True
    assert result["fields_complete"] is False
    assert result["field_quality"]["missing_by_field"]["turn"] == 2


def test_quality_scope_does_not_hide_coverage_gaps_or_include_other_securities(tmp_path):
    frame = seed(tmp_path).iloc[[0]].copy()
    frame.loc[0, "pe_ttm"] = float("inf")
    frame.to_parquet(tmp_path / "valuation.parquet", index=False)
    all_codes = check(tmp_path, ["valuation"], str(DAY), str(DAY), [])['checks'][0]
    assert all_codes["ready"] is False
    assert all_codes["coverage"] == "gaps"
    assert all_codes["missing_stock_days"] == 1
    assert all_codes["invalid_valuation_rows"] == 1
    selected = check(tmp_path, ["valuation"], str(DAY), str(DAY), ["000002"])['checks'][0]
    assert selected["invalid_valuation_rows"] == 0


def test_catalog_rechecks_mutated_valuation_instead_of_trusting_old_quality(tmp_path):
    frame = seed(tmp_path)
    path = tmp_path / "valuation.parquet"
    frame.to_parquet(path, index=False)
    assert check(tmp_path, ["valuation"], str(DAY), str(DAY), [])['checks'][0]["ready"] is True
    changed(frame, "infinite").to_parquet(path, index=False)
    assert check(tmp_path, ["valuation"], str(DAY), str(DAY), [])['checks'][0]["ready"] is False


@pytest.mark.parametrize("values", [[False, True], [0, 1], [0.0, 1.0], [False, None]])
def test_boolean_numeric_and_nullable_st_values_are_accepted_without_truthy_strings(tmp_path, values):
    frame = seed(tmp_path)
    frame["is_st"] = values
    frame.to_parquet(tmp_path / "valuation.parquet", index=False)
    result = check(tmp_path, ["valuation"], str(DAY), str(DAY), [])['checks'][0]
    assert result["ready"] is True
    assert result["field_quality"]["missing_by_field"]["is_st"] == int(values[-1] is None)
    DataManagement._validate_delta("valuation", frame, ["000001", "000002"], DAY, DAY, root=tmp_path)


@pytest.mark.parametrize("missing", [None, float("nan"), pd.NA], ids=["none", "nan", "pd_na"])
@pytest.mark.parametrize("existing_nullable", [False, True])
def test_manager_preserves_unknown_st_flag_when_appending_to_existing_boolean_schema(
    tmp_path, missing, existing_nullable,
):
    frame = seed(tmp_path)
    existing = frame.iloc[[0]].copy()
    if existing_nullable:
        existing["is_st"] = existing.is_st.astype("boolean")
    existing.to_parquet(tmp_path / "valuation.parquet", index=False)
    incoming = frame.iloc[[1]].copy()
    incoming["is_st"] = pd.Series([missing], index=incoming.index, dtype=object)

    class Provider:
        def fetch(self, codes, start, end):
            return incoming.copy()

    manager = DataManagement(tmp_path, launch=False)
    job = manager.create(["valuation"], str(DAY), str(DAY), codes=["000002"])
    manager.run(job["id"], providers={"valuation": Provider()})
    result = manager.get(job["id"])
    assert result["status"] == "completed", result
    stored = pd.read_parquet(tmp_path / "valuation.parquet")
    assert pd.isna(stored.set_index("stock_code").loc["000002", "is_st"])
    quality = check(tmp_path, ["valuation"], str(DAY), str(DAY), [])['checks'][0]
    assert quality["field_quality"]["missing_by_field"]["is_st"] == 1


@pytest.mark.parametrize("missing", [None, float("nan"), pd.NA], ids=["none", "nan", "pd_na"])
@pytest.mark.parametrize("existing_nullable", [False, True])
def test_direct_writer_preserves_unknown_st_in_existing_boolean_schema(tmp_path, missing, existing_nullable):
    from traderharness.data.writers import TableWriter

    frame = seed(tmp_path)
    existing = frame.iloc[[0]].copy()
    if existing_nullable:
        existing["is_st"] = existing.is_st.astype("boolean")
    path = tmp_path / "valuation.parquet"
    existing.to_parquet(path, index=False)
    incoming = frame.iloc[[1]].copy()
    incoming["is_st"] = pd.Series([missing], index=incoming.index, dtype=object)
    TableWriter(path, ["stock_code", "date"]).merge(incoming)
    stored = pd.read_parquet(path)
    assert pd.isna(stored.set_index("stock_code").loc["000002", "is_st"])
