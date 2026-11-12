import threading
from datetime import date

import pandas as pd
import pytest

from traderharness.data.daily_pipeline import DailyPipeline
from traderharness.data.management import DataManagement


def candle():
    return pd.DataFrame([dict(stock_code='000001',date=pd.Timestamp('2026-10-14'),
        open=10.,high=11.,low=9.,close=10.,volume=1000.,amount=10000.)])


def test_independent_jobs_and_one_internal_paper_preparation_can_acquire_together(tmp_path):
    manager=DataManagement(tmp_path,launch=False)
    manager.create(['news'],'2026-10-14','2026-10-14')
    manager.create(['benchmark'],'2026-10-14','2026-10-14')
    with pytest.raises(RuntimeError):
        manager.create(['news'],'2026-10-14','2026-10-14')
    prep=manager.create(['daily','benchmark'],'2026-10-14','2026-10-14',purpose='paper_preparation')
    assert prep['purpose']=='paper_preparation'
    with pytest.raises(ValueError):
        manager.create(['news'],'2026-10-14','2026-10-14',purpose='paper_preparation')
    with pytest.raises(RuntimeError):
        manager.create(['daily'],'2026-10-14','2026-10-14',purpose='paper_preparation')


def test_long_news_acquisition_does_not_hold_canonical_lock_or_block_paper_commit(tmp_path):
    manager=DataManagement(tmp_path,launch=False)
    # Keep this an explicit single-security fixture, never a reduced production universe.
    candle().assign(date=pd.Timestamp('2026-10-13')).to_parquet(tmp_path/'daily.parquet',index=False)
    long_job=manager.create(['news'],'2026-10-14','2026-10-14')
    ready,release=threading.Event(),threading.Event()

    class News:
        def fetch(self,start,end):
            ready.set()
            assert release.wait(10)
            return pd.DataFrame([dict(id='fixture-news',display_time=pd.Timestamp('2026-10-14 10:00'),
                title='fixture',content='fixture',ctime=1791943200)])

    thread=threading.Thread(target=manager.run,args=(long_job['id'],),kwargs={'providers':{'news':News()}})
    thread.start()
    try:
        assert ready.wait(3)
        prep=manager.create(['daily','benchmark'],'2026-10-14','2026-10-14',purpose='paper_preparation')

        class Daily:
            def fetch_day(self,day):
                assert day==date(2026,10,14)
                return candle()

        class Benchmark:
            def fetch(self,start,end):
                return candle().drop(columns='stock_code')

        manager.run(prep['id'],providers={'daily':DailyPipeline(tmp_path,providers={'fixture':Daily()}),
                                          'benchmark':Benchmark()})
        assert manager.get(prep['id'])['status']=='completed'
        assert manager.get(long_job['id'])['status']=='running'
        check=manager.check(['daily','benchmark'],'2026-10-14','2026-10-14')
        assert all(item['ready'] for item in check['checks'])
    finally:
        release.set()
        thread.join(timeout=10)
    assert not thread.is_alive()
    assert manager.get(long_job['id'])['status']=='completed'
