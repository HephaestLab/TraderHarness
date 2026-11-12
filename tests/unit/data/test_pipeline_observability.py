from datetime import date

import pandas as pd
import pytest

from traderharness.data.minute_pipeline import MinutePipeline


def test_failed_request_time_and_preparation_are_visible(tmp_path, monkeypatch):
    clock = [0.0]
    monkeypatch.setattr("traderharness.data.minute_pipeline.time.monotonic", lambda: clock[0])

    class Failed:
        def fetch(self, *args):
            clock[0] += 7
            raise ConnectionError("controlled failed transport")

    day = date(2026, 9, 8)
    anchor = pd.DataFrame([dict(stock_code="000001", date=day, open=10., high=10.,
                                low=10., close=10., volume=4800, amount=48000.)])
    pipeline = MinutePipeline(tmp_path, providers={"failed": Failed()}, crosscheck_every=0)

    def prepare(*args):
        clock[0] += 5
        return {}

    monkeypatch.setattr(pipeline, "_stage_canonical", prepare)
    result = pipeline.collect(["000001"], day, day, daily=anchor)
    assert result.failures
    assert pipeline.metrics["suppliers"]["failed"]["seconds"] == 7
    assert pipeline.metrics["preparation_seconds"] == 5
    assert pipeline.metrics["collection_seconds"] == 7
    assert pipeline.metrics["elapsed_seconds"] == 12


def test_commit_confirmation_rejects_anchor_changed_after_collection(tmp_path):
    from tests.unit.data.test_minute_pipeline import DAY, Provider, daily

    anchor = daily(["000001"])
    anchor.to_parquet(tmp_path / "daily.parquet", index=False)
    pipeline = MinutePipeline(tmp_path, providers={"one": Provider()}, crosscheck_every=0)
    result = pipeline.collect(["000001"], DAY, DAY)
    assert result.anchor_digest
    pipeline.confirm_anchors(result, ["000001"], DAY, DAY)
    anchor["high"] = 11.
    anchor.to_parquet(tmp_path / "daily.parquet", index=False)
    with pytest.raises(ValueError, match="daily_anchor_changed"):
        pipeline.confirm_anchors(result, ["000001"], DAY, DAY)
