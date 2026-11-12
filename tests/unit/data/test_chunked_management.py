from datetime import date

import pandas as pd
import pytest

from traderharness.core.calendar import TradingCalendar
from traderharness.data.daily_pipeline import DailyPipeline
from traderharness.data.errors import CancelledError
from traderharness.data.management import DataManagement


def test_history_commits_bounded_windows_before_fetching_the_next(tmp_path):
    calls = []
    events = []

    class Source:
        def fetch(self, codes, start, end):
            assert (end - start).days <= 30
            if calls:
                assert (tmp_path / "daily.parquet").exists()
                assert pd.read_parquet(tmp_path / "daily.parquet").date.max().date() < start
            calls.append((start, end))
            return pd.DataFrame(
                [
                    dict(
                        stock_code="000001",
                        date=pd.Timestamp(day),
                        open=10.0,
                        high=11.0,
                        low=9.0,
                        close=10.0,
                        volume=1000.0,
                        amount=10000.0,
                    )
                    for day in TradingCalendar(strict=True).get_trading_days(start, end)
                ]
            )

    from traderharness.data.updater import DataUpdater

    manager = DataManagement(tmp_path, launch=False)
    job = manager.create(["daily"], "2026-07-01", "2026-08-14", codes=["000001"])
    updater = DataUpdater(tmp_path, daily_provider=DailyPipeline(tmp_path, providers={"test": Source()}))
    result = manager._update_daily(
        updater, job, ["000001"], date(2026, 7, 1), date(2026, 8, 14), lambda: None, lambda **v: events.append(v), None
    )
    assert len(calls) == 2
    assert result["status"] == "completed"
    assert result["completed_windows"] == 2
    assert result["rows_added"] == 33
    assert any(v.get("completed_windows") == 1 for v in events)


def test_windows_follow_calendar_months_and_failed_windows_are_not_saved(tmp_path, monkeypatch):
    manager = DataManagement(tmp_path, launch=False)
    calls, events = [], []

    def update(*args):
        calls.append((args[3], args[4]))
        return dict(status="failed" if len(calls) == 1 else "completed", rows_added=0)

    monkeypatch.setattr(manager, "_update_daily", update)
    monkeypatch.setattr(manager, "check", lambda *a, **k: {"checks": [{"ready": False}]})
    result = manager._update_price_windows(
        "daily",
        None,
        {"codes": ["000001"]},
        ["000001"],
        date(2026, 7, 15),
        date(2026, 9, 2),
        lambda: None,
        lambda **v: events.append(v),
        None,
    )
    assert calls == [
        (date(2026, 7, 15), date(2026, 7, 31)),
        (date(2026, 8, 1), date(2026, 8, 31)),
        (date(2026, 9, 1), date(2026, 9, 2)),
    ]
    first_terminal = [event for event in events if event.get("phase", "").startswith("window_")][0]
    assert first_terminal["phase"] == "window_failed"
    assert first_terminal["completed_windows"] == 0
    assert first_terminal["processed_windows"] == 1
    assert result["completed_windows"] == 2
    assert result["processed_windows"] == 3
    assert result["window_results"][0]["end_date"] == "2026-07-31"


def test_cancel_after_month_commit_preserves_data_and_progress(tmp_path):
    calls, events = [], []

    class Source:
        def fetch(self, codes, start, end):
            calls.append((start, end))
            return pd.DataFrame(
                [
                    dict(
                        stock_code="000001",
                        date=pd.Timestamp(day),
                        open=10.0,
                        high=11.0,
                        low=9.0,
                        close=10.0,
                        volume=1000.0,
                        amount=10000.0,
                    )
                    for day in TradingCalendar(strict=True).get_trading_days(start, end)
                ]
            )

    def checkpoint():
        if any(event.get("phase") == "window_committed" for event in events):
            raise CancelledError("cancel after first safe commit")

    from traderharness.data.updater import DataUpdater

    manager = DataManagement(tmp_path, launch=False)
    job = manager.create(["daily"], "2026-07-15", "2026-09-02", codes=["000001"])
    updater = DataUpdater(tmp_path, daily_provider=DailyPipeline(tmp_path, providers={"test": Source()}))
    with pytest.raises(CancelledError):
        manager._update_daily(
            updater,
            job,
            ["000001"],
            date(2026, 7, 15),
            date(2026, 9, 2),
            checkpoint,
            lambda **v: events.append(v),
            None,
        )
    assert calls == [(date(2026, 7, 15), date(2026, 7, 31))]
    assert pd.read_parquet(tmp_path / "daily.parquet").date.max().date() == date(2026, 7, 31)
    assert events[-1]["completed_windows"] == 1
    assert events[-1]["phase"] == "window_committed"
