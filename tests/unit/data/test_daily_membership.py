import json
from datetime import date, datetime
from zoneinfo import ZoneInfo

import pandas as pd

from traderharness.data.daily_pipeline import DailyPipeline
from traderharness.data.historical_universe import FIELDS, _digest
from traderharness.data.zzshare_source import ZzshareDailySource


def registry(root):
    raw=dict(payload=dict(fields=FIELDS,rows=[
        ["sz.000001","normal","2000-01-01","","1","1"],
        ["sh.601059","listed but absent quote","2023-02-01","","1","1"],
        ["sz.002087","retired","2000-01-01","2024-06-05","1","0"],
    ]),complete=True,last_page=1,per_page_count=100,last_page_rows=3)
    raw.update(version=1,endpoint="query_stock_basic",sha256=_digest(raw["payload"]),
               saved_at=datetime(2026,9,29,12,tzinfo=ZoneInfo("Asia/Shanghai")).timestamp())
    path=root/".daily_shards/baostock_stock_basic.json"
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(raw),encoding="utf-8")


def bar(code, day):
    return pd.DataFrame([dict(stock_code=code,date=pd.Timestamp(day),open=10.,high=11.,low=9.,
                              close=10.,volume=1000.,amount=10000.)])


def test_quote_only_market_response_cannot_erase_missing_registered_security(tmp_path, monkeypatch):
    registry(tmp_path)
    day=date(2026,10,14)
    source=ZzshareDailySource(tmp_path)
    monkeypatch.setattr(source,"fetch_day",lambda requested:bar("000001",requested))

    class Residual:
        def fetch(self,codes,start,end):
            raise ValueError("no suspension or candle proof")

    pipeline=DailyPipeline(tmp_path,providers={"zzshare":source,"residual":Residual()})
    result=pipeline.collect(["000001","601059","002087"],day,day,universe_mode="all")
    assert any(row["code"]=="601059" for row in result.failures)
    gaps=json.loads((tmp_path/".daily_shards/gaps.json").read_text(encoding="utf-8"))
    assert gaps["601059"]==[str(day)]
    assert "002087" not in gaps  # Only independent dated delisting evidence excludes it.


def test_registry_hash_changes_cannot_be_used_to_clear_market_membership(tmp_path):
    import pytest

    registry(tmp_path)
    path=tmp_path/".daily_shards/baostock_stock_basic.json"
    value=json.loads(path.read_text(encoding="utf-8"))
    value["payload"]["rows"][1][0]="sh.600519"
    path.write_text(json.dumps(value),encoding="utf-8")
    with pytest.raises(ValueError):
        ZzshareDailySource(tmp_path).expected_members(date(2026,10,14))
