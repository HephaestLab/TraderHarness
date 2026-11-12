"""Read committed UI progress without consuming or changing an Agent turn."""
from __future__ import annotations

import copy
import json
import math
from functools import lru_cache
from pathlib import Path

from traderharness.core.checkpoint import read_checkpoint
from traderharness.core.live_feed import LiveFeed


def settled_accounts(engine: dict, entity_masker=None) -> dict:
    """Project the completed boundary only; never read prices beyond that boundary."""
    accounts = {}
    for agent_id, state in engine['agents'].items():
        bus = state['bus']
        portfolio = bus['portfolio']
        days = state.get('agent', {}).get('day_results', [])
        value = {
            'source': 'settled', 'date': str(engine['completed_date']),
            'cash': portfolio['cash'],
            'total_value': portfolio['equity_history'][-1][1] if portfolio['equity_history'] else portfolio['cash'],
            'positions': list(portfolio.get('positions', {}).values()),
            'position_count': len(portfolio.get('positions', {})),
            'trades': bus.get('trade_history', [])[-200:],
            'trade_count': len(bus.get('trade_history', [])),
            'orders': list(bus.get('conditional_orders', {}).values())[-64:],
            'summary': days[-1].get('summary', '') if days else '',
        }
        value = LiveFeed._json_value(value)
        accounts[str(agent_id)] = entity_masker.mask_obj(value) if entity_masker is not None else value
    return accounts


def read_activity(path: Path, *, before: int | None, agent_id: str | None, limit: int = 40) -> dict:
    """Read masked committed evidence, excluding raw receipts and torn appends."""
    selected = []
    limit = max(1, min(100, limit))
    if not path.exists():
        return {'items': [], 'next_before': None}
    with path.open(encoding='utf-8') as stream:
        for line in stream:
            if not line.endswith('\n'):
                break
            try:
                action = json.loads(line)
            except ValueError:
                continue
            seq = action.get('sequence', 0)
            if before is not None and seq >= before:
                break
            if action.get('discarded') or (agent_id and action.get('agent_id') != agent_id):
                continue
            if action.get('type') not in {'sanitized_decision', 'tool_result', 'run_terminal'}:
                continue
            # Keep a bounded page even for a multi-month action journal.
            selected.append({key: action[key] for key in (
                'sequence', 'type', 'recorded_at', 'agent_id', 'date', 'phase', 'sub_window',
                'output', 'tool', 'result', 'error', 'status',
            ) if key in action})
            if len(selected) > limit + 1:
                selected.pop(0)
    page = list(reversed(selected[-limit:]))
    return {'items': page, 'next_before': page[-1]['sequence'] if len(selected) > limit else None}


@lru_cache(maxsize=32)
def _read_progress(path: str, mtime_ns: int, size: int, initial_cash: float) -> dict:
    del mtime_ns, size  # Cache keys identify the atomically replaced checkpoint.
    saved = read_checkpoint(Path(path))
    engine = saved["engine"]
    equity = {}
    returns = {}
    total_days = 0
    for agent_id, state in engine["agents"].items():
        bus = state["bus"]
        total_days = max(total_days, int(bus["total_days"]))
        points = [[str(day), float(value)] for day, value in bus["portfolio"]["equity_history"]]
        if not all(math.isfinite(value) for _, value in points):
            raise ValueError("Non-finite committed equity")
        equity[str(agent_id)] = points
        if points and initial_cash > 0:
            returns[str(agent_id)] = (points[-1][1] - initial_cash) / initial_cash * 100
    accounts = saved.get('web_accounts', {})
    if not accounts:
        # Legacy checkpoints did not save a masked account projection. Expose
        # scalar balances without leaking canonical position identities.
        for agent_id, state in engine['agents'].items():
            portfolio = state['bus']['portfolio']
            days = state.get('agent', {}).get('day_results', [])
            accounts[agent_id] = {
                'source': 'settled', 'date': str(engine['completed_date']),
                'cash': float(portfolio['cash']) if 'cash' in portfolio else None,
                'total_value': equity[agent_id][-1][1] if equity[agent_id] else None,
                'position_count': len(portfolio.get('positions', {})),
                'positions': [] if not portfolio.get('positions') else None,
                'trade_count': len(state['bus'].get('trade_history', [])),
                'summary': days[-1].get('summary', '') if days else '',
            }
    return {
        "completed_days": int(engine["completed_days"]), "total_days": total_days,
        "date": str(engine["completed_date"]), "equity": equity, "returns_pct": returns,
        'accounts': accounts,
    }


def read_web_progress(path: Path, initial_cash: float) -> dict | None:
    try:
        stamp = path.stat()
        return copy.deepcopy(_read_progress(str(path), stamp.st_mtime_ns, stamp.st_size, initial_cash))
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError, OverflowError):
        return {"error": "已完成交易日的进度记录不可读，请检查运行恢复状态。"}
