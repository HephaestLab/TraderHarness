"""Whole-request routing cannot be distorted by durable 25-security batches."""

import json
from datetime import date

import pandas as pd
import pytest

from traderharness.data.batch_checkpoints import collect_batches
from traderharness.data.errors import CancelledError
from traderharness.data.governance import ProviderCooldownError, QuotaExceededError

START, END = date(2022, 7, 20), date(2026, 9, 11)


class RangeProvider:
    batch_size = 20

    def __init__(self):
        self.calls = []

    def fetch(self, codes, start, end):
        self.calls.append((list(codes), start, end))
        return pd.DataFrame(dict(stock_code=codes, date=[start] * len(codes), pe_ttm=[None] * len(codes)))


class SnapshotProvider(RangeProvider):
    def cached_for_routing(self, day):
        return None


def router(root, *, range_provider=None, snapshots=None):
    from traderharness.data.valuation_source import CostAwareValuationProvider

    return CostAwareValuationProvider(root, range_provider=range_provider or RangeProvider(),
                                      snapshots=snapshots or SnapshotProvider())


def test_production_valuation_provider_selects_for_whole_request(tmp_path):
    from traderharness.data.management import production_updater

    provider = production_updater(tmp_path).providers['valuation']
    assert callable(getattr(provider, 'select_for_request', None))


def test_small_universe_long_history_selects_governed_range_and_reports_cost(tmp_path):
    source = router(tmp_path)
    codes = [f'{number:06}' for number in range(291)]
    selected = source.select_for_request(codes, START, END)
    assert selected is source.range_provider
    plan = source.selection_receipt
    assert plan['securities'] == 291 and plan['sessions'] == 1008
    assert plan['baostock_request_floor'] == 337
    assert plan['zzshare_request_floor'] == 2016
    assert plan['selected'] == 'baostock_range'
    assert plan['estimate_kind'] == 'request_floor_not_duration_guarantee'
    assert not selected.calls


def test_full_market_short_window_keeps_snapshot_route_for_every_25_stock_batch(tmp_path):
    source = router(tmp_path)
    codes = [f'{number:06}' for number in range(100)]
    seen = []
    result = collect_batches(tmp_path, 'valuation', dict(id='job'), source, codes,
                             date(2026, 9, 10), date(2026, 9, 11), checkpoint=lambda: None,
                             progress=lambda **values: seen.append(values), validate=lambda frame, batch: None)
    assert not source.range_provider.calls
    assert [len(codes) for codes, _, _ in source.snapshots.calls] == [25, 25, 25, 25]
    assert result.pe_ttm.isna().all()  # Routing never turns nulls into observations.
    assert result.attrs['valuation_route']['securities'] == 100
    assert any(item.get('valuation_route', {}).get('selected') == 'zzshare_daily' for item in seen)


def test_selection_checks_cancellation_before_any_provider_or_cache_read(tmp_path):
    source = router(tmp_path)
    with pytest.raises(CancelledError):
        source.select_for_request(['000001'], START, END, checkpoint=lambda: (_ for _ in ()).throw(CancelledError()))
    assert not source.range_provider.calls and not source.snapshots.calls


@pytest.mark.parametrize('error', [CancelledError(), ProviderCooldownError('baostock', 60),
                                 QuotaExceededError('spent'), ConnectionError('unavailable')])
def test_selected_provider_error_is_not_replaced_by_success_or_another_source(tmp_path, error):
    class FailedRange(RangeProvider):
        def fetch(self, *args):
            raise error

    source = router(tmp_path, range_provider=FailedRange())
    with pytest.raises(type(error)):
        source.fetch(['000001'], START, END)
    assert not source.snapshots.calls


def test_different_routes_do_not_reuse_each_others_batch_checkpoint(tmp_path):
    codes = [f'{number:06}' for number in range(100)]
    first = router(tmp_path)
    args = (tmp_path, 'valuation', dict(id='original'), first, codes, date(2026, 9, 11), date(2026, 9, 11))
    options = dict(checkpoint=lambda: None, progress=lambda **values: None, validate=lambda frame, batch: None)
    collect_batches(*args, **options)
    second = router(tmp_path)
    second.select_for_request = lambda *args, **kwargs: second.range_provider
    collect_batches(tmp_path, 'valuation', dict(id='retry', resume_origin='original'), second, codes,
                    date(2026, 9, 11), date(2026, 9, 11), **options)
    assert len(second.range_provider.calls) == 4
    identities = [json.loads(path.read_text())['identity'] for path in
                  (tmp_path / '.management/checkpoints/original/valuation').glob('*.json')]
    assert any('RangeProvider' in value for value in identities)
    assert any('SnapshotProvider' in value for value in identities)


