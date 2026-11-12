from datetime import date

import pandas as pd

from traderharness.data import catalog
from traderharness.data.management import DataManagement

START, END = date(2026, 9, 7), date(2026, 9, 8)


def test_latest_plan_includes_old_unledgered_invalid_minutes_only_in_selected_scope(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(catalog, "today", lambda: END)
    monkeypatch.setattr(catalog, "latest_session", lambda: END)
    daily, minutes = [], []
    for code in ["000001", "000002"]:
        for day in [START, END]:
            anchor = dict(stock_code=code, date=day, open=10., high=10., low=10., close=10., volume=4800,
                          amount=48000.)
            daily.append(anchor)
            clock = pd.date_range(f"{day} 09:35", periods=24, freq="5min").append(
                pd.date_range(f"{day} 13:05", periods=24, freq="5min")
            )
            bars = pd.DataFrame(dict(stock_code=code, datetime=clock, open=10., high=10., low=10., close=10.,
                                     volume=100, amount=1000.))
            if code == "000001" and day == START:
                bars.loc[0, "amount"], bars.loc[1, "amount"] = 1500., 500.
            minutes.append(bars)
    pd.DataFrame(daily).to_parquet(tmp_path / "daily.parquet", index=False)
    folder = tmp_path / "5min_clean"
    folder.mkdir()
    pd.concat(minutes, ignore_index=True).to_parquet(folder / "bars.parquet", index=False)
    manager = DataManagement(tmp_path, launch=False)
    assert not (tmp_path / ".minute_shards/gaps.json").exists()
    for codes in [[], ["000001"]]:
        plan = manager.plan_latest(["5min"], codes)
        assert plan["ranges"]["5min"]["start_date"] == str(START)
        windows = [w for w in plan["repair_windows"]["5min"] if w.get("invalid_minute_stock_days")]
        assert windows[0]["invalid_minute_stock_days"] == 1
    assert manager.plan_latest(["5min"], ["000002"])["ranges"]["5min"]["start_date"] == str(END)
