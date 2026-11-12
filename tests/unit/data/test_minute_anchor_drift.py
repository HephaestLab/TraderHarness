"""Long minute downloads may not commit against an obsolete daily snapshot."""
import pandas as pd

from traderharness.data.management import DataManagement
from traderharness.data.minute_pipeline import MinutePipeline


def test_daily_anchor_change_keeps_acquired_shards_but_stops_canonical_commit(tmp_path):
    day = "2026-09-15"
    anchor = pd.DataFrame({"stock_code": ["000001"], "date": pd.to_datetime([day]),
                           "open": [10.0], "high": [10.0], "low": [10.0], "close": [10.0],
                           "volume": [4800.0], "amount": [48000.0]})
    anchor.to_parquet(tmp_path / "daily.parquet", index=False)
    times = list(pd.date_range(day + " 09:35", day + " 11:30", freq="5min"))
    times += list(pd.date_range(day + " 13:05", day + " 15:00", freq="5min"))
    frame = pd.DataFrame({"stock_code": "000001", "datetime": times,
                          "open": 10.0, "high": 10.0, "low": 10.0, "close": 10.0,
                          "volume": 100.0, "amount": 1000.0})

    class ChangedDuringFetch:
        quality_source = "sina"

        def fetch(self, codes, start, end):
            anchor.assign(volume=4900.0, amount=49000.0).to_parquet(tmp_path / "daily.parquet", index=False)
            return frame

    manager = DataManagement(tmp_path, launch=False)
    job = manager.create(["5min"], day, day, codes=["000001"])
    manager.run(job["id"], providers={"5min": MinutePipeline(tmp_path, providers={"sina": ChangedDuringFetch()})})

    finished = manager.get(job["id"])
    assert finished["status"] == "failed"
    assert "daily_anchor_changed" in finished["results"]["5min"]["error"]
    assert len(list((tmp_path / ".minute_shards").glob("*.parquet"))) == 1
    assert not list((tmp_path / "5min_clean").glob("**/*.parquet"))
