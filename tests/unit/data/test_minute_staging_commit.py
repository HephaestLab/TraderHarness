"""Only actual canonical observations can resolve durable coverage gaps."""

from datetime import date

import pandas as pd
import pytest

from traderharness.data.errors import CancelledError
from traderharness.data.minute_gaps import known_minute_gaps, update_minute_gaps
from traderharness.data.minute_pipeline import MinutePipeline

DAY = date(2026, 9, 8)


def bars(code):
    times = list(pd.date_range("2026-09-08 09:35", periods=24, freq="5min")) + list(
        pd.date_range("2026-09-08 13:05", periods=24, freq="5min")
    )
    return pd.DataFrame(dict(
        stock_code=code, datetime=times, open=10., high=10., low=10., close=10., volume=100, amount=1000.,
    ))


def daily(codes):
    return pd.DataFrame([
        dict(stock_code=code, date=DAY, open=10., high=10., low=10., close=10., volume=4800, amount=48000.)
        for code in codes
    ])


class Provider:
    def __init__(self):
        self.calls = []

    def fetch(self, codes, *args):
        self.calls.append(codes[0])
        return bars(codes[0])


def seed(root, codes, status):
    update_minute_gaps(root, [
        dict(code=code, date=str(DAY), status=status, source="prior", error="Existing unresolved gap") for code in codes
    ])


def cancelled_collect(pipeline, codes):
    cancelled = [False]

    def progress(**values):
        if values.get("saved_shards", 0) >= 1:
            cancelled[0] = True

    def checkpoint():
        if cancelled[0]:
            raise CancelledError("ordinary cancellation after a saved shard")

    with pytest.raises(CancelledError):
        pipeline.collect(codes, DAY, DAY, daily=daily(codes), checkpoint=checkpoint, progress=progress)


@pytest.mark.parametrize("status", ["provider_unavailable", "quality_failed"])
def test_cancel_after_valid_stage_keeps_all_uncommitted_known_gaps(tmp_path, status):
    codes = ["000001", "000002"]
    seed(tmp_path, codes, status)
    pipeline = MinutePipeline(tmp_path, providers={"source": Provider()}, crosscheck_every=0)
    cancelled_collect(pipeline, codes)
    assert list((tmp_path / ".minute_shards").glob("000001_*.parquet"))
    assert not list(tmp_path.glob("5min_clean/**/*.parquet"))
    assert known_minute_gaps(tmp_path, DAY, DAY)["missing_stock_days"] == 2


def test_cancel_after_validated_cache_reuse_does_not_resolve_its_gap(tmp_path):
    codes = ["000001", "000002"]
    provider = Provider()
    pipeline = MinutePipeline(tmp_path, providers={"source": provider}, crosscheck_every=0)
    pipeline.collect(codes[:1], DAY, DAY, daily=daily(codes[:1]))
    seed(tmp_path, codes, "provider_unavailable")
    before = list(provider.calls)
    cancelled_collect(pipeline, codes)
    assert provider.calls == before
    assert known_minute_gaps(tmp_path, DAY, DAY)["missing_stock_days"] == 2


def test_failed_primary_then_valid_fallback_stage_does_not_resolve_gap_on_cancel(tmp_path):
    class BadPrimary(Provider):
        canonical_primary = True

        def fetch(self, codes, *args):
            result = super().fetch(codes, *args)
            result[["volume", "amount"]] *= 2
            return result

    codes = ["000001", "000002"]
    seed(tmp_path, codes, "provider_unavailable")
    primary, fallback = BadPrimary(), Provider()
    pipeline = MinutePipeline(tmp_path, providers={"primary": primary, "fallback": fallback}, crosscheck_every=0)
    cancelled_collect(pipeline, codes)
    assert primary.calls and fallback.calls
    assert list((tmp_path / ".minute_shards/rejected").glob("*.parquet"))
    assert known_minute_gaps(tmp_path, DAY, DAY)["missing_stock_days"] == 2


@pytest.mark.parametrize("status", ["provider_unavailable", "empty_response", "quality_failed"])
def test_valid_stage_resolves_gap_only_after_normal_manager_commit(tmp_path, status):
    from traderharness.data.management import DataManagement

    codes = ["000001"]
    daily(codes).to_parquet(tmp_path / "daily.parquet", index=False)
    seed(tmp_path, codes, status)
    provider = Provider()
    pipeline = MinutePipeline(tmp_path, providers={"source": provider}, crosscheck_every=0)
    pipeline.collect(codes, DAY, DAY)
    assert known_minute_gaps(tmp_path, DAY, DAY)["missing_stock_days"] == 1
    manager = DataManagement(tmp_path, launch=False)
    job = manager.create(["5min"], str(DAY), str(DAY), codes=codes)
    manager.run(job["id"], providers={"5min": pipeline})
    assert manager.get(job["id"])["status"] == "completed"
    assert len(provider.calls) == 1
    assert known_minute_gaps(tmp_path, DAY, DAY)["missing_stock_days"] == 0
