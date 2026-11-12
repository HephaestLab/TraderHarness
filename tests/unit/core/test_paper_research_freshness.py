from datetime import date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pandas as pd
import pytest

from traderharness.core.paper_execution import MARKET_TIMEZONE
from traderharness.core.paper_runner import PaperRunConfig, PaperTradingRunner
from traderharness.core.portfolio import Portfolio
from traderharness.data.news_data_manager import NewsDataManager
from traderharness.tools.news import handle_get_narrative_news
from traderharness.tools.registry import ToolContext


@pytest.mark.asyncio
async def test_premarket_news_requests_prior_visible_period_not_future_open():
    requests = []
    class News:
        def fetch_latest(self, start, end):
            requests.append((start, end))
            assert start < end
            assert start == datetime(2026, 9, 7)
            return pd.DataFrame({'id':['visible','future'], 'content':['央行盘前消息','未来消息'],
                                 'display_time':pd.to_datetime(['2026-09-10 08:55','2026-09-10 09:05'])})
    runner = PaperTradingRunner(PaperRunConfig(session_id='test', agents=[], session_date=date(2026,9,10)))
    runner._news_provider=News()
    ctx=ToolContext(current_date=date(2026,9,10),current_phase='pre_market',portfolio=Portfolio(Decimal('10000')),
                    initial_cash=Decimal('10000'),_bus=SimpleNamespace(_news_manager=NewsDataManager()),
                    tool_call_cache={'watchlist':{}})
    await runner._emit_news('a','A',ctx,'pre_market',datetime(2026,9,10,9))
    assert ctx.tool_call_cache['_news_data']['content'].tolist()==['央行盘前消息']
    # A delayed poll's wall-clock time must not become a future query boundary.
    runner._last_news_poll = datetime.now(MARKET_TIMEZONE) - timedelta(minutes=5)
    await runner._emit_news('a','A',ctx,'pre_market',datetime(2026,9,10,9))
    assert ctx.tool_call_cache['_news_data']['content'].tolist()==['央行盘前消息']
    assert requests == [(datetime(2026, 9, 7), datetime(2026, 9, 10, 9))] * 2


@pytest.mark.asyncio
async def test_empty_live_text_query_discloses_stale_cache_instead_of_no_news():
    ctx=SimpleNamespace(current_date=date(2026,9,10),tool_contract_version='v13',
        tool_call_cache={'_market_as_of':datetime(2026,9,10,9),
                        '_news_data':pd.DataFrame({'display_time':pd.to_datetime(['2026-07-31']),
                                                  'content':['旧新闻']})})
    result=await handle_get_narrative_news({},ctx)
    assert result['success'] is False
    assert result['data_quality']['status']=='unavailable'
    assert result['data_quality']['latest']=='2026-07-31'
    # Historical replay contract retains its original empty-query semantics.
    ctx.tool_call_cache.pop('_market_as_of')
    ctx.tool_call_cache.pop('_narrative_news_cache',None)
    assert (await handle_get_narrative_news({},ctx))['count']==0
