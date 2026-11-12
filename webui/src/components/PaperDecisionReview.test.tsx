import { fireEvent, render, screen, within } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { api } from '../api';
import { PaperDecisionReview } from './PaperDecisionReview';
vi.mock('../api',()=>({api:{paperAnalysis:vi.fn()}}));
it('presents dated conclusions and tabular evidence without forcing users to read raw JSON',async()=>{
  vi.mocked(api.paperAnalysis).mockResolvedValue({account_id:'a',revision:7,date:'2026-09-10',dates:['2026-09-09','2026-09-10'],summary:'催化未核实，保持现金；下次等待板块扩散。',offset:0,total:2,next_offset:null,data_scope:'当前本地覆盖',data_sources:[{key:'daily',label:'研究日线',latest:'2026-07-31',status:'stale',detail:'旧数据'}],items:[
    {id:'tool-1',index:1,data:{type:'tool_call',date:'2026-09-10',data:{phase:'pre_market',name:'get_business_segments',args:{stock_code:'300663'},result:{segments:[{name:'银行',revenue_pct:'47.7%'}]}}}},
    {id:'decision-2',index:2,data:{type:'assistant',date:'2026-09-10',data:{phase:'pre_market',content:'主营已核实，等待新催化。'}}}
  ]});
  render(<PaperDecisionReview accountId="a" onSelect={vi.fn()}/>);
  expect(await screen.findByText('催化未核实，保持现金；下次等待板块扩散。')).toBeVisible();
  expect(screen.getByText(/研究日线：截至 2026-07-31/)).toBeVisible();
  fireEvent.click(screen.getByText(/展开本阶段决策链/));
  fireEvent.click(screen.getByText('查看已返回的数据 · 展示 1 条'));
  expect(screen.getByRole('cell',{name:'47.7%'})).toBeVisible();
  expect(document.querySelector('.paper-original')?.hasAttribute('open')).toBe(false);
  fireEvent.change(screen.getByLabelText('搜索模拟盘决策'),{target:{value:'300663'}});
  expect(document.querySelector('.paper-phase-summary')).toHaveTextContent('主营已核实，等待新催化。');
  fireEvent.click(within(screen.getByLabelText('模拟盘交易日期')).getByRole('button',{name:/2026-09-09/}));
  expect(api.paperAnalysis).toHaveBeenLastCalledWith('a','2026-09-09');
});
