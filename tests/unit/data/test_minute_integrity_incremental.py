import os
from datetime import date

import duckdb
import pandas as pd
import pytest

from traderharness.data.minute_integrity import minute_integrity


def seed(root):
    folder = root / "5min_clean/year=2026"
    folder.mkdir(parents=True)
    anchors = []
    for month in (8, 9):
        day = date(2026, month, 3)
        pd.DataFrame([dict(stock_code="000001", datetime=pd.Timestamp(f"{day} 09:35"),
                           open=10., high=10., low=10., close=10., volume=100.,
                           amount=1000., data_source="sina")]).to_parquet(folder / f"{month}.parquet", index=False)
        anchors.append(dict(stock_code="000001", date=day, open=10., high=10., low=10.,
                            close=10., volume=100., amount=1000.))
    pd.DataFrame(anchors).to_parquet(root / "daily.parquet", index=False)
    return folder


def test_monthly_update_reuses_unchanged_month_and_checks_live_anchors(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path / "home"))
    folder = seed(tmp_path)
    start, end = date(2026, 8, 1), date(2026, 9, 30)
    calls = []
    connect = duckdb.connect

    class Observed:
        def __enter__(self):
            self.inner = connect(config={"threads": 1, "memory_limit": "512MB"})
            return self

        def __exit__(self, *args):
            self.inner.close()

        def execute(self, sql, parameters=None):
            if "FROM checked GROUP BY" in sql:
                calls.append((parameters[1], parameters[2]))
            return self.inner.execute(sql, parameters) if parameters is not None else self.inner.execute(sql)

    monkeypatch.setattr(duckdb, "connect", lambda **kw: Observed())
    assert minute_integrity(tmp_path, start, end)["invalid_minute_stock_days"] == 0
    assert len(calls) == 2
    changed = pd.read_parquet(folder / "9.parquet")
    changed["high"] = 11.
    changed.to_parquet(folder / "9.parquet", index=False)
    calls.clear()
    assert minute_integrity(tmp_path, start, end)["invalid_minute_stock_days"] == 1
    assert calls == [(date(2026, 9, 1), end)]
    anchors = pd.read_parquet(tmp_path / "daily.parquet")
    anchors.loc[anchors.date.eq(date(2026, 9, 3)), "high"] = 11.
    anchors.to_parquet(tmp_path / "daily.parquet", index=False)
    calls.clear()
    assert minute_integrity(tmp_path, start, end)["invalid_minute_stock_days"] == 0
    assert calls == []


def test_aggregate_cache_content_tampering_is_not_a_quality_certificate(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path / "home"))
    folder = seed(tmp_path)
    frame = pd.read_parquet(folder / "9.parquet")
    frame["high"] = 11.
    frame.to_parquet(folder / "9.parquet", index=False)
    start, end = date(2026, 9, 1), date(2026, 9, 30)
    assert minute_integrity(tmp_path, start, end)["invalid_minute_stock_days"] == 1
    for path in (tmp_path / "home/cache/minute-integrity").rglob("*.parquet"):
        previous = path.stat()
        cached = pd.read_parquet(path)
        cached["high"] = 10.
        cached.to_parquet(path, index=False)
        os.utime(path, ns=(previous.st_atime_ns, previous.st_mtime_ns))
    assert minute_integrity(tmp_path, start, end)["invalid_minute_stock_days"] == 1


def test_missing_timestamp_statistics_never_exclude_a_partition(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path / "home"))
    folder = seed(tmp_path)
    frame = pd.read_parquet(folder / "9.parquet")
    frame["high"] = 11.
    frame.to_parquet(folder / "9.parquet", index=False, write_statistics=False)
    assert minute_integrity(tmp_path, date(2026, 9, 1), date(2026, 9, 30))["invalid_minute_stock_days"] == 1


