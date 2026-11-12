import json
import time
from datetime import date

import pandas as pd

from traderharness.data.minute_pipeline import MinutePipeline, production_minute_sources

DAY = date(2026, 9, 8)


def fixtures(codes):
    times = list(pd.date_range('2026-09-08 09:35', periods=24, freq='5min')) + list(
        pd.date_range('2026-09-08 13:05', periods=24, freq='5min')
    )
    bars = pd.DataFrame(dict(datetime=times, open=10., high=10., low=10., close=10., volume=100, amount=1000.))
    daily = pd.DataFrame([
        dict(stock_code=c, date=DAY, open=10., high=10., low=10., close=10., volume=4800, amount=48000.)
        for c in codes
    ])
    return bars, daily


class Source:
    def __init__(self, *, primary=False, bad=()):
        self.canonical_primary = primary
        self.bad = bad
        self.calls = []

    def fetch(self, codes, start, end):
        self.calls.append(codes[0])
        frame, _ = fixtures(codes)
        if codes[0] in self.bad:
            frame = frame.iloc[:-1]
        return frame.assign(stock_code=codes[0])


def test_primary_is_used_first_for_every_security_and_only_bad_days_fall_back(tmp_path):
    codes = ['000001', '000002', '000003']
    _, daily = fixtures(codes)
    primary, backup = Source(primary=True, bad=['000002']), Source()
    pipeline = MinutePipeline(tmp_path, providers={'backup': backup, 'preferred': primary}, crosscheck_every=0)
    result = pipeline.collect(codes, DAY, DAY, daily=daily)
    assert len(result.paths) == 3 and not result.failures
    assert primary.calls == codes
    assert backup.calls == ['000002']
    assert pipeline.metrics['source_policy'] == 'canonical_primary_then_validated_day_fallback'


def test_persisted_primary_outage_allows_backup_without_waiting_or_bypassing_cooldown(tmp_path):
    cache = tmp_path / '.minute_shards'
    cache.mkdir()
    until = time.time() + 1800
    (cache/'suppliers.json').write_text(json.dumps({'preferred': {'cooldown_until': until}}))
    codes = ['000001', '000002']
    _, daily = fixtures(codes)
    primary, backup = Source(primary=True), Source()
    pipeline = MinutePipeline(tmp_path, providers={'preferred': primary, 'backup': backup}, crosscheck_every=0)
    result = pipeline.collect(codes, DAY, DAY, daily=daily)
    assert len(result.paths) == 2 and not result.failures
    assert not primary.calls and backup.calls == codes
    assert pipeline.metrics['suppliers']['preferred']['cooldown_until'] == until


def test_production_sources_have_explicit_sina_primary(tmp_path):
    sources = production_minute_sources(tmp_path)
    assert next(iter(sources)) == '新浪'
    assert sources['新浪'].canonical_primary is True
    assert not any(getattr(source, 'canonical_primary', False) for name, source in sources.items() if name != '新浪')


def test_using_one_supplier_preserves_other_persisted_circuits(tmp_path):
    cache = tmp_path / '.minute_shards'
    cache.mkdir()
    other = {'cooldown_until': time.time() + 1800, 'last_error': 'connection reset'}
    (cache/'suppliers.json').write_text(json.dumps({'other': other}))
    _, daily = fixtures(['000001'])
    pipeline = MinutePipeline(tmp_path, providers={'preferred': Source(primary=True)}, crosscheck_every=0)
    result = pipeline.collect(['000001'], DAY, DAY, daily=daily)
    assert len(result.paths) == 1
    persisted = json.loads((cache/'suppliers.json').read_text())
    assert persisted['other'] == other
    assert persisted['preferred']['status'] == 'ready'
