import time

import pytest

from traderharness.data.governance import ProviderCooldownError
from traderharness.data.zzshare_minute import ZzshareMinuteSource
from traderharness.data.zzshare_source import ZzshareDailySource
from traderharness.data.zzshare_valuation import ZzshareValuationSource


def clients(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path / "home"))
    return [ZzshareMinuteSource(tmp_path), ZzshareDailySource(tmp_path), ZzshareValuationSource(tmp_path)]


def test_minute_separate_interval_keeps_shared_daily_valuation_budget(tmp_path, monkeypatch):
    minute, daily, valuation = clients(tmp_path, monkeypatch)
    assert minute.budget.interval == 2.5
    assert daily.budget.interval == valuation.budget.interval == 6.5
    assert minute.budget.path == daily.budget.path == valuation.budget.path
    assert minute.budget.name == daily.budget.name == valuation.budget.name == "zzshare"


def test_cross_client_reservations_keep_existing_next_at_and_used(tmp_path, monkeypatch):
    minute, daily, valuation = clients(tmp_path, monkeypatch)
    now = [1792070000.0]
    waited = []

    def advance(seconds):
        waited.append(seconds)
        now[0] += seconds

    monkeypatch.setattr("traderharness.data.governance.time.sleep", advance)
    for source in (minute, daily, valuation):
        source.budget.clock = lambda: now[0]
    origin = now[0]
    daily.budget.reserve(scope="daily")
    minute.budget.reserve(scope="minute")
    minute.budget.reserve(scope="minute")
    valuation.budget.reserve(scope="valuation")
    state = daily.budget.snapshot()
    assert waited == [6.5, 2.5, 2.5]
    assert state["used"] == 4
    assert state["next_at"] == origin + 18.0
    assert minute.budget.snapshot() == valuation.budget.snapshot() == state


def test_existing_slow_reservation_deadline_does_not_refund_or_shorten_it(tmp_path, monkeypatch):
    minute, daily, _ = clients(tmp_path, monkeypatch)
    now = 1792070000.0
    minute.budget.clock = daily.budget.clock = lambda: now
    daily.budget.reserve(scope="daily")
    before = daily.budget.snapshot()
    with pytest.raises(TimeoutError, match="截止时间"):
        minute.budget.reserve(scope="minute", deadline=time.monotonic() + 0.01)
    assert minute.budget.snapshot() == before
    assert before["used"] == 1 and before["next_at"] == now + 6.5


def test_minute_global_429_blocks_all_clients_without_new_reservation(tmp_path, monkeypatch):
    minute, daily, valuation = clients(tmp_path, monkeypatch)
    minute.budget.reserve(scope="minute")
    minute.budget.defer(300)
    before = minute.budget.snapshot()
    for source, scope in ((minute, "minute"), (daily, "daily"), (valuation, "valuation")):
        with pytest.raises(ProviderCooldownError):
            source.budget.reserve(scope=scope)
        assert source.budget.snapshot() == before
    assert before["used"] == 1


def test_new_minute_client_inherits_existing_shared_cooldown(tmp_path, monkeypatch):
    minute, daily, _ = clients(tmp_path, monkeypatch)
    daily.budget.defer(300)
    before = daily.budget.snapshot()
    fresh = ZzshareMinuteSource(tmp_path)
    with pytest.raises(ProviderCooldownError):
        fresh.budget.reserve(scope="minute")
    assert fresh.budget.snapshot() == minute.budget.snapshot() == before
