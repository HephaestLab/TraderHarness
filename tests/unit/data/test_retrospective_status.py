import hashlib
import json
from datetime import date

import pandas as pd
import pytest

from traderharness.data.daily_coverage import daily_integrity
from traderharness.data.daily_status import confirmed_nontrading_days

DAY=date(2026,5,28)


def retrospective(root):
    folder=root/'.daily_shards/status'
    folder.mkdir(parents=True)
    capture=folder/'official-extracted.json'
    capture.write_text(json.dumps(dict(source='official PDF extract',fact='full session suspension')),encoding='utf-8')
    row=dict(stock_code='001331',status='full_session_suspension',start_date='2026-05-28',end_date='2026-06-26',
             published_date='2026-06-27',reason='official original full text reviewed',
             usage='coverage_only_retrospective_fact',reviewed_at='2026-10-15T10:00:00+08:00',documents=[dict(
                 url='https://static.cninfo.com.cn/finalpage/2026-06-27/1225390910.PDF',path=capture.name,
                 sha256=hashlib.sha256(capture.read_bytes()).hexdigest(),published_date='2026-06-27',
                 capture_kind='official_pdf_text_extraction',original_pdf_bytes_available=False,
                 locator='page1 paragraphs1-2; page2 finalparagraph',verified_at='2026-10-15T09:59:00+08:00')])
    path=folder/'confirmed.json'
    path.write_text(json.dumps(dict(version=1,records=[row])),encoding='utf-8')
    return path,row


def test_retrospective_nontrading_fact_requires_explicit_local_coverage_opt_in(tmp_path):
    retrospective(tmp_path)
    assert confirmed_nontrading_days(tmp_path,DAY,DAY)=={}
    assert confirmed_nontrading_days(tmp_path,DAY,DAY,include_retrospective=True)=={'001331':{DAY}}
    # It never becomes an agent-facing/PIT status merely because time advances.
    assert confirmed_nontrading_days(tmp_path,date(2026,6,30),date(2026,6,30))=={}


@pytest.mark.parametrize('field,value',[
    ('locator',''),('published_date',''),('capture_kind','search_result_title'),
    ('original_pdf_bytes_available',True),('verified_at',''),
])
def test_retrospective_evidence_contract_rejects_incomplete_or_mislabelled_capture(tmp_path,field,value):
    path,row=retrospective(tmp_path)
    row['documents'][0][field]=value
    path.write_text(json.dumps(dict(version=1,records=[row])),encoding='utf-8')
    with pytest.raises(ValueError,match='证据'):
        confirmed_nontrading_days(tmp_path,DAY,DAY,include_retrospective=True)


def test_retrospective_fact_does_not_make_nan_daily_candles_valid(tmp_path):
    retrospective(tmp_path)
    pd.DataFrame([dict(stock_code='001331',date=pd.Timestamp(DAY),open=10.,high=10.,low=10.,close=10.,
                       volume=float('nan'),amount=float('nan'))]).to_parquet(tmp_path/'daily.parquet')
    assert daily_integrity(tmp_path,DAY,DAY)['invalid_daily_rows']==1


def test_retrospective_fact_rejects_an_interval_that_has_not_happened_by_review(tmp_path):
    path,row=retrospective(tmp_path)
    row['end_date']='2026-10-16'
    path.write_text(json.dumps(dict(version=1,records=[row])),encoding='utf-8')
    with pytest.raises(ValueError,match='证据'):
        confirmed_nontrading_days(tmp_path,DAY,DAY,include_retrospective=True)
