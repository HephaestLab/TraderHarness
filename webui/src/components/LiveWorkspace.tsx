import { ArrowDownLeft, ArrowUpRight, BrainCircuit, ChevronDown, Search, Wallet, Wrench } from 'lucide-react';
import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { Link } from 'react-router-dom';
import { api } from '../api';
import type { RunContext } from '../liveDerived';
import { formatDate, phaseLabel, sideLabel, toolLabel, windowLabel } from '../locale';
import type { LiveEvent, RunState, LiveAccount } from '../types';
import { EquityChart } from './EquityChart';
import { ExpandableText, StructuredPayload } from './StructuredPayload';
import { hasConfirmedReturn, liveEvidence } from '../activityProjection';
import { ActionRail, Workspace, type ActionEvidence } from './Workspace';
import './LiveWorkspace.css';

const money = (value: unknown) => typeof value === 'number' && Number.isFinite(value) ? value.toLocaleString('zh-CN', {minimumFractionDigits:2,maximumFractionDigits:2}) : '—';
const obj = (value: unknown): Record<string, unknown> => value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : {};
const tabs = ['账户概览', '持仓', '成交与条件单', '决策与研究'] as const;
type Tab = typeof tabs[number];

function researchDate(value: unknown) {
  if (typeof value !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(value)) return null;
  const parsed = new Date(`${value}T00:00:00Z`);
  return Number.isFinite(parsed.getTime()) && parsed.toISOString().slice(0,10) === value ? formatDate(value) : null;
}

function recordedTime(event: LiveEvent) {
  let stamp = typeof event.data.recorded_at === 'string' ? Date.parse(event.data.recorded_at) : NaN;
  if (!Number.isFinite(stamp) && event.ts > 0) stamp = event.ts * 1000;
  const parsed = new Date(stamp);
  return Number.isFinite(parsed.getTime()) ? parsed.toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false}) : null;
}

function evidence(event: LiveEvent) {
  const data = event.data;
  const output = obj(data.output);
  const kind = data.codex_action_type;
  if (kind === 'response_accepted' || data.discarded) return null;
  const content = String(output.content ?? data.content ?? data.decision_summary ?? '');
  if (event.type === 'llm_response' && (content || Array.isArray(output.tool_calls) && output.tool_calls.length)) return {kind:'decision',content:content || '正在查询研究工具',output};
  if (event.type === 'tool_call') return {kind:'tool',content:String(data.tool ?? ''),output};
  return null;
}

function LazyDetails({title,children}: {title:string;children:ReactNode}) {
  const [open,setOpen]=useState(false);
  return <details onToggle={e=>setOpen(e.currentTarget.open)}><summary>{title}</summary>{open && children}</details>;
}

function ResearchCard({event}: {event: LiveEvent}) {
  const item = evidence(event);
  if (!item) return null;
  const data = event.data;
  const calls = Array.isArray(item.output.tool_calls) ? item.output.tool_calls : [];
  const date = researchDate(data.date);
  const recorded = recordedTime(event);
  return <article className={`lr-evidence ${item.kind}`} data-codex-kind={item.kind === 'decision' ? 'decision' : 'tool_call'} data-codex-id={`live-${event.sequence}`} data-codex-label={item.kind === 'decision' ? item.content.slice(0,100) : toolLabel(item.content)}>
    <div className="lr-evidence-icon">{item.kind === 'decision' ? <BrainCircuit size={17}/> : <Wrench size={17}/>}</div>
    <div className="lr-evidence-content"><header><strong>{item.kind === 'decision' ? '策略决策' : toolLabel(item.content)}</strong><span>{date ?? '交易日未记录'} · {phaseLabel(String(data.phase ?? ''))}{data.sub_window ? ` / ${windowLabel(String(data.sub_window))}` : ''}</span><code>#{event.sequence}</code></header>
      {Boolean((!date && data.date) || recorded) && <p className="muted"><small>{!date && data.date ? <span>策略相对日 {String(data.date)}</span> : null}{!date && data.date && recorded ? ' · ' : ''}{recorded ? <span>记录于 {recorded}</span> : null}</small></p>}
      {item.kind === 'decision' ? <><ExpandableText text={item.content}/>{calls.map((call, index) => {
        const fn = obj(obj(call).function);
        return <LazyDetails key={index} title={`${toolLabel(String(fn.name ?? ''))} · 调用参数`}><StructuredPayload value={fn.arguments}/></LazyDetails>;
      })}</> : <LazyDetails title="展开研究结果">{data.args ? <StructuredPayload title="查询条件" value={data.args}/> : null}<StructuredPayload title="工具返回" value={data.result ?? {说明:'此事件没有记录工具返回内容'}}/></LazyDetails>}
    </div>
  </article>;
}

