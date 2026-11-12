import { Ban, FolderOpen, Pause, Play, Plus, Radio } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { api, eventSocketUrl } from "../api";
import { ErrorNotice, Metric, PageHeader } from "../components/Metric";
import { LiveWorkspace } from "../components/LiveWorkspace";
import "../live-panel.css";
import { StructuredPayload } from "../components/StructuredPayload";
import { OfficeFloor } from "../components/OfficeFloor";
import { ExecutorJobPanel } from "../components/Execution";
import {
  EVENT_GROUP_LABELS,
  buildRunContext,
  eventAgentId,
  filterEvents,
  type EventGroup,
} from "../liveDerived";
import {
  agentDisplayName,
  eventTypeLabel,
  phaseLabel,
  sideLabel,
  statusLabel,
  toolLabel,
  windowLabel,
} from "../locale";
import type { AgentCard, LiveEvent, RunState } from "../types";

const TERMINAL = new Set(["done", "failed", "cancelled"]);
// Month-long multi-agent runs emit tens of thousands of events; the page
// keeps a bounded window (dedup + totals tracked separately) so memory and
// re-render cost stay flat no matter how long the run goes.
const MAX_BUFFERED_EVENTS = 400;
const MAX_RENDERED_EVENTS = 80;
// 进度 / 净值曲线依赖的里程碑事件量很小（每交易日两条），单独累积，
// 不被上面的滚动缓冲淘汰，保证长时间运行的曲线完整。
const MILESTONE_TYPES = new Set(["run_start", "day_start", "day_end", "run_end"]);
const GROUP_ORDER: EventGroup[] = ["all", "phase", "tool", "order", "error", "think"];

function eventLabel(event: LiveEvent) {
  const codexLabel = ({ checkpoint: "已保存恢复记录", checkpoint_resumed: "已恢复运行记录", process_recovery: "恢复进程", run_finalizing: "正在整理运行结果", cancel_requested: "收到取消请求", pause_requested: "收到暂停请求", run_continued: "恢复执行" } as Record<string, string>)[String(event.data.codex_action_type ?? "")];
  if (codexLabel) return codexLabel;
  if (event.type === "phase_change") return `阶段 · ${phaseLabel(String(event.data.phase ?? ""))}`;
  if (event.type === "tool_call") return `工具 · ${toolLabel(String(event.data.tool ?? ""))}`;
  if (event.type === "order_placed") return `订单 · ${sideLabel(String(event.data.side ?? ""))}`;
  if (event.type === "run_error") return `错误 · ${String(event.data.error ?? "")}`;
  return eventTypeLabel(event.type);
}

function EventDetails({event}: {event: LiveEvent}) {
  const [open,setOpen] = useState(false);
  return <details onToggle={e=>setOpen(e.currentTarget.open)}><summary>查看事件详情</summary>{open && <StructuredPayload value={event.data}/>}</details>;
}

