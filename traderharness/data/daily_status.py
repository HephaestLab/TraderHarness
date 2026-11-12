"""Audited, dated non-trading facts, kept separate from market candles.

Missing quotes never create a status. Only explicitly reviewed full-session
suspension evidence can remove the need for a candle; the original gap ledger
is retained. Source bytes and hashes remain available to audit the decision.
"""

import hashlib
import json
from datetime import date, datetime
from pathlib import Path
from urllib.parse import urlparse

from traderharness.core.calendar import TradingCalendar
from traderharness.core.checkpoint import read_state_text
from traderharness.data.delisting_coverage import MARKET_TIMEZONE
from traderharness.data.governance import atomic_json
from traderharness.data.stock_registry_loader import is_a_share_stock_code
from traderharness.data.write_lock import CanonicalWriteLock


def _evidence_bytes(folder, relative, digest):
    path = (folder / relative).resolve()
    if not path.is_relative_to(folder.resolve()):
        raise ValueError('停牌证据路径越界')
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError('停牌原始证据摘要不符')
    return raw


def _market_date(stamp):
    """Evidence dates denote exchange-local days, independent of capture offset."""
    if stamp.tzinfo is None or stamp.utcoffset() is None:
        raise ValueError('证据时间缺少时区')
    return stamp.astimezone(MARKET_TIMEZONE).date()


def _exchange_status_evidence(folder, row, doc, first, last, published, reviewed):
    """Validate a captured complete SSE snapshot, never a missing-quote inference.

    The endpoint has no original publication timestamp. Its observation date is
    only a conservative local availability date; this evidence is never PIT data.
    """
    url = 'https://query.sse.com.cn/commonSoaQuery.do'
    receipt = json.loads(_evidence_bytes(folder, doc['request_receipt_path'],
                                        doc['request_receipt_sha256']))
    observed = datetime.fromisoformat(receipt['observed_at'])
    observed_day = _market_date(observed)
    if (row.get('usage') != 'coverage_only_retrospective_fact'
            or row.get('original_publication_date_unknown') is not True
            or doc.get('published_date') or row.get('availability_date') != str(observed_day)
            or published != observed_day or observed > reviewed
            or doc['verified_at'] != receipt['observed_at']
            or receipt['method'] != 'GET' or receipt['status'] != 200
            or receipt['url'] != url or doc['url'] != url or receipt['sha256'] != doc['sha256']):
        raise ValueError('交易所 API 证据缺少保守观察日期、完整请求或回顾用途')
    params = receipt['params']
    required = {'isPagination', 'sqlId', 'productCode', 'keyWords', 'startStopDate',
                'endStopDate', 'pageHelp.pageSize', 'pageHelp.pageNo'}
    if (set(params) != required or params['sqlId'] != 'GW_PL_JYTS_TFPXX'
            or params['isPagination'] != 'true' or str(params['pageHelp.pageNo']) != '1'
            or params['keyWords'] != '' or params['productCode'] not in ('', row['stock_code'])
            or params['startStopDate'] != params['endStopDate']):
        raise ValueError('交易所 API 证据不是已验证的单日完整查询')
    query = datetime.strptime(params['startStopDate'], '%Y%m%d').date()
    if params['startStopDate'] != query.strftime('%Y%m%d'):
        raise ValueError('交易所 API 证据查询日格式无效')
    payload = json.loads(_evidence_bytes(folder, doc['path'], doc['sha256']))
    rows, page = payload['result'], payload['pageHelp']
    if (payload['sqlId'] != 'GW_PL_JYTS_TFPXX' or payload['isPagination'] != 'true'
            or payload.get('actionErrors') or payload.get('fieldErrors')
            or not isinstance(rows, list) or not rows or rows != page['data']
            or page['pageCount'] != 1 or page['pageNo'] != 1 or page['total'] != len(rows)
            or int(page['pageSize']) < len(rows) or int(params['pageHelp.pageSize']) < len(rows)):
        raise ValueError('交易所 API 证据分页不完整或返回失败')
    identities = []
    selected = []
    for source in rows:
        beginning = datetime.strptime(source['startStopDate'], '%Y%m%d').date()
        ending = (datetime.strptime(source['endStopDate'], '%Y%m%d').date()
                  if source['endStopDate'] else None)
        if beginning > query or (ending is not None and (query > ending or beginning > ending)):
            raise ValueError('交易所 API 证据与实际查询日期不相交')
        identities.append(tuple(source[key] for key in
                                ('productCode', 'startStopDate', 'endStopDate', 'controlType', 'type', 'stopTime')))
        if source['productCode'] == row['stock_code']:
            selected.append(source)
    if len(set(identities)) != len(rows) or len(selected) != 1:
        raise ValueError('交易所 API 证据身份或区间不唯一')
    source = selected[0]
    if (not row['stock_code'].startswith('6') or source['controlType'] != 'TR'
            or source['type'] != 'LXTP' or source['stopTime'] not in ('', 'WH')
            or source['startStopDate'] != first.strftime('%Y%m%d')
            or source['endStopDate'] != last.strftime('%Y%m%d')
            or not first <= query <= last <= observed_day):
        raise ValueError('交易所 API 证据不能证明该股票已发生的完整连续停牌区间')


