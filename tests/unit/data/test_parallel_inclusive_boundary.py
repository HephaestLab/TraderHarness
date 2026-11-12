import pytest

from traderharness.data.management import DataManagement


@pytest.mark.parametrize("minute_end,may_run", [("2026-09-08", False), ("2026-09-07", True)])
def test_inclusive_boundary_keeps_minutes_dependent_on_daily_commit(tmp_path, monkeypatch, minute_end, may_run):
    manager = DataManagement(tmp_path, launch=False)
    called = []
    # The old daily file can be complete while the requested refresh fails.
    # A minute range touching that refresh boundary must still depend on it.
    monkeypatch.setattr(manager, "check", lambda *args: {"checks": [{"ready": True}]})

    def update(updater, name, *args, **kwargs):
        called.append(name)
        return {"status": "failed" if name == "daily" else "completed"}

    monkeypatch.setattr(manager, "_update_one", update)
    job = manager.create(["daily", "5min"], "2026-09-07", "2026-09-09", codes=["000001"], ranges={
        "daily": dict(start_date="2026-09-08", end_date="2026-09-09"),
        "5min": dict(start_date="2026-09-07", end_date=minute_end),
    })
    manager.run(job["id"], providers={})
    assert ("5min" in called) is may_run
    assert manager.get(job["id"])["results"]["5min"]["status"] == ("completed" if may_run else "failed")
