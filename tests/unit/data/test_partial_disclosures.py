import json
from datetime import date, datetime

import httpx
import pandas as pd
import pytest

from traderharness.data.disclosure_checkpoints import DisclosureJournal
from traderharness.data.live_minutes import MARKET_TIMEZONE
from traderharness.data.management import DataManagement

DAY=date(2026,9,30)


def staged_page(root):
    from traderharness.data.update_providers import CninfoAnnouncementsProvider

    item=dict(secCode='600519',announcementId='real-id',announcementTitle='真实已验证公告',
              announcementTime=int(datetime(2026,9,30,18,tzinfo=MARKET_TIMEZONE).timestamp()*1000))
    journal=DisclosureJournal('announcements','cninfo',DAY,DAY,root=root,resume_key='failed-job')
    journal.page([str(DAY),1],lambda:dict(totalAnnouncement=31,announcements=[item]),
                 lambda payload:pd.DataFrame(CninfoAnnouncementsProvider._parse_items(payload['announcements'])))
    return journal.folder


def test_verified_partial_pages_can_be_committed_but_never_publish_complete_coverage(tmp_path):
    from traderharness.data.disclosure_checkpoints import read_disclosure_coverage, validated_disclosure_partial

    folder=staged_page(tmp_path)
    frame=validated_disclosure_partial(tmp_path,folder,error='page 2 repeated page 1')

    class Provider:
        requires_collection_receipt=True

        def fetch(self,start,end,**options):
            return frame

    manager=DataManagement(tmp_path,launch=False)
    job=manager.create(['announcements'],str(DAY),str(DAY))
    manager.run(job['id'],providers={'announcements':Provider()})
    final=manager.get(job['id'])
    assert final['status']=='partial'
    assert final['results']['announcements']['rows_added']==1
    assert not final['results']['announcements']['collection_receipt']['complete']
    assert not read_disclosure_coverage(tmp_path,'announcements',DAY,DAY)['collection_complete']
    assert len(pd.read_parquet(tmp_path/'announcements.parquet'))==1


def test_modified_raw_partial_page_is_rejected(tmp_path):
    from traderharness.data.disclosure_checkpoints import validated_disclosure_partial

    folder=staged_page(tmp_path)
    next(folder.glob('*.raw.json')).write_text('{}')
    with pytest.raises(ValueError,match='摘要'):
        validated_disclosure_partial(tmp_path,folder,error='original pagination failure')


def test_rejected_raw_response_without_accepted_manifest_never_enters_partial(tmp_path):
    from traderharness.data.disclosure_checkpoints import validated_disclosure_partial

    folder=staged_page(tmp_path)
    (folder/'unaccepted.raw.json').write_text(json.dumps(dict(announcements=[dict(
        secCode='600519',announcementId='unaccepted-id',announcementTitle='must not enter')])))
    frame=validated_disclosure_partial(tmp_path,folder,error='rejected repeated page')
    assert len(frame)==1
    assert frame.iloc[0].title=='真实已验证公告'


def test_partial_does_not_trust_arbitrary_receipt_from_provider(tmp_path):
    folder=staged_page(tmp_path)
    journal=json.loads((folder/'collection.json').read_text())
    frame=pd.read_parquet(next(folder.glob('*.parquet')))
    frame.attrs['collection_receipt']=dict(journal,source_scope='validated_pages',complete=False,
                                           verified_page_manifests=[],failure='page 2 repeated')

    class Provider:
        requires_collection_receipt=True

        def fetch(self,start,end,**options):
            return frame

    manager=DataManagement(tmp_path,launch=False)
    job=manager.create(['announcements'],str(DAY),str(DAY))
    manager.run(job['id'],providers={'announcements':Provider()})
    assert manager.get(job['id'])['status']=='failed'
    assert not (tmp_path/'announcements.parquet').exists()


def test_cascade_retains_original_source_errors_when_committing_verified_partial(tmp_path):
    from traderharness.data.disclosure_checkpoints import validated_disclosure_partial
    from traderharness.data.eastmoney_disclosures import CascadingAnnouncementsProvider

    folder=staged_page(tmp_path)

    class Primary:
        def fetch(self,*args,**kwargs):
            raise ValueError('page 101 repeated page 1')

        def partial(self,*args,**kwargs):
            return validated_disclosure_partial(tmp_path,folder,error='page 101 repeated page 1')

    class Backup:
        def fetch(self,*args,**kwargs):
            raise httpx.ReadTimeout('backup timeout')

    frame=CascadingAnnouncementsProvider(primary=Primary(),fallback=Backup()).fetch(DAY,DAY)
    receipt=frame.attrs['collection_receipt']
    assert receipt['primary_error']['message']=='page 101 repeated page 1'
    assert receipt['fallback_error']['message']=='backup timeout'
    assert receipt['source_scope']=='validated_pages'
    assert receipt['complete'] is False


def test_cancellation_during_backup_never_recovers_a_partial_result():
    from traderharness.data.eastmoney_disclosures import CascadingAnnouncementsProvider
    from traderharness.data.errors import CancelledError

    class Primary:
        def fetch(self,*args,**kwargs):
            raise ValueError('primary incomplete')

        def partial(self,*args,**kwargs):
            raise AssertionError('must honor cancellation before recovering files')

    class Backup:
        def fetch(self,*args,**kwargs):
            raise CancelledError()

    with pytest.raises(CancelledError):
        CascadingAnnouncementsProvider(primary=Primary(),fallback=Backup()).fetch(DAY,DAY)
