import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, expect, it, vi } from 'vitest';
import { api } from '../api';
import { PaperWorkspace } from './PaperWorkspace';
import type { ContinuousPaperAccount, PaperReviewPage } from '../types';
vi.mock('./OfficeFloor',()=>({OfficeFloor:()=>null}));
vi.mock('../api',()=>({api:{paperReview:vi.fn(),paperAnalysis:vi.fn()}}));
const account={id:'one',name:'观察账户',agent_id:'a',agent_name:'策略 A',initial_cash:1000,cash:1000,revision:7,desired:'running',status:'waiting',positions:{},trades:[],conditional_orders:{},equity_curve:[],clock:{next_start:'2026-09-10T09:00:00+08:00'}} as unknown as ContinuousPaperAccount;
beforeEach(()=>{vi.clearAllMocks();vi.mocked(api.paperAnalysis).mockResolvedValue({account_id:'one',revision:6,date:'2026-09-09',dates:['2026-09-09'],summary:'保持观察',items:[],offset:0,total:0,next_offset:null,data_sources:[],data_scope:''});});
it('loads a bounded tail with the acknowledged revision and selects its exact evidence',async()=>{
  vi.mocked(api.paperReview).mockImplementation(async(id,section,offset=0)=>({account_id:id,section,revision:6,total:100000,offset,next_offset:offset+20<100000?offset+20:null,items:Array.from({length:20},(_,i)=>({id:`record-${offset+i}`,index:offset+i,data:{type:'assistant',date:'2026-09-09',data:{content:`策略说明 ${offset+i}`}}}))}));
  render(<PaperWorkspace account={account}/>);
  await waitFor(()=>expect(api.paperReview).toHaveBeenCalledWith('one','decisions',99980,6));
   await screen.findByText('保持观察');
   fireEvent.click(await screen.findByRole('button',{name:'查看依据 →'}));
  const rail=screen.getByLabelText('Agent 行动与证据');expect(within(rail).getByText('record-99999')).toBeVisible();
  fireEvent.click(within(rail).getByText('预览提供给 Codex 的上下文'));expect(within(rail).getByText(/"record_id": "record-99999"/)).toBeVisible();expect(within(rail).getByText(/"revision": 6/)).toBeVisible();
  fireEvent.click(screen.getByRole('tab',{name:'持仓'}));expect(screen.getByText('当前没有持仓')).toBeVisible();
});
it('keeps a revision conflict actionable and allows a fresh read',async()=>{
  const page:PaperReviewPage={account_id:'one',section:'decisions',revision:8,total:0,offset:0,next_offset:null,items:[]};
  vi.mocked(api.paperReview).mockRejectedValue(new Error('Account revision changed'));
  vi.mocked(api.paperAnalysis).mockRejectedValue(new Error('Account revision changed'));
  render(<PaperWorkspace account={account}/>);const retry=await screen.findByRole('button',{name:'重新载入'});
  vi.mocked(api.paperReview).mockResolvedValue(page);
  vi.mocked(api.paperAnalysis).mockResolvedValue({account_id:'one',revision:8,date:'2026-09-09',dates:[],summary:'',items:[],offset:0,total:0,next_offset:null,data_sources:[],data_scope:''});fireEvent.click(retry);
  expect(await screen.findByText('此日期尚无已保存决策。')).toBeVisible();
});
it('dates the last saved action when today has no accepted strategy output',async()=>{
  vi.mocked(api.paperReview).mockResolvedValue({account_id:'one',section:'decisions',revision:182,total:1,offset:0,next_offset:null,items:[{id:'old-summary',index:0,data:{type:'assistant',date:'2026-10-16',data:{content:'旧交易日的原始总结保持原样'}}}]});
  render(<PaperWorkspace account={{...account,revision:182,current_date:'2026-10-19',completed_date:'2026-10-16',desired:'paused',status:'paused'}}/>);
  const rail=screen.getByLabelText('Agent 行动与证据');
  expect(await within(rail).findByText('旧交易日的原始总结保持原样')).toBeVisible();
  expect(within(rail).getByText('最近已保存记录')).toBeVisible();
  expect(within(rail).getByText('记录日期：2026-10-16')).toBeVisible();
  expect(within(rail).queryByText('刚完成')).not.toBeInTheDocument();
  expect(within(rail).queryByText('记录日期：2026-10-19')).not.toBeInTheDocument();
});
it('does not guess a missing saved action date from the current or completed trading day',async()=>{
  vi.mocked(api.paperReview).mockResolvedValue({account_id:'one',section:'decisions',revision:182,total:1,offset:0,next_offset:null,items:[{id:'undated',index:0,data:{type:'assistant',data:{content:'没有记录日期的原文'}}}]});
  render(<PaperWorkspace account={{...account,current_date:'2026-10-19',completed_date:'2026-10-16'}}/>);
  const rail=screen.getByLabelText('Agent 行动与证据');
  expect(await within(rail).findByText('没有记录日期的原文')).toBeVisible();
  expect(within(rail).getByText('记录日期：未记录')).toBeVisible();
});
