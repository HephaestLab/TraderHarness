import hashlib
import json
from datetime import date, datetime, timedelta

import pytest

from traderharness.data.daily_status import confirmed_nontrading_days, record_confirmed_suspensions

DAY = date(2024, 6, 3)
URL = 'https://static.cninfo.com.cn/finalpage/2024-06-05/official.PDF'


def capture(root):
    folder = root / '.daily_shards/status'
    folder.mkdir(parents=True)
    reviewed = datetime.now().astimezone()
    observed = (reviewed - timedelta(minutes=2)).isoformat()
    verified = (reviewed - timedelta(minutes=1)).isoformat()
    pdf = b'%PDF-1.7\n1 0 obj\n<<>>\nendobj\n%%EOF\n'
    text = b'Reviewed issuer600001: full-session suspension June3 throughJune4.'
    receipt = dict(method='GET', url=URL, status=200, observed_at=observed,
                   sha256=hashlib.sha256(pdf).hexdigest())
    document = dict(url=URL, path='extracted.txt', sha256=hashlib.sha256(text).hexdigest(),
                    published_date='2024-06-05', capture_kind='official_pdf_text_extraction',
                    original_pdf_bytes_available=True, verified_at=verified, locator='PDFp1statusparagraph',
                    original_pdf_path='original.pdf', original_pdf_sha256=hashlib.sha256(pdf).hexdigest(),
                    original_pdf_request_receipt_path='original-request.json',
                    original_pdf_observed_at=observed)
    row = dict(stock_code='600001', status='full_session_suspension', start_date='2024-06-03',
               end_date='2024-06-04', published_date='2024-06-05',
               usage='coverage_only_retrospective_fact', reviewed_at=reviewed.isoformat(),
               reason='Reviewed exact issuer official full-text bounded suspension.', documents=[document])
    return folder, row, pdf, text, receipt


def store(folder, row, pdf, text, receipt):
    (folder / 'original.pdf').write_bytes(pdf)
    (folder / 'extracted.txt').write_bytes(text)
    original = json.dumps(receipt).encode()
    (folder / 'original-request.json').write_bytes(original)
    row['documents'][0]['original_pdf_request_receipt_sha256'] = hashlib.sha256(original).hexdigest()


def test_retained_original_pdf_and_extraction_are_only_local_retrospective_facts(tmp_path):
    folder, row, pdf, text, receipt = capture(tmp_path)
    store(folder, row, pdf, text, receipt)
    record_confirmed_suspensions(tmp_path, [row])
    assert confirmed_nontrading_days(tmp_path, DAY, date(2024, 6, 4)) == {}
    assert confirmed_nontrading_days(tmp_path, DAY, date(2024, 6, 4), include_retrospective=True) == {
        '600001': {DAY, date(2024, 6, 4)}}


@pytest.mark.parametrize('offset', ['+08:00', '+00:00'])
def test_pdf_publication_and_capture_use_market_day_at_utc_midnight_boundary(tmp_path, offset):
    folder, row, pdf, text, receipt = capture(tmp_path)
    zone = datetime.fromisoformat('2024-06-05T01:00:00' + offset).tzinfo
    stamp = datetime.fromisoformat('2024-06-05T01:00:00+08:00')
    document = row['documents'][0]
    receipt['observed_at'] = document['original_pdf_observed_at'] = stamp.astimezone(zone).isoformat()
    document['verified_at'] = (stamp + timedelta(minutes=1)).astimezone(zone).isoformat()
    row['reviewed_at'] = (stamp + timedelta(minutes=2)).astimezone(zone).isoformat()
    store(folder, row, pdf, text, receipt)
    record_confirmed_suspensions(tmp_path, [row])
    assert confirmed_nontrading_days(tmp_path, DAY, date(2024, 6, 4), include_retrospective=True) == {
        '600001': {DAY, date(2024, 6, 4)}}


def test_existing_text_only_false_contract_is_unchanged(tmp_path):
    folder, row, pdf, text, receipt = capture(tmp_path)
    document = row['documents'][0]
    document['original_pdf_bytes_available'] = False
    for key in list(document):
        if key.startswith('original_pdf_') and key != 'original_pdf_bytes_available':
            del document[key]
    (folder / 'extracted.txt').write_bytes(text)
    record_confirmed_suspensions(tmp_path, [row])
    assert confirmed_nontrading_days(tmp_path, DAY, DAY) == {}
    assert confirmed_nontrading_days(tmp_path, DAY, DAY, include_retrospective=True) == {'600001': {DAY}}