def test_baostock_range_adds_real_source_contract_without_fabricating_observation(tmp_path, monkeypatch):
    from traderharness.data.update_providers import BaostockValuationProvider
    from traderharness.data.valuation_source import BaostockRangeValuationSource

    original = pd.DataFrame(dict(stock_code=['000001'], date=[START], pe_ttm=[None]))
    calls = []

    def fetch(self, codes, start, end, **kwargs):
        calls.append((codes, start, end, kwargs))
        return original.copy()

    monkeypatch.setattr(BaostockValuationProvider, 'fetch', fetch)
    result = BaostockRangeValuationSource().fetch(['000001'], START, END)
    assert calls == [(['000001'], START, END, {})]
    assert result.source.tolist() == ['baostock']
    assert 'query_history_k_data_plus' in result.source_contract.iloc[0]
    assert result.pe_ttm.isna().all()
    assert 'observed_at' not in result and 'query_receipt' not in result.attrs


def snapshot_cache(root, day):
    from traderharness.data.zzshare_source import ENDPOINT as DAILY_ENDPOINT
    from traderharness.data.zzshare_valuation import ENDPOINT, _digest

    quote = dict(ts_code='000001.SZ', trade_date=day.strftime('%Y%m%d'), open=10, high=10,
                 low=10, close=10, volume=100, turnover=1000, is_paused=0, is_st=0)
    quotes = [dict(code=200, data=dict(list=[quote], trade_date=day.strftime('%Y%m%d'),
                                     count=1, total=1, candle_mode=0))]
    valuation = dict(code=200, count=1, data=[dict(code='000001.SZ', trade_date=str(day),
                     pe_ratio=None, pb_ratio=1., ps_ratio=.5, turnover_ratio=1.2)])
    paths = (root / '.daily_shards/zzshare' / f'{day}.json',
             root / '.valuation_shards/zzshare' / f'{day}.json')
    for path, payload, endpoint in zip(paths, [quotes, valuation], [DAILY_ENDPOINT, ENDPOINT], strict=True):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(dict(version=1, date=str(day), endpoint=endpoint,
                                       page_size=6000, payload=payload, sha256=_digest(payload))))
    return paths


def offline_snapshots(root):
    from traderharness.data.zzshare_valuation import ZzshareValuationSource

    class OfflineDaily:
        cache = root / '.daily_shards/zzshare'

        def fetch_day(self, day):
            pytest.fail('a cost estimate or validated cache must not fetch daily data')

        def close(self):
            pass

    return ZzshareValuationSource(root, daily=OfflineDaily())


def test_validated_quote_and_valuation_cache_changes_route_without_network(tmp_path):
    day = date(2026, 9, 11)
    snapshot_cache(tmp_path, day)
    snapshots = offline_snapshots(tmp_path)
    source = router(tmp_path, snapshots=snapshots)
    selected = source.select_for_request(['000001'], day, day)
    assert selected is snapshots
    assert source.selection_receipt['zzshare_request_floor'] == 0
    assert source.selection_receipt['cached_zzshare_days'] == 1
    frame = selected.fetch(['000001'], day, day)
    assert frame.source.tolist() == ['zzshare_jq_valuation']
    assert frame.pe_ttm.isna().all() and snapshots.requests == 0


@pytest.mark.parametrize('mutation', ['digest', 'endpoint', 'quote_st', 'quote_missing', 'pages'])
def test_unverified_snapshot_cache_never_earns_cost_discount(tmp_path, mutation):
    from traderharness.data.zzshare_valuation import _digest

    day = date(2026, 9, 11)
    quote_path, value_path = snapshot_cache(tmp_path, day)
    path = quote_path if mutation.startswith('quote') else value_path
    record = json.loads(path.read_text())
    if mutation == 'quote_missing':
        path.unlink()
    else:
        if mutation == 'digest':
            record['sha256'] = 'invalid'
        elif mutation == 'endpoint':
            record['endpoint'] = 'different'
        elif mutation == 'quote_st':
            record['payload'][0]['data']['list'][0]['is_st'] = None
            record['sha256'] = _digest(record['payload'])
        else:
            record['payload']['has_more'] = True
            record['sha256'] = _digest(record['payload'])
        path.write_text(json.dumps(record))
    source = router(tmp_path, snapshots=offline_snapshots(tmp_path))
    assert source.select_for_request(['000001'], day, day) is source.range_provider
    assert source.selection_receipt['cached_zzshare_days'] == 0
    assert source.selection_receipt['zzshare_request_floor'] == 2


