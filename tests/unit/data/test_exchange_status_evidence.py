import copy
import hashlib
import json
from datetime import date, datetime, timedelta

import pandas as pd
import pytest

from traderharness.data.daily_coverage import daily_integrity
from traderharness.data.daily_status import confirmed_nontrading_days, record_confirmed_suspensions

DAY = date(2026, 5, 29)
URL = 'https://query.sse.com.cn/commonSoaQuery.do'


def capture(root):
    folder = root / '.daily_shards/status'
    folder.mkdir(parents=True)
    source = dict(productCode='600608', productName='*ST沪科', startStopDate='20260430',
                  endStopDate='20260605', controlType='TR', type='LXTP', stopTime='', stopReason='重要公告')
    payload = dict(sqlId='GW_PL_JYTS_TFPXX', isPagination='true', actionErrors=[], fieldErrors={},
                   result=[source], pageHelp=dict(data=[source], total=1, pageCount=1, pageNo=1, pageSize=2000))
    receipt = dict(method='GET', url=URL, status=200, observed_at='2026-10-15T19:00:00+08:00',
                   params={'isPagination': 'true', 'sqlId': 'GW_PL_JYTS_TFPXX', 'productCode': '',
                           'keyWords': '', 'startStopDate': '20260529', 'endStopDate': '20260529',
                           'pageHelp.pageSize': '2000', 'pageHelp.pageNo': '1'})
    row = dict(stock_code='600608', status='full_session_suspension', start_date='2026-04-30',
               end_date='2026-06-05', published_date='2026-10-15', availability_date='2026-10-15',
               original_publication_date_unknown=True, usage='coverage_only_retrospective_fact',
               reviewed_at='2026-10-15T19:01:00+08:00', reason='Reviewed official closed continuous suspension',
               documents=[dict(url=URL, path='response.json', request_receipt_path='receipt.json',
                               capture_kind='official_exchange_status_api',
                               verified_at=receipt['observed_at'])])
    return folder, row, payload, receipt


def install(folder, row, payload, receipt):
    raw = json.dumps(payload, ensure_ascii=False).encode()
    (folder / 'response.json').write_bytes(raw)
    digest = hashlib.sha256(raw).hexdigest()
    row['documents'][0]['sha256'] = receipt['sha256'] = digest
    original = json.dumps(receipt).encode()
    (folder / 'receipt.json').write_bytes(original)
    row['documents'][0]['request_receipt_sha256'] = hashlib.sha256(original).hexdigest()
    record_confirmed_suspensions(folder.parent.parent, [row])


def test_official_exchange_capture_only_exempts_explicit_local_coverage(tmp_path):
    folder, row, payload, receipt = capture(tmp_path)
    install(folder, row, payload, receipt)
    assert confirmed_nontrading_days(tmp_path, DAY, DAY) == {}
    assert confirmed_nontrading_days(tmp_path, DAY, DAY, include_retrospective=True) == {'600608': {DAY}}
    assert confirmed_nontrading_days(tmp_path, date(2026, 10, 15), date(2026, 10, 15)) == {}
    # The explicit end date is inclusive; the following session is not exempt.
    assert confirmed_nontrading_days(tmp_path, date(2026, 6, 5), date(2026, 6, 8),
                                    include_retrospective=True) == {'600608': {date(2026, 6, 5)}}
    # Status does not reclassify a malformed stored candle as valid.
    pd.DataFrame([dict(stock_code='600608', date=pd.Timestamp(DAY), open=10., high=10., low=10.,
                       close=10., volume=float('nan'), amount=float('nan'))]).to_parquet(tmp_path / 'daily.parquet')
    assert daily_integrity(tmp_path, DAY, DAY)['invalid_daily_rows'] == 1


@pytest.mark.parametrize('offset', ['+08:00', '+00:00'])
@pytest.mark.parametrize('availability', ['2026-10-15', '2026-10-14'])
def test_api_observation_cannot_move_availability_to_previous_utc_date(tmp_path, offset, availability):
    folder, row, payload, receipt = capture(tmp_path)
    zone = datetime.fromisoformat('2026-10-15T01:00:00' + offset).tzinfo
    stamp = datetime.fromisoformat('2026-10-15T01:00:00+08:00')
    receipt['observed_at'] = row['documents'][0]['verified_at'] = stamp.astimezone(zone).isoformat()
    row['reviewed_at'] = (stamp + timedelta(minutes=1)).astimezone(zone).isoformat()
    row['published_date'] = row['availability_date'] = availability
    if availability == '2026-10-14':
        with pytest.raises(ValueError):
            install(folder, row, payload, receipt)
    else:
        install(folder, row, payload, receipt)
        assert confirmed_nontrading_days(tmp_path, DAY, DAY, include_retrospective=True) == {'600608': {DAY}}


