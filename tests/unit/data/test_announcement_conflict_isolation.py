import json
from datetime import date

import pandas as pd
import pytest

from traderharness.data.announcement_writer import AnnouncementsWriter
from traderharness.data.management import DataManagement

DAY = date(2026, 6, 30)


def row(identifier, **changes):
    return dict(stock_code="600193", title="original",
                pdf_url=f"https://static.cninfo.com.cn/finalpage/{DAY}/{identifier}.PDF",
                announcement_time=pd.Timestamp("2026-06-30 18:40:28"), **changes)


def test_isolated_conflict_preserves_old_observation_and_commits_other_identities(tmp_path):
    path = tmp_path / "announcements.parquet"
    old = pd.DataFrame([row("111")])
    old.to_parquet(path, index=False)
    changed = dict(row("111"), announcement_time=pd.Timestamp("2026-06-30 18:40:29"))
    writer = AnnouncementsWriter(path)
    result = writer.merge(pd.DataFrame([changed, row("222")]), isolate_conflicts=True)
    assert result.rows_added == 1
    after = pd.read_parquet(path)
    pd.testing.assert_frame_equal(after.iloc[:1].reset_index(drop=True), old)
    assert writer.last_report["identity_conflicts"] == 1
    assert writer.merge(pd.DataFrame([changed, row("222")]), isolate_conflicts=True).rows_added == 0
    assert writer.last_report["identity_conflicts"] == 1


def test_two_new_conflicting_versions_both_stay_out_of_canonical(tmp_path):
    path = tmp_path / "announcements.parquet"
    changed = dict(row("111"), title="changed")
    writer = AnnouncementsWriter(path)
    result = writer.merge(pd.DataFrame([row("111"), changed, row("222")]), isolate_conflicts=True)
    assert result.rows_added == 1
    assert pd.read_parquet(path).pdf_url.tolist() == [row("222")["pdf_url"]]
    # A later single-source retry must not turn either isolated version into
    # an accepted identity just because the other version is absent this time.
    assert writer.merge(pd.DataFrame([row("111")]), isolate_conflicts=True).rows_added == 0
    assert writer.last_report["identity_conflicts"] == 1


def test_prior_complete_receipt_is_blocked_by_later_conflict_and_corrupt_evidence(tmp_path):
    from traderharness.data.disclosure_checkpoints import commit_disclosure_receipt, read_disclosure_coverage

    receipt = dict(version=1, dataset="announcements", source="cninfo", source_scope="source_wide",
                   start_date=str(DAY), end_date=str(DAY), complete=True, as_of="2026-07-01T12:00:00+08:00")
    commit_disclosure_receipt(tmp_path, "original", receipt)
    assert read_disclosure_coverage(tmp_path, "announcements", DAY, DAY)["collection_complete"]
    writer = AnnouncementsWriter(tmp_path / "announcements.parquet")
    writer.merge(pd.DataFrame([row("111"), dict(row("111"), title="changed")]), isolate_conflicts=True)
    assert not read_disclosure_coverage(tmp_path, "announcements", DAY, DAY)["collection_complete"]
    with pytest.raises(ValueError, match="身份冲突"):
        commit_disclosure_receipt(tmp_path, "retry", receipt)
    evidence = next((tmp_path / ".announcement_identity_conflicts").glob("*/incoming.parquet"))
    evidence.write_bytes(b"corrupt")
    assert not read_disclosure_coverage(tmp_path, "announcements", DAY, DAY)["collection_complete"]
    with pytest.raises(ValueError, match="digest"):
        writer.merge(pd.DataFrame([row("222")]), isolate_conflicts=True)


@pytest.mark.parametrize("change", ["empty", "other_date", "other_identity"])
def test_mutated_conflict_manifest_cannot_silently_clear_the_quarantine(tmp_path, change):
    from traderharness.data.announcement_writer import announcement_conflict_report

    writer = AnnouncementsWriter(tmp_path / "announcements.parquet")
    writer.merge(pd.DataFrame([row("111"), dict(row("111"), title="changed")]), isolate_conflicts=True)
    path = next((tmp_path / ".announcement_identity_conflicts").glob("*/conflicts.json"))
    payload = json.loads(path.read_text("utf-8"))
    if change == "empty":
        payload["conflicts"] = []
    elif change == "other_date":
        payload["conflicts"][0]["incoming"]["announcement_time"] = "2026-07-01 18:40:28"
    else:
        payload["conflicts"][0]["identity"][0] = "600000"
    path.write_text(json.dumps(payload), "utf-8")
    with pytest.raises(ValueError):
        announcement_conflict_report(tmp_path, DAY, DAY)


