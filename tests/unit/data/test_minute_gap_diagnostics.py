import json
from datetime import date

from traderharness.data.minute_gaps import clear_minute_gaps, known_minute_gaps, update_minute_gaps

DAY = date(2026, 9, 21)


def failure(**updates):
    return dict(code='000001', date=str(DAY), status='quality_failed', source='sina', error='daily volume mismatch',
                evidence={'record': 'rejected/one.json', 'sha256': 'a' * 64}, **updates)


def test_no_observation_cannot_replace_proven_quality_cause_and_api_exposes_evidence(tmp_path):
    update_minute_gaps(tmp_path, [failure()])
    update_minute_gaps(tmp_path, [dict(code='000001', date=str(DAY), status='provider_unavailable',
                                       source='unknown', error='offline/no providers')])
    row = known_minute_gaps(tmp_path, DAY, DAY)['missing_examples'][0]
    assert row['status'] == 'quality_failed' and row['source'] == 'sina'
    assert row['error'] == 'daily volume mismatch'
    assert row['last_quality_failure']['evidence']['sha256'] == 'a' * 64
    assert row['last_attempt']['status'] == 'provider_unavailable'


def test_fresh_transport_error_keeps_quality_proof_until_successful_canonical_commit(tmp_path):
    update_minute_gaps(tmp_path, [failure()])
    update_minute_gaps(tmp_path, [dict(code='000001', date=str(DAY), status='provider_error',
                                       source='sina', error='ConnectError: connection reset')])
    row = known_minute_gaps(tmp_path, DAY, DAY)['missing_examples'][0]
    assert row['last_attempt']['error'] == 'ConnectError: connection reset'
    assert row['last_quality_failure']['source'] == 'sina'
    assert row['last_quality_failure']['evidence']['record'] == 'rejected/one.json'
    clear_minute_gaps(tmp_path, [('000001', DAY)])
    assert known_minute_gaps(tmp_path, DAY, DAY)['missing_stock_days'] == 0
    persisted = json.loads((tmp_path/'.minute_shards/gaps.json').read_text())
    assert not persisted['items']
