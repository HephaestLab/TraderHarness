from datetime import date
from decimal import Decimal

from traderharness.core.checkpoint import write_checkpoint


def test_settled_account_view_preserves_cash_positions_and_masks_symbols(tmp_path):
    from traderharness.codex.web_progress import read_web_progress, settled_accounts

    class Mask:
        def mask_obj(self, value):
            if isinstance(value, str):
                return value.replace('600001', 'SHM-000001')
            if isinstance(value, dict):
                return {self.mask_obj(k): self.mask_obj(v) for k, v in value.items()}
            if isinstance(value, list):
                return [self.mask_obj(v) for v in value]
            return value

    engine = {'completed_days': 1, 'completed_date': date(2024, 3, 14), 'agents': {'a': {
        'bus': {'total_days': 2, 'portfolio': {'cash': Decimal('800'),
            'positions': {'600001': {'stock_code': '600001', 'quantity': 20, 'avg_cost': Decimal('10')}},
            'equity_history': [(date(2024, 3, 14), Decimal('1020'))]},
            'trade_history': [{'stock_code': '600001', 'action': 'buy', 'quantity': 20, 'commission': Decimal('5')}],
            'conditional_orders': {}},
        'agent': {'day_results': [{'summary': '保留现金等待确认'}]},
    }}}
    view = settled_accounts(engine, Mask())
    path = tmp_path / 'engine-checkpoint.json'
    write_checkpoint(path, {'engine': engine, 'web_accounts': view})
    account = read_web_progress(path, 1000)['accounts']['a']
    assert account['cash'] == 800 and account['total_value'] == 1020
    assert account['positions'][0]['stock_code'] == 'SHM-000001'
    assert account['trades'][0]['commission'] == 5
    assert account['summary'] == '保留现金等待确认'
    assert '600001' not in str(account)
    assert engine['agents']['a']['bus']['portfolio']['positions']['600001']['quantity'] == 20


def test_live_activity_pages_omit_protocol_receipts_and_partial_lines(tmp_path):
    import json

    from traderharness.codex.web_progress import read_activity
    path = tmp_path / 'actions.jsonl'
    rows = [
        {'sequence': 1, 'type': 'response_accepted', 'agent_id': 'a', 'phase_token': 'private'},
        {'sequence': 2, 'type': 'sanitized_decision', 'agent_id': 'a', 'output': {'content': '等待确认'}},
        {'sequence': 3, 'type': 'tool_result', 'agent_id': 'b', 'tool': 'get_portfolio', 'result': {'cash': 100}},
        {'sequence': 4, 'type': 'sanitized_decision', 'agent_id': 'a',
         'discarded': True, 'output': {'content': 'discarded'}},
        {'sequence': 5, 'type': 'tool_result', 'agent_id': 'a', 'tool': 'get_news', 'result': []},
    ]
    path.write_text(''.join(json.dumps(r)+'\n' for r in rows) + '{"sequence":', encoding='utf-8')
    page = read_activity(path, before=None, agent_id='a', limit=1)
    assert [row['sequence'] for row in page['items']] == [5]
    assert page['next_before'] == 5
    older = read_activity(path, before=page['next_before'], agent_id='a', limit=1)
    assert [row['sequence'] for row in older['items']] == [2]
    assert older['next_before'] is None
    assert 'private' not in str(page) + str(older)
