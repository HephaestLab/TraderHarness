from datetime import date, datetime

import httpx
import pandas as pd
import pytest

from traderharness.data import business_collector
from traderharness.data.business_segments import SOURCE_COLUMNS
from traderharness.data.live_minutes import MARKET_TIMEZONE


def payload(code="600001"):
    return {"zygcfx": [dict(SECURITY_CODE=code, REPORT_DATE="2026-06-30", MAINOP_TYPE="2",
                            ITEM_NAME="product", MAIN_BUSINESS_INCOME=100, MBI_RATIO=1)]}


def test_business_transport_uses_shared_budget_and_retains_raw(monkeypatch, tmp_path):
    from traderharness.data.governance import ProviderBudget

    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path))
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=payload(), request=request))
    with httpx.Client(transport=transport) as client:
        frame = business_collector.fetch_one_stock("600001", client=client)
    assert ProviderBudget("eastmoney").snapshot()["used"] == 1
    assert frame.attrs["raw_payload"] == payload()
    assert frame.attrs["source_url"].endswith("/BusinessAnalysis/PageAjax")


def test_business_retry_reuses_success_with_original_observation_and_commits_each_stock(tmp_path):
    calls, committed = [], []
    fail = {"600002"}
    now = [datetime(2026, 11, 3, 10, tzinfo=MARKET_TIMEZONE)]

    def fetch(code):
        calls.append(code)
        if code in fail:
            raise ValueError("unavailable")
        frame = pd.DataFrame(payload(code)["zygcfx"]).rename(columns=SOURCE_COLUMNS)
        frame.attrs["raw_payload"] = payload(code)
        return frame

    provider = business_collector.BusinessSnapshotProvider(fetcher=fetch, clock=lambda: now[0])
    args = (["600001", "600002"], date(2026, 10, 1), date(2026, 11, 2))
    first = provider.fetch(*args, checkpoint_root=tmp_path, resume_key="job-a",
                           on_batch=lambda frame, codes: committed.extend(codes))
    assert first.attrs["query_receipt"]["complete"] is False
    assert committed == ["600001"]
    assert first.pub_date.tolist() == ["2026-11-04"]
    fail.clear()
    now[0] = datetime(2026, 11, 4, 10, tzinfo=MARKET_TIMEZONE)
    second = provider.fetch(*args, checkpoint_root=tmp_path, resume_key="job-a")
    assert calls == ["600001", "600002", "600002"]
    assert second.pub_date.tolist() == ["2026-11-04", "2026-11-05"]
    assert second.attrs["query_receipt"]["complete"] is True
    assert second.attrs["query_receipt"]["reused_units"] == 1
    provider.fetch(*args, checkpoint_root=tmp_path, resume_key="job-b")
    assert calls[-2:] == ["600001", "600002"]


def test_business_corrupt_raw_checkpoint_is_refetched(tmp_path):
    calls = []

    def fetch(code):
        calls.append(code)
        return pd.DataFrame(payload(code)["zygcfx"]).rename(columns=SOURCE_COLUMNS)

    provider = business_collector.BusinessSnapshotProvider(fetcher=fetch)
    args = (["600001"], date(2026, 10, 1), date(2026, 11, 2))
    provider.fetch(*args, checkpoint_root=tmp_path, resume_key="job")
    raw = next(tmp_path.rglob("*.raw.json"))
    raw.write_text("{}", encoding="utf-8")
    result = provider.fetch(*args, checkpoint_root=tmp_path, resume_key="job")
    assert calls == ["600001", "600001"]
    assert len(result) == 1


def test_business_cooldown_does_not_loop_over_remaining_stocks(tmp_path):
    from traderharness.data.network import ProviderCircuitOpenError

    calls = []

    def fetch(code):
        calls.append(code)
        raise ProviderCircuitOpenError("cooldown")

    provider = business_collector.BusinessSnapshotProvider(fetcher=fetch)
    with pytest.raises(ProviderCircuitOpenError):
        provider.fetch(["600001", "600002"], date(2026, 10, 1), date(2026, 11, 2),
                       checkpoint_root=tmp_path, resume_key="job")
    assert calls == ["600001"]


def test_business_rejected_response_retains_raw_evidence(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path))
    wrong = payload("600002")
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=wrong, request=request))
    with httpx.Client(transport=transport) as client:
        provider = business_collector.BusinessSnapshotProvider(
            fetcher=lambda code: business_collector.fetch_one_stock(code, client=client))
        result = provider.fetch(["600001"], date(2026, 10, 1), date(2026, 11, 2),
                                checkpoint_root=tmp_path, resume_key="job")
    assert result.empty
    rejected = result.attrs["query_receipt"]["rejected_records"][0]
    assert len(rejected["raw_sha256"]) == 64
    assert list(tmp_path.rglob("rejected/*.raw.json"))