def test_absent_valuation_cache_does_not_decode_unusable_daily_cache(tmp_path, monkeypatch):
    from traderharness.data import zzshare_valuation

    day = date(2026, 9, 11)
    _, value = snapshot_cache(tmp_path, day)
    value.unlink()
    monkeypatch.setattr(zzshare_valuation, 'read_state_text', lambda path: pytest.fail('unnecessary decode'))
    assert offline_snapshots(tmp_path).cached_for_routing(day) is None


def test_snapshot_cancellation_never_activates_legacy_fallback(tmp_path):
    snapshots = offline_snapshots(tmp_path)
    snapshots.fallback = RangeProvider()
    snapshots.checkpoint = lambda: (_ for _ in ()).throw(CancelledError())
    with pytest.raises(CancelledError):
        snapshots.fetch(['000001'], date(2026, 9, 11), date(2026, 9, 11))
    assert not snapshots.fallback.calls


def test_new_request_replaces_cancelled_cache_probe_callback(tmp_path):
    day = date(2026, 9, 11)
    snapshots = offline_snapshots(tmp_path)
    snapshots.checkpoint = lambda: (_ for _ in ()).throw(CancelledError())
    source = router(tmp_path, snapshots=snapshots)
    assert source.select_for_request(['000001'], day, day, checkpoint=lambda: None) is source.range_provider


@pytest.mark.parametrize('corrupt', [False, True])
def test_baostock_daily_cache_is_validated_and_reused_without_fetch(tmp_path, corrupt):
    from traderharness.data.daily_sources import DAILY_FIELDS, BaostockDailySource

    day = date(2026, 9, 11)
    payload = dict(fields=(DAILY_FIELDS + ',turn,peTTM,pbMRQ,psTTM,isST').split(','),
                   rows=[[str(day), 'sz.000001', '10', '10', '10', '10', '100', '1000', '1', '3',
                          '1.2', '', '1', '0.5', '0']])
    record = dict(version=1, date=str(day), endpoint='query_daily_history_k_AStock', payload=payload,
                  sha256='bad' if corrupt else BaostockDailySource._digest(payload))
    path = tmp_path / '.daily_shards/baostock_days' / f'{day}.json'
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(record))
    source = router(tmp_path)
    selected = source.select_for_request(['000001'], day, day)
    if corrupt:
        assert selected is source.range_provider
        assert source.selection_receipt['cached_baostock_days'] == 0
    else:
        assert source.selection_receipt['selected'] == 'baostock_cached_days'
        frame = selected.fetch(['000001'], day, day)
        assert frame.pe_ttm.isna().all() and frame.source.tolist() == ['baostock']
    assert not source.range_provider.calls


def test_validation_failure_leaves_no_successful_batch_checkpoint(tmp_path):
    source = router(tmp_path)

    def reject(frame, batch):
        assert frame.pe_ttm.isna().all()
        raise ValueError('unknown valuation remains a coverage failure')

    with pytest.raises(ValueError, match='coverage failure'):
        collect_batches(tmp_path, 'valuation', dict(id='failed'), source, ['000001'], START, END,
                        checkpoint=lambda: None, progress=lambda **values: None, validate=reject)
    assert not list((tmp_path / '.management').rglob('*.parquet'))


def test_cancel_during_provider_fetch_prevents_checkpoint_write(tmp_path):
    cancelled = []

    class CancelDuringFetch(RangeProvider):
        def fetch(self, *args):
            frame = super().fetch(*args)
            cancelled.append(True)
            return frame

    def checkpoint():
        if cancelled:
            raise CancelledError()

    source = router(tmp_path, range_provider=CancelDuringFetch())
    with pytest.raises(CancelledError):
        collect_batches(tmp_path, 'valuation', dict(id='cancelled'), source, ['000001'], START, END,
                        checkpoint=checkpoint, progress=lambda **values: None, validate=lambda frame, batch: None)
    assert not list((tmp_path / '.management').rglob('*.parquet'))


def test_cancel_during_reused_checkpoint_validation_does_not_refetch(tmp_path):
    source = router(tmp_path)
    args = (tmp_path, 'valuation', dict(id='original'), source, ['000001'], START, END)
    options = dict(checkpoint=lambda: None, progress=lambda **values: None)
    collect_batches(*args, **options, validate=lambda frame, batch: None)
    calls = len(source.range_provider.calls)
    with pytest.raises(CancelledError):
        collect_batches(*args, **options,
                        validate=lambda *args: (_ for _ in ()).throw(CancelledError()))
    assert len(source.range_provider.calls) == calls
