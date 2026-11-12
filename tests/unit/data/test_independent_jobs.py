import pytest

from traderharness.data.management import DataManagement


def test_independent_disclosure_job_does_not_block_price_job(tmp_path):
    manager = DataManagement(tmp_path, launch=False)
    news = manager.create(["announcements"], "2026-09-08", "2026-09-08")
    prices = manager.create(["daily", "valuation"], "2026-09-08", "2026-09-08")
    assert news["id"] != prices["id"]
    with pytest.raises(RuntimeError):
        manager.create(["daily"], "2026-09-08", "2026-09-08")


def test_cross_job_parallelism_is_bounded(tmp_path):
    manager = DataManagement(tmp_path, launch=False)
    for name in ["daily", "news", "announcements", "fundamentals"]:
        manager.create([name], "2026-09-08", "2026-09-08")
    with pytest.raises(RuntimeError):
        manager.create(["valuation"], "2026-09-08", "2026-09-08")
