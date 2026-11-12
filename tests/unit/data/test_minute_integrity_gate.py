from datetime import date

import pandas as pd
import pytest

from traderharness.data.catalog import check
from traderharness.data.preflight import minute_stock_check, session_check

DAY = date(2026, 9, 8)


def seed(root, corruption=None):
    times = pd.date_range(f"{DAY} 09:35", periods=24, freq="5min").append(
        pd.date_range(f"{DAY} 13:05", periods=24, freq="5min")
    )
    frame = pd.DataFrame(dict(stock_code="000001", datetime=times, open=10., high=10.,
                              low=10., close=10., volume=100, amount=1000., data_source="sina"))
    anchor = pd.DataFrame([dict(stock_code="000001", date=DAY, open=10., high=10., low=10.,
                                close=10., volume=4800, amount=48000.)])
    if corruption == "missing_bar":
        frame = frame.iloc[:1]
    elif corruption == "off_grid":
        frame.loc[0, "datetime"] = pd.Timestamp(f"{DAY} 09:31")
    elif corruption == "opposite_amount_errors":
        frame.loc[0, "amount"], frame.loc[1, "amount"] = 1500., 500.
    elif corruption == "mixed_sources":
        frame.loc[0, "data_source"] = "tdx"
    elif corruption == "duplicate":
        frame.loc[0, "datetime"] = frame.loc[1, "datetime"]
    elif corruption == "bad_ohlc":
        frame.loc[0, "high"] = 9.
    elif corruption == "negative_volume":
        frame.loc[0, "volume"] = -100
    elif corruption == "fractional_timestamp":
        frame.loc[0, "datetime"] += pd.Timedelta(microseconds=1)
    elif corruption == "missing_timestamp":
        frame = pd.concat([frame, frame.iloc[:1].assign(datetime=pd.NaT)], ignore_index=True)
    folder = root / "5min_clean/year=2026"
    folder.mkdir(parents=True)
    frame.to_parquet(folder / "part.parquet", index=False)
    anchor.to_parquet(root / "daily.parquet", index=False)
    return frame, anchor, folder


@pytest.mark.parametrize("corruption", ["missing_bar", "off_grid", "opposite_amount_errors", "mixed_sources",
                                        "duplicate", "bad_ohlc", "negative_volume", "fractional_timestamp",
                                        "missing_timestamp"])
def test_all_minute_readiness_consumers_reject_unrecorded_corruption(tmp_path, monkeypatch, corruption):
    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path / "home"))
    seed(tmp_path, corruption)
    assert not (tmp_path / ".minute_shards/gaps.json").exists()
    assert session_check(tmp_path, "5min", [DAY])["ready"] is False
    assert minute_stock_check(tmp_path, DAY, DAY)["ready"] is False
    assert check(tmp_path, ["5min"], str(DAY), str(DAY))["checks"][0]["ready"] is False


def test_legitimate_sparse_day_is_accepted_and_daily_anchor_changes_are_rechecked(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path / "home"))
    frame, anchor, folder = seed(tmp_path)
    frame.iloc[:-1].to_parquet(folder / "part.parquet", index=False)
    anchor[["volume", "amount"]] = [4700, 47000.]
    anchor.to_parquet(tmp_path / "daily.parquet", index=False)
    assert minute_stock_check(tmp_path, DAY, DAY)["ready"] is True
    assert session_check(tmp_path, "5min", [DAY])["ready"] is True
    assert check(tmp_path, ["5min"], str(DAY), str(DAY))["checks"][0]["ready"] is True
    anchor["amount"] = 48000.
    anchor.to_parquet(tmp_path / "daily.parquet", index=False)
    assert minute_stock_check(tmp_path, DAY, DAY)["ready"] is False


def test_minute_partition_changes_invalidate_integrity_cache(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path / "home"))
    frame, _, folder = seed(tmp_path)
    assert minute_stock_check(tmp_path, DAY, DAY)["ready"] is True
    frame.loc[0, "amount"], frame.loc[1, "amount"] = 1500., 500.
    frame.to_parquet(folder / "part.parquet", index=False)
    assert minute_stock_check(tmp_path, DAY, DAY)["ready"] is False


@pytest.mark.parametrize("source,accepted", [("tdx", True), ("通达信", True), (None, False), ("sina", False)])
def test_integrity_retains_only_documented_tdx_wire_precision(tmp_path, monkeypatch, source, accepted):
    from traderharness.data.minute_integrity import minute_integrity

    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path / "home"))
    frame, anchor, folder = seed(tmp_path)
    frame = frame.iloc[:1].copy()
    frame[["open", "high", "low", "close"]] = [1277.86, 1278.54, 1277.32, 1278.25]
    frame["volume"], frame["amount"], frame["data_source"] = 15800, 20093376., source
    anchor[["open", "high", "low", "close"]] = [1277.86, 1278.54, 1277.32, 1278.25]
    anchor["volume"], anchor["amount"] = 15800, 20093376.
    frame.to_parquet(folder / "part.parquet", index=False)
    anchor.to_parquet(tmp_path / "daily.parquet", index=False)
    assert (minute_integrity(tmp_path, DAY, DAY)["invalid_minute_stock_days"] == 0) is accepted


