import base64
import hashlib
import json
from datetime import date
from pathlib import Path

import httpx
import pandas as pd
import pytest

from traderharness.data.governance import ProviderCooldownError
from traderharness.data.minute_pipeline import MinutePipeline, production_minute_sources
from traderharness.data.minute_quality import validate_minute_shard
from traderharness.data.zzshare_minute import ZzshareMinuteSource

DAY = date(2026, 9, 8)


def records(day=DAY, code="600036.SH"):
    times = list(pd.date_range(f"{day} 09:35", periods=24, freq="5min")) + list(
        pd.date_range(f"{day} 13:05", periods=24, freq="5min")
    )
    return [
        dict(
            code=code,
            trade_time=t.strftime("%Y%m%d%H%M"),
            open=10.0,
            high=10.0,
            low=10.0,
            close=10.0,
            vol=100,
            amount=1000.0,
        )
        for t in times
    ]


def response(rows, **extra):
    return dict(code=200, data=dict(list=rows, **extra))


def make_source(tmp_path, monkeypatch, payloads):
    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path / "limits"))
    requests = []

    def handler(request):
        requests.append(request)
        assert request.headers["sdk-key"] == "anonymous"
        assert request.url.params["candle_mode"] == "0"
        value = payloads[len(requests) - 1]
        return value if isinstance(value, httpx.Response) else httpx.Response(200, json=value)

    source = ZzshareMinuteSource(tmp_path, client=httpx.Client(transport=httpx.MockTransport(handler)))
    source.budget.interval = 0
    return source, requests


def anchors(*days):
    return pd.DataFrame(
        [
            dict(stock_code="600036", date=day, open=10.0, high=10.0, low=10.0, close=10.0, volume=4800, amount=48000.0)
            for day in days
        ]
    )


def test_documented_shares_amount_right_end_and_raw_sha_cache(tmp_path, monkeypatch):
    source, requests = make_source(tmp_path, monkeypatch, [response(records())])
    frame = source.fetch(["600036"], DAY, DAY)
    clean, quality = validate_minute_shard(frame, anchors(DAY), "600036", DAY, DAY, source=source.quality_source)
    assert len(clean) == 48 and quality["source"] == "zzshare"
    assert frame.volume.sum() == 4800 and frame.amount.sum() == 48000
    assert frame.datetime.min() == pd.Timestamp("2026-09-08 09:35")
    assert frame.attrs["interval_contract"] == "zzshare_native_5m_right_end_v1"
    assert frame.attrs["raw_response"][0]["upstream_providers"] == "undisclosed"
    assert requests[0].url.params["start_time"] == "20260908 09:30:00"
    assert requests[0].url.params["end_time"] == "20260908 15:00:00"
    assert requests[0].url.params["count"] == "500"
    assert len(source.fetch(["600036"], DAY, DAY)) == 48 and len(requests) == 1
    assert source.metrics["cached_requests"] == 1
    proof = frame.attrs["raw_response"][0]
    raw_record = json.loads(Path(proof["record"]).read_text(encoding="utf-8"))
    original = base64.b64decode(raw_record["raw_base64"])
    assert hashlib.sha256(original).hexdigest() == raw_record["raw_sha256"] == proof["raw_sha256"]
    assert len(json.loads(original)["data"]["list"]) == 48


@pytest.mark.parametrize(
    "problem", ["code", "date", "clock", "duplicate", "adjusted", "missing_amount", "business", "nan"]
)
def test_bad_source_contract_is_rejected_without_normal_cache(tmp_path, monkeypatch, problem):
    rows = records()
    extra = {}
    if problem == "code":
        rows[0]["code"] = "000001.SZ"
    elif problem == "date":
        rows[0]["trade_time"] = "202609070935"
    elif problem == "clock":
        rows[0]["trade_time"] = "202609080930"
    elif problem == "duplicate":
        rows.append(rows[0].copy())
    elif problem == "adjusted":
        extra["candle_mode"] = 1
    elif problem == "missing_amount":
        del rows[0]["amount"]
    elif problem == "nan":
        rows[0]["vol"] = None
    value = response(rows, **extra)
    if problem == "business":
        value["code"] = 500
    source, requests = make_source(tmp_path, monkeypatch, [value])
    with pytest.raises((ValueError, ConnectionError)):
        source.fetch(["600036"], DAY, DAY)
    assert len(requests) == 1 and not list(source.cache.glob("*.json"))
    assert list((source.cache / "raw").glob("*.json"))


