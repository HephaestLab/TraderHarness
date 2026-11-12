import {
  Activity,
  AlertTriangle,
  Bot,
  CheckCircle2,
  Database,
  ExternalLink,
  FileCheck2,
  KeyRound,
  RefreshCw,
  Send,
  ShieldCheck,
} from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import {
  callTool,
  getInitialSnapshot,
  persistUiState,
  sendFollowUp,
  subscribeSnapshots,
} from "./bridge";
import type { MetricSet, WorkspaceSnapshot } from "./types";

const TERMINAL = new Set(["complete", "cancelled", "failed"]);

function pct(value?: number) {
  if (value == null || !Number.isFinite(value)) return "—";
  return `${value >= 0 ? "+" : ""}${value.toFixed(2)}%`;
}

function statusLabel(status?: string) {
  return ({
    complete: "已完成",
    cancelled: "已取消",
    failed: "失败",
    waiting_agent: "等待 Codex 决策",
    finalizing: "正在落盘",
    running: "运行中",
    created: "正在启动",
  } as Record<string, string>)[status ?? ""] ?? "暂无运行";
}

function Status({ status }: { status?: string }) {
  const active = Boolean(status && !TERMINAL.has(status));
  const failed = status === "failed";
  return (
    <span className={`control-status${active ? " active" : ""}${failed ? " failed" : ""}`}>
      <i />{statusLabel(status)}
    </span>
  );
}

function MetricStrip({ metrics }: { metrics?: MetricSet }) {
  const rows = [
    ["累计收益", pct(metrics?.total_return_pct)],
    ["夏普", metrics?.sharpe_ratio?.toFixed(2) ?? "—"],
    ["最大回撤", pct(metrics?.max_drawdown_pct)],
    ["成交", String(metrics?.total_trades ?? 0)],
  ];
  return (
    <div className="control-metrics">
      {rows.map(([label, value]) => <div key={label}><span>{label}</span><strong>{value}</strong></div>)}
    </div>
  );
}

