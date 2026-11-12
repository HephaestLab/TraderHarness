import hashlib
import json
from datetime import date

import pandas as pd

from traderharness.data.catalog import inventory
from traderharness.data.daily_gaps import record_missing
from traderharness.data.daily_status import record_confirmed_suspensions


def daily_item(root):
    return next(item for item in inventory(root)["datasets"] if item["id"] == "daily")


def write_daily(root):
    pd.DataFrame({"date": [pd.Timestamp("2024-05-13")], "stock_code": ["000001"],
                  "close": [10.0], "volume": [1000.0], "amount": [10000.0]}).to_parquet(root / "daily.parquet")


def test_inventory_surfaces_known_daily_gap_without_scanning_all_candles(tmp_path):
    write_daily(tmp_path)
    record_missing(tmp_path, {"000001": {date(2024, 5, 14)}}, {})
    item = daily_item(tmp_path)
    assert item["status"] == "unreadable"
    assert item["known_missing_stock_days"] == 1
    assert "1 个证券交易日" in item["detail"]


def test_inventory_keeps_documented_suspension_separate_from_a_missing_candle(tmp_path):
    write_daily(tmp_path)
    record_missing(tmp_path, {"000001": {date(2024, 5, 14)}}, {})
    folder = tmp_path / ".daily_shards/status"
    folder.mkdir()
    raw = b"Test fixture: reviewed official full-session suspension."
    (folder / "notice.txt").write_bytes(raw)
    record_confirmed_suspensions(tmp_path, [{
        "stock_code": "000001", "start_date": "2024-05-14", "end_date": "2024-05-14",
        "published_date": "2024-05-01", "status": "full_session_suspension", "reason": "Reviewed suspension",
        "documents": [{"url": "https://www.sse.com.cn/notice.pdf", "path": "notice.txt",
                       "sha256": hashlib.sha256(raw).hexdigest()}],
    }])
    item = daily_item(tmp_path)
    assert item["status"] != "unreadable"
    assert item["known_missing_stock_days"] == 0
    assert item["documented_nontrading_stock_days"] == 1
    assert json.loads((tmp_path / ".daily_shards/gaps.json").read_text())["000001"] == ["2024-05-14"]


def test_inventory_reports_corrupt_daily_gap_records(tmp_path):
    write_daily(tmp_path)
    folder = tmp_path / ".daily_shards"
    folder.mkdir()
    (folder / "gaps.json").write_text("broken JSON", encoding="utf-8")
    item = daily_item(tmp_path)
    assert item["status"] == "unreadable"
    assert "日线缺口记录无法读取" in item["detail"]
