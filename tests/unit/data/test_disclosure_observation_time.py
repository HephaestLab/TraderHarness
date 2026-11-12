import json
from datetime import date, datetime

import pandas as pd
import pytest

from traderharness.data import disclosure_checkpoints as module


def test_cached_page_reuse_after_midnight_cannot_upgrade_the_observation_date(tmp_path, monkeypatch):
    current = [datetime.fromisoformat("2026-09-30T23:30:00+08:00")]

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return current[0] if tz is None else current[0].astimezone(tz)

    monkeypatch.setattr(module, "datetime", Clock)
    day = date(2026, 9, 30)
    calls = []

    def collect():
        journal = module.DisclosureJournal("news", "cls", day, day, root=tmp_path, resume_key="cross-day")
        _, frame = journal.page(["actual-page"], lambda: calls.append(1) or {}, lambda payload: pd.DataFrame())
        return journal.finish([frame]).attrs["collection_receipt"]

    first = collect()
    current[0] = datetime.fromisoformat("2026-10-01T09:00:00+08:00")
    resumed = collect()
    assert calls == [1]
    assert resumed["as_of"] != first["as_of"]
    assert resumed["coverage_observed_at"] == first["coverage_observed_at"]
    module.commit_disclosure_receipt(tmp_path, "snapshot-not-closed", resumed)
    assert module.read_disclosure_coverage(tmp_path, "news", day, day)["missing_collection_dates"] == [str(day)]


@pytest.mark.parametrize("legacy", ["absent", None])
def test_unproven_legacy_cache_observation_is_refetched_not_assigned_a_new_capture_time(tmp_path, legacy):
    day = date(2026, 9, 30)
    calls = []

    def collect():
        journal = module.DisclosureJournal("news", "cls", day, day, root=tmp_path, resume_key="old-cache")
        _, frame = journal.page(["page"], lambda: calls.append(1) or {}, lambda payload: pd.DataFrame())
        return journal.finish([frame]).attrs["collection_receipt"]

    receipt = collect()
    path = next((tmp_path / ".management/disclosures").rglob("*.page.json"))
    value = json.loads(path.read_text(encoding="utf-8"))
    value.pop("fetched_at")
    if legacy is None:
        value["fetched_at"] = None
    path.write_text(json.dumps(value), encoding="utf-8")
    resumed = collect()
    assert calls == [1, 1]
    assert resumed["observation_contract"] == receipt["observation_contract"]