def _retained_pdf_evidence(folder, doc, published, verified):
    """Bind a retained original to its actual request, separately from review."""
    raw = _evidence_bytes(folder, doc['original_pdf_path'], doc['original_pdf_sha256'])
    receipt = json.loads(_evidence_bytes(folder, doc['original_pdf_request_receipt_path'],
                                        doc['original_pdf_request_receipt_sha256']))
    observed = datetime.fromisoformat(receipt['observed_at'])
    if (not raw.startswith(b'%PDF-') or receipt.get('method') != 'GET'
            or receipt.get('status') != 200 or receipt.get('url') != doc['url']
            or receipt.get('sha256') != doc['original_pdf_sha256']
            or receipt['observed_at'] != doc['original_pdf_observed_at']
            or observed.tzinfo is None or observed > verified or published > _market_date(observed)):
        raise ValueError('保留的 PDF 原件证据缺少完整请求、绑定摘要或真实观察时间')


def _records(folder, value):
    if not isinstance(value, dict) or value.get('version') != 1 or not isinstance(value.get('records'), list):
        raise ValueError('全日停牌证据格式无效')
    final_trade_intervals = {}
    for row in value['records']:
        try:
            if isinstance(row, dict) and row.get('status') == 'post_final_trade_pre_delisting':
                from traderharness.data.post_final_trade import validate_post_final_trade

                result = validate_post_final_trade(Path(folder).parent.parent, folder, row)
                identity = (row['last_trading_date'], row['effective_delisting_date'], row['start_date'])
                if row['stock_code'] in final_trade_intervals and final_trade_intervals[row['stock_code']] != identity:
                    raise ValueError('conflicting official final-trade intervals')
                final_trade_intervals[row['stock_code']] = identity
                yield result
                continue
            code = row['stock_code']
            first, last, published = (date.fromisoformat(row[key])
                                      for key in ('start_date', 'end_date', 'published_date'))
            if (not isinstance(code, str) or not is_a_share_stock_code(code)
                    or row['status'] != 'full_session_suspension' or first > last
                    or not row['reason'] or not row['documents']):
                raise ValueError('缺少完整停牌状态或区间')
            usage = row.get('usage', 'point_in_time_status')
            if usage not in {'point_in_time_status', 'coverage_only_retrospective_fact'}:
                raise ValueError('停牌证据使用范围无效')
            retrospective = usage == 'coverage_only_retrospective_fact'
            if retrospective:
                reviewed = datetime.fromisoformat(row['reviewed_at'])
                if (reviewed.tzinfo is None or last > _market_date(reviewed)
                        or _market_date(reviewed) > datetime.now(MARKET_TIMEZONE).date()):
                    raise ValueError('回顾停牌证据缺少有效核验时间或区间尚未发生')
            for doc in row['documents']:
                if not isinstance(doc, dict):
                    raise ValueError('停牌证据文件格式无效')
                if doc.get('capture_kind') == 'official_exchange_status_api':
                    if not retrospective:
                        raise ValueError('交易所 API 证据只能用于本地回顾覆盖检查')
                    _exchange_status_evidence(folder, row, doc, first, last, published, reviewed)
                    continue
                if doc.get('published_date'):
                    published = max(published, date.fromisoformat(doc['published_date']))
                if doc.get('original_pdf_bytes_available') is True and not retrospective:
                    raise ValueError('保留的 PDF 原件提取证据只能用于本地回顾覆盖检查')
                if retrospective:
                    verified = datetime.fromisoformat(doc['verified_at'])
                    if (doc.get('capture_kind') != 'official_pdf_text_extraction'
                            or (doc.get('original_pdf_bytes_available') is not False
                                and doc.get('original_pdf_bytes_available') is not True)
                            or not doc.get('locator')
                            or not doc.get('published_date') or verified.tzinfo is None
                            or verified > reviewed
                            or date.fromisoformat(doc['published_date']) > _market_date(verified)):
                        raise ValueError('官方原文提取证据缺少真实捕获类型、定位、公开日期或核验时间')
                    if doc['original_pdf_bytes_available'] is True:
                        _retained_pdf_evidence(folder, doc, date.fromisoformat(doc['published_date']), verified)
                hostname = urlparse(doc['url']).hostname or ''
                if not any(hostname == domain or hostname.endswith('.' + domain)
                           for domain in ('sse.com.cn', 'szse.cn', 'cninfo.com.cn')):
                    raise ValueError('停牌证据不是交易所或法定披露来源')
                _evidence_bytes(folder, doc['path'], doc['sha256'])
            yield code, first, last, published, retrospective
        except (KeyError, TypeError, OSError, ValueError) as exc:
            raise ValueError(f'全日停牌证据无法验证: {exc}') from exc