@pytest.mark.parametrize('change', [
    'wrong_query_day', 'range_query', 'wrong_identity', 'wrong_interval', 'partial_page',
    'mismatched_data', 'duplicate_identity', 'temporary', 'partial_session', 'other_security',
    'open_interval', 'future_interval', 'wrong_endpoint', 'wrong_sql', 'false_publication',
    'known_publication', 'pit_usage', 'request_failure', 'unbound_receipt', 'invalid_capture_time',
    'ambiguous_stock', 'unrelated_interval', 'wrong_filter', 'failed_response', 'wrong_raw_sql',
    'document_publication', 'response_path_escape', 'receipt_path_escape', 'noncanonical_date',
])
def test_exchange_capture_rejects_unsupported_or_misbound_proof(tmp_path, change):
    folder, row, payload, receipt = capture(tmp_path)
    target = payload['result'][0]
    if change == 'wrong_query_day':
        receipt['params']['startStopDate'] = receipt['params']['endStopDate'] = '20260701'
    elif change == 'range_query':
        receipt['params']['endStopDate'] = '20260530'
    elif change == 'wrong_identity':
        row['stock_code'] = '600421'
    elif change == 'wrong_interval':
        row['end_date'] = '2026-06-04'
    elif change == 'partial_page':
        payload['pageHelp'].update(total=2, pageCount=2)
    elif change == 'mismatched_data':
        payload['pageHelp']['data'] = []
    elif change == 'duplicate_identity':
        payload['result'].append(copy.deepcopy(target))
        payload['pageHelp']['data'] = payload['result']
        payload['pageHelp']['total'] = 2
    elif change == 'temporary':
        target['type'] = 'LSTP'
    elif change == 'partial_session':
        target['stopTime'] = 'AM'
    elif change == 'other_security':
        target['controlType'] = 'GB'
    elif change == 'open_interval':
        target['endStopDate'] = ''
    elif change == 'future_interval':
        target['endStopDate'] = '20261016'
        row['end_date'] = '2026-10-16'
    elif change == 'wrong_endpoint':
        receipt['url'] = row['documents'][0]['url'] = 'https://query.sse.com.cn/other.do'
    elif change == 'wrong_sql':
        receipt['params']['sqlId'] = 'UNRELATED_QUERY'
    elif change == 'false_publication':
        row['published_date'] = '2026-04-30'
    elif change == 'known_publication':
        row['original_publication_date_unknown'] = False
    elif change == 'pit_usage':
        row['usage'] = 'point_in_time_status'
    elif change == 'request_failure':
        receipt['status'] = 403
    elif change == 'unbound_receipt':
        receipt['observed_at'] = '2026-10-14T19:00:00+08:00'
    elif change == 'invalid_capture_time':
        receipt['observed_at'] = row['documents'][0]['verified_at'] = '2026-10-15T19:00:00'
    elif change == 'ambiguous_stock':
        duplicate = dict(target, type='LSTP')
        payload['result'].append(duplicate)
        payload['pageHelp']['data'] = payload['result']
        payload['pageHelp']['total'] = 2
    elif change == 'unrelated_interval':
        payload['result'].append(dict(target, productCode='600421', startStopDate='20260701', endStopDate='20260702'))
        payload['pageHelp']['data'] = payload['result']
        payload['pageHelp']['total'] = 2
    elif change == 'wrong_filter':
        receipt['params']['productCode'] = '600421'
    elif change == 'failed_response':
        payload['actionErrors'] = ['query failed']
    elif change == 'wrong_raw_sql':
        payload['sqlId'] = 'UNRELATED_QUERY'
    elif change == 'document_publication':
        row['documents'][0]['published_date'] = '2026-04-30'
    elif change == 'response_path_escape':
        row['documents'][0]['path'] = '../response.json'
    elif change == 'receipt_path_escape':
        row['documents'][0]['request_receipt_path'] = '../receipt.json'
    elif change == 'noncanonical_date':
        receipt['params']['startStopDate'] = receipt['params']['endStopDate'] = '2026529'
    with pytest.raises(ValueError, match='证据'):
        install(folder, row, payload, receipt)


@pytest.mark.parametrize('file', ['response.json', 'receipt.json'])
def test_exchange_capture_rejects_tampered_original_bytes(tmp_path, file):
    folder, row, payload, receipt = capture(tmp_path)
    install(folder, row, payload, receipt)
    with (folder / file).open('ab') as stream:
        stream.write(b' ')
    with pytest.raises(ValueError, match='证据'):
        confirmed_nontrading_days(tmp_path, DAY, DAY, include_retrospective=True)
