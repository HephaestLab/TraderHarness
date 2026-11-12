import os
from datetime import date

import pandas as pd

from traderharness.data.minute_coverage import minute_coverage

DAY = date(2026, 9, 8)


def seed(root, *, year=2026):
    folder = root / f"5min_clean/year={year}"
    folder.mkdir(parents=True)
    frame = pd.DataFrame(dict(stock_code=["000001", "000003", "000005"],
                              datetime=pd.Timestamp(f"{DAY} 09:35"), volume=100.))
    frame.to_parquet(folder / "part.parquet", index=False, compression=None, use_dictionary=False)
    pd.DataFrame(dict(stock_code=frame.stock_code, date=DAY, volume=100.)).to_parquet(root / "daily.parquet")
    return folder / "part.parquet"


def test_presence_uses_actual_time_even_in_wrong_year_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path / "home"))
    seed(tmp_path, year=2025)
    assert minute_coverage(tmp_path, DAY, DAY)["missing_stock_days"] == 0


def test_presence_cache_rejects_schema_valid_corruption(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path / "home"))
    path = seed(tmp_path)
    frame = pd.read_parquet(path)
    frame["stock_code"] = ["000001", "000004", "000005"]
    frame.to_parquet(path, index=False)
    cache = tmp_path / "cache"
    assert minute_coverage(tmp_path, DAY, DAY, cache_root=cache)["missing_stock_days"] == 1
    for target in cache.glob("*.parquet"):
        index = pd.read_parquet(target)
        index["stock_code"] = index.stock_code.replace({"000004": "000003"})
        index.to_parquet(target, index=False)
    assert minute_coverage(tmp_path, DAY, DAY, cache_root=cache)["missing_stock_days"] == 1


def test_presence_tracks_same_size_restored_mtime_source_change(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path / "home"))
    path = seed(tmp_path)
    assert minute_coverage(tmp_path, DAY, DAY)["missing_stock_days"] == 0
    previous = path.stat()
    frame = pd.read_parquet(path)
    frame["stock_code"] = ["000001", "000004", "000005"]
    frame.to_parquet(path, index=False, compression=None, use_dictionary=False)
    os.utime(path, ns=(previous.st_atime_ns, previous.st_mtime_ns))
    assert path.stat().st_size == previous.st_size
    assert minute_coverage(tmp_path, DAY, DAY)["missing_stock_days"] == 1
