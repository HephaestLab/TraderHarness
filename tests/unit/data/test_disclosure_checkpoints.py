from datetime import date, datetime, timedelta
from urllib.parse import parse_qs

import httpx
import pytest

from traderharness.data import update_providers as providers
from traderharness.data.live_minutes import MARKET_TIMEZONE

DAY = date(2026, 9, 24)


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path / "home"))


def mock_client(monkeypatch, respond):
    original = httpx.Client
    monkeypatch.setattr(providers.httpx, "Client", lambda **kw: original(transport=httpx.MockTransport(respond), **kw))


def announcement(number):
    return {
        "announcementId": str(number),
        "secCode": "000001",
        "announcementTitle": f"公告 {number}",
        "pageColumn": "SZZB",
        "announcementTime": int(datetime(2026, 9, 24, tzinfo=MARKET_TIMEZONE).timestamp() * 1000),
    }


def test_cninfo_page_budget_resume_preserves_raw_and_normalized_pages(tmp_path, monkeypatch):
    calls = []

    def respond(request):
        query = parse_qs(request.content.decode())
        page = int(query["pageNum"][0])
        market = query["column"][0]
        calls.append((market, page))
        if market != "szse":
            return httpx.Response(200, json={"totalAnnouncement": 0, "announcements": []})
        items = [announcement(n) for n in range((page - 1) * 30, min(page * 30, 65))]
        return httpx.Response(200, json={"totalAnnouncement": 65, "announcements": items})

    mock_client(monkeypatch, respond)
    provider = providers.CninfoAnnouncementsProvider(request_interval=0, max_pages=2)
    with pytest.raises(ValueError, match="分页预算"):
        provider.fetch(DAY, DAY, checkpoint_root=tmp_path, resume_key="job-a")
    assert calls == [("szse", 1), ("szse", 2)]
    assert len(list(tmp_path.rglob("*.raw.json"))) == 2
    assert len(list(tmp_path.rglob("*.parquet"))) == 2
    frame = provider.fetch(DAY, DAY, checkpoint_root=tmp_path, resume_key="job-a", max_pages=3)
    assert calls == [("szse", 1), ("szse", 2), ("szse", 3), ("sse", 1), ("bse", 1)]
    assert len(frame) == 65
    assert frame.attrs["collection_receipt"]["complete"] is True
    assert frame.attrs["collection_receipt"]["pages"] == 5
    # A deliberate fresh job refreshes even a formerly completed date.
    provider.fetch(DAY, DAY, checkpoint_root=tmp_path, resume_key="job-b", max_pages=5)
    assert calls[-5:] == [("szse", 1), ("szse", 2), ("szse", 3), ("sse", 1), ("bse", 1)]


@pytest.mark.parametrize("bad", ["missing_total", "repeated", "short", "changed_total"])
def test_cninfo_never_certifies_truncated_or_inconsistent_pages(tmp_path, monkeypatch, bad):
    def respond(request):
        page = int(parse_qs(request.content.decode())["pageNum"][0])
        if bad == "missing_total":
            return httpx.Response(200, json={"announcements": []})
        start = 0 if bad == "repeated" else (page - 1) * 30
        count = 0 if page == 2 and bad == "short" else 30
        total = 61 if page == 2 and bad == "changed_total" else 60
        return httpx.Response(
            200,
            json={"totalAnnouncement": total, "announcements": [announcement(n) for n in range(start, start + count)]},
        )

    mock_client(monkeypatch, respond)
    with pytest.raises(ValueError):
        providers.CninfoAnnouncementsProvider(request_interval=0).fetch(
            DAY, DAY, checkpoint_root=tmp_path, resume_key=bad
        )


def test_cninfo_explicit_zero_total_is_a_complete_empty_query(tmp_path, monkeypatch):
    mock_client(monkeypatch, lambda request: httpx.Response(200, json={"totalAnnouncement": 0, "announcements": []}))
    frame = providers.CninfoAnnouncementsProvider(request_interval=0).fetch(
        DAY, DAY, checkpoint_root=tmp_path, resume_key="zero"
    )
    assert frame.empty
    assert frame.attrs["collection_receipt"]["complete"] is True


def test_cninfo_100_page_boundary_never_requests_wrapped_page_101(tmp_path):
    from traderharness.data.disclosure_checkpoints import collect_cninfo

    calls=[]

    def fetch(scope,page):
        calls.append(page)
        offset=0 if page>100 else (page-1)*30
        return dict(totalAnnouncement=3585,announcements=[announcement(n) for n in range(offset,offset+30)])

    with pytest.raises(ValueError,match='100'):
        collect_cninfo(fetch,providers.CninfoAnnouncementsProvider._parse_items,DAY,DAY,root=tmp_path)
    assert calls==list(range(1,101))
    assert len(list(tmp_path.rglob('*.page.json')))==100


def test_cls_empty_history_is_incomplete_and_cursor_resume_is_automatic(tmp_path, monkeypatch):
    calls = []
    upper = int(datetime(2026, 9, 25, tzinfo=MARKET_TIMEZONE).timestamp())
    middle = upper - 3600
    lower_crossing = int(datetime(2026, 9, 23, 23, 59, tzinfo=MARKET_TIMEZONE).timestamp())

    def respond(request):
        cursor = int(request.url.params["last_time"])
        calls.append(cursor)
        items = [{"id": "first", "ctime": middle}] if cursor == upper else []
        if len(calls) > 2:
            items = [{"id": "before", "ctime": lower_crossing}]
        return httpx.Response(200, json={"data": {"roll_data": items}})

    mock_client(monkeypatch, respond)
    provider = providers.ClsNewsProvider(delay=0)
    with pytest.raises(ValueError, match="空页"):
        provider.fetch(DAY, DAY, checkpoint_root=tmp_path, resume_key="cls")
    frame = provider.fetch(DAY, DAY, checkpoint_root=tmp_path, resume_key="cls")
    assert calls == [upper, middle, middle]
    assert frame.id.tolist() == ["first"]
    assert frame.attrs["collection_receipt"]["complete"] is True


