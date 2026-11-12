import { Bell, Check, Pause, Play, RefreshCw } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api";
import type { ExecutionCatalog, ExecutorJob, ExecutorState, ModelSelection } from "../types";
import { ErrorNotice } from "./Metric";
import "./Execution.css";

const effortNames: Record<string, string> = { low: "轻量", medium: "标准", high: "深入", xhigh: "更深入", max: "最高" };
export const jobStatus: Record<string, string> = { queued: "排队准备", preparing: "加载市场数据", thinking: "模型正在决策", submitting: "等待环境确认", running: "持续执行", waiting: "等待下一决策窗口", recovering: "恢复运行", retrying: "连接中断，正在重试", blocked: "需要处理", paused: "已暂停", cancelled: "已取消", complete: "完成并通过重放审计", verifying: "正在核对重放结果", corrupt: "记录异常" };

export function useExecutionModels() {
  const [catalog, setCatalog] = useState<ExecutionCatalog | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const refresh = useCallback(async (force = true) => {
    setLoading(true); setError("");
    try { setCatalog(await api.executionModels(force)); }
    catch (reason) { setError((reason as Error).message); setCatalog(null); }
    finally { setLoading(false); }
  }, []);
  useEffect(() => { void refresh(false); }, [refresh]);
  return { catalog, loading, error, refresh };
}

export function defaultSelection(catalog: ExecutionCatalog | null): ModelSelection {
  const model = catalog?.models.find((item) => item.id === "gpt-5.6-sol") ?? catalog?.models.find((item) => item.is_default) ?? catalog?.models[0];
  return { model: model?.id ?? "", reasoning_effort: model?.default_effort ?? "" };
}

export function ModelFields({ catalog, value, onChange, label = "执行模型", disabled = false }: {
  catalog: ExecutionCatalog; value: ModelSelection; onChange: (value: ModelSelection) => void; label?: string; disabled?: boolean;
}) {
  const model = catalog.models.find((item) => item.id === value.model);
  return <div className="execution-model-fields">
    <label>{label}<select required aria-label={label} disabled={disabled || !catalog.available} value={value.model} onChange={(event) => {
      const selected = catalog.models.find((item) => item.id === event.target.value);
      onChange({ model: event.target.value, reasoning_effort: selected?.efforts.includes(value.reasoning_effort) ? value.reasoning_effort : "" });
    }}><option value="" disabled>请选择可用模型</option>{catalog.models.map((item) => <option key={item.id} value={item.id}>{item.name || item.id}</option>)}</select></label>
    <label>推理强度<select required aria-label={`${label}推理强度`} disabled={disabled || !model} value={value.reasoning_effort} onChange={(event) => onChange({ ...value, reasoning_effort: event.target.value })}>
      <option value="" disabled>{model ? "请选择该模型的推理强度" : "先选择模型"}</option>{model?.efforts.map((effort) => <option key={effort} value={effort}>{effortNames[effort] ?? effort} · {effort}</option>)}
    </select></label>
  </div>;
}

export function ModelConnection({ loading, error, catalog, refresh }: ReturnType<typeof useExecutionModels>) {
  return <div className="execution-connection" role="status"><span className={`status-dot ${catalog?.available ? "positive" : "warning"}`} />
    <span>{loading ? "正在读取本机 Codex 模型…" : error || catalog?.error || (catalog?.available ? "已连接本机 Codex，无需另外填写 API Key" : "尚未连接 Codex")}</span>
    <button type="button" className="button compact" disabled={loading} onClick={() => void refresh()}><RefreshCw size={14} />重新检查</button>
    {!loading && !catalog?.available && <Link to="/settings">检查设置</Link>}
  </div>;
}

export function useExecutorState(enabled = true) {
  const [state, setState] = useState<ExecutorState | null>(null);
  const [error, setError] = useState("");
  const refresh = useCallback(async () => {
    try { setState(await api.executorState()); setError(""); }
    catch (reason) { setError((reason as Error).message); }
  }, []);
  useEffect(() => { if (!enabled) return; void refresh(); const timer = setInterval(() => void refresh(), 5000); return () => clearInterval(timer); }, [enabled, refresh]);
  return { state, error, refresh };
}