export function LiveWorkspace({run, context, events}: {run: RunState | null; context: RunContext; events: LiveEvent[]}) {
  const [tab,setTab] = useState<Tab>('账户概览');
  const [inspected,setInspected] = useState<ActionEvidence|null>(null);
  const [selection,setSelection] = useState('');
  const [query,setQuery] = useState('');
  const [history,setHistory] = useState<LiveEvent[]>([]);
  const [before,setBefore] = useState<number | null>(null);
  const [loading,setLoading] = useState(false);
  const [historyError,setHistoryError] = useState('');
  const [visibleCount,setVisibleCount] = useState(60);
  const [reading,setReading]=useState<{key:string;through:number}>();
  const selected = context.agents.find(a => a.id === selection) ?? context.agents[0];
  const id = selected?.id ?? '';
  const historyKey = useRef(`${run?.id}:${id}`);
  const settled = run?.progress?.accounts?.[id];
  const live = run?.live_accounts?.[id];
  const account: LiveAccount | undefined = !['done','cancelled','failed'].includes(run?.status ?? '') && live && !live.error ? live : settled;
  const points = context.equity[id] ?? [];
  const total = account?.total_value ?? points.at(-1)?.[1];
  const initial = run?.initial_cash;
  const returns = initial && total != null ? (total-initial)/initial*100 : context.returnsPct?.[id];
  const pnl = initial && total != null ? total-initial : null;
  const currentPhase = run?.current_phases?.[id];
  const stateLabel = ({paused:'已暂停',pausing:'正在暂停',interrupted:'等待恢复',done:'已完成',failed:'运行失败',cancelled:'已取消'} as Record<string,string>)[run?.phase_state ?? ''] ?? ({done:'已完成',failed:'运行失败',cancelled:'已取消'} as Record<string,string>)[run?.status ?? ''];
  const progress = Math.min(100,Math.max(0,(context.dayIndex+1)/(context.totalDays || 1)*100));

  useEffect(() => {setSelection('');setTab('账户概览');setQuery('');},[run?.id]);
  useEffect(() => {historyKey.current=`${run?.id}:${id}`;setHistory([]);setInspected(null);setBefore(null);setHistoryError('');setLoading(false);setVisibleCount(60);return()=>{historyKey.current='';};},[run?.id,id]);
  async function loadHistory(cursor?: number) {
    if (!run || loading) return;
    setLoading(true);setHistoryError('');
    const key = `${run.id}:${id}`;
    try {
      const page = await api.runActivity(run.id, id, cursor);
      if (historyKey.current !== key) return;
      const older = page.items.map(row => ({sequence:row.sequence,ts:0,type:row.type === 'sanitized_decision' ? 'llm_response' : 'tool_call',data:{...row,codex_action_type:row.type}}));
      setHistory(rows => cursor ? [...rows,...older] : older);setBefore(page.next_before);
    } catch(error) {if(historyKey.current === key)setHistoryError((error as Error).message);}
    finally {if(historyKey.current === key)setLoading(false);}
  }
  useEffect(() => {
    if (run?.decision_provider === 'codex_host') void loadHistory();
    // Fetch on navigation, then merge live socket evidence without polling the journal.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  },[run?.id,id]);
  const research = useMemo(() => {
    const combined = new Map([...history,...events].filter(e => !id || e.data.agent_id === id).map(e => [e.sequence,e]));
    return [...combined.values()].filter(e => evidence(e)).sort((a,b)=>b.sequence-a.sequence);
  },[history,events,id]);
  const readingKey=`${run?.id}:${id}`;
  useEffect(()=>{
    if(tab==='决策与研究' && research.length && reading?.key!==readingKey)setReading({key:readingKey,through:research[0].sequence});
  },[tab,research,readingKey,reading?.key]);
  const newer=reading?.key===readingKey?research.filter(e=>e.sequence>reading.through).length:0;
  const filtered = research.filter(e => (reading?.key!==readingKey || e.sequence<=reading.through) && (!query || JSON.stringify(e.data).toLowerCase().includes(query.toLowerCase())));
  const latestDecision = research.find(e => evidence(e)?.kind === 'decision');
  const hasRelativeDates = research.some(event => !!event.data.date && !researchDate(event.data.date));
  const datedReview = run?.result_file ? `/results?${new URLSearchParams({file:run.result_file,agent:id,tab:'decisions'})}` : null;
  const latestText = latestDecision ? evidence(latestDecision)?.content : account?.summary;
  const completed = research.filter(event=>hasConfirmedReturn(event as unknown as Record<string,unknown>)).map(event=>liveEvidence(event,run?.id)).find(Boolean) ?? undefined;
  const current = {title:stateLabel ?? (currentPhase ? `${phaseLabel(currentPhase.phase)} · ${run?.phase_state==='waiting_agent'?'等待模型返回':'执行中'}` : '等待运行状态'), detail:stateLabel ? '执行状态以保存的运行记录为准。' : '当前阶段由环境报告；策略工具的返回结果在决策与研究中查看。'};
  const next = run?.status === 'done' ? {title:'查看回测结果',detail:'回测已完成。进入研究档案，核对收益、风险与逐笔决策。'} : run?.status === 'cancelled' ? {title:'查看保留的记录',detail:'本轮已取消。已有动作仍可核对，需要继续验证时新建回测。'} : {title:stateLabel ? '检查后恢复执行' : '按历史窗口推进',detail:stateLabel ? '查看执行控制中的中断原因与恢复条件。' : '当前阶段完成后推进下一个窗口。下一笔交易计划以策略实际声明为准。'};
  const chartPoints: Array<[string,number]> = initial ? [['初始资金',initial],...points] : points;
  return <div className="live-workspace">
    <div className="lr-account-bar"><div><span className="eyebrow">策略账户</span>{context.agents.length > 1 ? <select aria-label="查看策略账户" value={id} onChange={e=>setSelection(e.target.value)}>{context.agents.map(a=><option key={a.id} value={a.id}>{a.name}</option>)}</select> : <h2>{selected?.name ?? '正在连接运行记录'}</h2>}</div><div className={`lr-phase${stateLabel ? " is-ended" : ""}`}><span className="pulse-dot"/><strong>{stateLabel ?? (currentPhase ? `${phaseLabel(currentPhase.phase)} ${currentPhase.sub_window ? windowLabel(currentPhase.sub_window) : ''}` : '等待下一次更新')}</strong><small>{currentPhase?.date ?? account?.date ?? '尚未开始'}</small></div></div>
    <div className="lr-metrics">
      <div className="lr-metric primary"><span><Wallet size={14}/>账户总资产</span><strong>{money(total)}</strong><small>{pnl != null ? `累计盈亏 ${pnl >= 0 ? '+' : ''}${money(pnl)}` : '等待账户快照'}</small></div>
      <div className="lr-metric"><span>累计收益</span><strong className={returns == null ? '' : returns>=0?'positive':'negative'}>{returns == null ? '—' : `${returns>=0?'+':''}${returns.toFixed(2)}%`}</strong><small>相对初始资金</small></div>
      <div className="lr-metric"><span>可用现金</span><strong>{money(account?.cash)}</strong><small>{account?.position_count != null ? `${account.position_count} 只持仓` : '持仓同步中'}</small></div>
      <div className="lr-metric"><span>已完成成交</span><strong>{account?.trade_count ?? '—'}<em>笔</em></strong><small>{account?.position_count === 0 ? '当前空仓，资金保留在账户' : '以环境确认成交为准'}</small></div>
    </div>
    <div className="lr-data-note">{account?.source === 'visible_window' ? `账户快照：${account.date ?? ''} ${phaseLabel(account.phase ?? '')}，在模型请求前更新；估值使用该窗口已可见价格。` : `账户快照：${account?.date ? `${formatDate(account.date)} 日终结算` : '等待首次记录'}。`}</div>
    <Workspace rail={<ActionRail currentLabel={stateLabel ? "当前状态" : "正在做"} name={selected?.name ?? id} completed={completed} current={current} next={next} selected={inspected} onSelect={setInspected} onClose={()=>setInspected(null)} model={<><span>请求配置 · 确认回执见执行控制</span><strong>{run?.codex_models?.[id]?.model ?? '随策略配置'} · {run?.codex_models?.[id]?.reasoning_effort ?? '待确认'}</strong>{run?.budget && <p>已用 {run.budget.accepted_calls} / {run.budget.max_calls} 次调用</p>}</>}/> }>
    <div className="lr-tabs" role="tablist" aria-label="运行研究视图">{tabs.map(name=><button key={name} role="tab" aria-selected={tab===name} onClick={()=>setTab(name)}>{name}</button>)}</div>
    <div role="tabpanel" aria-label={tab} className="lr-tab-panel">
      {tab === '账户概览' && <div className="lr-overview">
        <article className="panel lr-equity"><header><div><span className="eyebrow">每日结算</span><h3>账户净值</h3></div><span>{context.totalDays ? `第 ${context.dayIndex+1} / ${context.totalDays} 个交易日` : '等待首日日终'}</span></header><div className="lr-progress"><i style={{width:`${progress}%`}}/></div><EquityChart series={chartPoints.length ? [{label:selected?.name ?? '账户',color:selected?.color ?? '#58d5ad',values:chartPoints}] : []}/><p>净值曲线只记录已完成交易日；盘中资产变化见上方账户快照。</p></article>
        <article className="panel lr-latest"><span className="eyebrow">正在关注</span><h3>最新策略判断</h3>{latestText ? <ExpandableText text={latestText}/> : <p>模型的下一条决策会显示在这里，研究查询和返回内容也会同步保留。</p>}{account?.summary && latestText !== account.summary && <details><summary>上一交易日总结</summary><ExpandableText text={account.summary}/></details>}<button className="lr-text-button" onClick={()=>setTab('决策与研究')}>查看决策与研究记录 <ArrowUpRight size={15}/></button></article>
      </div>}
      {tab === '持仓' && <div className="panel lr-table-panel"><h3>账户持仓 <span>{account?.position_count ?? '—'} 只</span></h3>{account?.positions?.length ? <div className="table-scroll"><table><thead><tr><th>证券</th><th>持有数量</th><th>平均成本</th><th>可见估值价</th><th>浮动收益</th></tr></thead><tbody>{account.positions.map((p,index)=><tr key={`${p.stock_code}-${index}`}><td><strong>{p.stock_code}</strong></td><td>{p.quantity?.toLocaleString()} 股</td><td>{money(p.avg_cost)}</td><td>{money(p.current_price)}</td><td className={(p.pnl_pct ?? 0)>=0?'positive':'negative'}>{p.pnl_pct == null?'—':`${p.pnl_pct.toFixed(2)}%`}</td></tr>)}</tbody></table></div> : <div className="lr-empty"><Wallet size={30}/><h4>{account?.position_count === 0 ? '当前没有持仓' : '持仓快照尚未就绪'}</h4><p>{account?.position_count === 0 ? '策略仍可以继续研究。是否买入、为何继续等待，可在决策与研究中查看。' : '旧运行未保存完整持仓展示，恢复到下一决策窗口后会更新。'}</p><button className="button" onClick={()=>setTab('决策与研究')}>查看策略判断</button></div>}</div>}
      {tab === '成交与条件单' && <div className="lr-orders"><article className="panel lr-table-panel"><h3>成交记录 <span>{account?.trade_count ?? 0} 笔</span></h3>{account?.trades?.length ? <><div className="table-scroll"><table><thead><tr><th>时间</th><th>证券 / 方向</th><th>数量</th><th>成交价</th><th>佣金</th></tr></thead><tbody>{[...account.trades].reverse().map((t,i)=><tr key={i}><td>{String(t.trade_date ?? t.date ?? '')}</td><td><strong>{String(t.stock_code ?? '')}</strong><small className={t.action==='buy'?'positive':'negative'}>{t.action==='buy'?<ArrowUpRight size={13}/>:<ArrowDownLeft size={13}/>} {sideLabel(String(t.action ?? t.side ?? ''))}</small></td><td>{String(t.quantity ?? '')}</td><td>{money(Number(t.price))}</td><td>{money(Number(t.commission ?? 0))}</td></tr>)}</tbody></table></div>{(account.trade_count ?? 0)>account.trades.length && <p>显示最近 {account.trades.length} 笔；完整成交在完成后的研究档案中查看。</p>}</> : <div className="lr-empty"><h4>{account?.trade_count ? '旧记录未保存可展示的成交明细' : '尚无已确认成交'}</h4><p>研究、提交订单与实际成交会分别记录。</p></div>}</article><article className="panel lr-table-panel"><h3>条件单</h3>{account?.orders?.length ? account.orders.map((order,i)=><details key={i}><summary>{String(order.stock_code ?? '')} · {String(order.status ?? '')} · {money(Number(order.trigger_price))}</summary><StructuredPayload value={order}/></details>) : <div className="lr-empty"><h4>暂无条件单记录</h4><p>已登记的价格条件及执行状态会显示在这里。</p></div>}</article></div>}
      {tab === '决策与研究' && <article className="panel lr-research"><header><div><span className="eyebrow">研究过程</span><h3>读懂每一步决策</h3></div><label className="lr-search"><Search size={15}/><input aria-label="搜索研究记录" placeholder="搜索证券、判断或工具…" value={query} onChange={e=>setQuery(e.target.value)}/></label></header><p>查看已记录的决策说明、查询条件与工具返回。新增记录会提示，阅读位置保持不变。</p>{hasRelativeDates && <p className="muted">这些记录保留了策略相对日期，未记录可核对的交易日。“记录于”表示运行记录的保存时间。{datedReview && <> <Link to={datedReview}>按交易日查看完整研究档案</Link></>}</p>}{newer>0 && <button className="button compact" onClick={()=>{setReading({key:readingKey,through:research[0].sequence});setVisibleCount(60);}}>新增 {newer} 条 · 查看最新</button>}{filtered.slice(0,visibleCount).map(event=><ResearchCard key={event.sequence} event={event}/>)}{!filtered.length && <div className="lr-empty"><BrainCircuit size={28}/><h4>{query?'没有匹配的研究记录':'等待第一条研究记录'}</h4></div>}{historyError && <p role="alert">{historyError}<button className="lr-text-button" onClick={()=>void loadHistory()}>重试</button></p>}{(filtered.length > visibleCount || (run?.decision_provider==='codex_host' && before !== null)) && <button className="button lr-load" disabled={loading} onClick={()=>{setVisibleCount(n=>n+40);if(filtered.length<=visibleCount && before!==null)void loadHistory(Math.min(before,research.at(-1)?.sequence ?? before));}}><ChevronDown size={15}/>{loading?'正在读取…':'加载更早记录'}</button>}{loading && <p role="status">正在读取历史研究记录…</p>}</article>}
    </div>
    </Workspace>
  </div>;
}
