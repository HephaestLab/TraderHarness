import copy
import hashlib
import json
from datetime import date, datetime
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import pandas as pd
import pytest

from traderharness.data import update_providers as providers
from traderharness.data.disclosure_checkpoints import (
    DisclosureJournal,
    commit_disclosure_receipt,
    read_disclosure_coverage,
)
from traderharness.data.live_minutes import MARKET_TIMEZONE

DAY = date(2026, 9, 30)


def test_changed_snapshot_error_identifies_partition_totals_and_refresh_action():
    from traderharness.data.cninfo_partitions import _check_page

    with pytest.raises(ValueError) as failure:
        _check_page({'totalAnnouncement': 595}, date(2026, 10, 15), 'szse', 3, 603, set(), set())
    message = str(failure.value)
    for detail in ['2026-10-15', 'szse', 'page=3', 'expected=603', 'actual=595', '新任务刷新该分区']:
        assert detail in message
SCOPE = "ashare_sh_sz_bj"
CONTRACT = "cninfo-ashare-markets-v1"
MARKETS = {"szse": ("sz", "000001", "SZZB"), "sse": ("sh", "600001", "SHZB"), "bse": ("bj", "920001", "BJS")}


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path / "home"))


def item(market, number):
    return dict(secCode=MARKETS[market][1], announcementId=f"{market}-{number}",
                announcementTitle=f"公告{number}", pageColumn=MARKETS[market][2],
                adjunctUrl=f"finalpage/2026-09-30/{market}-{number}.PDF",
                announcementTime=int(datetime(2026, 9, 30, 18, tzinfo=MARKET_TIMEZONE).timestamp() * 1000))


def mock_provider(monkeypatch, totals=None, mutate=None, max_pages=5000):
    totals = totals or {"szse": 31, "sse": 0, "bse": 1}
    calls = []

    def respond(request):
        query = parse_qs(request.content.decode())
        market = query.get("column", ["all"])[0]
        page = int(query["pageNum"][0])
        calls.append((market, page))
        if market == "all":
            return httpx.Response(200, json=dict(totalAnnouncement=9999, announcements=[]))
        assert query["plate"] == [MARKETS[market][0]]
        total = totals[market]
        payload = dict(totalAnnouncement=total, totalpages=total // 30,
                       announcements=[item(market, n) for n in range((page - 1) * 30, min(page * 30, total))])
        if mutate:
            mutate(market, page, payload)
        return httpx.Response(200, json=payload)

    original = httpx.Client
    monkeypatch.setattr(providers.httpx, "Client", lambda **kwargs: original(
        transport=httpx.MockTransport(respond), **kwargs))
    return providers.CninfoAnnouncementsProvider(request_interval=0, max_pages=max_pages), calls


def test_three_market_scope_uses_ceil_total_and_successfully_observes_zero_partition(tmp_path, monkeypatch):
    provider, calls = mock_provider(monkeypatch)
    frame = provider.fetch(DAY, DAY, checkpoint_root=tmp_path, resume_key="new-scope")
    assert calls == [("szse", 1), ("szse", 2), ("sse", 1), ("bse", 1)]
    receipt = frame.attrs["collection_receipt"]
    assert len(frame) == 32 and receipt["complete"] is True
    assert receipt["source_scope"] == SCOPE and receipt["partition_contract"] == CONTRACT
    assert len(receipt["partitions"]) == 3 and receipt["raw_received_items"] == 32
    from traderharness.data.announcement_writer import AnnouncementsWriter
    AnnouncementsWriter(tmp_path / "announcements.parquet").merge(frame)
    commit_disclosure_receipt(tmp_path, "complete", receipt)
    coverage = read_disclosure_coverage(tmp_path, "announcements", DAY, DAY)
    assert coverage["collection_complete"] and coverage["source_scope"] == SCOPE


def test_all_zero_requires_three_real_successful_queries(tmp_path, monkeypatch):
    provider, calls = mock_provider(monkeypatch, {market: 0 for market in MARKETS})
    frame = provider.fetch(DAY, DAY, checkpoint_root=tmp_path, resume_key="zero")
    assert frame.empty and calls == [(market, 1) for market in MARKETS]
    assert len(frame.attrs["collection_receipt"]["partitions"]) == 3