export function ExecutorJobPanel({ kind, targetId }: { kind: "backtest" | "paper"; targetId: string }) {
  const { state, error, refresh } = useExecutorState();
  const [pending, setPending] = useState(false);
  const [actionError, setActionError] = useState("");
  const job = state?.jobs.find((item) => item.kind === kind && item.target_id === targetId);
  const validCount = (value: unknown): value is number =>
    typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
  const counts = job?.attempts && Object.values(job.attempts);
  const total = counts?.every(validCount) ? counts.reduce((sum, count) => sum + count, 0) : null;
  const totalAttempts = validCount(total) ? total : null;
  // Paper attempts are keyed by the service's trading date; wall-clock dates and
  // cumulative totals cannot stand in for a missing day entry.
  const tradingDate = kind === "paper" && /^\d{4}-\d{2}-\d{2}$/.test(job?.date ?? "") ? job?.date : undefined;
  const dayCount = tradingDate && Object.prototype.hasOwnProperty.call(job?.attempts ?? {}, tradingDate)
    ? job?.attempts?.[tradingDate] : undefined;
  const tradingDayAttempts = validCount(dayCount) ? dayCount : null;
  async function control(action: "pause" | "resume") {
    if (!job) return;
    setPending(true); setActionError("");
    try { await api.controlExecutor(job.id, action); await refresh(); }
    catch (reason) { setActionError((reason as Error).message); }
    finally { setPending(false); }
  }
  if (error && !state) return <ErrorNotice message={`暂时无法读取后台状态：${error}`} />;
  return <article className="panel execution-job" aria-label="后台执行状态">
    <div className="execution-heading"><div><span className="eyebrow">独立后台执行</span><h3>{!state ? "正在读取执行任务…" : job ? jobStatus[job.status] ?? job.status : "启动账户后开始执行"}</h3></div>
      {kind === "backtest" && job && !["complete", "cancelled", "corrupt"].includes(job.status) && (job.error_code === "call_budget_exhausted" ? <Link to="/">规划新的回测 →</Link> : <button className="button" disabled={pending} onClick={() => void control(job.desired === "running" ? "pause" : "resume")}>{job.desired === "running" ? <Pause size={15} /> : <Play size={15} />}{pending ? "正在处理…" : job.desired === "running" ? "暂停执行" : "恢复执行"}</button>)}
    </div>
    {(error || actionError || job?.error) && <ErrorNotice message={actionError || error || job?.error || ""} />}
    {job && <><div className="execution-model-summary">{Object.entries(job.config.models).map(([agent, model]) => <div key={agent}><small>{agent}</small><strong>{model.model}</strong><span>{effortNames[model.reasoning_effort] ?? model.reasoning_effort}推理</span></div>)}</div>
      <p className="execution-note">{job.last_provenance ? `Codex 已确认模型：${job.last_provenance.resolved_model} · ${job.last_provenance.resolved_reasoning_effort ? `已确认推理强度：${job.last_provenance.resolved_reasoning_effort}` : "旧记录未保存推理强度回执"}` : "等待首次模型调用确认。"} · {totalAttempts === null ? "累计调用次数未记录" : `累计 ${totalAttempts} 次模型调用尝试`}{job.tokens?.totalTokens ? ` · 累计 ${job.tokens.totalTokens.toLocaleString()} tokens` : ""}</p>
      {kind === "paper" && <p className="execution-note">{tradingDate ? `交易日 ${tradingDate}：${tradingDayAttempts === null ? "当日调用次数未记录" : `已用 ${tradingDayAttempts} / ${job.config.max_calls} 次`}` : "交易日与当日调用次数未记录"}</p>}
      <p className="execution-note">预算 {job.config.max_calls} 次{kind === "paper" ? " / 交易日" : " / 本次回测"}，失败尝试也计入。{job.last_decision_at ? `最近确认：${new Date(job.last_decision_at).toLocaleString("zh-CN")}` : "尚无已确认动作。"}</p></>}
    <p className="execution-note">{!state ? "正在读取后台执行状态…" : state.daemon.running ? "后台在线，关闭 Codex 窗口后仍可执行。电脑需保持开机、联网。" : "后台当前未运行；启动或恢复任务会自动连接。"} <Link to="/settings">后台与通知设置</Link></p>
  </article>;
}