def confirmed_nontrading_days(root, start, end, codes=None, *, include_retrospective=False):
    """Return only externally proved whole sessions, public by that session.

Publication dates have day resolution. Records published on the effective
session are conservatively usable from the next day to avoid intraday leakage.
Only local data coverage callers may explicitly include reviewed retrospective
facts. Those records are never returned through the default PIT read path and
must not be exposed to an historical decision Agent.
"""
    folder = Path(root) / '.daily_shards/status'
    try:
        value = json.loads(read_state_text(folder / 'confirmed.json'))
    except FileNotFoundError:
        return {}
    selected = set(codes or [])
    sessions = set(TradingCalendar(strict=True).get_trading_days(
        date.fromisoformat(str(start)), date.fromisoformat(str(end))))
    result = {}
    for code, first, last, published, retrospective in _records(folder, value):
        if retrospective and not include_retrospective:
            continue
        if not selected or code in selected:
            covered = {day for day in sessions if first <= day <= last and (retrospective or published < day)}
            if covered:
                result.setdefault(code, set()).update(covered)
    return result


def record_confirmed_suspensions(root, records):
    """Install reviewed source evidence atomically; never touch price or gaps.

    Document paths are relative to .daily_shards/status and must already contain
    the source bytes. Caller retains its extraction/review receipt separately.
    """
    folder = Path(root) / '.daily_shards/status'
    value = dict(version=1, records=list(records))
    list(_records(folder, value))
    with CanonicalWriteLock(root, lambda: None):
        try:
            previous = json.loads(read_state_text(folder / 'confirmed.json'))
        except FileNotFoundError:
            previous = dict(version=1, records=[])
        list(_records(folder, previous))
        by_key = {(row['stock_code'], row['start_date'], row['end_date'], row['published_date']): row
                  for row in previous['records'] + value['records']}
        value['records'] = list(by_key.values())
        list(_records(folder, value))
        atomic_json(folder / 'confirmed.json', value)