def test_management_partial_commit_cannot_publish_complete_receipt_or_hide_conflict(tmp_path):
    path = tmp_path / "announcements.parquet"
    pd.DataFrame([row("111")]).to_parquet(path, index=False)
    changed = dict(row("111"), announcement_time=pd.Timestamp("2026-06-30 18:40:29"))
    frame = pd.DataFrame([changed, row("222")])
    frame.attrs["collection_receipt"] = dict(
        version=1, dataset="announcements", source="cninfo", source_scope="source_wide",
        start_date=str(DAY), end_date=str(DAY), complete=True,
    )

    class Provider:
        requires_collection_receipt = True

        def fetch(self, *args, **kwargs):
            return frame

    manager = DataManagement(tmp_path, launch=False)
    job = manager.create(["announcements"], str(DAY), str(DAY))
    manager.run(job["id"], providers={"announcements": Provider()})
    final = manager.get(job["id"])
    assert final["status"] == "partial", final
    result = final["results"]["announcements"]
    assert result["rows_added"] == 1
    assert result["write_report"]["identity_conflicts"] == 1
    assert result["check"]["ready"] is False
    assert not list((tmp_path / ".disclosure_coverage").glob("*.json"))
    checked = manager.check(["announcements"], str(DAY), str(DAY))["checks"][0]
    assert checked["ready"] is False
    assert checked["unresolved_identity_conflicts"] == 1
    assert checked["collection_complete"] is False


def test_nonempty_conflict_subset_cannot_clear_another_identity(tmp_path):
    from traderharness.data.announcement_writer import announcement_conflict_report

    original = [row("111"), row("222")]
    pd.DataFrame(original).to_parquet(tmp_path / "announcements.parquet", index=False)
    writer = AnnouncementsWriter(tmp_path / "announcements.parquet")
    writer.merge(pd.DataFrame([dict(item, title="changed") for item in original]), isolate_conflicts=True)
    path = next((tmp_path / ".announcement_identity_conflicts").glob("*/conflicts.json"))
    payload = json.loads(path.read_text("utf-8"))
    payload["conflicts"] = payload["conflicts"][:1]
    path.write_text(json.dumps(payload), "utf-8")
    with pytest.raises(ValueError):
        announcement_conflict_report(tmp_path, DAY, DAY)


def test_old_observation_date_is_bound_even_after_canonical_append(tmp_path):
    from traderharness.data.announcement_writer import announcement_conflict_report

    pd.DataFrame([row("111")]).to_parquet(tmp_path / "announcements.parquet", index=False)
    writer = AnnouncementsWriter(tmp_path / "announcements.parquet")
    next_day = pd.Timestamp("2026-07-01 18:40:28")
    writer.merge(pd.DataFrame([dict(row("111"), announcement_time=next_day), row("222")]),
                 isolate_conflicts=True)
    assert announcement_conflict_report(tmp_path, DAY, DAY)["unresolved_identity_conflicts"] == 1
    path = next((tmp_path / ".announcement_identity_conflicts").glob("*/conflicts.json"))
    payload = json.loads(path.read_text("utf-8"))
    payload["conflicts"][0]["existing"][0]["announcement_time"] = str(next_day)
    path.write_text(json.dumps(payload), "utf-8")
    with pytest.raises(ValueError):
        announcement_conflict_report(tmp_path, DAY, DAY)


def test_post_commit_conflict_check_failure_preserves_real_progress(tmp_path, monkeypatch):
    frame = pd.DataFrame([row("111")])

    class Provider:
        def fetch(self, *args, **kwargs):
            return frame

    manager = DataManagement(tmp_path, launch=False)
    job = manager.create(["announcements"], str(DAY), str(DAY))

    def unavailable(*args, **kwargs):
        raise ValueError("conflict evidence temporarily unavailable")

    monkeypatch.setattr("traderharness.data.announcement_writer.announcement_conflict_report", unavailable)
    manager.run(job["id"], providers={"announcements": Provider()})
    final = manager.get(job["id"])
    assert len(pd.read_parquet(tmp_path / "announcements.parquet")) == 1
    assert final["status"] == "partial", final
    result = final["results"]["announcements"]
    assert result["status"] == "incomplete"
    assert result["committed_rows"] == result["rows_added"] == 1


