import { useEffect, useState, type FormEvent } from "react";
import { CheckCircle2, Database, RefreshCw, TriangleAlert } from "lucide-react";
import { Link } from "react-router-dom";
import { api } from "../api";
import type { AgentCard, BacktestDataCheck, RuntimeStatus } from "../types";
import { ErrorNotice } from "./Metric";
import { useCodexPage } from "../codex/PageBridge";
const names: Record<string, string> = {
  daily: "日线行情",
  five_minute: "五分钟行情",
  announcements: "公告",
  news: "新闻",
  news_cls: "财经新闻",
  fundamentals: "财务数据",
  valuation: "估值",
  dividends: "分红与公司行动",
  index_300: "沪深 300 基准",
  benchmark: "基准指数",
};
export function DataPreflight() {
  const [runtime, setRuntime] = useState<RuntimeStatus>();
  const [agents, setAgents] = useState<AgentCard[]>([]);
  const [agent, setAgent] = useState("");
  const [start, setStart] = useState("");
  const [end, setEnd] = useState("");
  const [result, setResult] = useState<BacktestDataCheck>();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const { setPageDetails } = useCodexPage();
  async function load() {
    setError("");
    try {
      const [status, cards] = await Promise.all([api.status(), api.agents()]);
      setRuntime(status);
      setAgents(cards);
      setAgent((old) => old || cards[0]?.id || "");
    } catch (e) {
      setError(String(e));
    }
  }
  useEffect(() => {
    void load();
  }, []);
  useEffect(() => {
    setPageDetails({
      view: "data",
      agent_id: agent,
      start_date: start,
      end_date: end,
      preflight: result ?? null,
    });
  }, [agent, start, end, result, setPageDetails]);
  async function check(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError("");
    setResult(undefined);
    try {
      setResult(
        await api.checkBacktestData({
          agent_ids: [agent],
          start_date: start,
          end_date: end,
        }),
      );
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <section className="data-page">
      <button className="button" disabled={busy} onClick={() => void load()}>
        <RefreshCw size={15} />
        刷新状态
      </button>
      {error && <ErrorNotice message={error} />}
      <div className="data-workspace task-column">
        <article className="panel">
          <div className="panel-heading">
            <h2>检查回测区间</h2>
            <Database size={18} />
          </div>
          <form className="data-check-form" onSubmit={check}>
            <label>
              策略版本
              <select
                required
                disabled={busy}
                value={agent}
                onChange={(e) => {
                  setAgent(e.target.value);
                  setResult(undefined);
                }}
              >
                {agents.map((a) => (
                  <option value={a.id} key={a.id}>
                    {a.name} · {a.id}
                  </option>
                ))}
              </select>
            </label>
            <div className="form-row">
              <label>
                开始日期
                <input
                  required
                  disabled={busy}
                  type="date"
                  value={start}
                  max={end || undefined}
                  onChange={(e) => {
                    setStart(e.target.value);
                    setResult(undefined);
                  }}
                />
              </label>
              <label>
                结束日期
                <input
                  required
                  disabled={busy}
                  type="date"
                  min={start || undefined}
                  value={end}
                  onChange={(e) => {
                    setEnd(e.target.value);
                    setResult(undefined);
                  }}
                />
              </label>
            </div>
            <button
              className="button primary"
              disabled={busy || !agent || !start || !end}
            >
              {busy ? "正在核对完整区间…" : "检查数据覆盖"}
            </button>
          </form>
          {result && (
            <div aria-live="polite">
              <h3 className="data-check-heading">
                {result.ready ? (
                  <CheckCircle2 size={18} />
                ) : (
                  <TriangleAlert size={18} />
                )}{" "}
                {result.ready ? "所选区间检查通过" : "存在阻止启动的数据缺口"}
              </h3>
              <p className="muted">
                {result.trading_days} 个交易日 · {result.history_sessions}{" "}
                个历史观察日
              </p>
              {result.checks
                .filter((row) => !row.ready)
                .map((row) => (
                  <section key={row.dataset} className="data-check-row">
                    <h3 className={row.ready ? "" : "warning"}>
                      {row.ready ? "✓" : "!"} {row.label}
                    </h3>
                    <p>{row.detail}</p>
                    {row.missing_dates?.length ||
                    row.missing_examples?.length ? (
                      <details>
                        <summary>查看缺失日期和证券</summary>
                        <p>{row.missing_dates?.join("、")}</p>
                        {row.missing_examples?.map((r, i) => (
                          <p key={i}>
                            {r.date} · {r.stock_code}
                          </p>
                        ))}
                      </details>
                    ) : null}
                  </section>
                ))}
              {result.checks.some((row) => row.ready) && (
                <details className="checked-sources">
                  <summary>
                    已通过的检查 ·{" "}
                    {result.checks.filter((row) => row.ready).length} 项
                  </summary>
                  {result.checks
                    .filter((row) => row.ready)
                    .map((row) => (
                      <p key={row.dataset}>
                        <strong>{row.label}</strong> · {row.detail}
                      </p>
                    ))}
                </details>
              )}
              <p className="muted">{result.scope}</p>
              {!result.ready && (
                <Link
                  className="button"
                  to={`/data?${new URLSearchParams({
                    datasets: result.checks
                      .filter((row) => !row.ready)
                      .map((row) =>
                        row.dataset === "five_minute"
                          ? "5min"
                          : row.dataset === "index_300"
                            ? "benchmark"
                            : row.dataset,
                      )
                      .join(","),
                    start: [
                      start,
                      ...result.checks.flatMap(
                        (row) => row.missing_dates || [],
                      ),
                    ].sort()[0],
                    end,
                  })}`}
                >
                  选择缺失数据并补齐 →
                </Link>
              )}
              {result.ready && (
                <Link
                  className="button primary"
                  to={`/backtests/new?agent=${encodeURIComponent(agent)}&start=${start}&end=${end}`}
                >
                  用此区间配置回测 →
                </Link>
              )}
            </div>
          )}
        </article>
        <details className="progressive-panel data-source-details">
          <summary>
            本机数据文件
            <span>
              {runtime
                ? `${Object.values(runtime.dataset).filter(Boolean).length} / ${Object.keys(runtime.dataset).length} 类已安装`
                : "正在读取…"}
            </span>
          </summary>
          <p className="muted">安装状态，仅用于定位缺失的数据源。</p>
          <div className="data-inventory">
            {runtime ? (
              Object.entries(runtime.dataset).map(([key, ok]) => (
                <div key={key}>
                  <strong>{names[key] || key}</strong>
                  <span>{ok ? "已安装" : "未安装"}</span>
                </div>
              ))
            ) : (
              <p role="status">正在读取…</p>
            )}
          </div>
        </details>
        <details className="progressive-panel">
          <summary>检查范围与补全方法</summary>
          <p className="muted">
            在 Codex 中说明缺失的数据源和区间，由 TraderHarness Skill
            检查本机数据。开始回测前仍会再次执行预检。
          </p>
          <p className="muted">
            模拟账户使用实时行情；报价迟到、缺失和交易窗口超时在账户页单独显示。
          </p>
          <Link to="/paper/accounts">查看模拟账户 →</Link>
        </details>
      </div>
    </section>
  );
}