@pytest.mark.parametrize("bad", ["market", "code_market", "unknown_board", "date", "identity",
                                 "duplicate", "total", "short"])
def test_bad_partition_stays_partial_with_rejected_raw_retained(tmp_path, monkeypatch, bad):
    def mutate(market, page, payload):
        if market != "szse":
            return
        if page == 1 and bad in {"market", "code_market", "unknown_board", "date", "identity"}:
            row = payload["announcements"][0]
            if bad in {"market", "unknown_board"}:
                row["pageColumn"] = "SHZB" if bad == "market" else "UNVERIFIED"
            if bad == "date":
                row["announcementTime"] += 86400000
            if bad == "identity":
                row["announcementId"] = ""
            if bad == "code_market":
                row["secCode"] = "600519"
        if page == 2:
            if bad == "duplicate":
                payload["announcements"] = [item(market, 0)]
            if bad == "total":
                payload["totalAnnouncement"] = 32
            if bad == "short":
                payload["announcements"] = []

    provider, _ = mock_provider(monkeypatch, mutate=mutate)
    with pytest.raises(ValueError):
        provider.fetch(DAY, DAY, checkpoint_root=tmp_path, resume_key=bad)
    receipts = [json.loads(path.read_text(encoding="utf-8")) for path in tmp_path.rglob("collection.json")]
    assert receipts and not any(row["complete"] for row in receipts)
    assert list(tmp_path.rglob("*.raw.json")) and not list(tmp_path.glob(".disclosure_coverage/*.json"))


def test_new_namespace_never_reuses_legacy_source_wide_pages_and_resumes_new_pages(tmp_path, monkeypatch):
    old = DisclosureJournal("announcements", "cninfo", DAY, DAY, root=tmp_path, resume_key="same")
    old.page([str(DAY), 1], lambda: dict(totalAnnouncement=0, announcements=[]), lambda value: pd.DataFrame())
    provider, calls = mock_provider(monkeypatch, max_pages=2)
    with pytest.raises(ValueError, match="分页预算"):
        provider.fetch(DAY, DAY, checkpoint_root=tmp_path, resume_key="same")
    first_calls = list(calls)
    frame = provider.fetch(DAY, DAY, checkpoint_root=tmp_path, resume_key="same")
    assert calls == first_calls + [("sse", 1), ("bse", 1)]
    assert frame.attrs["collection_receipt"]["checkpoint_path"] != str(old.folder)
    assert json.loads((old.folder / "collection.json").read_text())["source_scope"] == "source_wide"


def test_complete_scope_is_not_trusted_without_every_actual_partition_page(tmp_path, monkeypatch):
    provider, _ = mock_provider(monkeypatch)
    receipt = provider.fetch(DAY, DAY, checkpoint_root=tmp_path).attrs["collection_receipt"]
    missing = copy.deepcopy(receipt)
    missing["partitions"].pop()
    with pytest.raises(ValueError):
        commit_disclosure_receipt(tmp_path, "missing-market", missing)
    raw = next(Path(receipt["checkpoint_path"]).glob("*.raw.json"))
    raw.write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError):
        commit_disclosure_receipt(tmp_path, "tampered-raw", receipt)


