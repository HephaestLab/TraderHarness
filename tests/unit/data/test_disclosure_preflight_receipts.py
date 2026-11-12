import json
from datetime import date

import pandas as pd
import pytest

from traderharness.data.preflight import _disclosure_check


def _rows(root, dataset):
    stamps = pd.to_datetime(["2024-01-05 09:00", "2024-01-09 09:00"])
    if dataset == "news":
        frame = pd.DataFrame({"ctime": stamps.tz_localize("Asia/Shanghai").as_unit("s").asi8})
        filename = "news_cls.parquet"
    else:
        frame = pd.DataFrame({"announcement_time": stamps})
        filename = "announcements.parquet"
    frame.to_parquet(root / filename)


def _receipt(root, dataset, start, end, *, complete=True, committed=True):
    folder = root / (".disclosure_coverage" if committed else ".management/disclosures/partial")
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (f"{dataset}-{start}.json" if committed else "collection.json")
    path.write_text(json.dumps(dict(
        version=1, dataset=dataset, complete=complete, committed=committed,
        source_scope="source_wide", start_date=start, end_date=end,
        as_of="2024-01-10T08:00:00+08:00",
        received_items=0,
    )), encoding="utf-8")


@pytest.mark.parametrize("dataset", ["news", "announcements"])
def test_preflight_blocks_internal_uncollected_days_between_receipts(tmp_path, dataset):
    _rows(tmp_path, dataset)
    for day in ["2024-01-05", "2024-01-09"]:
        _receipt(tmp_path, dataset, day, day)
    result = _disclosure_check(tmp_path, dataset, date(2024, 1, 5), date(2024, 1, 9))
    assert result["ready"] is False
    assert result["missing_collection_dates"] == ["2024-01-06", "2024-01-07", "2024-01-08"]


@pytest.mark.parametrize("dataset", ["news", "announcements"])
def test_partial_pages_cannot_certify_a_range_from_its_first_and_last_rows(tmp_path, dataset):
    _rows(tmp_path, dataset)
    _receipt(tmp_path, dataset, "2024-01-05", "2024-01-09", complete=False, committed=False)
    assert not _disclosure_check(tmp_path, dataset, date(2024, 1, 5), date(2024, 1, 9))["ready"]


@pytest.mark.parametrize("dataset", ["news", "announcements"])
def test_complete_receipt_allows_days_with_no_disclosures_and_supersedes_partial(tmp_path, dataset):
    _rows(tmp_path, dataset)
    _receipt(tmp_path, dataset, "2024-01-05", "2024-01-09", complete=False, committed=False)
    _receipt(tmp_path, dataset, "2024-01-05", "2024-01-09")
    assert _disclosure_check(tmp_path, dataset, date(2024, 1, 5), date(2024, 1, 9))["ready"]


def test_later_receipts_do_not_relabel_legacy_history_as_failed_collection(tmp_path):
    _rows(tmp_path, "news")
    _receipt(tmp_path, "news", "2024-02-01", "2024-02-02")
    assert _disclosure_check(tmp_path, "news", date(2024, 1, 5), date(2024, 1, 9))["ready"]


def test_empty_completed_range_is_valid_without_fabricated_disclosure_rows(tmp_path):
    _receipt(tmp_path, "announcements", "2024-01-05", "2024-01-09")
    assert _disclosure_check(tmp_path, "announcements", date(2024, 1, 5), date(2024, 1, 9))["ready"]


@pytest.mark.parametrize("broken", [False, True])
def test_receipt_never_hides_missing_or_damaged_nonempty_canonical_data(tmp_path, broken):
    _receipt(tmp_path, "news", "2024-01-05", "2024-01-09")
    path = next((tmp_path / ".disclosure_coverage").glob("*.json"))
    receipt = json.loads(path.read_text(encoding="utf-8"))
    receipt["received_items"] = 5
    path.write_text(json.dumps(receipt), encoding="utf-8")
    if broken:
        (tmp_path / "news_cls.parquet").write_bytes(b"broken")
    assert not _disclosure_check(tmp_path, "news", date(2024, 1, 5), date(2024, 1, 9))["ready"]


def test_today_observation_does_not_certify_the_entire_day(tmp_path):
    _rows(tmp_path, "news")
    _receipt(tmp_path, "news", "2024-01-05", "2024-01-09")
    path = next((tmp_path / ".disclosure_coverage").glob("*.json"))
    receipt = json.loads(path.read_text(encoding="utf-8"))
    receipt["as_of"] = "2024-01-09T08:00:00+08:00"
    path.write_text(json.dumps(receipt), encoding="utf-8")
    result = _disclosure_check(tmp_path, "news", date(2024, 1, 5), date(2024, 1, 9))
    assert not result["ready"]
    assert result["missing_collection_dates"] == ["2024-01-09"]


@pytest.mark.parametrize("entry", [[], None, "broken", {"version": 1, "dataset": "news"}])
def test_malformed_collection_records_fail_closed_without_crashing_preflight(tmp_path, entry):
    from traderharness.data import catalog

    _rows(tmp_path, "news")
    folder = tmp_path / ".disclosure_coverage"
    folder.mkdir()
    (folder / "broken.json").write_text(json.dumps(entry), encoding="utf-8")
    assert not _disclosure_check(tmp_path, "news", date(2024, 1, 5), date(2024, 1, 9))["ready"]
    assert not catalog.check(tmp_path, ["news"], "2024-01-05", "2024-01-09")["checks"][0]["collection_complete"]
