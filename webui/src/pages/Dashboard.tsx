import { Play, Plus, ArrowUpRight } from "lucide-react";
import { useEffect, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { api } from "../api";
import { ErrorNotice, PageHeader } from "../components/Metric";
import { RunForm } from "../components/RunForm";
import { CodexRunForm } from "../components/CodexRunForm";
import { ResearchQueue } from "../components/ResearchQueue";
import { useToast } from "../components/Toast";
import { formatDate, statusTone } from "../locale";
import type { AgentCard, ResultSummary, RuntimeStatus } from "../types";

export function Dashboard({ setup = false }: { setup?: boolean }) {
  const [status, setStatus] = useState<RuntimeStatus | null>(null);
  const [agents, setAgents] = useState<AgentCard[]>([]);
  const [results, setResults] = useState<ResultSummary[]>([]);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const navigate = useNavigate();
  const [params] = useSearchParams();
  const toast = useToast();
  // Preserve strategy links from older versions of the app.
  const configuring = setup || params.has("agent") || params.get("new") === "1";
  const codexHosted = status?.providers.codex_host_available === true;
  const providerReady =
    status?.providers.deepseek_configured ||
    status?.providers.llm_source === "settings";
  useEffect(() => {
    let closed = false;
    Promise.all([api.status(), api.agents(), api.results()])
      .then(([runtime, cards, runs]) => {
        if (closed) return;
        setStatus(runtime);
        setAgents(cards);
        setResults([...runs].sort((a, b) => b.file.localeCompare(a.file)));
      })
      .catch((reason: Error) => {
        if (!closed) setError(reason.message);
      })
      .finally(() => {
        if (!closed) setLoading(false);
      });
    return () => {
      closed = true;
    };
  }, []);
  function openRun(id: string) {
    localStorage.setItem("traderharness.activeRun", id);
    navigate(`/live?run=${encodeURIComponent(id)}`);
  }
  async function startDemo() {
    setBusy(true);
    setError("");
    try {
      openRun((await api.startDemo()).id);
    } catch (reason) {
      setError((reason as Error).message);
      setBusy(false);
    }
  }
  return (
    <section className={configuring ? "backtest-setup-page" : "dashboard-page"}>
      <PageHeader
        eyebrow={configuring ? "历史策略验证" : "研究工作台"}
        title={configuring ? "新建回测" : "工作台"}
        description={
          configuring
            ? "选择策略、区间和模型。数据检查通过后开始执行。"
            : "继续当前任务，或查看最近完成的回测。"
        }
        actions={
          configuring ? (
            <Link className="button" to="/live">
              返回回测运行
            </Link>
          ) : (
            <Link className="button primary" to="/backtests/new">
              <Plus size={16} />
              新建回测
            </Link>
          )
        }
      />
      {error && <ErrorNotice message={error} />}
      {loading && (
        <div
          className="skeleton skeleton-panel"
          role="status"
          aria-label="正在加载工作台"
        />
      )}
      {!loading &&
        (configuring ? (
          <article className="panel setup-panel">
            {codexHosted ? (
              <CodexRunForm
                key={params.get("agent")}
                initialAgentId={params.get("agent")}
                initialStartDate={params.get("start")}
                initialEndDate={params.get("end")}
                agents={agents}
                dataReady={
                  !!status?.dataset.daily && !!status?.dataset.five_minute
                }
                onStarted={openRun}
              />
            ) : agents.length ? (
              <RunForm
                key={params.get("agent")}
                initialAgentId={params.get("agent")}
                initialStartDate={params.get("start")}
                initialEndDate={params.get("end")}
                agents={agents}
                busy={busy}
                onSubmit={async (payload) => {
                  setBusy(true);
                  setError("");
                  try {
                    openRun((await api.startRun(payload)).id);
                  } catch (reason) {
                    const message = (reason as Error).message;
                    setError(message);
                    toast.error(`回测启动失败：${message}`);
                    setBusy(false);
                  }
                }}
              />
            ) : (
              <div className="empty-state">
                先<Link to="/agents">选择或创建策略</Link>，再启动回测。
              </div>
            )}
          </article>
        ) : (
          <>
            <ResearchQueue />
            <article className="panel recent-panel dashboard-recent">
              <div className="panel-heading">
                <h2>最近完成</h2>
                <Link className="text-action" to="/results">
                  全部回测结果 <ArrowUpRight size={14} />
                </Link>
              </div>
              <div className="result-list compact">
                {results
                  .filter((result) => result.status === "done")
                  .slice(0, 4)
                  .map((result) => (
                    <button
                      key={result.file}
                      onClick={() =>
                        navigate(
                          `/results?file=${encodeURIComponent(result.file)}`,
                        )
                      }
                    >
                      <span
                        className={`status-dot ${statusTone(result.status)}`}
                      />
                      <span className="result-row-main">
                        <strong>
                          {formatDate(result.start_date)} →{" "}
                          {formatDate(result.end_date)}
                        </strong>
                        <small>
                          {result.agent_count ?? 1} 个策略 ·{" "}
                          {result.trading_days} 个交易日
                        </small>
                      </span>
                      <span
                        className={
                          result.metrics?.total_return_pct == null
                            ? "number"
                            : result.metrics.total_return_pct >= 0
                              ? "number positive"
                              : "number negative"
                        }
                      >
                        {result.metrics?.total_return_pct == null
                          ? "—"
                          : `${result.metrics.total_return_pct.toFixed(2)}%`}
                      </span>
                    </button>
                  ))}
                {!results.some((r) => r.status === "done") && (
                  <p className="muted">
                    完成首次回测后，在这里查看表现与决策依据。
                  </p>
                )}
              </div>
            </article>
            <details className="progressive-panel">
              <summary>
                环境与快速体验
                <span>
                  {codexHosted
                    ? "Codex 托管"
                    : providerReady
                      ? "模型 API 已配置"
                      : "仅可回放"}{" "}
                  · {agents.length} 个策略
                </span>
              </summary>
              <p>
                历史行情
                {status?.dataset.daily && status?.dataset.five_minute
                  ? "已安装；启动前会检查所选区间。"
                  : "尚未完整安装。"}
              </p>
              <p>免密演示会回放固定规则在真实历史行情上的录制，不调用模型，也不代表模型策略表现。</p>
              <div className="secondary-actions">
                <Link className="button" to="/data">
                  检查数据
                </Link>
                <button className="button" onClick={startDemo} disabled={busy}>
                  <Play size={15} />
                  {busy ? "正在启动…" : "运行免密演示"}
                </button>
                <Link className="text-action" to="/showcase">
                  了解遮罩对照 →
                </Link>
              </div>
            </details>
          </>
        ))}
    </section>
  );
}
