"""Read-only paper disclosures, derived exclusively from acknowledged records."""
from __future__ import annotations

import json
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path

import pyarrow.parquet as pq


@lru_cache(maxsize=64)
def _latest(path: str, column: str, modified: int, size: int):
    metadata = pq.read_metadata(path)
    index = metadata.schema.names.index(column)
    values = []
    for i in range(metadata.num_row_groups):
        stats = metadata.row_group(i).column(index).statistics
        if stats and stats.has_min_max:
            values.append(str(stats.max)[:10])
        else:
            # Older parquet writers may omit statistics. Read only this column.
            table = pq.read_table(path, columns=[column])
            import pyarrow.compute as pc
            value = pc.max(table[column]).as_py()
            return str(value)[:10] if value is not None else None
    return max(values) if values else None


def source_coverage(root: Path, as_of: str):
    try:
        target = date.fromisoformat(as_of)
    except ValueError:
        target = date.today()
    from traderharness.core.calendar import TradingCalendar
    calendar = TradingCalendar(strict=True)
    expected = calendar.prev_trading_day(target)
    sources = []
    for key, filename, column, label in (
        ('daily', 'daily.parquet', 'date', '研究日线'),
        ('valuation', 'valuation.parquet', 'date', '估值'),
        ('news', 'news_cls.parquet', 'display_time', '本地新闻'),
        ('announcements', 'announcements.parquet', 'announcement_time', '公告'),
    ):
        path = root / filename
        try:
            stat = path.stat()
            latest = _latest(str(path), column, stat.st_mtime_ns, stat.st_size)
            threshold = str(expected if key in {'daily', 'valuation'} else target - timedelta(days=3))
            status = 'missing' if not latest else 'stale' if latest < threshold else 'available'
            detail = ('本地文件可读；日期范围不等于每个证券和查询都完整。' if status == 'available'
                      else '数据尚未覆盖近期研究区间，不能将查询为空解释为市场没有信息。')
        except (OSError, ValueError, TypeError):
            latest, status, detail = None, 'missing', '文件缺失或无法读取。'
        sources.append({'key': key, 'label': label, 'latest': latest, 'status': status, 'detail': detail})
    return sources


def saved_display(directory: Path):
    """Recover display evidence; never use it as a matching or portfolio source."""
    from traderharness.codex.executor_store import read_json
    saved = read_json(directory / 'display.json', {})
    if saved.get('snapshot'):
        return saved
    # Upgrade old accounts: scan newest journals backwards, without loading the
    # complete event history into memory. A torn tail cannot erase older evidence.
    for path in sorted((directory / 'events').glob('*.jsonl'), key=lambda p: p.stat().st_mtime_ns, reverse=True):
        with path.open('rb') as stream:
            stream.seek(0, 2)
            position, pending = stream.tell(), b''
            while position:
                size = min(position, 65536)
                position -= size
                stream.seek(position)
                chunks = (stream.read(size) + pending).split(b'\n')
                pending = chunks.pop(0) if position else b''
                for line in reversed(chunks):
                    try:
                        event = json.loads(line)
                    except (ValueError, UnicodeDecodeError):
                        continue
                    if event.get('type') == 'paper_snapshot':
                        return {'snapshot': event['data']}
    return saved


def analysis(document, root, selected=None, offset=0, limit=200):
    state = document.get('state') or {}
    agent = state.get('agent') or {}
    steps = (agent.get('trajectory') or {}).get('steps') or []
    memory = agent.get('memory_events') or []
    dates = sorted({str(x.get('date')) for x in steps + memory if x.get('date')})
    selected = selected or (dates[-1] if dates else str(state.get('current_date') or ''))
    # Do not show duplicate llm_exchange envelopes as independent decisions.
    indices = [i for i, row in enumerate(steps) if str(row.get('date')) == selected
               and row.get('type') != 'llm_exchange']
    rows = [{'id': f"paper-{document['id']}-decision-{i}", 'index': i, 'data': steps[i]}
            for i in indices[offset:offset + limit]]
    summary = next((m.get('summary', '') for m in reversed(memory) if str(m.get('date')) == selected), '')
    return {'account_id': document['id'], 'revision': document['revision'], 'date': selected, 'dates': dates,
            'items': rows, 'offset': offset, 'total': len(indices),
            'next_offset': offset + len(rows) if offset + len(rows) < len(indices) else None,
            'summary': summary, 'coverage': (state.get('coverage_history') or {}).get(selected),
            'data_sources': source_coverage(root, selected or str(date.today())),
            'data_scope': ('当前本地文件覆盖；历史决策仍以当时保存的工具回执为准。'
                           '盘中新快讯单独更新，不代表近三日新闻完整。')}
