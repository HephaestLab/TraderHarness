import { expect, it } from 'vitest';
import { describeTool } from './toolDisclosure';

it('distinguishes no matching news from unavailable data and preserves zero values', () => {
  expect(describeTool('get_narrative_news', {days:3}, {news:[],count:0}).detail).toContain('不能据此证明');
  expect(describeTool('get_narrative_news', {}, {success:false,error:'新闻源过期'}).title).toContain('未完成');
  const value = describeTool('get_narrative_market_overview', {}, {total_stocks:5000,up_count:0,down_count:4000});
  expect(value.detail).toContain('上涨 0');
});
it('explains a confirmed trade, its thesis and risk without presenting a rejected request as a fill', () => {
  const args={action:'buy',stock_code:'300663',reasoning:'板块扩散得到确认',decision_card:{theme_logic:'订单增长带动收入',invalidation:'主线扩散失效'}};
  const filled=describeTool('place_order',args,{success:true,action:'buy',price:8.3,quantity:100,total_cost:835,warning:'保护单创建失败'});
  expect(filled.title).toContain('买入已成交');
  expect(filled.detail).toContain('板块扩散得到确认');
  expect(filled.facts).toContainEqual({label:'失效条件',value:'主线扩散失效'});
  expect(filled.facts).toContainEqual({label:'执行警告',value:'保护单创建失败'});
  const rejected=describeTool('place_order',args,{success:false,error:'确认条件未触发'});
  expect(rejected.title).not.toContain('已成交');
  expect(rejected.detail).toContain('确认条件未触发');
});
it('extracts readable observations, purpose and exact tables instead of JSON', () => {
  const value = describeTool('get_business_segments', {stock_code:'300663'}, {segments:[{name:'银行',revenue_pct:'47.7%'}]});
  expect(value.title).toContain('300663');
  expect(value.table?.rows[0]).toContain('47.7%');
  expect(value.detail).toContain('主营');
  expect(describeTool('add_watchlist', {}, {reason:'等待板块扩散',total_watching:1}).detail).toContain('等待板块扩散');
});
