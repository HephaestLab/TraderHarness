import { useEffect, useRef, useState } from 'react';
import { api } from '../api';
import { objectValue, projectEvidence } from '../activityProjection';
import { phaseLabel, windowLabel } from '../locale';
import type { PaperAnalysis } from '../types';
import type { ActionEvidence } from './Workspace';
import { ExpandableText, StructuredPayload } from './StructuredPayload';
import './PaperDecisionReview.css';

export function PaperDecisionReview({accountId, onSelect}:{accountId:string;onSelect:(item:ActionEvidence)=>void}) {
  const [date,setDate]=useState(''),[phase,setPhase]=useState('all'),[query,setQuery]=useState('');
  const [data,setData]=useState<PaperAnalysis>(),[error,setError]=useState(''),[busy,setBusy]=useState(false),[refresh,setRefresh]=useState(0);
  const requestGeneration=useRef(0);
  useEffect(()=>{
    ++requestGeneration.current;
    let cancelled=false;setBusy(true);setError('');setData(undefined);
    api.paperAnalysis(accountId,date).then(p=>{if(!cancelled)setData(p);}).catch(e=>{if(!cancelled)setError(String(e));}).finally(()=>{if(!cancelled)setBusy(false);});
    return ()=>{cancelled=true;++requestGeneration.current;};
  },[accountId,date,refresh]);
  async function more(){
    if(!data || data.next_offset===null)return;
    const generation=requestGeneration.current;
    setBusy(true);setError('');
    try{const p=await api.paperAnalysis(accountId,data.date,data.next_offset,data.revision);if(generation===requestGeneration.current)setData({...p,items:[...data.items,...p.items]});}
    catch(e){if(generation===requestGeneration.current)setError(String(e));}finally{if(generation===requestGeneration.current)setBusy(false);}
  }
  if(!data)return <div className="workspace-empty" role={error?'alert':'status'}>{error || '正在整理已保存的决策与证据…'}{error && <button className="button" onClick={()=>setRefresh(x=>x+1)}>重新载入</button>}</div>;
  const tools=data.items.filter(x=>x.data.type==='tool_call');
  const notes=data.items.filter(x=>x.data.type==='assistant' || x.data.type==='sanitized_decision');
  const visible=data.items.filter(x=>x.data.type!=='phase_start');
  const filtered=visible.filter(x=>{
    const d=objectValue(x.data.data);return (phase==='all'||(d.sub_window || d.phase)===phase)
      && (!query||JSON.stringify(x.data).toLowerCase().includes(query.toLowerCase()));
  });
  const phases=[...new Set(visible.map(x=>String(objectValue(x.data.data).sub_window || objectValue(x.data.data).phase || '')).filter(Boolean))];
  const label=(value:string)=>value.includes('_1')||value.includes('_2')?windowLabel(value):phaseLabel(value);
  const groups=phases.filter(p=>phase==='all'||p===phase);
  const unknown=filtered.filter(x=>!objectValue(x.data.data).phase && !objectValue(x.data.data).sub_window);
  const stale=data.data_sources.filter(x=>x.status!=='available');
  const watch=tools.filter(x=>objectValue(x.data.data).name==='add_watchlist');
  return <div className="paper-decision-review">
    <div className="paper-review-heading"><div><span className="eyebrow">策略复盘 · 已保存状态 #{data.revision}</span><h2>Agent 为什么这样做</h2></div><button className="button compact" onClick={()=>setRefresh(x=>x+1)} disabled={busy}>刷新复盘</button></div>
    {stale.length>0 && <aside className="paper-data-warning" role="status"><strong>研究数据存在缺口，空仓不能直接归因于策略</strong><p>{stale.map(x=>`${x.label}：${x.latest?`截至 ${x.latest}`:'尚未取得'}`).join('；')}。盘中报价更新不会自动补齐这些资料。</p><details><summary>查看数据来源与补全范围</summary><p>{data.data_scope}</p><table><thead><tr><th>来源</th><th>最新日期</th><th>状态</th></tr></thead><tbody>{data.data_sources.map(x=><tr key={x.key}><td>{x.label}</td><td>{x.latest || '未记录'}</td><td>{x.status==='available'?'文件可用，完整性需核验':x.status==='stale'?'未覆盖近期':'缺失或不可读'}</td></tr>)}</tbody></table><p>需要补全研究日线、估值、近三日新闻与候选公告，再判断策略是否有足够信息。历史记录保持原样。</p></details></aside>}
    <div className="decision-workbench">
      <aside className="day-rail" aria-label="模拟盘交易日期"><span className="rail-label">交易日期</span>{[...data.dates].reverse().map(d=><button className={data.date===d?'active':''} key={d} onClick={()=>{setDate(d);setPhase('all');setQuery('');}}><strong>{d}</strong><small>{d===data.dates.at(-1)?'最近记录':'历史复盘'}</small></button>)}</aside>
      <div className="decision-main">
        <header className="paper-day-heading"><h3>{data.date || '尚未开始'}</h3><span>{notes.length} 条策略说明 · {tools.length} 次工具调用{data.next_offset!==null?' · 当前已加载':''}</span></header>
        <section className="paper-thesis"><span className="eyebrow">{data.summary?'当日结论 · Agent 已保存总结':'最近判断 · 当日总结尚未保存'}</span><ExpandableText text={data.summary || String(objectValue(notes.at(-1)?.data.data).content || '尚无策略文字说明；下面仅展示已收到的环境证据。')} />
          {data.coverage && <small>{data.coverage.expired_phases.length ? `${data.coverage.expired_phases.length} 个窗口超时：${data.coverage.expired_phases.map(label).join('、')}` : '没有记录到超时窗口'} · {data.coverage.agent_summary_received?'已收到日终总结':'尚未收到日终总结'}</small>}
        </section>
        {watch.length>0 && <details className="paper-watch"><summary>研究过的观察对象 · {watch.length} 次登记</summary>{watch.map(x=>{const d=objectValue(x.data.data);const r=objectValue(d.result);return <article key={x.id}><strong>{String(r.stock_code || objectValue(d.args).stock_code || '')}</strong><p>{String(r.reason || objectValue(d.args).reason || '没有保存观察理由')}</p></article>;})}</details>}
        <div className="paper-review-filters"><label>阶段<select aria-label="筛选决策阶段" value={phase} onChange={e=>setPhase(e.target.value)}><option value="all">全部阶段</option>{phases.map(p=><option key={p} value={p}>{label(p)}</option>)}</select></label><label>证券或关键字<input aria-label="搜索模拟盘决策" value={query} onChange={e=>setQuery(e.target.value)} placeholder="例如 300663、催化、空仓" /></label></div>
        {[...groups,...(unknown.length?['']:[])].map(p=>{
          const items=filtered.filter(x=>String(objectValue(x.data.data).sub_window || objectValue(x.data.data).phase || '')===p);
          if(!items.length)return null;
          const phaseItems=visible.filter(x=>String(objectValue(x.data.data).sub_window || objectValue(x.data.data).phase || '')===p);
          const last=phaseItems.filter(x=>{const d=objectValue(x.data.data);return x.data.type==='tool_call' && ['finish_day','complete_phase'].includes(String(d.name)) && objectValue(d.result).success!==false && !objectValue(d.result).error;}).at(-1)
            || phaseItems.filter(x=>x.data.type==='assistant').at(-1);
          const thesis=last?projectEvidence(last.id,last.data):undefined;
          return <section className="paper-phase" key={p}><h3>{p?label(p):'市场资料与日终记录'}</h3>{thesis && <div className="paper-phase-summary"><ExpandableText text={thesis.detail}/></div>}
          <details className="paper-phase-chain" open={query?true:undefined}><summary>展开本阶段决策链与查询证据 · {items.filter(x=>x.data.type!=='phase_start').length} 条</summary>{items.map(x=>{
            const payload=objectValue(x.data.data),kind=String(x.data.type),tool=kind==='tool_call';
            const evidence=projectEvidence(x.id,x.data,{paper_account_id:accountId,record_id:x.id,revision:data.revision,date:data.date});
            const narrative=['assistant','sanitized_decision'].includes(kind);
            if(kind==='phase_start')return null;
            if(kind==='morning_brief')return <details className="brief-evidence" key={x.id}><summary>Agent 当时收到的盘前资料</summary><ExpandableText text={String(payload.content || '本条未保存晨报正文')} /></details>;
            return <article className={`paper-evidence ${narrative?'decision':'tool'}`} key={x.id} data-codex-kind={tool?'tool':'decision'} data-codex-id={x.id} data-codex-identifiers={JSON.stringify(evidence.identifiers)}>
              <header><span>{narrative?'策略判断':tool?'查证与执行':'保存的证据'}</span><small>步骤 {String(x.data.step ?? x.index+1)}</small></header>
              <h4>{narrative?String(payload.content || '尚未保存说明').split(/[。\n]/)[0].slice(0,80):evidence.title}</h4>
              <ExpandableText text={evidence.detail} />
              {evidence.facts?.length ? <div className="paper-evidence-facts">{evidence.facts.slice(0,6).map((f,i)=><span key={i}><small>{f.label}</small><b>{f.value}</b></span>)}</div>:null}
              {evidence.table && <details className="paper-fact-table"><summary>查看已返回的数据 · 展示 {evidence.table.rows.length} 条</summary><div className="table-scroll"><table><thead><tr>{evidence.table.columns.map(c=><th key={c}>{c}</th>)}</tr></thead><tbody>{evidence.table.rows.map((row,i)=><tr key={i}>{row.map((c,j)=><td key={j}>{c}</td>)}</tr>)}</tbody></table></div></details>}
              <details className="paper-original"><summary>核对原始记录</summary><StructuredPayload value={x.data} /></details>
              <button className="text-action" onClick={()=>onSelect(evidence)}>在侧栏查看证据 →</button>
            </article>;
          })}</details></section>;
        })}
        {!filtered.length && <p className="workspace-empty">{data.total?'没有符合筛选条件的记录。':'此日期尚无已保存决策。'}</p>}
        {error && <p role="alert">{error}。请刷新复盘，避免混用不同状态的证据。</p>}
        {data.next_offset!==null && <button className="button" disabled={busy} onClick={more}>继续读取当天记录（已加载 {data.items.length} / {data.total}）</button>}
      </div>
    </div>
  </div>;
}
