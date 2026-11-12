import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, expect, it, vi } from 'vitest';
import { api } from '../api';
import type { ExecutorJob, ExecutorState } from '../types';
import { ExecutorJobPanel } from './Execution';

vi.mock('../api',()=>({api:{executorState:vi.fn()}}));
const job:ExecutorJob={id:'job-one',kind:'paper',target_id:'one',status:'blocked',desired:'paused',date:'2026-10-19',attempts:{'2026-10-16':90,'2026-10-19':4},config:{models:{a:{model:'gpt-6-astra',reasoning_effort:'high'}},max_calls:150},tokens:{totalTokens:2204736},last_decision_at:'2026-10-16T06:55:27Z',last_provenance:{requested_model:'gpt-6-astra',resolved_model:'gpt-6-astra',reasoning_effort:'high',resolved_reasoning_effort:'high',source:'codex_app_server_thread_start'}};
function show(value:ExecutorJob) {
  vi.mocked(api.executorState).mockResolvedValue({daemon:{running:true,detached:true},startup:{supported:true,enabled:true,detail:''},settings:{desktop_notifications:false},jobs:[value],notifications:[]} satisfies ExecutorState);
  render(<MemoryRouter><ExecutorJobPanel kind={value.kind} targetId="one"/></MemoryRouter>);
}
beforeEach(()=>vi.clearAllMocks());
it('separates the exact trading-day attempts from cumulative attempts and tokens',async()=>{
  show(job);
  expect(await screen.findByText('交易日 2026-10-19：已用 4 / 150 次')).toBeVisible();
  expect(screen.getByText(/累计 94 次模型调用尝试/)).toBeVisible();
  expect(screen.getByText(/累计 2,204,736 tokens/)).toBeVisible();
  expect(screen.queryByText(/已用 94 \/ 150/)).not.toBeInTheDocument();
});
it('does not invent a daily zero or reuse the total when the exact date key is absent',async()=>{
  show({...job,attempts:{'2026-10-16':90}});
  expect(await screen.findByText('交易日 2026-10-19：当日调用次数未记录')).toBeVisible();
  expect(screen.getByText(/累计 90 次模型调用尝试/)).toBeVisible();
  expect(screen.queryByText(/已用 (0|90) \/ 150/)).not.toBeInTheDocument();
});
it('keeps an explicitly saved zero and labels the service date instead of assuming today',async()=>{
  show({...job,date:'2026-10-16',attempts:{'2026-10-16':0,'2026-10-19':4}});
  expect(await screen.findByText('交易日 2026-10-16：已用 0 / 150 次')).toBeVisible();
  expect(screen.getByText(/累计 4 次模型调用尝试/)).toBeVisible();
});
it('does not present malformed counts as a trustworthy daily or cumulative budget',async()=>{
  show({...job,attempts:{'2026-10-16':90,'2026-10-19':-4}});
  expect(await screen.findByText('交易日 2026-10-19：当日调用次数未记录')).toBeVisible();
  expect(screen.getByText(/累计调用次数未记录/)).toBeVisible();
  expect(screen.queryByText(/累计 86 次/)).not.toBeInTheDocument();
});
it('keeps legacy jobs with an omitted attempts map readable without inventing counts',async()=>{
  show({...job,attempts:undefined});
  expect(await screen.findByText('交易日 2026-10-19：当日调用次数未记录')).toBeVisible();
  expect(screen.getByText(/累计调用次数未记录/)).toBeVisible();
});
it('does not choose a trading date from the current clock or from unrelated attempt keys',async()=>{
  show({...job,date:undefined});
  expect(await screen.findByText('交易日与当日调用次数未记录')).toBeVisible();
  expect(screen.getByText(/累计 94 次模型调用尝试/)).toBeVisible();
});
it('keeps backtest run usage separate from paper trading-day usage',async()=>{
  show({...job,kind:'backtest',date:'2022-03-14',attempts:{run:17},config:{...job.config,max_calls:20}});
  expect(await screen.findByText(/累计 17 次模型调用尝试/)).toBeVisible();
  expect(screen.getByText(/预算 20 次 \/ 本次回测/)).toBeVisible();
  expect(screen.queryByText(/交易日 2022-03-14：/)).not.toBeInTheDocument();
});