export function ExecutorSettings() {
  const models = useExecutionModels();
  const { state, error, refresh } = useExecutorState();
  const [pending, setPending] = useState("");
  const [message, setMessage] = useState("");
  const [actionError, setActionError] = useState("");
  async function action(name: string, operation: () => Promise<unknown>) {
    setPending(name); setActionError(""); setMessage("");
    try { await operation(); await refresh(); }
    catch (reason) { setActionError((reason as Error).message); }
    finally { setPending(""); }
  }
  const daemonLabel = state ? (state.daemon.running ? "后台在线" : "后台未运行") : error ? "后台状态未知" : "正在读取后台状态…";
  return <article className="panel executor-settings"><div className="panel-heading"><div><span className="eyebrow">Codex 与连续执行</span><h2>让任务在后台继续</h2></div><span className="status-chip">{daemonLabel}</span></div>
    <ModelConnection {...models} />
    <p className="execution-note">回测和模拟账户各自选择模型与推理强度。关闭桌面应用不会暂停后台；睡眠、关机或断网期间无法交易，恢复后不会补造错过的成交。</p>
    {(error || actionError) && <ErrorNotice message={actionError || error} />}
    {message && <p role="status">{message}</p>}
    {state && <><div className="execution-settings-row"><div><strong>登录 Windows 后自动启动</strong><p>{state.startup.detail}{state.startup.needs_update ? "启动路径已变化，请重新启用。" : ""}</p></div><button className="button" aria-pressed={state.startup.enabled} disabled={!!pending || !state.startup.supported} onClick={() => void action("startup", () => api.executorStartup(!state.startup.enabled))}>{state.startup.enabled ? "已启用 · 点击关闭" : "启用自动启动"}</button></div>
      <div className="execution-settings-row"><div><strong>执行中断与完成通知</strong><p>通知中心始终保存记录。桌面通知还受系统设置和勿扰模式影响。</p></div><div className="execution-actions"><button className="button" aria-pressed={state.settings.desktop_notifications} disabled={!!pending} onClick={() => void action("notification", () => api.executorNotifications(!state.settings.desktop_notifications))}>{state.settings.desktop_notifications ? "桌面通知已开启" : "开启桌面通知"}</button><button className="button" disabled={!!pending} onClick={() => void action("test", async () => { const result = await api.testExecutorNotification(); setMessage(result.delivery.detail); })}>发送测试通知</button></div></div>
      <div className="execution-settings-row"><div><strong>独立执行器</strong><p>暂停会保留账户和回测记录；启动后台后，可在各任务页面恢复。</p></div><button className="button" disabled={!!pending} onClick={() => void action("power", () => api.executorPower(state.daemon.running ? "stop" : "start"))}>{pending === "power" ? "正在处理…" : state.daemon.running ? "暂停全部任务并停止后台" : "启动后台"}</button></div>
      {state.jobs.length > 0 && <div className="executor-task-list"><h3>后台任务</h3>{state.jobs.map((job: ExecutorJob) => <Link key={job.id} to={job.kind === "paper" ? `/paper/accounts?account=${job.target_id}` : `/live?run=${job.target_id}`}><span>{job.kind === "paper" ? "模拟账户" : "历史回测"} · {job.target_id.slice(-8)}</span><strong>{jobStatus[job.status] ?? job.status} →</strong></Link>)}</div>}
    </>}
  </article>;
}

export function ExecutorNotifications() {
  const { state, error, refresh } = useExecutorState();
  const [open, setOpen] = useState(false);
  const [actionError, setActionError] = useState("");
  const unread = state?.notifications.filter((item) => !item.read).length ?? 0;
  return <div className="executor-notifications"><button className="button compact" aria-label={`通知中心${unread ? `，${unread} 条未读` : ""}`} aria-expanded={open} onClick={() => setOpen(!open)}><Bell size={16} /><span>通知{unread ? ` ${unread}` : ""}</span></button>
    {open && <section className="panel executor-notice-popover" aria-label="通知中心" onKeyDown={(event) => { if (event.key === "Escape") setOpen(false); }}><div className="execution-heading"><h3>执行通知</h3><button className="button compact" onClick={() => setOpen(false)}>关闭</button></div>
      {(error || actionError) && <ErrorNotice message={actionError || error} />}
      {!state?.notifications.length && !error && <p className="execution-note">暂无执行通知。任务完成或需要处理时会显示在这里。</p>}
      {state?.notifications.map((notice) => <article className={`executor-notice ${notice.read ? "read" : ""}`} key={notice.id}><strong>{notice.title}</strong><p>{notice.message}</p><small>{new Date(notice.created_at).toLocaleString("zh-CN")}</small><div className="execution-actions"><Link to={notice.target} onClick={() => setOpen(false)}>查看详情 →</Link>{!notice.read && <button className="button compact" onClick={() => { void api.readExecutorNotice(notice.id).then(refresh).catch((reason: Error) => setActionError(reason.message)); }}><Check size={14} />标为已读</button>}</div></article>)}
    </section>}
  </div>;
}
