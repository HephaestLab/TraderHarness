import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { LiveWorkspace } from './LiveWorkspace';
import { api } from '../api';
import { MemoryRouter } from 'react-router-dom';

vi.mock('../api', () => ({ api: { runActivity: vi.fn().mockResolvedValue({items: [], next_before: null}) } }));

it('preserves the research reading position until new evidence is explicitly requested',()=>{
  const props={run:{id:'stream',status:'running' as const,created_at:'',agents:['a']},context:{status:'running' as const,date:null,dayIndex:-1,totalDays:2,agents:[{id:'a',name:'A',color:'#55cbaa'}],equity:{}}};
  const first={sequence:1,ts:1,type:'llm_response',data:{agent_id:'a',output:{content:'已有判断'}}};
  const view=render(<LiveWorkspace {...props} events={[first]}/>);
  fireEvent.click(screen.getByRole('tab',{name:'决策与研究'}));
  const newer={sequence:2,ts:2,type:'llm_response',data:{agent_id:'a',output:{content:'最新判断'}}};
  view.rerender(<LiveWorkspace {...props} events={[first,newer]}/>);
  expect(document.querySelector('.lr-research')?.textContent).not.toContain('最新判断');
  fireEvent.click(screen.getByRole('button',{name:'新增 1 条 · 查看最新'}));
  expect(document.querySelector('.lr-research')?.textContent).toContain('最新判断');
});

it('loads history before the oldest socket evidence instead of repeating overlapping pages', async () => {
  const activity = vi.mocked(api.runActivity);
  activity.mockClear();
  activity.mockResolvedValue({items:[],next_before:26});
  render(<LiveWorkspace run={{id:'paging',status:'running',created_at:'',agents:['a'],decision_provider:'codex_host'}}
    context={{status:'running',date:null,dayIndex:-1,totalDays:2,agents:[{id:'a',name:'A',color:'#55cbaa'}],equity:{}}}
    events={Array.from({length:65},(_,index)=>({sequence:index+1,ts:0,type:'llm_response',data:{agent_id:'a',output:{content:`Decision ${index+1}`}}}))}/>);
  fireEvent.click(screen.getByRole('tab',{name:'决策与研究'}));
  await waitFor(()=>expect(activity).toHaveBeenCalledTimes(1));
  await waitFor(()=>expect(screen.queryByRole('status')).not.toBeInTheDocument());
  fireEvent.click(screen.getByRole('button',{name:'加载更早记录'}));
  fireEvent.click(screen.getByRole('button',{name:'加载更早记录'}));
  await waitFor(()=>expect(activity).toHaveBeenLastCalledWith('paging','a',1));
});

it('shows account state and lets users inspect actual decision and tool details while running', async () => {
  render(<LiveWorkspace run={{ id: 'r', status: 'running', agents: ['a'], created_at: '', initial_cash: 1000,
    live_accounts: {a: {source: 'visible_window', cash: 800, total_value: 1020, positions: [{stock_code: 'SHM-1', quantity: 20, avg_cost: 10, current_price: 11}], position_count: 1, trade_count: 1, trades: []}},
  }} context={{status: 'running', date: '2024-03-14', dayIndex: 0, totalDays: 2, agents: [{id:'a',name:'策略 A',color:'#55cbaa'}], equity:{a:[['2024-03-14',1020]]}}} events={[
    {sequence: 1, ts: 1, type: 'llm_response', data: {agent_id:'a',codex_action_type:'sanitized_decision',output:{content:'等待板块扩散确认，再决定是否加仓。'}}},
    {sequence: 2, ts: 2, type: 'tool_call', data: {agent_id:'a',tool:'get_news',result:{title:'新增催化证据'}}},
  ]} />);
  expect(screen.getByText('1,020.00')).toBeInTheDocument();
  fireEvent.click(screen.getByRole('tab', {name:'持仓'}));
  expect(screen.getByText('SHM-1')).toBeInTheDocument();
  fireEvent.click(screen.getByRole('tab', {name:'决策与研究'}));
  expect(screen.getByText('等待板块扩散确认，再决定是否加仓。')).toBeInTheDocument();
  fireEvent.click(screen.getByText('展开研究结果'));
  expect(await screen.findByText('新增催化证据')).toBeInTheDocument();
});

it('does not label repeated masked relative days as historical trading dates', () => {
  render(<MemoryRouter><LiveWorkspace
    run={{id:'dated-review',status:'done',created_at:'',agents:['a'],result_file:'20261015_161545_result.json'}}
    context={{status:'done',date:'2022-03-15',dayIndex:1,totalDays:2,agents:[{id:'a',name:'A',color:'#55cbaa'}],equity:{}}}
    events={[
      {sequence:1,ts:0,type:'llm_response',data:{agent_id:'a',date:'D+0',phase:'pre_market',recorded_at:'2026-10-15T08:10:00+00:00',output:{content:'第一天的研究判断'}}},
      {sequence:2,ts:0,type:'llm_response',data:{agent_id:'a',date:'D+0',phase:'pre_market',recorded_at:'2026-10-15T09:10:00+00:00',output:{content:'第二天的研究判断'}}},
    ]}/></MemoryRouter>);
  fireEvent.click(screen.getByRole('tab',{name:'决策与研究'}));
  expect(screen.getAllByText(/交易日未记录/)).toHaveLength(2);
  expect(screen.getAllByText('策略相对日 D+0')).toHaveLength(2);
  expect(screen.getByText('记录于 2026/10/15 16:10:00')).toBeInTheDocument();
  expect(screen.getByText('记录于 2026/10/15 17:10:00')).toBeInTheDocument();
  expect(screen.getByRole('link',{name:'按交易日查看完整研究档案'})).toHaveAttribute(
    'href','/results?file=20261015_161545_result.json&agent=a&tab=decisions');
});

it('keeps an explicitly recorded calendar date on research evidence', () => {
  render(<LiveWorkspace run={{id:'calendar',status:'running',created_at:'',agents:['a']}}
    context={{status:'running',date:'2024-03-15',dayIndex:1,totalDays:2,agents:[{id:'a',name:'A',color:'#55cbaa'}],equity:{}}}
    events={[{sequence:1,ts:0,type:'llm_response',data:{agent_id:'a',date:'2024-03-14',phase:'pre_market',output:{content:'已记录交易日的判断'}}}]}/>);
  fireEvent.click(screen.getByRole('tab',{name:'决策与研究'}));
  expect(document.querySelector('.lr-evidence header')).toHaveTextContent('2024/03/14');
  expect(screen.queryByText(/交易日未记录/)).not.toBeInTheDocument();
});