def test_truncated_range_keeps_missing_day_and_complete_day_can_be_validated(tmp_path, monkeypatch):
    source, _ = make_source(tmp_path, monkeypatch, [response(records())])
    tomorrow = date(2026, 9, 9)
    frame = source.fetch(["600036"], DAY, tomorrow)
    assert frame.attrs["coverage"]["missing_dates"] == [str(tomorrow)]
    assert not frame.attrs["coverage"]["collection_complete"]
    with pytest.raises(ValueError, match="缺少"):
        validate_minute_shard(frame, anchors(DAY, tomorrow), "600036", DAY, tomorrow, source="zzshare")
    assert len(validate_minute_shard(frame, anchors(DAY), "600036", DAY, DAY, source="zzshare")[0]) == 48


def test_tampered_original_raw_is_retrieved_again_not_accepted(tmp_path, monkeypatch):
    source, requests = make_source(tmp_path, monkeypatch, [response(records()), response(records())])
    frame = source.fetch(["600036"], DAY, DAY)
    path = frame.attrs["raw_response"][0]["record"]
    value = json.loads(open(path, encoding="utf-8").read())
    value["raw_base64"] = base64.b64encode(b"{}").decode()
    open(path, "w", encoding="utf-8").write(json.dumps(value))
    assert len(source.fetch(["600036"], DAY, DAY)) == 48 and len(requests) == 2


@pytest.mark.parametrize("status", [401, 403, 429])
def test_denial_has_one_attempt_and_persists_shared_supplier_budget(tmp_path, monkeypatch, status):
    source, requests = make_source(
        tmp_path, monkeypatch, [httpx.Response(status, headers={"Retry-After": "60"}, json={"error": "denied"})]
    )
    with pytest.raises(ProviderCooldownError):
        source.fetch(["600036"], DAY, DAY)
    other, other_requests = make_source(tmp_path, monkeypatch, [])
    with pytest.raises(ProviderCooldownError):
        other.fetch(["600036"], DAY, DAY)
    assert len(requests) == 1 and not other_requests
    if status == 429:
        from traderharness.data.zzshare_source import ZzshareDailySource

        daily = ZzshareDailySource(tmp_path)
        with pytest.raises(ProviderCooldownError):
            daily.fetch_day(DAY)


def test_factory_is_whole_day_fallback_after_primary(tmp_path):
    sources = production_minute_sources(tmp_path)
    assert list(sources)[:2] == ["新浪", "自在量化分钟"]
    assert isinstance(sources["自在量化分钟"], ZzshareMinuteSource)
    assert not sources["自在量化分钟"].canonical_primary


def test_pipeline_reuses_canonical_instead_of_replacing_it_with_other_source(tmp_path, monkeypatch):
    source, requests = make_source(tmp_path, monkeypatch, [])
    frame = pd.DataFrame(records()).rename(columns={"trade_time": "datetime", "vol": "volume"})
    frame["datetime"] = pd.to_datetime(frame.datetime, format="%Y%m%d%H%M")
    frame["stock_code"] = "600036"
    clean, _ = validate_minute_shard(frame, anchors(DAY), "600036", DAY, DAY, source="sina")
    folder = tmp_path / "5min_clean/year=2026"
    folder.mkdir(parents=True)
    clean.drop(columns="year").to_parquet(folder / "original.parquet", index=False)
    pipeline = MinutePipeline(tmp_path, providers={"自在量化分钟": source})
    result = pipeline.collect(["600036"], DAY, DAY, daily=anchors(DAY))
    assert not requests and not result.failures
    assert pd.read_parquet(folder / "original.parquet").data_source.eq("sina").all()