def test_disclosure_receipt_only_counts_committed_exact_calendar_scope(tmp_path):
    from traderharness.data.disclosure_checkpoints import commit_disclosure_receipt, read_disclosure_coverage

    receipt = {
        "version": 1,
        "dataset": "news",
        "source": "cls",
        "source_scope": "source_wide",
        "start_date": str(DAY),
        "end_date": str(DAY),
        "complete": True,
        "as_of": "2026-09-29T12:00:00+08:00",
    }
    assert not read_disclosure_coverage(tmp_path, "news", DAY, DAY)["collection_complete"]
    commit_disclosure_receipt(tmp_path, "job", receipt)
    result = read_disclosure_coverage(tmp_path, "news", DAY, DAY + timedelta(days=1))
    assert result["missing_collection_dates"] == ["2026-09-25"]
    assert read_disclosure_coverage(tmp_path, "news", DAY, DAY)["collection_complete"]


def test_manager_requires_complete_receipt_from_real_disclosure_provider(tmp_path):
    import pandas as pd

    from traderharness.data.management import DataManagement

    class BrokenProvider:
        requires_collection_receipt = True

        def fetch(self, start, end, **kwargs):
            return pd.DataFrame([{"id": 1, "display_time": str(DAY), "content": "partial"}])

    manager = DataManagement(tmp_path, launch=False)
    job = manager.create(["news"], str(DAY), str(DAY))
    manager.run(job["id"], providers={"news": BrokenProvider()})
    assert manager.get(job["id"])["status"] == "failed"
    assert not (tmp_path / "news_cls.parquet").exists()


def test_manager_retry_automatically_resumes_and_commits_empty_disclosure_query(tmp_path, monkeypatch):
    from traderharness.data.disclosure_checkpoints import read_disclosure_coverage
    from traderharness.data.management import DataManagement

    calls = []

    def respond(request):
        day = parse_qs(request.content.decode())["seDate"][0]
        calls.append(day)
        return httpx.Response(200, json={"totalAnnouncement": 0, "announcements": []})

    mock_client(monkeypatch, respond)
    provider = providers.CninfoAnnouncementsProvider(request_interval=0, max_pages=3)
    manager = DataManagement(tmp_path, launch=False)
    job = manager.create(["announcements"], str(DAY), str(DAY + timedelta(days=1)))
    manager.run(job["id"], providers={"announcements": provider})
    assert manager.get(job["id"])["status"] == "failed"
    assert not read_disclosure_coverage(tmp_path, "announcements", DAY, DAY)["collection_complete"]
    retry = manager.retry(job["id"])
    manager.run(retry["id"], providers={"announcements": provider})
    assert manager.get(retry["id"])["status"] == "completed", manager.get(retry["id"])
    assert calls == ["2026-09-24~2026-09-24"] * 3 + ["2026-09-25~2026-09-25"] * 3
    assert read_disclosure_coverage(tmp_path, "announcements", DAY, DAY + timedelta(days=1))["collection_complete"]


def test_tampered_raw_page_is_refetched_and_cancelled_collection_never_commits(tmp_path, monkeypatch):
    from traderharness.data.errors import CancelledError

    calls = []

    def respond(request):
        calls.append(1)
        return httpx.Response(200, json={"totalAnnouncement": 0, "announcements": []})

    mock_client(monkeypatch, respond)
    provider = providers.CninfoAnnouncementsProvider(request_interval=0)
    provider.fetch(DAY, DAY, checkpoint_root=tmp_path, resume_key="tamper")
    next(tmp_path.rglob("*.raw.json")).write_text("{}", encoding="utf-8")
    provider.fetch(DAY, DAY, checkpoint_root=tmp_path, resume_key="tamper")
    assert len(calls) == 4

    def cancelled():
        raise CancelledError()

    with pytest.raises(CancelledError):
        provider.fetch(DAY, DAY, checkpoint_root=tmp_path, resume_key="cancel", checkpoint=cancelled)
    assert len(calls) == 4


def test_cls_stalled_cursor_does_not_publish_partial_receipt(tmp_path, monkeypatch):
    upper = int(datetime(2026, 9, 25, tzinfo=MARKET_TIMEZONE).timestamp())
    mock_client(
        monkeypatch,
        lambda request: httpx.Response(200, json={"data": {"roll_data": [{"id": "stalled", "ctime": upper}]}}),
    )
    with pytest.raises(ValueError, match="游标"):
        providers.ClsNewsProvider(delay=0).fetch(DAY, DAY, checkpoint_root=tmp_path, resume_key="stalled")
    assert not list(tmp_path.rglob("*.page.json"))


def test_cninfo_publication_timestamp_is_shanghai_independent_of_machine_timezone(monkeypatch):
    from tests.unit.data.test_cls_news_deadline import UtcMachineDateTime

    monkeypatch.setattr(providers, "datetime", UtcMachineDateTime)
    assert providers.parse_cninfo_announcement(announcement(1))["announcement_time"] == datetime(2026, 9, 24)
