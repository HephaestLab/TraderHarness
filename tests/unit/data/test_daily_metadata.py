import json

import pandas as pd
import pytest

from traderharness.data.management import DataManagement
from traderharness.data.updater import DataUpdater


def _bars(code, day):
    return pd.DataFrame([dict(stock_code=code, date=pd.Timestamp(day),
                             open=10.0, high=10.0, low=10.0, close=10.0, volume=100.0, amount=1000.0)])


def _old_metadata(root):
    value = dict(daily=dict(total_rows=999, stock_count=888, date_range=['2000-01-01', '2000-01-02']),
                 other=dict(keep='unchanged'), watermarks=dict(daily='2000-01-02', unrelated='keep'))
    (root / 'metadata.json').write_text(json.dumps(value), encoding='utf-8')


def test_managed_daily_increment_refreshes_full_inventory_preserving_other_metadata(tmp_path):
    pd.concat([_bars('000001', '2026-09-07'), _bars('000002', '2026-09-07')]).to_parquet(
        tmp_path / 'daily.parquet', index=False)
    _old_metadata(tmp_path)

    class Provider:
        def fetch(self, codes, start, end):
            return _bars('000001', '2026-09-08')

    manager = DataManagement(tmp_path, launch=False)
    job = manager.create(['daily'], '2026-09-08', '2026-09-08', codes=['000001'])
    manager.run(job['id'], providers={'daily': Provider()})
    assert manager.get(job['id'])['status'] == 'completed'
    metadata = json.loads((tmp_path / 'metadata.json').read_text('utf-8'))
    assert metadata['daily']['total_rows'] == 3
    assert metadata['daily']['stock_count'] == 2
    assert metadata['daily']['date_range'] == ['2026-09-07', '2026-09-08']
    assert metadata['daily']['refreshed_at']
    assert metadata['other'] == dict(keep='unchanged')
    assert metadata['watermarks'] == dict(unrelated='keep')


def test_standalone_refresh_updates_full_daily_counts_without_claiming_coverage(tmp_path):
    _bars('000001', '2026-09-07').to_parquet(tmp_path / 'daily.parquet', index=False)
    _old_metadata(tmp_path)
    DataUpdater(tmp_path)._refresh_metadata()
    metadata = json.loads((tmp_path / 'metadata.json').read_text('utf-8'))
    assert metadata['daily']['total_rows'] == 1
    assert metadata['daily']['stock_count'] == 1
    assert metadata['daily']['date_range'] == ['2026-09-07', '2026-09-07']
    assert metadata['other'] == dict(keep='unchanged')


def test_daily_summary_empty_and_missing_tables_are_distinct(tmp_path):
    from traderharness.data.daily_metadata import daily_metadata_summary

    assert daily_metadata_summary(tmp_path) is None
    _bars('000001', '2026-09-07').iloc[:0].to_parquet(tmp_path / 'daily.parquet', index=False)
    assert daily_metadata_summary(tmp_path) == dict(total_rows=0, stock_count=0, date_range=[])


def test_daily_summary_rejects_malformed_table(tmp_path):
    from traderharness.data.daily_metadata import daily_metadata_summary

    pd.DataFrame(dict(other=[1])).to_parquet(tmp_path / 'daily.parquet', index=False)
    with pytest.raises(ValueError, match='stock_code|date'):
        daily_metadata_summary(tmp_path)