def test_long_request_is_partitioned_by_ten_real_sessions_not_silently_cut_at_500(tmp_path, monkeypatch):
    from traderharness.core.calendar import TradingCalendar

    start, end = date(2026, 9, 1), date(2026, 9, 30)
    days = TradingCalendar(strict=True).get_trading_days(start, end)
    payloads = [response([row for day in days[i : i + 10] for row in records(day)]) for i in range(0, len(days), 10)]
    source, requests = make_source(tmp_path, monkeypatch, payloads)
    frame = source.fetch(["600036"], start, end)
    assert len(frame) == len(days) * 48
    assert len(requests) == len(payloads) and len(requests) <= 3
    assert set(frame.datetime.dt.date) == set(days)
    assert frame.attrs["coverage"]["missing_dates"] == []


def test_cancel_between_windows_keeps_raw_cache_and_sends_no_second_request(tmp_path, monkeypatch):
    from traderharness.core.calendar import TradingCalendar

    start, end = date(2026, 9, 1), date(2026, 9, 30)
    days = TradingCalendar(strict=True).get_trading_days(start, end)
    source, requests = make_source(
        tmp_path, monkeypatch, [response([row for day in days[:10] for row in records(day)])]
    )

    def cancel():
        if list(source.cache.glob("*.json")):
            raise InterruptedError("cancel after first durable window")

    source.set_checkpoint(cancel)
    with pytest.raises(InterruptedError):
        source.fetch(["600036"], start, end)
    assert len(requests) == 1 and len(list((source.cache / "raw").glob("*.json"))) == 1


def test_today_raw_is_archived_but_not_permanently_reused(tmp_path, monkeypatch):
    from datetime import datetime

    import traderharness.data.zzshare_minute as module

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 9, 8, 20, tzinfo=tz)

    monkeypatch.setattr(module, "datetime", FixedDateTime)
    source, requests = make_source(tmp_path, monkeypatch, [response(records()), response(records())])
    source.fetch(["600036"], DAY, DAY)
    source.fetch(["600036"], DAY, DAY)
    assert len(requests) == 2 and source.metrics["cached_requests"] == 0


def test_business_429_persists_same_shared_limit_without_http_retry(tmp_path, monkeypatch):
    source, requests = make_source(tmp_path, monkeypatch, [dict(code=429, message="rate limited")])
    with pytest.raises(ProviderCooldownError):
        source.fetch(["600036"], DAY, DAY)
    other, other_requests = make_source(tmp_path, monkeypatch, [])
    with pytest.raises(ProviderCooldownError):
        other.fetch(["600036"], DAY, DAY)
    assert len(requests) == 1 and not other_requests


def test_same_source_name_does_not_allow_conflicting_canonical_replacement(tmp_path):
    from traderharness.data.writers import Min5PartitionWriter

    frame = pd.DataFrame(records()).rename(columns={"trade_time": "datetime", "vol": "volume"})
    frame["datetime"] = pd.to_datetime(frame.datetime, format="%Y%m%d%H%M")
    frame["stock_code"] = "600036"
    clean, _ = validate_minute_shard(frame, anchors(DAY), "600036", DAY, DAY, source="zzshare")
    root = tmp_path / "5min_clean"
    old = root / "year=2026/original.parquet"
    old.parent.mkdir(parents=True)
    clean.drop(columns="year").to_parquet(old, index=False)
    original = old.read_bytes()
    new = tmp_path / "changed.parquet"
    changed = clean.copy()
    changed.loc[0, "open"] = 11
    changed.to_parquet(new, index=False)
    writer = Min5PartitionWriter(root)
    with writer.prepared_files([new]) as packed:
        kept, conflicts = writer.isolate_conflicts(packed)
        assert not kept and len(conflicts) == 1
    assert old.read_bytes() == original


@pytest.mark.parametrize("invalid", [None, 17, "bad", {}])
def test_invalid_record_container_raises_valueerror_and_carries_raw_receipt(tmp_path, monkeypatch, invalid):
    source, requests = make_source(tmp_path, monkeypatch, [dict(code=200, data=dict(list=invalid, count=1))])
    with pytest.raises(ValueError) as error:
        source.fetch(["600036"], DAY, DAY)
    assert Path(error.value.raw_response["record"]).is_file() and len(requests) == 1


