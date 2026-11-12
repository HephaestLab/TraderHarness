import json

import pandas as pd

from traderharness.codex import session


def manager_for(root, monkeypatch):
    monkeypatch.setattr(session, 'dataset_dir', lambda: root)
    monkeypatch.setattr(session, 'list_cards', lambda: [])
    return session.CodexSessionManager()


def test_runtime_distinguishes_retained_source_metadata_from_current_inventory(tmp_path, monkeypatch):
    legacy = {'intraday': {'total_rows': 999}}
    (tmp_path / 'metadata.json').write_text(json.dumps(legacy), encoding='utf-8')
    target = tmp_path / '5min_clean/year=2024'
    target.mkdir(parents=True)
    pd.DataFrame({'stock_code': ['000001', '000001'],
                  'datetime': pd.to_datetime(['2024-05-13 09:35', '2024-05-13 09:40']),
                  'close': [10.0, 10.0]}).to_parquet(target / 'fixture.parquet')
    data = manager_for(tmp_path, monkeypatch).inspect_runtime()['dataset']
    assert data['metadata'] == legacy
    assert data['metadata_scope'] == 'retained_source_metadata_not_current_inventory'
    current = data['current_inventory']
    item = next(item for item in current['datasets'] if item['id'] == '5min')
    assert item['rows'] == 2
    assert current['scope']
    assert 'coverage_complete' not in item


def test_runtime_empty_inventory_does_not_claim_data_readiness(tmp_path, monkeypatch):
    data = manager_for(tmp_path, monkeypatch).inspect_runtime()['dataset']
    assert data['daily_ready'] is False
    assert data['intraday_ready'] is False
    current = data['current_inventory']
    assert len(current['datasets']) == 12
    assert all(item['rows'] == 0 and item['file_count'] == 0 for item in current['datasets'])
    assert all(item['status'] == 'missing' for item in current['datasets']
               if item['id'] in {'daily', '5min'})
