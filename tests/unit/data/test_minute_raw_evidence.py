"""Keep upstream evidence separate from parsed prices, without request credentials."""

import sys
from datetime import date
from types import SimpleNamespace

import httpx
import pytest

from traderharness.data.update_providers import Eastmoney5MinProvider, _fetch_baostock_batch_owned


def test_baostock_batch_retains_each_raw_query_after_concatenation(monkeypatch):
    rows_by_code = {
        code: [["20260921093500000", code, "14.6500", "14.7900", "14.3900", "14.4900", "26188873", "380219110.7300"]]
        for code in ("sz.000032", "sz.000078")
    }

    class Result:
        error_code = "0"
        fields = ["time", "code", "open", "high", "low", "close", "volume", "amount"]

        def __init__(self, rows):
            self.rows = iter(rows)

        def next(self):
            self.current = next(self.rows, None)
            return self.current is not None

        def get_row_data(self):
            return self.current

    sdk = SimpleNamespace(
        login=lambda: SimpleNamespace(error_code="0"),
        logout=lambda: None,
        query_history_k_data_plus=lambda code, *args, **kwargs: Result(rows_by_code[code]),
    )
    monkeypatch.setitem(sys.modules, "baostock", sdk)
    monkeypatch.setattr("traderharness.data.update_providers.socket.setdefaulttimeout", lambda value: None)
    frame, failed = _fetch_baostock_batch_owned(
        (["000032", "000078"], date(2026, 9, 21), date(2026, 9, 21), "5", 20, 0)
    )

    assert failed == []
    assert frame["volume"].tolist() == [26188873, 26188873]
    evidence = frame.attrs["raw_response"]
    assert evidence["endpoint"] == "query_history_k_data_plus"
    assert len(evidence["responses"]) == 2
    assert evidence["responses"][0]["fields"] == Result.fields
    assert evidence["responses"][0]["rows"] == rows_by_code["sz.000032"]
    assert evidence["responses"][1]["rows"] == rows_by_code["sz.000078"]
    assert "headers" not in evidence and "cookies" not in evidence


@pytest.mark.parametrize("empty", [False, True])
def test_eastmoney_preserves_exact_response_body_including_empty_result(tmp_path, monkeypatch, empty):
    text = '{"rc": 0, "data": null}' if empty else (
        '{"rc": 0, "data": {"klines": ["2026-09-21 09:35,14.65,14.49,14.79,14.39,123,179043.7300"]}}'
    )
    response = httpx.Response(200, text=text)
    monkeypatch.setattr("traderharness.data.update_providers.resilient_request", lambda *args, **kwargs: response)
    provider = Eastmoney5MinProvider(cache_dir=tmp_path)

    frame = provider._fetch_one(object(), "000032", date(2026, 9, 21), date(2026, 9, 21))

    assert frame.attrs["raw_response"] == text
    if not empty:
        assert frame.iloc[0]["volume"] == 12300
        assert frame.iloc[0]["amount"] == 179043.73
