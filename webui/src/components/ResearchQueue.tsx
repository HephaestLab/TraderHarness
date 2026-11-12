import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { Activity, ArrowUpRight, TriangleAlert } from "lucide-react";
import { api } from "../api";
import { paperActionState } from "../activityProjection";
import { statusLabel } from "../locale";
import type { ContinuousPaperAccount, RunState } from "../types";
export function ResearchQueue() {
  const [accounts, setAccounts] = useState<ContinuousPaperAccount[]>([]);
  const [runs, setRuns] = useState<RunState[]>([]);
  const [error, setError] = useState("");
  const [loaded, setLoaded] = useState(false);
  useEffect(() => {
    let closed = false;
    let timer: ReturnType<typeof setTimeout>;
    async function load() {
      try {
        const [a, r] = await Promise.all([api.paperAccounts(), api.runs()]);
        if (!closed) {
          setAccounts(a);
          setRuns(r);
          setError("");
          setLoaded(true);
        }
      } catch (e) {
        if (!closed) setError(`运行列表暂未同步：${String(e)}`);
      } finally {
        if (!closed) timer = setTimeout(load, 5000);
      }
    }
    void load();
    return () => {
      closed = true;
      clearTimeout(timer);
    };
  }, []);
  const active = runs
    .filter((r) => !["done", "cancelled"].includes(r.status))
    .slice(0, 3);
  return (
    <section className="overview-queue" aria-label="继续研究">
      <div className="overview-queue-head">
        <h2>继续上次的研究</h2>
        <div className="queue-destinations"><Link className="text-action" to="/paper/accounts">模拟盘 <ArrowUpRight size={13}/></Link><Link className="text-action" to="/live">回测运行 <ArrowUpRight size={13}/></Link></div>
      </div>
      {error ? (
        <p role="status" className="muted">
          {error}
        </p>
      ) : (
        <div className="overview-queue-items">
          {accounts.slice(0, 3).map((account) => {
            const state = paperActionState(account);
            return (
              <Link
                key={account.id}
                className={`research-item${state.current.tone === "warning" ? " warning" : ""}`}
                to={`/paper/accounts?account=${account.id}`}
              >
                <span className="eyebrow">
                  {state.current.tone === "warning" ? (
                    <TriangleAlert size={13} />
                  ) : (
                    <Activity size={13} />
                  )}
                  模拟账户 · {state.current.title}
                </span>
                <strong>{account.name}</strong>
                <small>{state.next.title}</small>
              </Link>
            );
          })}
          {active.map((run) => (
            <Link
              className={`research-item${run.status === "failed" ? " warning" : ""}`}
              key={run.id}
              to={`/live?run=${run.id}`}
            >
              <span className="eyebrow">
                历史回测 · {statusLabel(run.status)}
              </span>
              <strong>{(run.agents ?? []).join(" / ")}</strong>
              <small>
                {run.error?.slice(0, 100) ||
                  `${run.progress?.completed_days ?? 0} / ${run.progress?.total_days ?? "—"} 个交易日已结算`}
              </small>
            </Link>
          ))}
          {!accounts.length && !active.length && loaded ? (
            <Link className="research-item" to="/agents">
              <span className="eyebrow">开始研究</span>
              <strong>验证一个策略想法</strong>
              <small>选择或创建策略版本，再用历史回测检查证据。</small>
            </Link>
          ) : null}
        </div>
      )}
    </section>
  );
}