@pytest.mark.parametrize("force_change_token_fallback", [False, True])
def test_source_edit_with_identical_footer_and_restored_mtime_is_revalidated(
        tmp_path, monkeypatch, force_change_token_fallback):
    from traderharness.data.minute_integrity import _partition_metadata

    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path / "home"))
    if force_change_token_fallback and os.name == "nt":
        import ctypes

        native_library = ctypes.WinDLL

        class UnsupportedChangeTime:
            def __init__(self, *args, **kwargs):
                self.kernel = native_library(*args, **kwargs)

            def __getattr__(self, name):
                if name == "GetFileInformationByHandleEx":
                    return lambda *args: 0
                return getattr(self.kernel, name)

        monkeypatch.setattr(ctypes, "WinDLL", UnsupportedChangeTime)
    folder = seed(tmp_path)
    path = folder / "9.parquet"
    frame = pd.read_parquet(path)
    frame = pd.concat([frame, frame.assign(datetime=frame.datetime + pd.Timedelta(minutes=5))], ignore_index=True)
    frame["low"], frame["high"], frame["amount"] = [9., 10.], [10., 11.], [950., 1050.]
    frame.to_parquet(path, index=False, compression=None, use_dictionary=False)
    anchor = pd.read_parquet(tmp_path / "daily.parquet")
    anchor.loc[anchor.date.eq(date(2026, 9, 3)), ["low", "high", "volume", "amount"]] = [9., 11., 200., 2000.]
    anchor.to_parquet(tmp_path / "daily.parquet", index=False)
    start, end = date(2026, 9, 1), date(2026, 9, 30)
    assert minute_integrity(tmp_path, start, end)["invalid_minute_stock_days"] == 0
    before, footer = path.stat(), _partition_metadata(path)["signature"][-1]
    frame["amount"] = [1050., 950.]
    frame.to_parquet(path, index=False, compression=None, use_dictionary=False)
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert path.stat().st_size == before.st_size
    assert _partition_metadata(path)["signature"][-1] == footer
    assert minute_integrity(tmp_path, start, end)["invalid_minute_stock_days"] == 1


def test_monthly_pruning_handles_old_partitions_without_optional_source_column(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path / "home"))
    folder = seed(tmp_path)
    old = pd.read_parquet(folder / "8.parquet").drop(columns=["data_source"])
    old.to_parquet(folder / "8.parquet", index=False)
    result = minute_integrity(tmp_path, date(2026, 8, 1), date(2026, 9, 30))
    assert result["invalid_minute_stock_days"] == 0


def test_daily_anchor_same_size_restored_mtime_change_during_scan_fails_closed(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path / "home"))
    seed(tmp_path)
    path = tmp_path / "daily.parquet"
    anchor = pd.read_parquet(path)
    anchor.to_parquet(path, index=False, compression=None, use_dictionary=False)
    previous = path.stat()
    connect = duckdb.connect
    changed = False

    class Observed:
        def __enter__(self):
            self.inner = connect(config={"threads": 1, "memory_limit": "512MB"})
            return self

        def __exit__(self, *args):
            self.inner.close()

        def execute(self, sql, parameters=None):
            nonlocal changed
            result = self.inner.execute(sql, parameters) if parameters is not None else self.inner.execute(sql)
            if "WITH expected AS" in sql and not changed:
                changed = True
                anchor["high"] = 11.
                anchor.to_parquet(path, index=False, compression=None, use_dictionary=False)
                os.utime(path, ns=(previous.st_atime_ns, previous.st_mtime_ns))
                assert path.stat().st_size == previous.st_size
            return result

    monkeypatch.setattr(duckdb, "connect", lambda **kw: Observed())
    with pytest.raises(ValueError):
        minute_integrity(tmp_path, date(2026, 9, 1), date(2026, 9, 30))


def test_integrity_reports_observed_group_denominator_and_all_failure_reasons(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path / "home"))
    folder = seed(tmp_path)
    august = pd.read_parquet(folder / "8.parquet")
    august["high"] = 11.
    august.to_parquet(folder / "8.parquet", index=False)
    september = pd.read_parquet(folder / "9.parquet")
    september["datetime"] -= pd.Timedelta(minutes=5)
    september.to_parquet(folder / "9.parquet", index=False)
    report = minute_integrity(tmp_path, date(2026, 8, 1), date(2026, 9, 30))
    assert report["observed_minute_stock_days"] == report["invalid_minute_stock_days"] == 2
    assert report["minute_integrity_reason_counts"] == {
        "daily_reconciliation_failed": 1, "invalid_bar_or_timestamp": 1,
    }
