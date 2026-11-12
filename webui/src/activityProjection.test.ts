import { describe, expect, it } from 'vitest';
import { paperActionState, projectEvidence } from './activityProjection';
import type { ContinuousPaperAccount } from './types';
describe('honest action projection',()=>{
  it('shows daily preparation before generic waiting and does not imply trading has started',()=>{
    const state=paperActionState({desired:'running',status:'waiting',clock:{state:'preparing_data',message:'正在补齐截至 2026-09-24 的日线与基准',as_of:'2026-09-24',data_job_id:'job-1'}} as ContinuousPaperAccount);
    expect(state.current.title).toBe('正在准备研究数据');
    expect(state.current.detail).toContain('2026-09-24');
    expect(state.next.title).toBe('数据检查通过后进入策略研究');
    expect(state.next.detail).toContain('不会使用缺失行情');
  });
  it('does not treat a requested order as a fill',()=>{
    const evidence=projectEvidence('x',{type:'llm_response',data:{content:'准备买入',tool_calls:[{function:{name:'place_order'}}]}});
    expect(evidence.title).not.toContain('成交');
    expect(evidence.detail).toContain('准备买入');
  });
  it('preserves a failed tool result and never invents a plan',()=>{
    const evidence=projectEvidence('x',{type:'tool_call',data:{name:'get_kline',result:{error:'数据不可用'}}});
    expect(evidence.title).toContain('失败');
    expect(evidence.detail).toContain('数据不可用');
    const state=paperActionState({desired:'paused',status:'waiting',clock:{next_start:'2026-09-10T09:00:00+08:00'}} as ContinuousPaperAccount);
    expect(state.next.title).toContain('未排程');
  });
  it('shows scheduler time only while running and flags recovery',()=>{
    const state=paperActionState({desired:'running',status:'waiting',recovery_required:true,clock:{next_start:'2026-09-10T09:00:00+08:00'}} as ContinuousPaperAccount);
    expect(state.current.title).toContain('恢复');
    expect(state.next.title).toContain('未排程');
  });
  it('distinguishes an executor failure pause from a user pause',()=>{
    const account={desired:'paused',status:'paused'} as ContinuousPaperAccount;
    const state=paperActionState(account,{status:'blocked',error:'[Errno 13] Permission denied: account.json'});
    expect(state.current.title).toContain('故障');
    expect(state.current.detail).toContain('文件访问');
    expect(paperActionState(account).current.title).toBe('账户已暂停');
  });
  it('discloses the tool content actually delivered, preserving fuller raw audit evidence',()=>{
    const raw={type:'tool_call',data:{name:'execute_code',result:{result:[{code:'visible'},{code:'hidden'}]},displayed_content:JSON.stringify({result:[{code:'visible'}],_truncation:true})}};
    const evidence=projectEvidence('x',raw);
    expect(evidence.table?.rows).toEqual([['visible']]);
    expect(evidence.facts?.some(x=>x.label==='披露范围')).toBe(true);
    expect(JSON.stringify(evidence.raw)).toContain('hidden');
  });
});