def test_each_original_observation_binds_its_own_document_publication(tmp_path):
    folder, row, pdf, text, receipt = capture(tmp_path)
    document = row['documents'][0]
    receipt['observed_at'] = document['original_pdf_observed_at'] = '2024-06-05T20:00:00+08:00'
    document['verified_at'] = '2024-06-05T21:00:00+08:00'
    store(folder, row, pdf, text, receipt)
    second = dict(document, url=URL.replace('official.PDF', 'progress.PDF'),
                  published_date='2024-06-06', original_pdf_path='progress.pdf',
                  original_pdf_request_receipt_path='progress-request.json',
                  original_pdf_observed_at='2024-06-06T20:00:00+08:00',
                  verified_at='2024-06-06T21:00:00+08:00')
    request = json.dumps(dict(receipt, url=second['url'], observed_at=second['original_pdf_observed_at'])).encode()
    (folder / 'progress.pdf').write_bytes(pdf)
    (folder / 'progress-request.json').write_bytes(request)
    second['original_pdf_request_receipt_sha256'] = hashlib.sha256(request).hexdigest()
    row['documents'].append(second)
    row['published_date'] = '2024-06-06'
    record_confirmed_suspensions(tmp_path, [row])
    assert confirmed_nontrading_days(tmp_path, DAY, date(2024, 6, 4), include_retrospective=True) == {
        '600001': {DAY, date(2024, 6, 4)}}


def test_retained_original_cannot_be_relabelled_as_point_in_time_fact(tmp_path):
    folder, row, pdf, text, receipt = capture(tmp_path)
    store(folder, row, pdf, text, receipt)
    row['usage'] = 'point_in_time_status'
    with pytest.raises(ValueError, match='证据'):
        record_confirmed_suspensions(tmp_path, [row])


@pytest.mark.parametrize('missing', [
    'original_pdf_path', 'original_pdf_sha256', 'original_pdf_request_receipt_path',
    'original_pdf_request_receipt_sha256', 'original_pdf_observed_at',
])
def test_retained_original_requires_each_bound_capture_field(tmp_path, missing):
    folder, row, pdf, text, receipt = capture(tmp_path)
    store(folder, row, pdf, text, receipt)
    del row['documents'][0][missing]
    with pytest.raises(ValueError, match='证据'):
        record_confirmed_suspensions(tmp_path, [row])


@pytest.mark.parametrize('file', ['original.pdf', 'extracted.txt', 'original-request.json'])
def test_retained_pdf_text_and_request_tampering_are_rejected(tmp_path, file):
    folder, row, pdf, text, receipt = capture(tmp_path)
    store(folder, row, pdf, text, receipt)
    with (folder / file).open('ab') as stream:
        stream.write(b' changed')
    with pytest.raises(ValueError, match='证据'):
        record_confirmed_suspensions(tmp_path, [row])


@pytest.mark.parametrize('field', ['original_pdf_path', 'original_pdf_request_receipt_path'])
def test_original_capture_paths_cannot_escape_status_root(tmp_path, field):
    folder, row, pdf, text, receipt = capture(tmp_path)
    store(folder, row, pdf, text, receipt)
    source = folder / row['documents'][0][field]
    external = folder.parent / source.name
    external.write_bytes(source.read_bytes())
    row['documents'][0][field] = '../' + source.name
    with pytest.raises(ValueError, match='证据'):
        record_confirmed_suspensions(tmp_path, [row])


@pytest.mark.parametrize('change', [
    'not_pdf', 'not_get', 'http_denial', 'partial_http', 'wrong_url', 'unbound_pdf_sha',
    'naive_observation', 'future_observation', 'different_doc_observation', 'verified_before_capture',
])
def test_retained_original_rejects_unproved_transport_or_observation(tmp_path, change):
    folder, row, pdf, text, receipt = capture(tmp_path)
    document = row['documents'][0]
    if change == 'not_pdf':
        pdf = b'<html>not an original PDF</html>'
        document['original_pdf_sha256'] = receipt['sha256'] = hashlib.sha256(pdf).hexdigest()
    elif change == 'not_get':
        receipt['method'] = 'POST'
    elif change == 'http_denial':
        receipt['status'] = 403
    elif change == 'partial_http':
        receipt['status'] = 206
    elif change == 'wrong_url':
        receipt['url'] = URL.replace('official.PDF', 'other.PDF')
    elif change == 'unbound_pdf_sha':
        receipt['sha256'] = '0' * 64
    elif change == 'naive_observation':
        stamp = datetime.fromisoformat(receipt['observed_at']).replace(tzinfo=None).isoformat()
        receipt['observed_at'] = document['original_pdf_observed_at'] = stamp
    elif change == 'future_observation':
        receipt['observed_at'] = document['original_pdf_observed_at'] = (
            datetime.now().astimezone() + timedelta(days=1)).isoformat()
    elif change == 'different_doc_observation':
        document['original_pdf_observed_at'] = (
            datetime.fromisoformat(receipt['observed_at']) - timedelta(seconds=1)).isoformat()
    elif change == 'verified_before_capture':
        document['verified_at'] = (
            datetime.fromisoformat(receipt['observed_at']) - timedelta(seconds=1)).isoformat()
    store(folder, row, pdf, text, receipt)
    with pytest.raises(ValueError, match='证据'):
        record_confirmed_suspensions(tmp_path, [row])
