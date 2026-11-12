from datetime import date

import pandas as pd

from traderharness.data.valuation_source import CachedDailyValuationProvider


def test_completed_daily_cache_supplies_valuation_without_duplicate_requests(tmp_path):
    class Daily:
        calls = 0

        def fetch_day(self, day):
            self.calls += 1
            return pd.DataFrame(dict(stock_code=["000001", "000002"], date=[day, day],
                                     turn=["1.2", "2"], peTTM=["-2", ""], pbMRQ=["1", "3"],
                                     psTTM=["0.2", "1.5"], isST=["0", "1"]))

        def close(self):
            pass

    class NoNetwork:
        def fetch(self, *args):
            raise AssertionError("unexpected extra per-security valuation fetch")

    daily = Daily()
    provider = CachedDailyValuationProvider(tmp_path, daily=daily, fallback=NoNetwork())
    provider.cache_days.add(date(2026, 9, 24))
    first = provider.fetch(["000001"], date(2026, 9, 24), date(2026, 9, 24))
    second = provider.fetch(["000002"], date(2026, 9, 24), date(2026, 9, 24))
    assert daily.calls == 1
    assert first.iloc[0].pe_ttm == -2
    assert pd.isna(second.iloc[0].pe_ttm)
    assert bool(second.iloc[0].is_st)
