from concurrent.futures import ThreadPoolExecutor
from threading import Event

from traderharness.data import daily_gaps


def test_priority_preparation_does_not_lose_research_gap_updates(tmp_path, monkeypatch):
    first_saving, release, second_started = Event(), Event(), Event()
    save = daily_gaps.atomic_json

    def delayed_save(path, value):
        if path.name == 'gaps.json' and '000001' in value and '000002' not in value:
            first_saving.set()
            assert release.wait(5)
        save(path, value)

    def second_update():
        second_started.set()
        daily_gaps.record_missing(tmp_path, {'000002': ['2026-10-15']}, {})

    monkeypatch.setattr(daily_gaps, 'atomic_json', delayed_save)
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(daily_gaps.record_missing, tmp_path, {'000001': ['2026-10-14']}, {})
        assert first_saving.wait(5)
        second = pool.submit(second_update)
        try:
            assert second_started.wait(5)
            # Without a ledger transaction, the second update completes against
            # stale state and the delayed first save erases its missing day.
            second_done = Event()
            second.add_done_callback(lambda _: second_done.set())
            second_done.wait(0.1)
        finally:
            release.set()
        first.result(timeout=5)
        second.result(timeout=5)
    assert daily_gaps.known_daily_gaps(tmp_path, '2026-10-14', '2026-10-15')['missing_stock_days'] == 2
