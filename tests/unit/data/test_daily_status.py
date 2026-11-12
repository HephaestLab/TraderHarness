import hashlib
import json
from datetime import date

import pandas as pd
import pytest

from traderharness.data.daily_gaps import earliest_daily_gap, known_daily_gaps, record_missing
from traderharness.data.daily_pipeline import DailyPipeline

DAY = date(2026, 10, 14)


def evidence(root, *, published='2026-09-08', corrupt=False):
    raw = root / '.daily_shards/status/raw/601059.html'
    raw.parent.mkdir(parents=True, exist_ok=True)
    content = '601059 自2026年9月15日起连续停牌，直至终止上市'.encode()
    raw.write_bytes(content)
    record = dict(version=1, records=[dict(
        stock_code='601059', status='full_session_suspension',
        start_date='2026-09-15', end_date='2026-10-16', published_date=published,
        reason='官方连续停牌公告', documents=[dict(
            url='https://www.sse.com.cn/official-announcement.html',
            path='raw/601059.html', sha256='0' * 64 if corrupt else hashlib.sha256(content).hexdigest(),
        )],
    )])
    (raw.parent.parent / 'confirmed.json').write_text(json.dumps(record), encoding='utf-8')


def bar():
    return pd.DataFrame([dict(stock_code='000001', date=pd.Timestamp(DAY),
                             open=10., high=11., low=9., close=10., volume=1000., amount=10000.)])


def test_proven_suspension_is_disclosed_separately_without_erasing_raw_gap(tmp_path):
    evidence(tmp_path)
    record_missing(tmp_path, {'601059': [DAY], '600519': [DAY]}, {})
    value = known_daily_gaps(tmp_path, DAY, DAY)
    assert value['missing_stock_days'] == 1
    assert value['confirmed_nontrading_stock_days'] == 1
    assert value['missing_examples'] == [dict(stock_code='600519', date=str(DAY))]
    assert earliest_daily_gap(tmp_path, ['601059']) is None
    assert json.loads((tmp_path / '.daily_shards/gaps.json').read_text())['601059'] == [str(DAY)]


@pytest.mark.parametrize('universe_mode', ['selected', 'all'])
def test_suspension_does_not_trigger_source_calls_or_create_price_rows(tmp_path, universe_mode):
    evidence(tmp_path)

    class Source:
        authoritative_day_universe = True

        def fetch_day(self, day):
            return bar()

        def expected_members(self, day):
            return {'000001', '601059'}

        def fetch(self, codes, start, end):
            assert codes == ['000001'], 'known whole-session suspension needs no synthetic candle'
            return bar()

    result = DailyPipeline(tmp_path, providers={'source': Source()}).collect(
        ['000001', '601059'], DAY, DAY, universe_mode=universe_mode)
    assert not result.failures
    assert result.rows == 1
    assert set(pd.concat([pd.read_parquet(path) for path in result.paths]).stock_code) == {'000001'}


def test_future_publication_cannot_exempt_a_historical_gap(tmp_path):
    evidence(tmp_path, published='2026-10-15')
    record_missing(tmp_path, {'601059': [DAY]}, {})
    assert known_daily_gaps(tmp_path, DAY, DAY)['missing_stock_days'] == 1


def test_all_supporting_documents_must_be_public_before_exempted_session(tmp_path):
    evidence(tmp_path)
    path = tmp_path / '.daily_shards/status/confirmed.json'
    value = json.loads(path.read_text())
    value['records'][0]['documents'][0]['published_date'] = '2026-10-15'
    path.write_text(json.dumps(value), encoding='utf-8')
    record_missing(tmp_path, {'601059': [DAY]}, {})
    assert known_daily_gaps(tmp_path, DAY, DAY)['missing_stock_days'] == 1


def test_tampered_official_raw_evidence_fails_closed(tmp_path):
    evidence(tmp_path, corrupt=True)
    record_missing(tmp_path, {'601059': [DAY]}, {})
    with pytest.raises(ValueError, match='证据'):
        known_daily_gaps(tmp_path, DAY, DAY)


def test_selected_suspended_stock_has_explicit_coverage_without_price_rows(tmp_path):
    from traderharness.data.catalog import check

    evidence(tmp_path)
    bar().to_parquet(tmp_path / 'daily.parquet')
    record_missing(tmp_path, {'601059': [DAY]}, {})
    value = check(tmp_path, ['daily'], str(DAY), str(DAY), ['601059'])
    daily = value['checks'][0]
    assert daily['ready']
    assert daily['rows_in_range'] == 0
    assert daily['confirmed_nontrading_stock_days'] == 1
