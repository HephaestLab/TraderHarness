"""Publisher document IDs survive ingestion and protect archived observations."""

from datetime import date

import httpx
import pandas as pd
import pytest

from traderharness.data.announcement_writer import AnnouncementsWriter, announcement_identity
from traderharness.data.eastmoney_disclosures import EastmoneyAnnouncementsProvider


def test_eastmoney_provider_supplies_writer_document_identity(tmp_path, monkeypatch):
    from traderharness.data import eastmoney_disclosures as module

    item = dict(
        art_code="AN202609240001", notice_date="2026-09-24",
        display_time="2026-09-24 18:31:23:000", eiTime="2026-09-24 18:31:55:000",
        title="original", codes=[dict(stock_code="000001", short_name="stock")], columns=[],
    )
    monkeypatch.setattr(module, "resilient_request", lambda *a, **kw: httpx.Response(
        200, json={"data": {"total_hits": 1, "list": [item]}},
    ))
    frame = EastmoneyAnnouncementsProvider(interval=0).fetch(
        date(2026, 9, 24), date(2026, 9, 24), checkpoint_root=tmp_path,
    )
    assert frame.iloc[0]["announcement_source"] == "eastmoney"
    assert frame.iloc[0]["announcement_id"] == item["art_code"]
    assert announcement_identity(frame.iloc[0]) == ("000001", "id:eastmoney:" + item["art_code"])


@pytest.mark.parametrize("change", [
    {"title": "revised"}, {"announcement_time": pd.Timestamp("2026-09-24 19:00")},
])
def test_legacy_eastmoney_id_detects_conflicting_observation_without_append(tmp_path, change):
    path = tmp_path / "announcements.parquet"
    legacy = dict(
        stock_code="000001", title="original", announcement_time=pd.Timestamp("2026-09-24 18:31"),
        source="eastmoney", source_id="AN202609240001", pdf_url="",
    )
    pd.DataFrame([legacy]).to_parquet(path, index=False)
    original = path.read_bytes()
    incoming = dict(legacy, announcement_source="eastmoney", announcement_id=legacy["source_id"], **change)
    writer = AnnouncementsWriter(path)

    with pytest.raises(ValueError, match="身份冲突"):
        writer.merge(pd.DataFrame([incoming]))

    assert path.read_bytes() == original
    assert writer.last_report["identity_conflicts"] == 1
    assert len(list((tmp_path / ".announcement_identity_conflicts").rglob("incoming.parquet"))) == 1


def test_unchanged_legacy_eastmoney_announcement_is_not_appended(tmp_path):
    path = tmp_path / "announcements.parquet"
    legacy = dict(stock_code="000001", title="original", source="eastmoney", source_id="AN123", pdf_url="")
    pd.DataFrame([legacy]).to_parquet(path, index=False)
    incoming = dict(legacy, announcement_source="eastmoney", announcement_id="AN123")

    result = AnnouncementsWriter(path).merge(pd.DataFrame([incoming]))

    assert result.rows_added == 0
    assert len(pd.read_parquet(path)) == 1


def test_unrecognized_source_alias_is_not_promoted_to_document_identity():
    assert announcement_identity(dict(stock_code="000001", source="unknown", source_id="AN123", pdf_url="")) is None
