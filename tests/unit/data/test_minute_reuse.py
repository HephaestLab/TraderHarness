from datetime import date

import numpy as np
import pandas as pd
import pytest

from traderharness.data.minute_quality import validate_minute_shard
from traderharness.data.minute_reuse import validated_canonical_days


def fixtures(days=60):
    frames, anchors = [], []
    for day in pd.bdate_range("2021-06-01", periods=days):
        times = pd.date_range(day + pd.Timedelta(hours=9, minutes=35), periods=24, freq="5min").append(
            pd.date_range(day + pd.Timedelta(hours=13, minutes=5), periods=24, freq="5min")
        )
        frame = pd.DataFrame(
            dict(
                stock_code="000001",
                datetime=times,
                open=10.0,
                high=11.0,
                low=9.0,
                close=10.0,
                volume=100,
                amount=1000.0,
                data_source="eastmoney",
            )
        )
        frames.append(frame)
        anchors.append(
            dict(stock_code="000001", date=day, open=10.0, high=11.0, low=9.0, close=10.0, volume=4800, amount=48000.0)
        )
    return pd.concat(frames, ignore_index=True), pd.DataFrame(anchors)


def oracle(frame, daily):
    result = {}
    for day, group in frame.groupby(pd.to_datetime(frame.datetime).dt.date):
        try:
            clean, _ = validate_minute_shard(group, daily, "000001", day, day)
            result[day] = len(clean)
        except (ValueError, KeyError):
            pass
    return result


def test_vectorized_days_equal_existing_quality_gate_for_mixed_corruptions():
    frame, daily = fixtures()
    for i in range(12):
        row = i * 48
        if i == 0:
            frame.loc[row, "amount"] = 100000
        elif i == 1:
            frame.loc[row, "volume"] = np.nan
        elif i == 2:
            frame.loc[row, "high"] = 8
        elif i == 3:
            frame.loc[row, "datetime"] = frame.loc[row + 1, "datetime"]
        elif i == 4:
            frame.loc[row, "stock_code"] = "600519"
        elif i == 5:
            frame.loc[row, "datetime"] += pd.Timedelta(seconds=1)
        elif i == 6:
            frame.loc[row, "data_source"] = "tdx"
        elif i == 7:
            daily.loc[i, "open"] = 12
        elif i == 8:
            daily.loc[i, "volume"] = 10000
        elif i == 9:
            daily.loc[i, "amount"] = np.nan
        elif i == 10:
            frame.loc[row, "datetime"] += pd.Timedelta(minutes=1)
        else:
            frame.loc[row, "low"] = 0
    first, last = daily.date.min().date(), daily.date.max().date()
    assert validated_canonical_days(frame, daily, "000001", first, last) == oracle(frame, daily)


@pytest.mark.parametrize("source", ["tdx", "通达信", "eastmoney", "canonical", None])
def test_source_specific_economics_and_sparse_sessions_are_equivalent(source):
    frame, daily = fixtures(2)
    frame["data_source"] = source
    frame.loc[0, "volume"] = 0
    daily.loc[0, "volume"] -= 100
    frame = frame.drop(index=range(48, 60))
    daily.loc[1, "volume"] = 3600
    daily.loc[1, "amount"] = 36000
    assert validated_canonical_days(frame, daily, "000001", date(2021, 6, 1), date(2021, 6, 2)) == oracle(frame, daily)


def test_daily_missing_optional_amount_and_duplicate_anchors_remain_equivalent():
    frame, daily = fixtures(2)
    daily = pd.concat([daily, daily.iloc[:1]], ignore_index=True).drop(columns="amount")
    assert validated_canonical_days(frame, daily, "000001", date(2021, 6, 1), date(2021, 6, 2)) == oracle(frame, daily)


def test_invalid_schema_or_timezone_declines_fast_path():
    frame, daily = fixtures(2)
    assert (
        validated_canonical_days(frame.drop(columns="amount"), daily, "000001", date(2021, 6, 1), date(2021, 6, 2))
        == {}
    )
    frame["datetime"] = frame.datetime.dt.tz_localize("Asia/Shanghai")
    assert validated_canonical_days(frame, daily, "000001", date(2021, 6, 1), date(2021, 6, 2)) == {}


def test_new_quality_version_disables_fast_path_until_revalidated(monkeypatch):
    frame, daily = fixtures(2)
    monkeypatch.setattr("traderharness.data.minute_reuse.QUALITY_VERSION", 3)
    assert validated_canonical_days(frame, daily, "000001", date(2021, 6, 1), date(2021, 6, 2)) == {}


def test_pipeline_fast_reuses_good_canonical_days_and_preserves_bad_day_evidence(tmp_path, monkeypatch):
    import json

    from traderharness.data.minute_pipeline import MinutePipeline

    frame, daily = fixtures(20)
    folder = tmp_path / "5min_clean/year=2021"
    folder.mkdir(parents=True)
    original = frame.copy()
    frame.loc[0, "amount"] = 100000
    frame.to_parquet(folder / "local.parquet", index=False)
    calls = []

    def tracked(bars, *args, **kwargs):
        calls.append(bars.datetime.min().date())
        return validate_minute_shard(bars, *args, **kwargs)

    monkeypatch.setattr("traderharness.data.minute_pipeline.validate_minute_shard", tracked)

    class Repair:
        def fetch(self, codes, start, end):
            assert start == end == date(2021, 6, 1)
            return original.iloc[:48].copy()

    first, last = daily.date.min().date(), daily.date.max().date()
    result = MinutePipeline(tmp_path, providers={"repair": Repair()}, crosscheck_every=0).collect(
        ["000001"], first, last, daily=daily
    )
    assert result.reused == 19 and result.rows == 960 and len(result.paths) == 1
    assert calls == [first, first]
    assert list((tmp_path / ".minute_shards/rejected").glob("*.parquet"))
    gaps = json.loads((tmp_path / ".minute_shards/gaps.json").read_text(encoding="utf-8"))
    assert len(gaps["items"]) == 1 and gaps["items"][0]["source"] == "canonical"