def test_legacy_coverage_entrypoint_validates_minute_integrity_by_default(tmp_path, monkeypatch):
    from traderharness.data.coverage import DataCoverageError, DatasetCoverage

    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path / "home"))
    seed(tmp_path, "missing_bar")
    pd.DataFrame([dict(date=DAY, close=10.)]).to_parquet(tmp_path / "index_300.parquet", index=False)
    with pytest.raises(DataCoverageError, match="invalid security-session"):
        DatasetCoverage(tmp_path).assert_backtest_ready(DAY, DAY)
    # Recorded replays alone use the explicitly preserved old coverage contract.
    assert DatasetCoverage(tmp_path).assert_backtest_ready(DAY, DAY, validate_minute_integrity=False)["ready"]


@pytest.mark.asyncio
async def test_engine_keeps_only_recorded_replays_on_legacy_minute_contract(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from traderharness.core.engine import BacktestEngine, EngineConfig
    from traderharness.data.coverage import DataCoverageError

    checker = Mock(side_effect=DataCoverageError("coverage reached"))
    monkeypatch.setattr("traderharness.data.coverage.DatasetCoverage.assert_backtest_ready", checker)
    monkeypatch.setattr("traderharness.data.preflight.require_backtest_data", Mock())
    for player in (object(), None):
        agent = SimpleNamespace(llm_client=SimpleNamespace(_player=player), allowed_tools=[])
        with pytest.raises(DataCoverageError, match="coverage reached"):
            await BacktestEngine(EngineConfig(dataset_dir=str(tmp_path))).run([agent], DAY, DAY)
        assert checker.call_args.kwargs["validate_minute_integrity"] is (player is None)


def test_integrity_bounds_raw_and_daily_aggregation_by_calendar_month(tmp_path, monkeypatch):
    import duckdb

    from traderharness.data.minute_integrity import minute_integrity

    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path / "home"))
    frame, anchor, folder = seed(tmp_path)
    last = date(2026, 11, 3)
    shift = pd.Timedelta(days=(last - DAY).days)
    pd.concat([frame, frame.assign(datetime=frame.datetime + shift)]).to_parquet(folder / "part.parquet", index=False)
    pd.concat([anchor, anchor.assign(date=last)]).to_parquet(tmp_path / "daily.parquet", index=False)
    raw_ranges, anchor_ranges = [], []
    connect = duckdb.connect

    class ObservedConnection:
        def __enter__(self):
            self.inner = connect(config={"threads": 1, "memory_limit": "512MB"})
            return self

        def __exit__(self, *args):
            self.inner.close()

        def execute(self, sql, parameters=None):
            if "FROM checked GROUP BY" in sql:
                raw_ranges.append((parameters[1], parameters[2]))
            if "WITH expected AS" in sql:
                anchor_ranges.append((parameters[1], parameters[2]))
            return self.inner.execute(sql, parameters) if parameters is not None else self.inner.execute(sql)

    monkeypatch.setattr(duckdb, "connect", lambda **kw: ObservedConnection())
    assert minute_integrity(tmp_path, DAY, last)["invalid_minute_stock_days"] == 0
    assert len(raw_ranges) == len(anchor_ranges) == 3
    assert all(first.year == end.year and first.month == end.month for first, end in raw_ranges + anchor_ranges)


@pytest.mark.parametrize("corruption,reason", [("duplicate", "invalid_bar_or_timestamp"),
                                              ("mixed_sources", "mixed_sources")])
def test_month_batches_inspect_all_partitions_for_same_day(tmp_path, monkeypatch, corruption, reason):
    from traderharness.data.minute_integrity import minute_integrity

    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path / "home"))
    frame, _, folder = seed(tmp_path)
    frame.iloc[:24].to_parquet(folder / "part.parquet", index=False)
    # Actual timestamps, not folder names, own a date. Do not miss a same-day
    # duplicate or second source in a different physical/year partition.
    other = tmp_path / "5min_clean/year=2025"
    other.mkdir()
    second = frame.iloc[24:].copy()
    if corruption == "duplicate":
        second = pd.concat([second, frame.iloc[:1]], ignore_index=True)
    else:
        second["data_source"] = "tdx"
    second.to_parquet(other / "extra.parquet", index=False)
    result = minute_integrity(tmp_path, DAY, date(2026, 11, 3))
    assert result["invalid_minute_stock_days"] == 1
    assert result["minute_integrity_examples"][0]["reason"] == reason


def test_integrity_reports_all_monthly_repair_windows_and_counts_null_time_once(tmp_path, monkeypatch):
    from traderharness.data.minute_integrity import minute_integrity

    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path / "home"))
    frame, anchor, folder = seed(tmp_path, "opposite_amount_errors")
    last = date(2026, 11, 3)
    shifted = frame.assign(datetime=frame.datetime + pd.Timedelta(days=(last-DAY).days))
    null = frame.iloc[:1].assign(datetime=pd.NaT)
    pd.concat([frame, shifted, null], ignore_index=True).to_parquet(folder / "part.parquet", index=False)
    pd.concat([anchor, anchor.assign(date=last)]).to_parquet(tmp_path / "daily.parquet", index=False)
    report = minute_integrity(tmp_path, DAY, last)
    assert report["invalid_minute_stock_days"] == 3
    assert report["first_invalid_date"] == str(DAY)
    assert report["last_invalid_date"] == str(last)
    assert report["repair_windows"] == [dict(start_date=str(day), end_date=str(day),
                                            invalid_minute_stock_days=1, invalid_minute_stock_count=1)
                                        for day in (DAY, last)]
