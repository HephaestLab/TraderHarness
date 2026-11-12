from datetime import date

import pandas as pd

from traderharness.server.paper_accounts import PaperAccountManager


def test_paper_analysis_uses_saved_day_and_exposes_stale_sources(tmp_path):
    manager = PaperAccountManager(storage_root=tmp_path / 'accounts', dataset_root=tmp_path,
                                  agent_root=tmp_path)
    account = manager.store.create(name='Review', card={'id': 'frozen'}, initial_cash=10000)
    pd.DataFrame({'date': [date(2026, 7, 31)], 'close': [10]}).to_parquet(tmp_path / 'daily.parquet')
    owner = manager.store.claim(account['id'])
    owner.commit({'completed_date': date(2026, 9, 10), 'agent': {'trajectory': {'steps': [
        {'date': '2026-09-09', 'type': 'assistant', 'data': {'content': 'Yesterday'}},
        {'date': '2026-09-10', 'type': 'assistant', 'data': {'content': '等待催化', 'phase': 'pre_market'}},
        {'date': '2026-09-10', 'type': 'tool_call', 'data': {'name': 'get_narrative_news',
         'args': {'days': 3}, 'result': {'news': [], 'count': 0}}},
    ]}, 'memory_events': [{'date': '2026-09-10', 'summary': '今日保持现金'}]},
        'bus': {'trade_history': []}}, operation={}, events=[])
    owner.release()
    analysis = manager.analysis(account['id'])
    assert analysis['date'] == '2026-09-10'
    assert analysis['dates'] == ['2026-09-09', '2026-09-10']
    assert len(analysis['items']) == 2
    assert analysis['items'][0]['id'].endswith('decision-1')
    assert analysis['summary'] == '今日保持现金'
    daily = next(x for x in analysis['data_sources'] if x['key'] == 'daily')
    assert daily['latest'] == '2026-07-31'
    assert daily['status'] == 'stale'
    assert manager.analysis(account['id'], date='2026-09-09')['items'][0]['data']['data']['content'] == 'Yesterday'
    assert manager.analysis(account['id'], date='2026-01-01')['items'] == []


def test_saved_snapshot_survives_manager_restart_without_claiming_live_quote(tmp_path):
    manager = PaperAccountManager(storage_root=tmp_path / 'accounts', dataset_root=tmp_path,
                                  agent_root=tmp_path)
    account = manager.store.create(name='Review', card={'id': 'frozen'}, initial_cash=10000)
    from traderharness.codex.executor_store import write_json
    write_json(manager.store.directory(account['id']) / 'display.json', {
        'snapshot': {'observed_at': '2026-09-10T15:00:00+08:00', 'account': {'equity': 10000}},
    })
    result = manager.get(account['id'])
    assert result['snapshot']['account']['equity'] == 10000
    assert result['snapshot_restored'] is True
    assert result['process_active'] is False


def test_old_journal_restores_last_snapshot_behind_large_torn_tail(tmp_path):
    import json

    from traderharness.server.paper_insights import saved_display

    events = tmp_path / 'events'
    events.mkdir()
    snapshot = {'observed_at': '2026-09-10T15:00:00+08:00', 'account': {'equity': 10000}}
    (events / 'day.jsonl').write_text(
        json.dumps({'type': 'paper_snapshot', 'data': snapshot}) + '\n' + '{' + 'x' * 70000,
        encoding='utf-8',
    )
    assert saved_display(tmp_path) == {'snapshot': snapshot}