def test_metrics_report_real_shared_budget_not_only_this_source_requests(tmp_path, monkeypatch):
    source, _ = make_source(tmp_path, monkeypatch, [response(records())])
    source.fetch(["600036"], DAY, DAY)
    snapshot = source.budget.snapshot()
    for field in ["day", "used", "limit", "blocked_until"]:
        assert source.metrics[field] == snapshot.get(field)
    assert source.metrics["requests"] == 1


@pytest.mark.parametrize("problem", ["ohlc", "nonpositive_price", "vwap"])
def test_per_bar_failure_keeps_raw_evidence_without_cacheable_index(tmp_path, monkeypatch, problem):
    rows = records()
    if problem == "ohlc":
        rows[0]["high"] = 9.0
    elif problem == "nonpositive_price":
        rows[0]["open"] = rows[0]["low"] = 0.0
    else:
        # Daily totals remain unchanged; each observation must still be checked.
        rows[0]["amount"], rows[1]["amount"] = 1500.0, 500.0
    source, requests = make_source(tmp_path, monkeypatch, [response(rows)])
    with pytest.raises(ValueError) as error:
        source.fetch(["600036"], DAY, DAY)
    assert len(requests) == source.metrics["requests"] == 1
    assert source.metrics["cached_requests"] == 0
    assert not list(source.cache.glob("*.json"))
    proof = Path(error.value.raw_response["record"])
    assert proof.is_file()
    receipt = json.loads(proof.read_text(encoding="utf-8"))
    assert hashlib.sha256(base64.b64decode(receipt["raw_base64"])).hexdigest() == receipt["raw_sha256"]


def seed_legacy_bad_raw_index(source):
    """Represent the pre-fix cache: structure passed but per-bar amounts failed."""
    index = next(source.cache.glob("*.json"))
    entry = json.loads(index.read_text(encoding="utf-8"))
    receipt = json.loads(Path(entry["record"]).read_text(encoding="utf-8"))
    bad = records()
    bad[0]["amount"], bad[1]["amount"] = 1500.0, 500.0
    raw = json.dumps(response(bad), separators=(",", ":")).encode()
    digest = hashlib.sha256(raw).hexdigest()
    path = source.cache / "raw" / f"{index.stem}-{digest}.json"
    receipt.update(raw_sha256=digest, raw_base64=base64.b64encode(raw).decode())
    path.write_text(json.dumps(receipt), encoding="utf-8")
    entry.update(record=str(path), raw_sha256=digest, cacheable=True)
    index.write_text(json.dumps(entry), encoding="utf-8")
    return index, path


def test_legacy_bad_raw_is_refetched_once_without_discarding_original_receipt(tmp_path, monkeypatch):
    source, requests = make_source(tmp_path, monkeypatch, [response(records()), response(records())])
    source.fetch(["600036"], DAY, DAY)
    _, old = seed_legacy_bad_raw_index(source)
    original = old.read_bytes()
    before = source.budget.snapshot()
    refreshed = source.fetch(["600036"], DAY, DAY)
    assert len(requests) == source.metrics["requests"] == 2
    assert source.metrics["cached_requests"] == 0
    assert refreshed.amount.eq(1000).all()
    assert old.read_bytes() == original
    assert source.budget.snapshot()["used"] == before["used"] + 1
    assert len(source.fetch(["600036"], DAY, DAY)) == 48
    assert len(requests) == 2 and source.metrics["cached_requests"] == 1


def test_legacy_bad_raw_refresh_does_not_retry_when_fresh_response_is_also_bad(tmp_path, monkeypatch):
    bad = records()
    bad[0]["amount"], bad[1]["amount"] = 1500.0, 500.0
    source, requests = make_source(tmp_path, monkeypatch, [response(records()), response(bad)])
    source.fetch(["600036"], DAY, DAY)
    index, old = seed_legacy_bad_raw_index(source)
    previous = index.read_bytes(), old.read_bytes()
    with pytest.raises(ValueError, match="VWAP"):
        source.fetch(["600036"], DAY, DAY)
    assert len(requests) == source.metrics["requests"] == 2
    assert source.metrics["cached_requests"] == 0
    assert (index.read_bytes(), old.read_bytes()) == previous
