from datetime import date

import httpx
import pandas as pd
import pytest


def item(identifier, display="2026-09-24 18:31:23:189", observed="2026-09-24 18:31:55:000"):
    return dict(
        art_code=identifier,
        notice_date="2026-09-25 00:00:00",
        display_time=display,
        eiTime=observed,
        title="真实公告",
        codes=[dict(stock_code="000001", short_name="平安银行", ann_type="A")],
        columns=[dict(column_name="财务报告")],
    )


def test_eastmoney_preserves_publication_times_and_filters_actual_availability(tmp_path, monkeypatch):
    from traderharness.data import eastmoney_disclosures as module
    from traderharness.data.eastmoney_disclosures import EastmoneyAnnouncementsProvider

    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path / "home"))
    calls = []

    def response(client, method, url, **kwargs):
        calls.append(kwargs["params"])
        return httpx.Response(
            200,
            json={
                "data": {
                    "total_hits": 3,
                    "list": [
                        item("1"),
                        item("2", observed="2026-09-25 00:01:00:000"),
                        item("3", display="2026-09-23 12:00:00:000", observed="2026-09-23 12:01:00:000"),
                    ],
                }
            },
        )

    monkeypatch.setattr(module, "resilient_request", response)
    frame = EastmoneyAnnouncementsProvider(interval=0).fetch(
        date(2026, 9, 24), date(2026, 9, 24), checkpoint_root=tmp_path, resume_key="em"
    )
    assert len(frame) == 1
    assert frame.iloc[0].announcement_time == pd.Timestamp("2026-09-24 18:31:55")
    assert frame.iloc[0].display_time == pd.Timestamp("2026-09-24 18:31:23.189")
    assert frame.iloc[0].notice_date == pd.Timestamp("2026-09-25")
    assert calls[0]["begin_time"] < "2026-09-24" < calls[0]["end_time"]
    assert frame.attrs["collection_receipt"]["source_scope"] == "nominal_date_window"


def test_eastmoney_date_only_notice_cannot_be_backfilled(tmp_path, monkeypatch):
    from traderharness.data import eastmoney_disclosures as module
    from traderharness.data.eastmoney_disclosures import EastmoneyAnnouncementsProvider

    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(
        module,
        "resilient_request",
        lambda *a, **kw: httpx.Response(
            200, json={"data": {"total_hits": 1, "list": [item("1", display="", observed="")]}}
        ),
    )
    with pytest.raises(ValueError, match="公开时间"):
        EastmoneyAnnouncementsProvider(interval=0).fetch(
            date(2026, 9, 24), date(2026, 9, 24), checkpoint_root=tmp_path, resume_key="bad"
        )


def test_transport_and_content_failure_trigger_independent_disclosure_fallback():
    from traderharness.data.eastmoney_disclosures import CascadingAnnouncementsProvider

    class Primary:
        error = httpx.ConnectError("primary offline")

        def fetch(self, *args, **kwargs):
            raise self.error

    class Backup:
        calls = 0

        def fetch(self, *args, **kwargs):
            self.calls += 1
            return pd.DataFrame()

    primary, backup = Primary(), Backup()
    provider = CascadingAnnouncementsProvider(primary, backup)
    provider.fetch(date(2026, 9, 24), date(2026, 9, 24))
    assert backup.calls == 1
    primary.error = ValueError("total changed")
    provider.fetch(date(2026, 9, 24), date(2026, 9, 24))
    assert backup.calls == 2


def test_content_fallback_retains_original_error_and_cannot_certify_source_wide_coverage(tmp_path):
    from traderharness.data.eastmoney_disclosures import CascadingAnnouncementsProvider
    from traderharness.data.management import DataManagement

    class Primary:
        def fetch(self, *args, **kwargs):
            raise ValueError("巨潮分页包含重复公告")

    class Backup:
        def fetch(self, start, end, **kwargs):
            frame = pd.DataFrame([dict(stock_code="000001", title="真实备用公告",
                                       announcement_time=pd.Timestamp("2026-09-24 18:31"))])
            frame.attrs["collection_receipt"] = dict(
                version=1, dataset="announcements", source="eastmoney", source_scope="nominal_date_window",
                start_date=str(start), end_date=str(end), complete=True, pages=1,
                limitation="名义公告日期扩展查询，实际公开时间区间尚未穷尽。")
            return frame

    manager = DataManagement(tmp_path, launch=False)
    job = manager.create(["announcements"], "2026-09-24", "2026-09-24")
    manager.run(job["id"], providers={"announcements": CascadingAnnouncementsProvider(Primary(), Backup())})
    saved = manager.get(job["id"])
    result = saved["results"]["announcements"]
    assert saved["status"] == "partial"
    assert result["status"] == "incomplete"
    assert result["collection_receipt"]["primary_error"] == {
        "source": "cninfo", "type": "ValueError", "message": "巨潮分页包含重复公告"}
    assert result["check"]["collection_complete"] is False
    assert not result["check"]["ready"]
    assert len(pd.read_parquet(tmp_path / "announcements.parquet")) == 1


def test_fallback_failure_keeps_original_content_error_as_cause():
    from traderharness.data.eastmoney_disclosures import CascadingAnnouncementsProvider

    original = ValueError("CNINFO duplicated identifiers")

    class Primary:
        def fetch(self, *args, **kwargs):
            raise original

    class Backup:
        def fetch(self, *args, **kwargs):
            raise httpx.ConnectError("independent source offline")

    with pytest.raises(httpx.ConnectError) as caught:
        CascadingAnnouncementsProvider(Primary(), Backup()).fetch(date(2026, 9, 24), date(2026, 9, 24))
    assert caught.value.__cause__ is original
