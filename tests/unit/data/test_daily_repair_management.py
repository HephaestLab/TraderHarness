from datetime import date

import pandas as pd

from traderharness.data.daily_pipeline import DailyPipeline
from traderharness.data.management import DataManagement
from traderharness.data.minute_pipeline import MinuteCollection
from traderharness.data.updater import DataUpdater


def test_historical_repair_commits_once_before_monthly_universe_discovery(tmp_path, monkeypatch):
    original = pd.DataFrame([
        dict(stock_code=code, date=pd.Timestamp(day), open=10., high=11., low=9., close=10.,
             volume=1000., amount=amount, custom_note=code)
        for code, day, amount in [("000001", "2024-01-02", float("nan")),
                                  ("000001", "2024-01-03", 10000.),
                                  ("000002", "2024-01-02", float("nan"))]
    ])
    path = tmp_path / "daily.parquet"
    original.to_parquet(path, index=False)
    calls, events = [], []

    class Archive:
        historical_prefill = True

        def iter_frames(self, codes, start, end):
            calls.append((start, end, codes))
            incoming = original[original.stock_code.eq("000001")].copy()
            incoming["amount"] = 10000.
            incoming.loc[incoming.date.eq(pd.Timestamp("2024-01-03")), ["open", "high", "low", "close", "amount"]] *= 2
            yield "000001", incoming, None
            yield "000002", pd.DataFrame(), "not in current archive"

    pipeline = DailyPipeline(tmp_path, providers={"archive": Archive()})
    windows = []

    def collect(codes, start, end, **kwargs):
        saved = pd.read_parquet(path)
        assert saved.loc[0, "amount"] == 10000
        assert saved.loc[1, "close"] == 10  # A valid row must not be overwritten.
        assert saved.custom_note.tolist() == original.custom_note.tolist()
        assert kwargs["universe_mode"] == "all"
        windows.append((start, end))
        return MinuteCollection(failures=[dict(code="000002", error="historical discovery unavailable")])

    monkeypatch.setattr(pipeline, "collect", collect)
    manager = DataManagement(tmp_path, launch=False)
    monkeypatch.setattr(manager, "check", lambda *a, **k: {"checks": [{"ready": False}]})
    updater = DataUpdater(tmp_path, daily_provider=pipeline)
    result = manager._update_daily(
        updater, {"codes": []}, ["000001", "000002"], date(2024, 1, 1), date(2024, 2, 29),
        lambda: None, lambda **values: events.append(values), None,
    )
    assert calls == [(date(2024, 1, 1), date(2024, 2, 29), ["000001", "000002"])]
    assert windows == [(date(2024, 1, 1), date(2024, 1, 31)), (date(2024, 2, 1), date(2024, 2, 29))]
    assert result["rows_repaired"] == 1 and result["rows_received"] == 1
    assert result["status"] == "incomplete" and not result["check"]["ready"]
    assert result["failed_shards"] == 2
    assert any(event.get("rows_repaired") == 1 for event in events)
    assert len(pd.read_parquet(path)) == 3
