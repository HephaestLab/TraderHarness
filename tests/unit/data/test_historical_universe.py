import json
from datetime import date

import pytest


def _response():
    return dict(payload=dict(
        fields=["code", "code_name", "ipoDate", "outDate", "type", "status"],
        rows=[["sz.000001", "current name", "1991-04-03", "", "1", "1"],
              ["sh.600896", "delisted name", "1996-05-03", "2022-07-25", "1", "0"],
              ["sz.301999", "new IPO", "2025-01-02", "", "1", "1"],
              ["sz.399001", "index", "1991-04-03", "", "2", "1"]]),
        complete=True, last_page=1, per_page_count=2000, last_page_rows=4)


def test_members_include_delisted_on_outdate_without_inventing_suspension_or_historical_names(tmp_path, monkeypatch):
    from traderharness.data.historical_universe import BaostockHistoricalUniverse

    calls = []
    monkeypatch.setattr(BaostockHistoricalUniverse, "_request", lambda self: calls.append(1) or _response())
    source = BaostockHistoricalUniverse(tmp_path)
    frame = source.fetch_members(date(2022, 7, 25))
    assert frame.stock_code.tolist() == ["000001", "600896"]
    assert "tradestatus" not in frame and "code_name" not in frame
    assert frame.attrs["universe_receipt"]["out_date_inclusive"] is True
    assert frame.attrs["universe_receipt"]["endpoint"] == "query_stock_basic"
    assert frame.attrs["universe_receipt"]["historical_names_verified"] is False
    assert source.fetch_members(date(2022, 7, 26)).stock_code.tolist() == ["000001"]
    assert BaostockHistoricalUniverse(tmp_path).fetch_members(date(2022, 7, 25)).equals(frame)
    assert calls == [1]


def test_expired_or_tampered_basic_cache_refreshes_without_stale_fallback(tmp_path, monkeypatch):
    from traderharness.data.historical_universe import BaostockHistoricalUniverse

    source = BaostockHistoricalUniverse(tmp_path)
    monkeypatch.setattr(source, "_request", _response)
    source.fetch_members(date(2022, 7, 25))
    record = json.loads(source.cache.read_text(encoding="utf-8"))
    record["saved_at"] -= 86401
    source.cache.write_text(json.dumps(record), encoding="utf-8")
    monkeypatch.setattr(source, "_request", lambda: (_ for _ in ()).throw(ConnectionError("offline")))
    with pytest.raises(ConnectionError, match="offline"):
        source.fetch_members(date(2022, 7, 25))
    record["saved_at"] += 86401
    record["payload"]["rows"][0][2] = "2024-01-01"
    source.cache.write_text(json.dumps(record), encoding="utf-8")
    with pytest.raises(ConnectionError, match="offline"):
        source.fetch_members(date(2022, 7, 25))


@pytest.mark.parametrize("bad", ["truncated", "missing_outdate", "duplicate", "bad_ipo"])
def test_invalid_basic_snapshot_cannot_prove_membership(tmp_path, monkeypatch, bad):
    from traderharness.data.historical_universe import BaostockHistoricalUniverse

    response = _response()
    if bad == "truncated":
        response["complete"] = False
    elif bad == "missing_outdate":
        response["payload"]["rows"][1][3] = ""
    elif bad == "duplicate":
        response["payload"]["rows"].append(response["payload"]["rows"][0])
        response["last_page_rows"] += 1
    else:
        response["payload"]["rows"][0][2] = "bad-date"
    source = BaostockHistoricalUniverse(tmp_path)
    monkeypatch.setattr(source, "_request", lambda: response)
    with pytest.raises(ValueError):
        source.fetch_members(date(2022, 7, 25))
    assert not source.cache.exists()


def test_unproved_early_or_future_date_is_rejected(tmp_path, monkeypatch):
    from traderharness.data.historical_universe import BaostockHistoricalUniverse

    source = BaostockHistoricalUniverse(tmp_path)
    monkeypatch.setattr(source, "_request", _response)
    with pytest.raises(ValueError, match="上市|范围|边界"):
        source.fetch_members(date(1990, 1, 2))
    with pytest.raises(ValueError, match="收盘|未来"):
        source.fetch_members(date(2099, 1, 2))


def test_interval_lifetimes_preserve_source_codes_and_effective_dates(tmp_path, monkeypatch):
    import pandas as pd

    from traderharness.data.historical_universe import BaostockHistoricalUniverse

    source = BaostockHistoricalUniverse(tmp_path)
    monkeypatch.setattr(source, "_request", _response)
    frame = source.fetch_interval_lifetimes(date(2022, 7, 25), date(2025, 1, 2))
    assert frame.columns.tolist() == ["stock_code", "ipoDate", "outDate"]
    assert frame.stock_code.tolist() == ["000001", "301999", "600896"]
    assert pd.isna(frame.loc[0, "outDate"])
    assert frame.loc[2, "outDate"] == pd.Timestamp("2022-07-25")
    receipt = frame.attrs["universe_receipt"]
    assert receipt["start_date"] == "2022-07-25" and receipt["end_date"] == "2025-01-02"
    assert receipt["out_date_inclusive"] is True
    assert source.fetch_interval_lifetimes("2022-07-26", "2024-01-02").stock_code.tolist() == ["000001"]
    with pytest.raises(ValueError):
        source.fetch_interval_lifetimes("2024-01-02", "2022-07-26")
    with pytest.raises(ValueError):
        source.fetch_interval_lifetimes("1980-01-01", "2024-01-02")