export function CodexWorkbench({ initialSnapshot }: { initialSnapshot?: WorkspaceSnapshot }) {
  const [snapshot, setSnapshot] = useState<WorkspaceSnapshot | undefined>(initialSnapshot ?? getInitialSnapshot());
  const [workspace, setWorkspace] = useState(snapshot?.workspace);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const rootRef = useRef<HTMLDivElement>(null);

  useEffect(() => subscribeSnapshots((next) => {
    setSnapshot(next);
    if (next.workspace) setWorkspace(next.workspace);
  }), []);
  useEffect(() => {
    persistUiState({
      run_id: snapshot?.selected_run?.run_id,
      result_file: snapshot?.selected_result?.file,
      surface: "control_card",
    });
  }, [snapshot?.selected_result?.file, snapshot?.selected_run?.run_id]);
  useEffect(() => {
    if (!snapshot?.selected_run || TERMINAL.has(snapshot.selected_run.status)) return;
    const timer = window.setTimeout(async () => {
      const next = await callTool("get_workspace_state", {
        run_id: snapshot.selected_run?.run_id ?? "",
        result_file: snapshot.selected_result?.file ?? "",
        result_detail: "summary",
      });
      if (next && typeof next === "object" && "schema_version" in next) setSnapshot(next as WorkspaceSnapshot);
    }, Math.max(1_000, snapshot.refresh_after_ms));
    return () => window.clearTimeout(timer);
  }, [snapshot]);
  useEffect(() => {
    if (!rootRef.current || !window.openai?.notifyIntrinsicHeight) return;
    const observer = new ResizeObserver(() => window.openai?.notifyIntrinsicHeight?.(rootRef.current?.scrollHeight ?? 560));
    observer.observe(rootRef.current);
    return () => observer.disconnect();
  }, []);

  const selectedAgent = useMemo(() => {
    const result = snapshot?.selected_result;
    const id = result?.comparison?.best_agent_id ?? Object.keys(result?.agents ?? {})[0];
    return id ? result?.agents[id] : undefined;
  }, [snapshot?.selected_result]);
  const run = snapshot?.selected_run;
  const result = snapshot?.selected_result;

  const refresh = async () => {
    if (!snapshot) return;
    setLoading(true);
    setError("");
    try {
      const next = await callTool("get_workspace_state", {
        run_id: run?.run_id ?? "",
        result_file: result?.file ?? "",
        result_detail: "summary",
      });
      if (next && typeof next === "object" && "schema_version" in next) setSnapshot(next as WorkspaceSnapshot);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason));
    } finally {
      setLoading(false);
    }
  };

  const ensureWorkspace = async () => {
    setLoading(true);
    setError("");
    try {
      const next = await callTool("launch_full_workbench", {
        run_id: run?.run_id ?? "",
        result_file: result?.file ?? "",
      });
      if (next && typeof next === "object" && "url" in next) setWorkspace(next as WorkspaceSnapshot["workspace"]);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason));
    } finally {
      setLoading(false);
    }
  };

  const askCodex = async () => {
    const target = result?.file
      ? `结果 ${result.file}`
      : run?.run_id
        ? `运行 ${run.run_id}`
        : "当前 TraderHarness 环境";
    await sendFollowUp(
      `请分析${target}。先读取 TraderHarness 的权威状态；如需页面上下文，请让我在完整工作台里选中对应曲线、交易或轨迹证据。`,
    );
  };

  if (!snapshot) {
    return (
      <div ref={rootRef} className="control-card control-loading">
        <RefreshCw className="spin" size={22} />
        <div><strong>正在连接 TraderHarness</strong><span>等待本地 Harness 返回权威状态</span></div>
      </div>
    );
  }

  return (
    <div ref={rootRef} className="control-card">
      <header className="control-header">
        <div className="control-brand"><span>TH</span><div><strong>TraderHarness</strong><small>Codex 控制卡片</small></div></div>
        <button type="button" aria-label="刷新控制卡片" disabled={loading} onClick={() => void refresh()}>
          <RefreshCw className={loading ? "spin" : ""} size={16} />
        </button>
      </header>

      <section className="control-hero">
        <div>
          <span className="control-eyebrow">FULL WEB APP + CODEX</span>
          <h1>完整研究台在 Codex 浏览器中运行</h1>
          <p>这张卡片只负责状态与入口；回测配置、模拟盘、图表、轨迹和页面框选提问都在完整 WebUI 中完成。</p>
        </div>
        <div className="control-actions">
          {workspace?.ready && workspace.url ? (
            <a className="control-primary" href={workspace.url} target="_blank" rel="noreferrer">
              打开完整工作台 <ExternalLink size={15} />
            </a>
          ) : (
            <button className="control-primary" type="button" disabled={loading} onClick={() => void ensureWorkspace()}>
              {loading ? <RefreshCw className="spin" size={15} /> : <ExternalLink size={15} />}启动完整工作台
            </button>
          )}
          <button className="control-secondary" type="button" onClick={() => void askCodex()}>
            <Send size={14} />让 Codex 分析
          </button>
        </div>
      </section>

      {error || workspace?.error ? <div className="control-error"><AlertTriangle size={15} />{error || workspace?.error}</div> : null}

      <section className="control-run">
        <div className="control-section-heading">
          <div><span className="control-eyebrow">CURRENT RUN</span><h2>{run?.run_id ?? "尚未创建 Codex 回测"}</h2></div>
          <Status status={run?.status} />
        </div>
        {run ? (
          <div className="control-run-grid">
            <div><Bot size={16} /><span>Agent</span><strong>{run.agents.join(" · ")}</strong></div>
            <div><Activity size={16} /><span>动作</span><strong>{run.action_count}</strong></div>
            <div><FileCheck2 size={16} /><span>结果</span><strong>{run.result_file ?? "尚未落盘"}</strong></div>
          </div>
        ) : (
          <p className="control-empty">在对话中让 Codex 创建回测后，这里会持续显示当前状态。</p>
        )}
      </section>

      {result ? (
        <section className="control-result">
          <div className="control-section-heading">
            <div><span className="control-eyebrow">LATEST RESULT</span><h2>{result.start_date} — {result.end_date}</h2></div>
            {result.codex?.replay_verified ? <span className="verified"><CheckCircle2 size={13} />回放一致</span> : null}
          </div>
          <MetricStrip metrics={selectedAgent?.metrics} />
        </section>
      ) : null}

      <footer className="control-footer">
        <span><Database size={12} />本地数据</span>
        <span><ShieldCheck size={12} />Harness 托管执行</span>
        <span><KeyRound size={12} />无需额外 LLM Key</span>
      </footer>
    </div>
  );
}