@pytest.mark.parametrize("observed", ["2026-09-30T23:00:00+08:00", "2026-09-29T17:00:00Z"])
def test_current_day_observation_does_not_certify_closed_day_until_fresh_observation(tmp_path, monkeypatch, observed):
    provider, _ = mock_provider(monkeypatch, {market: 0 for market in MARKETS})
    frame = provider.fetch(DAY, DAY, checkpoint_root=tmp_path)
    receipt = frame.attrs["collection_receipt"]
    folder = Path(receipt["checkpoint_path"])
    receipt["coverage_observed_at"] = observed.replace("Z", "+00:00")
    for partition in receipt["partitions"]:
        for proof in partition["page_manifests"]:
            path = folder / proof["name"]
            value = json.loads(path.read_text(encoding="utf-8"))
            value["fetched_at"] = observed
            path.write_text(json.dumps(value, sort_keys=True), encoding="utf-8")
            proof["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    (folder / "collection.json").write_text(json.dumps(receipt), encoding="utf-8")
    commit_disclosure_receipt(tmp_path, "today-snapshot", receipt)
    assert read_disclosure_coverage(tmp_path, "announcements", DAY, DAY)["missing_collection_dates"] == [str(DAY)]


def test_management_accepts_only_validated_ashare_scope_and_publishes_canonical_coverage(tmp_path, monkeypatch):
    from traderharness.data.management import DataManagement

    provider, _ = mock_provider(monkeypatch)
    manager = DataManagement(tmp_path, launch=False)
    job = manager.create(["announcements"], str(DAY), str(DAY))
    manager.run(job["id"], providers={"announcements": provider})
    result = manager.get(job["id"])
    assert result["status"] == "completed", result
    assert (tmp_path / "announcements.parquet").is_file()
    assert read_disclosure_coverage(tmp_path, "announcements", DAY, DAY)["collection_complete"]


def test_individual_partition_over_100_pages_stops_without_requesting_wrap(tmp_path, monkeypatch):
    provider, calls = mock_provider(monkeypatch, {"szse": 3001, "sse": 0, "bse": 0})
    with pytest.raises(ValueError, match="100"):
        provider.fetch(DAY, DAY, checkpoint_root=tmp_path)
    assert calls == [("szse", 1)]
    assert len(list(tmp_path.rglob("*.page.json"))) == 1


def test_new_scope_cannot_be_claimed_for_news(tmp_path, monkeypatch):
    provider, _ = mock_provider(monkeypatch)
    receipt = provider.fetch(DAY, DAY, checkpoint_root=tmp_path).attrs["collection_receipt"]
    receipt["dataset"] = "news"
    with pytest.raises(ValueError):
        commit_disclosure_receipt(tmp_path, "not-news", receipt)


@pytest.mark.parametrize("requested, observed", [("2022-01-04", "2026-10-15T12:00:00+08:00"),
                                                 ("2026-09-30", "2026-09-30T23:00:00+08:00")])
def test_unrelated_or_still_open_receipt_does_not_scan_all_raw_pages(tmp_path, monkeypatch, requested, observed):
    from traderharness.data import disclosure_checkpoints as module

    directory = tmp_path / ".disclosure_coverage"
    directory.mkdir()
    (directory / "irrelevant.json").write_text(json.dumps(dict(
        version=1, dataset="announcements", source="cninfo", complete=True, committed=True, source_scope=SCOPE,
        start_date="2026-09-30", end_date="2026-09-30", as_of=observed,
        observation_contract="disclosure-page-observation-v1", coverage_observed_at=observed)), encoding="utf-8")
    calls = []
    monkeypatch.setattr(module, "complete_disclosure_scope", lambda *args: calls.append(1) or True)
    result = module.read_disclosure_coverage(tmp_path, "announcements", requested, requested)
    assert result["collection_complete"] is False and calls == []


def test_publishing_complete_rejects_canonical_writer_that_dropped_a_distinct_pdf(tmp_path, monkeypatch):
    from traderharness.data.writers import TableWriter

    def same_title(market, page, payload):
        for record in payload["announcements"]:
            record["announcementTitle"] = "同题同时间但不同PDF"

    provider, _ = mock_provider(monkeypatch, {"szse": 2, "sse": 0, "bse": 0}, mutate=same_title)
    frame = provider.fetch(DAY, DAY, checkpoint_root=tmp_path)
    legacy = TableWriter(tmp_path / "announcements.parquet", ["stock_code", "title", "announcement_time"])
    assert legacy.merge(frame).rows_added == 1
    with pytest.raises(ValueError, match="落库|身份"):
        commit_disclosure_receipt(tmp_path, "must-not-publish", frame.attrs["collection_receipt"])
    assert not read_disclosure_coverage(tmp_path, "announcements", DAY, DAY)["collection_complete"]
