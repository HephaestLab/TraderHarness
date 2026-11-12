import { useEffect, useRef, useState, type FormEvent } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { ArrowUpRight, Pause, Play, Plus, ShieldCheck, WalletCards } from "lucide-react";
import { api } from "../api";
import { PaperWorkspace } from "../components/PaperWorkspace";
import { defaultSelection, ModelConnection, ModelFields, useExecutionModels } from "../components/Execution";
import { ErrorNotice, PageHeader } from "../components/Metric";
import type { AgentCard, ContinuousPaperAccount as PaperAccount, ModelSelection } from "../types";
import "./PaperAccounts.css";
import { useCodexPage } from "../codex/PageBridge";

function accountStatus(account: PaperAccount) {
  if (account.status === "failed") return "运行中断";
  if (account.desired === "paused") return account.process_active ? "正在安全暂停" : "已暂停";
  if (account.recovery_required) return "等待恢复";
  return account.status === "waiting" ? "等待下一交易日" : "运行中";
}

export function PaperAccounts() {
  const { setPageDetails } = useCodexPage();
  const [params, setParams] = useSearchParams();
  const initialAgent = useRef(params.get('agent'));
  const [accounts, setAccounts] = useState<PaperAccount[]>([]);
  const [agents, setAgents] = useState<AgentCard[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [syncedAt, setSyncedAt] = useState("");
  const [syncError, setSyncError] = useState("");
  const [error, setError] = useState("");
  const [creating, setCreating] = useState(params.get('new')==='1');
  const [pending, setPending] = useState("");
  const [name, setName] = useState("");
  const [agentId, setAgentId] = useState("");
  const [cash, setCash] = useState(1_000_000);
  const [provider, setProvider] = useState<"codex" | "api">("codex");
  const [dailyCalls, setDailyCalls] = useState(150);
  const [executionMode, setExecutionMode] = useState<"manual" | "background">("background");
  const connection = useExecutionModels();
  const [model, setModel] = useState<ModelSelection>({ model: "", reasoning_effort: "" });
  useEffect(() => { if (connection.catalog && !model.model) setModel(defaultSelection(connection.catalog)); }, [connection.catalog, model.model]);
  const epoch = useRef(0);
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    let closed = false;
    let timer: ReturnType<typeof setTimeout>;
    let failures = 0;
    const refresh = async () => {
      const current = epoch.current;
      try {
        const result = await api.paperAccounts();
        if (!closed && current === epoch.current) { setAccounts(result); setSyncError(""); setLoaded(true); setSyncedAt(new Date().toISOString()); }
        failures = 0;
      } catch (reason) {
        if (!closed && current === epoch.current) setSyncError(`账户同步失败，正在重试：${String(reason)}`);
        failures++;
      } finally {
        if (!closed) timer = setTimeout(refresh, Math.min(15000, 3000 * 2 ** failures));
      }
    };
    void refresh();
    void api.agents().then((result) => {
      if (closed) return;
      const ordered = [...result].sort((a, b) => Number(!!b.version_metadata) - Number(!!a.version_metadata));
      setAgents(ordered); setAgentId(ordered.find(a=>a.id===initialAgent.current)?.id ?? ordered[0]?.id ?? "");
    }).catch((reason) => { if (!closed) setError(`策略列表加载失败：${String(reason)}`); });
    return () => { closed = true; mounted.current = false; clearTimeout(timer); };
  }, []);
  const selected = accounts.find((item) => item.id === params.get("account")) ?? accounts[0];
  useEffect(() => {
    setPageDetails({ view: "paper_accounts", account_id: selected?.id ?? null, accounts: accounts.map((item) => ({
      id: item.id, name: item.name, strategy_id: item.agent_id, status: item.status, desired: item.desired,
      process_active: item.process_active, revision: item.revision, cash: item.cash, completed_date: item.completed_date,
    })), selected_account: selected ?? null, actions: ["create", "pause", "resume"], data_mode: "live_paper_unmasked" });
  }, [accounts, selected, setPageDetails]);
  const adopt = (account: PaperAccount) => {
    epoch.current++;
    setAccounts((previous) => [account, ...previous.filter((item) => item.id !== account.id)]);
  };
  async function create(event: FormEvent) {
    event.preventDefault(); setPending("create"); setError(""); epoch.current++;
    try {
      const card = agents.find((item) => item.id === agentId);
      const account = await api.createPaperAccount({ name, agent_id: agentId, initial_cash: cash, max_attention_codes: Math.max(8, card?.max_positions ?? 4), decision_provider: provider, max_decision_calls_per_day: dailyCalls,
        execution_mode: provider === "codex" ? executionMode : "manual", ...(provider === "codex" && executionMode === "background" ? { codex_model: model.model, codex_reasoning_effort: model.reasoning_effort } : {}) });
      if (mounted.current) { adopt(account); setParams({ account: account.id }); setCreating(false); setName(""); }
    } catch (reason) { if (mounted.current) setError(String(reason)); }
    finally { if (mounted.current) setPending(""); }
  }
  async function control(account: PaperAccount, action: "pause" | "resume") {
    setPending(account.id); setError(""); epoch.current++;
    try {
      const updated = await api.controlPaperAccount(account.id, action);
      if (mounted.current) adopt(updated);
    } catch (reason) { if (mounted.current) setError(`${action === "pause" ? "暂停" : "恢复"}失败：${String(reason)}`); }
    finally { if (mounted.current) setPending(""); }
  }
  return <section className="paper-accounts-page">
    <PageHeader eyebrow="模拟盘 · 连续账户" title={selected?.name ?? "模拟账户"}
      description={selected ? undefined : "资金、持仓和策略记忆跨交易日保留。"}
      actions={<><button className="button" onClick={() => { setCreating(true); setError(""); }}><Plus size={16} /> 新建模拟账户</button>{selected && <button className={`button ${selected.desired === "running" && !selected.recovery_required ? "secondary" : "primary"}`} disabled={!!pending || !selected.agent_id || (selected.desired === "paused" && selected.process_active)} onClick={() => control(selected, selected.desired === "running" && !selected.recovery_required ? "pause" : "resume")}>{selected.desired === "running" && !selected.recovery_required ? <Pause size={15}/> : <Play size={15}/>} {pending === selected.id ? "正在处理…" : selected.desired === "running" && !selected.recovery_required ? "暂停账户" : selected.process_active ? "等待安全暂停…" : "启动 / 恢复"}</button>}</>} />
    <div className="account-context"><span><ShieldCheck size={16} /> 模拟资金 · 每笔成交保存后确认</span><Link to="/paper/daily">单日对比实验 <ArrowUpRight size={14} /></Link></div>
    {syncError && <ErrorNotice message={syncError} />}
    {error && <ErrorNotice message={error} />}
    {creating && <form className="panel account-create" onSubmit={create} aria-label="新建模拟账户">
      <div><h2>给策略一个持续账户</h2><p>创建后处于暂停状态。启动时使用冻结的策略副本，资金不会因重启而重置。</p></div>
      <label>账户名称<input required maxLength={100} value={name} onChange={(event) => setName(event.target.value)} placeholder="例如：回踩确认观察账户" /></label>
      <label>策略版本<select required value={agentId} onChange={(event) => setAgentId(event.target.value)}>{agents.map((agent) => <option key={agent.id} value={agent.id}>{agent.name} · {agent.id}</option>)}</select></label>
      <label>初始模拟资金<input required type="number" min={1} step={1} value={cash} onChange={(event) => setCash(Number(event.target.value))} /></label>
      <label>策略由谁执行<select value={provider === "api" ? "api" : executionMode} onChange={(event) => { setProvider(event.target.value === "api" ? "api" : "codex"); if (event.target.value !== "api") setExecutionMode(event.target.value as "manual" | "background"); }}><option value="background">后台 Codex（关闭桌面窗口后继续）</option><option value="manual">当前 Codex 对话（需保持会话执行）</option><option value="api">策略中配置的模型 API</option></select></label>
      {provider === "codex" && <>{executionMode === "background" && <div className="account-model-setup"><ModelConnection {...connection} />{connection.catalog && <ModelFields catalog={connection.catalog} value={model} onChange={setModel} disabled={!!pending} />}</div>}<label>每日最多模型调用<input required type="number" min={1} max={10000} step={1} value={dailyCalls} onChange={(event) => setDailyCalls(Number(event.target.value))} /></label><p className="account-runtime-note">{executionMode === "background" ? "后台自动调用所选模型，无需另外填写 API Key。电脑需保持开机、联网；失败尝试也计入每日预算。" : "启动后，在 Codex 中使用 TraderHarness Skill 连接并执行。请保持执行会话在线；错过的交易窗口会记录为缺失。"}</p></>}
      <div className="account-form-actions"><button className="button" type="button" disabled={!!pending} onClick={() => setCreating(false)}>取消</button><button className="button primary" disabled={!!pending || !agentId || !name.trim() || (provider === "codex" && executionMode === "background" && (!connection.catalog?.available || !model.model || !model.reasoning_effort))}>{pending === "create" ? "正在创建…" : "创建账户"}</button></div>
    </form>}
    {!loaded && !syncError ? <div className="panel account-empty">正在读取模拟账户…</div> : null}
    {loaded && !accounts.length && !creating ? <div className="panel account-empty"><WalletCards size={34} /><h2>从一个账户开始观察</h2><p>选择策略版本，设置模拟资金，再启动运行。收市后自动等待下一交易日。</p><button className="button primary" onClick={() => setCreating(true)}>创建第一个账户</button></div> : null}
    {accounts.length ? <div className="account-layout">
      <div className="account-tabs-header"><label htmlFor="paper-account-choice">当前账户</label><select id="paper-account-choice" value={selected?.id ?? ''} onChange={e=>setParams({account:e.target.value})}>{accounts.map(account=><option value={account.id} key={account.id}>{account.name} · {accountStatus(account)}</option>)}</select></div>
      {selected ? <div className="account-detail">
        {selected.error && <ErrorNotice message={selected.error} />}
        <PaperWorkspace key={selected.id} account={selected} syncedAt={syncedAt} syncError={syncError}/>
      </div> : null}
    </div> : null}
  </section>;
}