def as_legacy(path):
    payload = json.loads(path.read_text("utf-8"))
    for key in ("evidence_version", "observed_conflict_count", "existing_observations_sha256"):
        payload.pop(key)
    path.write_text(json.dumps(payload), "utf-8")
    return payload


def test_legacy_subset_with_changed_count_still_cannot_clear_a_conflict(tmp_path):
    from traderharness.data.announcement_writer import announcement_conflict_report

    original = [row("111"), row("222")]
    pd.DataFrame(original).to_parquet(tmp_path / "announcements.parquet", index=False)
    AnnouncementsWriter(tmp_path / "announcements.parquet").merge(
        pd.DataFrame([dict(item, title="changed") for item in original]), isolate_conflicts=True,
    )
    path = next((tmp_path / ".announcement_identity_conflicts").glob("*/conflicts.json"))
    payload = as_legacy(path)
    payload["conflicts"] = payload["conflicts"][:1]
    payload["report"]["identity_conflicts"] = 1
    path.write_text(json.dumps(payload), "utf-8")
    with pytest.raises(ValueError):
        announcement_conflict_report(tmp_path, DAY, DAY)


@pytest.mark.parametrize("change", [None, "old_date", "missing_old_row"])
def test_legacy_binds_canonical_and_within_input_observations(tmp_path, change):
    from traderharness.data.announcement_writer import announcement_conflict_report

    canonical = tmp_path / "announcements.parquet"
    pd.DataFrame([row("111")]).to_parquet(canonical, index=False)
    AnnouncementsWriter(canonical).merge(pd.DataFrame([
        dict(row("111"), announcement_time=pd.Timestamp("2026-07-01 18:40:28")),
        row("222"), dict(row("222"), title="changed"), row("333"),
    ]), isolate_conflicts=True)
    path = next((tmp_path / ".announcement_identity_conflicts").glob("*/conflicts.json"))
    payload = as_legacy(path)
    original_manifest = path.read_bytes()
    if change == "old_date":
        payload["conflicts"][0]["existing"][0]["announcement_time"] = "2026-07-01 18:40:28"
        path.write_text(json.dumps(payload), "utf-8")
    elif change == "missing_old_row":
        pd.DataFrame([row("333")]).to_parquet(canonical, index=False)
    if change:
        with pytest.raises(ValueError):
            announcement_conflict_report(tmp_path, DAY, DAY)
    else:
        assert announcement_conflict_report(tmp_path, DAY, DAY)["unresolved_identity_conflicts"] == 2
        assert path.read_bytes() == original_manifest


def test_new_archive_binds_the_retained_old_bytes(tmp_path):
    from traderharness.data.announcement_writer import announcement_conflict_report

    canonical = tmp_path / "announcements.parquet"
    pd.DataFrame([row("111")]).to_parquet(canonical, index=False)
    AnnouncementsWriter(canonical).merge(pd.DataFrame([dict(row("111"), title="changed")]),
                                         isolate_conflicts=True)
    previous = next((tmp_path / ".announcement_identity_conflicts").glob("*/existing-observations.parquet"))
    previous.write_bytes(b"damaged retained observations")
    with pytest.raises(ValueError, match="digest"):
        announcement_conflict_report(tmp_path, DAY, DAY)


def test_identical_retry_reuses_verified_archive_without_overwriting_it(tmp_path):
    canonical = tmp_path / "announcements.parquet"
    pd.DataFrame([row("111")]).to_parquet(canonical, index=False)
    frame = pd.DataFrame([dict(row("111"), title="changed"), row("222")])
    writer = AnnouncementsWriter(canonical)
    writer.merge(frame, isolate_conflicts=True)
    folder = next((tmp_path / ".announcement_identity_conflicts").iterdir())
    before = {path.name: path.read_bytes() for path in folder.iterdir()}
    for attempt in range(2):
        frame.attrs["collection_receipt"] = {"as_of": f"2026-07-0{attempt + 1}"}
        assert writer.merge(frame, isolate_conflicts=True).rows_added == 0
    assert list((tmp_path / ".announcement_identity_conflicts").iterdir()) == [folder]
    assert {path.name: path.read_bytes() for path in folder.iterdir()} == before
    assert writer.last_report["conflict_evidence_reused"] is True
    changed = frame.copy()
    changed.loc[0, "title"] = "another real observation"
    writer.merge(changed, isolate_conflicts=True)
    assert len(list((tmp_path / ".announcement_identity_conflicts").iterdir())) == 2
    assert {path.name: path.read_bytes() for path in folder.iterdir()} == before