export function LiveRun() {
  const [params, setParams] = useSearchParams();
  const navigate = useNavigate();
  const [run, setRun] = useState<RunState | null>(null);
  const [agents, setAgents] = useState<AgentCard[]>([]);
  const [events, setEvents] = useState<LiveEvent[]>([]);
  const [milestones, setMilestones] = useState<LiveEvent[]>([]);
  const [eventCount, setEventCount] = useState(0);
  const [groupFilter, setGroupFilter] = useState<EventGroup>("all");
  const [agentFilter, setAgentFilter] = useState("all");
  const [paused, setPaused] = useState(false);
  // 暂停滚动时冻结渲染快照；新事件继续在 events 里累积。
  const [snapshot, setSnapshot] = useState<LiveEvent[]>([]);
  const [error, setError] = useState("");
  const [runLoadError, setRunLoadError] = useState("");
  const [runListError, setRunListError] = useState("");
  const [socketState, setSocketState] = useState("offline");
  const [runList, setRunList] = useState<RunState[]>([]);
  const [listLoaded, setListLoaded] = useState(false);
  const [demoBusy, setDemoBusy] = useState(false);
  const retry = useRef(0);
  const seen = useRef<Set<number>>(new Set());
  const paramRunId = params.get("run");
  const runId = paramRunId
    ?? localStorage.getItem("traderharness.activeRun")
    ?? "";

  const refreshRuns = useCallback(() => {
    api
      .runs()
      .then((list) => {
        setRunList(list);
        setListLoaded(true);
        setRunListError("");
      })
      .catch((reason: Error) => {
        setListLoaded(true);
        setRunListError(reason.message);
      });
  }, []);

  useEffect(() => {
    api.agents().then(setAgents).catch((reason: Error) => setError(reason.message));
    refreshRuns();
  }, [refreshRuns]);

  useEffect(() => {
    if (!runListError) return;
    const timer = window.setInterval(refreshRuns, 2000);
    return () => clearInterval(timer);
  }, [runListError, refreshRuns]);

  // 没有指定运行时，自动打开最近的一个（优先仍在运行中的）。
  useEffect(() => {
    if (runId || !listLoaded) return;
    const preferred = runList.find((item) => !TERMINAL.has(item.status)) ?? runList[0];
    if (preferred) setParams({ run: preferred.id }, { replace: true });
  }, [runId, listLoaded, runList, setParams]);

  // 运行到达终态后刷新列表，让切换器里的状态保持最新。
  useEffect(() => {
    if (run && TERMINAL.has(run.status)) refreshRuns();
  }, [run, refreshRuns]);

  useEffect(() => {
    if (!runId) return;
    localStorage.setItem("traderharness.activeRun", runId);
    seen.current = new Set();
    setEvents([]);
    setMilestones([]);
    setEventCount(0);
    setGroupFilter("all");
    setAgentFilter("all");
    setPaused(false);
    setSnapshot([]);
    setRun(null);
    setRunLoadError("");
    let socket: WebSocket | null = null;
    let timer: number | undefined;
    let pollTimer: number | undefined;
    let stopped = false;
    let finished = false;
    const load = () =>
      api.run(runId).then((state) => {
        if (stopped) return;
        setRun(state);
        setRunLoadError("");
        finished = TERMINAL.has(state.status);
      }).catch((reason: Error) => {
        if (stopped) return;
        // URL 未指定运行时，本地记忆的运行 ID 可能已随服务重启失效：
        // 清除记忆并回退到"自动选择最近运行"，而不是困在报错页。
        if (!paramRunId) {
          localStorage.removeItem("traderharness.activeRun");
          refreshRuns();
          return;
        }
        setRunLoadError(reason.message);
      });
    // The run_end event races the manager persisting the result artifact, so
    // a single status fetch can still observe "running"; poll briefly until
    // the run reaches a terminal state.
    const pollUntilTerminal = (attempt = 0) => {
      api.run(runId)
        .then((state) => {
          if (stopped) return;
          setRun(state);
          setRunLoadError("");
          finished = TERMINAL.has(state.status);
          if (!stopped && !TERMINAL.has(state.status) && attempt < 30) {
            pollTimer = window.setTimeout(() => pollUntilTerminal(attempt + 1), 1000);
          }
        })
        .catch((reason: Error) => { if (!stopped) setRunLoadError(reason.message); });
    };
    const accept = (incoming: LiveEvent) => {
      if (seen.current.has(incoming.sequence)) return;
      seen.current.add(incoming.sequence);
      setEventCount((count) => count + 1);
      setEvents((current) => {
        const next = [...current, incoming];
        return next.length > MAX_BUFFERED_EVENTS
          ? next.slice(next.length - MAX_BUFFERED_EVENTS)
          : next;
      });
      if (MILESTONE_TYPES.has(incoming.type)) {
        setMilestones((current) => [...current, incoming]);
      }
      if (["run_end", "run_error", "error"].includes(incoming.type)) {
        pollUntilTerminal();
      }
    };
    const connect = () => {
      if (stopped) return;
      setSocketState("connecting");
      socket = new WebSocket(eventSocketUrl(runId));
      socket.onopen = () => {
        retry.current = 0;
        setSocketState("live");
      };
      socket.onmessage = (message) => {
        if (!stopped) accept(JSON.parse(message.data) as LiveEvent);
      };
      socket.onclose = () => {
        setSocketState("offline");
        // Once the run has ended the server closes the stream for good;
        // reconnecting would only replay the same events forever.
        if (!stopped && !finished) {
          const delay = Math.min(1000 * 2 ** retry.current++, 8000);
          timer = window.setTimeout(connect, delay);
        }
      };
    };
    load();
    const statusTimer = window.setInterval(() => { if (!stopped && !finished) load(); }, 2000);
    connect();
    return () => {
      stopped = true;
      if (timer) window.clearTimeout(timer);
      if (pollTimer) window.clearTimeout(pollTimer);
      if (statusTimer) window.clearInterval(statusTimer);
      socket?.close();
    };
  }, [runId, paramRunId, refreshRuns]);

  // 未暂停时渲染快照跟随最新事件流；暂停期间保持冻结。
  useEffect(() => {
    if (!paused) setSnapshot(events);
  }, [events, paused]);

  const visibleAgents = useMemo(() => {
    const ids = run?.agents ?? [];
    const matches = agents.filter((agent) => ids.includes(agent.id));
    return matches.length
      ? matches.map(({ id, name }) => ({ id, name: agentDisplayName(id, name) }))
      : ids.map((id) => ({ id, name: agentDisplayName(id, id) }));
  }, [agents, run]);
  const agentNames = useMemo(
    () => new Map(visibleAgents.map((agent) => [agent.id, agent.name])),
    [visibleAgents],
  );

  const runContext = useMemo(
    () => {
      const context = buildRunContext(milestones, visibleAgents, run?.status);
      const progress = run?.progress;
      return progress && !progress.error ? {
        ...context, dayIndex: (progress.completed_days ?? 0) - 1,
        totalDays: progress.total_days ?? 0, date: progress.date ?? null,
         equity: progress.equity ?? {},
         returnsPct: progress.returns_pct ?? {},
      } : context;
    },
    [milestones, visibleAgents, run],
  );

  const filter = useMemo(
    () => ({ types: groupFilter, agentId: agentFilter }),
    [groupFilter, agentFilter],
  );
  const filteredLatest = useMemo(() => filterEvents(events, filter), [events, filter]);
  const filteredSnapshot = useMemo(
    () => filterEvents(snapshot, filter),
    [snapshot, filter],
  );
  const pendingCount = paused ? filteredLatest.length - filteredSnapshot.length : 0;
  const visibleEvents = useMemo(
    () => filteredSnapshot.slice(-MAX_RENDERED_EVENTS).reverse(),
    [filteredSnapshot],
  );

  const latest = events.at(-1);

  async function startDemo() {
    setDemoBusy(true);
    setError("");
    try {
      const started = await api.startDemo();
      localStorage.setItem("traderharness.activeRun", started.id);
      setParams({ run: started.id });
    } catch (reason) {
      setError((reason as Error).message);
      setDemoBusy(false);
    }
  }

  const [officeOpen, setOfficeOpen] = useState(false);
  // Empty state starts with the user's next task, without empty visual panels.
  if (!runId) {
    return (
      <section>
        <PageHeader
          eyebrow="实时运行"
          title="回测运行"
          description="启动一次回测，在这里观察账户、决策与已确认动作。"
        />
        {(error || runLoadError || runListError) ? <ErrorNotice message={error || runLoadError || runListError} /> : null}
        <div className="idle-run-workspace">
          <div className="lp-rail">
            <aside className="panel lp-idle-panel" aria-label="启动回测">
              <span className="eyebrow">待命</span>
              <h2>{listLoaded ? "暂无运行记录" : "正在查询运行记录…"}</h2>
              <p>
                 新建一次历史回测，观察进度、收益和策略行动。
              </p>
              <div className="lp-idle-actions">
                <button className="button secondary" disabled={demoBusy} onClick={startDemo}>
                  <Play size={15} />
                  {demoBusy ? "正在启动…" : "运行免密演示"}
                </button>
                <button className="button primary" onClick={() => navigate("/backtests/new")}>
                  <Plus size={15} />
                  新建回测
                </button>
              </div>
            </aside>
          </div>
        </div>
      </section>
    );
  }

  return (
    <section className="live-run-page">
      <PageHeader
        eyebrow="实时运行"
        title="回测运行"
        description={undefined}
        actions={
          <>
            {runList.length ? (
              <select
                className="lp-select lp-run-switcher"
                aria-label="切换运行"
                value={runId}
                onChange={(event) => {
                  localStorage.setItem("traderharness.activeRun", event.target.value);
                  setParams({ run: event.target.value });
                }}
              >
                {runList.map((item) => (
                  <option key={item.id} value={item.id}>
                    {item.id.slice(0, 8)} · {statusLabel(item.status)} ·{" "}
                    {item.agents?.length ?? 0} 个智能体
                  </option>
                ))}
              </select>
            ) : null}
            {run && !TERMINAL.has(run.status) ? (
              <button
                className="button danger"
                onClick={() => api.cancelRun(runId).then(setRun).catch((reason: Error) => setError(reason.message))}
              >
                <Ban size={16} />
                安全取消
              </button>
            ) : null}
            {run?.status === "done" && run.result_file ? (
              <button
                className="button primary"
                onClick={() =>
                  navigate(`/results?file=${encodeURIComponent(run.result_file!)}`)
                }
              >
                <FolderOpen size={16} />
                查看研究档案 →
              </button>
            ) : null}
            <button className="button" onClick={() => navigate('/backtests/new')}><Plus size={15}/>新建回测</button>
          </>
        }
      />
      {run?.agents?.includes("pit-fixed-policy") ? (
        <p role="status" className="run-announcement">固定规则演示正在回放真实历史行情录制，不调用模型，不代表模型策略表现。</p>
      ) : null}
      {(error || runLoadError || runListError) ? <ErrorNotice message={error || runLoadError || runListError} /> : null}

      {run?.status === "failed" && run.error ? (
        <ErrorNotice message={`回测失败：${run.error}`} />
      ) : null}
      {run?.progress?.error ? <ErrorNotice message={run.progress.error} /> : null}
      {run?.decision_provider === "codex_host" ? (
        <p role="status" className="run-announcement">
          {({ paused: "已暂停", interrupted: "运行已中断，等待恢复", waiting_agent: "等待 Codex 决策", created: "正在准备运行" } as Record<string, string>)[run.phase_state ?? ""] ?? statusLabel(run.status)}
          {Object.entries(run.current_phases ?? {}).map(([id, phase]) => <span key={id}> · {agentNames.get(id) ?? id}：{phaseLabel(phase.phase)} {phase.sub_window ? windowLabel(phase.sub_window) : ""}</span>)}
        </p>
      ) : null}
      <LiveWorkspace run={run} context={runContext} events={events}/>
      {run?.decision_provider === "codex_host" && run.codex_models && <details className="live-control-section" open={run.status === 'failed' || run.status === 'paused' || undefined}><summary>执行控制与模型 · {Object.values(run.codex_models).map(model=>`${model.model} / ${model.reasoning_effort}`).join(' · ')}{run.budget ? ` · ${run.budget.accepted_calls} / ${run.budget.max_calls} 次调用` : ''}</summary><ExecutorJobPanel kind="backtest" targetId={runId} /></details>}
      <details className="progressive-panel office-disclosure" onToggle={e=>setOfficeOpen(e.currentTarget.open)}><summary>像素办公室<span>查看执行者的状态动画</span></summary>{officeOpen && <OfficeFloor agents={visibleAgents} events={events} latestEvent={latest} runContext={runContext}/>}</details>
      <details className="live-diagnostics"><summary>运行日志与连接 · {eventCount} 条事件</summary>
      <div className="metric-grid live-metrics">
        <Metric
          label="事件连接"
           value={run && TERMINAL.has(run.status) && socketState === "offline" ? "已结束" : statusLabel(socketState)}
           note={<><Radio size={13} /> {run && TERMINAL.has(run.status) && socketState === "offline" ? "事件流已关闭，可查看历史记录" : "连接中断后自动恢复"}</>}
           tone={run && TERMINAL.has(run.status) || socketState === "live" ? "positive" : "warning"}
        />
        <Metric label="事件数量" value={eventCount} note="按事件序号去重" />
        <Metric label="执行者数量" value={run?.agents?.length ?? "—"} note="账户相互隔离" />
        {run?.budget ? <Metric label="已用决策预算" value={`${run.budget.accepted_calls} / ${run.budget.max_calls}`} note={`剩余 ${run.budget.remaining_calls} 次；宿主 token 和费用另计`} /> : null}
      </div>
      <div className="lr-event-layout">
        <div>
          <aside className="event-stream panel">
            <div className="panel-heading">
              <div>
                <span className="eyebrow">事件日志</span>
                <h2>决策事件流</h2>
              </div>
              <span className="status-chip">{eventCount} 条事件</span>
            </div>
            <div className="lp-stream-toolbar">
              <div className="lp-chips" role="group" aria-label="按类型过滤">
                {GROUP_ORDER.map((group) => (
                  <button
                    key={group}
                    className={`lp-chip${groupFilter === group ? " active" : ""}`}
                    onClick={() => setGroupFilter(group)}
                  >
                    {EVENT_GROUP_LABELS[group]}
                  </button>
                ))}
              </div>
              <div className="lp-stream-controls">
                {visibleAgents.length > 1 ? (
                  <select
                    className="lp-select"
                    aria-label="按智能体过滤"
                    value={agentFilter}
                    onChange={(event) => setAgentFilter(event.target.value)}
                  >
                    <option value="all">全部智能体</option>
                    {visibleAgents.map((agent) => (
                      <option key={agent.id} value={agent.id}>
                        {agent.name}
                      </option>
                    ))}
                  </select>
                ) : null}
                <button
                  className={`lp-pause${paused ? " active" : ""}`}
                  aria-pressed={paused}
                  onClick={() => setPaused((current) => !current)}
                >
                  {paused ? <Play size={13} /> : <Pause size={13} />}
                  {paused ? "恢复滚动" : "暂停滚动"}
                </button>
              </div>
            </div>
            <div className="lp-stream-body">
              {paused && pendingCount > 0 ? (
                <button className="lp-new-pill" onClick={() => setPaused(false)}>
                  +{pendingCount} 条新事件，点击恢复
                </button>
              ) : null}
              <ol>
                {visibleEvents.map((event) => {
                  const owner = eventAgentId(event);
                  return (
                    <li key={event.sequence}>
                      <span className={`event-dot ${event.type}`} />
                      <div>
                        <strong>{eventLabel(event)}</strong>
                        <small>
                          #{event.sequence} · {String(event.data.date ?? "运行时")}
                          {owner ? (
                            <span className="event-agent">{agentNames.get(owner) ?? owner}</span>
                          ) : null}
                        </small>
                        <EventDetails event={event}/>
                      </div>
                    </li>
                  );
                })}
              </ol>
            </div>
          </aside>
        </div>
      </div>
      </details>
    </section>
  );
}
