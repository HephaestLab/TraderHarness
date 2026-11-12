import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api";
import type { AgentCard, BacktestDataCheck, ModelSelection } from "../types";
import { defaultSelection, ModelConnection, ModelFields, useExecutionModels } from "./Execution";
import { ErrorNotice } from "./Metric";

export function CodexRunForm({ agents, dataReady, onStarted, initialAgentId, initialStartDate, initialEndDate, minimumAgents=1 }: { agents: AgentCard[]; dataReady: boolean; onStarted: (id: string) => void; initialAgentId?:string|null;initialStartDate?:string|null;initialEndDate?:string|null;minimumAgents?:number }) {
  const connection = useExecutionModels();
  const [selected, setSelected] = useState<string[]>([]);
  const [models, setModels] = useState<Record<string, ModelSelection>>({});
  const [start, setStart] = useState(initialStartDate || "2024-03-14");
  const [end, setEnd] = useState(initialEndDate || "2024-03-14");
  const [cash, setCash] = useState(1_000_000);
  const [calls, setCalls] = useState(150);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [dataCheck, setDataCheck] = useState<{ key: string; report?: BacktestDataCheck; error?: string } | null>(null);
  const [checkAttempt, setCheckAttempt] = useState(0);
  const checkKey = JSON.stringify({ agent_ids: selected, start_date: start, end_date: end });
  const currentCheck = dataCheck?.key === checkKey ? dataCheck : null;
  const checking = selected.length > 0 && !currentCheck;
  useEffect(() => {
    if (!selected.length) return;
    let active = true;
    setDataCheck(null);
    const timer = window.setTimeout(() => {
      api.checkBacktestData(JSON.parse(checkKey)).then(
        (report) => { if (active) setDataCheck({ key: checkKey, report }); },
        (reason) => { if (active) setDataCheck({ key: checkKey, error: (reason as Error).message }); },
      );
    }, 350);
    return () => { active = false; window.clearTimeout(timer); };
  }, [checkKey, checkAttempt, selected.length]);
  const request = useRef<{ payload: string; id: string } | null>(null);
  useEffect(() => { if (!selected.length && agents.length) { const first=agents.find(item=>item.id===initialAgentId)?.id ?? agents.find(item=>item.id==="trend-breakout")?.id ?? agents[0].id;setSelected([first,...agents.map(a=>a.id).filter(id=>id!==first)].slice(0,minimumAgents)); } }, [agents,initialAgentId,selected.length,minimumAgents]); // Initial suggestion only; later choices are the user's.
  useEffect(() => {
    if (!connection.catalog) return;
    setModels((previous) => Object.fromEntries(selected.map((id) => [id, previous[id] ?? defaultSelection(connection.catalog)])));
  }, [connection.catalog, selected]);
  const ready = connection.catalog?.available && selected.length >= minimumAgents && selected.every((id) => models[id]?.model && models[id]?.reasoning_effort);
  function replaceStrategy(index: number, next: string) {
    const current = selected[index];
    setModels((previous) => ({ ...previous, [next]: previous[current] ?? defaultSelection(connection.catalog) }));
    setSelected((previous) => previous.map((value, i) => i === index ? next : value));
  }
  async function startRun(event: React.FormEvent) {
    event.preventDefault(); if (!ready || busy || !dataReady || !currentCheck?.report?.ready) return;
    setBusy(true); setError("");
    const payload = { agent_ids: selected, models: Object.fromEntries(selected.map((id) => [id, models[id]])), start_date: start, end_date: end, initial_cash: cash, max_decision_calls: calls, max_trading_days: 2520 };
    const serialized = JSON.stringify(payload);
    if (request.current?.payload !== serialized) request.current = { payload: serialized, id: crypto.randomUUID() };
    try { const run = await api.startBackgroundRun({ ...payload, request_id: request.current!.id }); onStarted(run.id); }
    catch (reason) { setError((reason as Error).message); setBusy(false); }
  }
  return <form className={`run-form codex-run-form${minimumAgents>1?" is-comparison":""}`} aria-label="Codex 后台回测" onSubmit={(event) => void startRun(event)}>
    <ModelConnection {...connection} />
    {error && <ErrorNotice message={error} />}
    {!dataReady && <ErrorNotice message="本地历史数据尚未就绪。请在 Codex 中使用 TraderHarness Skill 准备完整数据后再运行。" />}
    {agents.length<minimumAgents && minimumAgents>1 && <p>横向对比至少需要两张策略卡片。</p>}
    {!agents.length && <p>先<Link to="/agents">创建策略</Link>，或让 Codex 把交易思路整理为策略版本。</p>}
    {selected.map((id, index) => <fieldset key={index} disabled={busy}><legend>策略 {index + 1}{selected.length > 1 ? " · 独立账户" : ""}</legend><div className="execution-strategy-row"><label>策略版本<select aria-label={`策略 ${index + 1}`} value={id} onChange={(event) => replaceStrategy(index, event.target.value)}>{agents.map((agent) => <option key={agent.id} value={agent.id} disabled={agent.id !== id && selected.includes(agent.id)}>{agent.name}</option>)}</select></label>{selected.length > minimumAgents && <button type="button" className="button compact" aria-label={`移除策略 ${index + 1}`} onClick={() => setSelected((previous) => previous.filter((_, i) => i !== index))}>移除</button>}</div>
      {connection.catalog && <ModelFields catalog={connection.catalog} value={models[id] ?? { model: "", reasoning_effort: "" }} label={`策略 ${index + 1} 执行模型`} onChange={(value) => setModels((previous) => ({ ...previous, [id]: value }))} />}
    </fieldset>)}
    {selected.length < Math.min(agents.length, 8) && <button type="button" className="button" disabled={busy} onClick={() => { const next = agents.find((agent) => !selected.includes(agent.id)); if (next) setSelected((previous) => [...previous, next.id]); }}>＋ 添加对比策略</button>}
    <div className="form-row"><label>开始日期<input type="date" required value={start} max={end} disabled={busy} onChange={(event) => setStart(event.target.value)} /></label><label>结束日期<input type="date" required value={end} min={start} disabled={busy} onChange={(event) => setEnd(event.target.value)} /></label></div>
    <section className="backtest-preflight" aria-label="回测数据检查" aria-live="polite" aria-busy={checking}>
      <strong>{checking ? '正在检查回测数据…' : currentCheck?.report?.ready ? '数据启动检查通过' : '数据准备未通过'}</strong>
      <p className="execution-note">自动检查完整区间，不消耗模型调用。</p>
      {currentCheck?.error && <ErrorNotice message={currentCheck.error} />}
      {currentCheck?.report && <>
        <ul>{currentCheck.report.checks.filter(item=>!item.ready).map((item) => <li key={item.dataset} className="preflight-failed"><span>！ {item.label}</span><p>{item.detail}</p>{!!item.missing_dates?.length && <small>涉及日期：{item.missing_dates.join('、')}</small>}{!!item.missing_examples?.length && <details><summary>查看缺失样例</summary>{item.missing_examples.map((entry) => <p key={`${entry.date}-${entry.stock_code}`}>{entry.date} · {entry.stock_code}</p>)}</details>}</li>)}</ul>
        <details><summary>查看检查范围与通过项</summary>{currentCheck.report.checks.filter(item=>item.ready).map(item=><p key={item.dataset}>✓ {item.label} · {item.detail}</p>)}<p className="execution-note">{currentCheck.report.scope} 尚未上市、停牌、未披露等状态按当时情况处理。</p></details>
      </>}
      <button type="button" className="button compact" disabled={checking || busy || !selected.length} onClick={() => { setDataCheck(null); setCheckAttempt((attempt) => attempt + 1); }}>重新检查数据</button>
    </section>
    <div className="form-row"><label>每个策略初始资金<input type="number" min={1} step={1} required disabled={busy} value={cash} onChange={(event) => setCash(Number(event.target.value))} /></label><label>本次最多模型调用<input type="number" min={1} max={100000} step={1} required disabled={busy} value={calls} onChange={(event) => setCalls(Number(event.target.value))} /></label></div>
    <p className="execution-note">预算由本次策略共用，失败尝试也计入；耗尽后暂停。</p>
    <p className="execution-note" aria-label="本次执行配置">本次执行：{selected.map((id) => `${agents.find((item) => item.id === id)?.name ?? id} · ${models[id]?.model ?? "待选择"} / ${models[id]?.reasoning_effort ?? "待选择"}`).join("；")}。</p>
    <button className="button primary" disabled={busy || !ready || !dataReady || !currentCheck?.report?.ready}>{busy ? "正在连接后台并创建回测…" : "开始后台回测"}</button>
    <details className="form-method"><summary>执行方式与遮罩规则</summary><p className="execution-note">模型配置随本次回测保存。开始后可关闭 Codex 窗口，在“回测运行”查看进度、暂停或恢复。日期与证券名称全程遮罩。各策略使用独立账户，同一交易日依次执行。</p></details>
  </form>;
}
