import { Activity, BrainCircuit, CandlestickChart as ChartIcon, ChevronLeft, ChevronRight, CircleDollarSign, Download, Eye, EyeOff, GitCompareArrows, List, Trash2, Trophy } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { api } from "../api";
import { conditionSymbol } from "../conditionalOrders";
import { DecisionTimeline } from "../components/DecisionTimeline";
import { ZeroOrderNotice } from '../components/ResearchQuality';
import { DrawdownChart } from "../components/DrawdownChart";
import { EquityChart, type EquityMarker } from "../components/EquityChart";
import { ErrorNotice, Metric, PageHeader } from "../components/Metric";
import { ResultCompare } from "../components/ResultCompare";
import { useToast } from "../components/Toast";
import { TradeReviewWorkbench } from "../components/TradeReviewWorkbench";
import { ActionRail, Workspace, type ActionEvidence } from "../components/Workspace";
import { useCodexPage } from "../codex/PageBridge";
import {
  agentDisplayName,
  behaviorLabel,
  benchmarkLabel,
  formatDate,
  sideLabel,
  statusLabel,
  statusTone,
  toolLabel,
  windowLabel,
} from "../locale";
import type { AnalyzedAgent, ResultAnalysis, ResultSummary } from "../types";

function pct(value?: number) {
  return value == null ? "—" : `${value.toFixed(2)}%`;
}

function recordedExcessReturn(agent: AnalyzedAgent): number | undefined {
  const recorded = agent.vs_benchmark;
  if (Number.isFinite(recorded.alpha)) return recorded.alpha;
  const benchmarkReturn = recorded.benchmark_return_pct;
  const agentReturn = agent.metrics.total_return_pct;
  if (Number.isFinite(benchmarkReturn) && Number.isFinite(agentReturn)) {
    return agentReturn! - benchmarkReturn;
  }
  return undefined;
}

function signedMoney(value: number) {
  const sign = value > 0 ? "+" : value < 0 ? "-" : "";
  return `${sign}¥${Math.abs(value).toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

function signedPct(value: number | null) {
  if (value == null) return "—";
  const sign = value > 0 ? "+" : "";
  return `${sign}${value.toFixed(2)}%`;
}

function securityLabel(stockCode?: string, stockName?: string) {
  const code = stockCode || "—";
  const name = stockName?.trim();
  return name && name !== code && !name.startsWith("公司-") ? `${name}（${code}）` : code;
}

type SortMode = "latest" | "return" | "days";

const MAX_COMPARE = 4;
const RESULT_REFRESH_MS = 2_000;

/** Recency key for result artifacts: YYYYMMDD_HHMMSS prefix, else full filename. */
export function resultArtifactRecencyKey(file: string): string {
  const match = /^(\d{8}_\d{6})/.exec(file);
  return match?.[1] ?? file;
}

function ConfirmDialog({
  file,
  busy,
  onCancel,
  onConfirm,
}: {
  file: string;
  busy: boolean;
  onCancel: () => void;
  onConfirm: () => void;
}) {
  return (
    <div className="modal-backdrop" role="presentation" onClick={onCancel}>
      <div
        className="confirm-dialog"
        role="alertdialog"
        aria-modal="true"
        aria-label="删除结果工件"
        onClick={(event) => event.stopPropagation()}
      >
        <h2>删除结果工件？</h2>
        <p>
          将永久删除 <code>{file}</code>，该操作无法恢复。
        </p>
        <div className="dialog-actions">
          <button className="button secondary" onClick={onCancel} disabled={busy}>取消</button>
          <button className="button danger" onClick={onConfirm} disabled={busy}>
            <Trash2 size={15} /> {busy ? "正在删除…" : "确认删除"}
          </button>
        </div>
      </div>
    </div>
  );
}

export function Results() {
  const [params, setParams] = useSearchParams();
  const [items, setItems] = useState<ResultSummary[]>([]);
  const [itemsLoaded, setItemsLoaded] = useState(false);
  const [analysis, setAnalysis] = useState<ResultAnalysis | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const [evidenceLoading, setEvidenceLoading] = useState(false);
  const [sharing, setSharing] = useState(false);
  const [filter, setFilter] = useState("");
  const [sort, setSort] = useState<SortMode>("latest");
  const [libraryCount,setLibraryCount]=useState(48);
  useEffect(()=>setLibraryCount(48),[filter,sort]);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [compareFiles, setCompareFiles] = useState<string[] | null>(null);
  const [pendingDelete, setPendingDelete] = useState<string | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [revealedFile, setRevealedFile] = useState<string | null>(null);
  const toast = useToast();
  const file = params.get("file");
  const revealEntities = Boolean(file && revealedFile === file);
  const requestKeyRef = useRef("");

  async function shareSummary() {
    if (!file || sharing) return;
    setSharing(true);
    try {
      const response = await fetch(`/api/results/${encodeURIComponent(file)}/share`);
      if (!response.ok) {
        const problem = await response.json().catch(() => ({}));
        throw new Error(problem.detail || `导出失败 (${response.status})`);
      }
      const url = URL.createObjectURL(await response.blob());
      const link = document.createElement("a");
      link.href = url; link.download = "traderharness-result.zip"; link.click();
      setTimeout(() => URL.revokeObjectURL(url), 10000);
      toast.info("分享包已生成：包含离线结果页、Markdown 摘要和审计清单");
    } catch (reason) { toast.error(`分享导出失败：${(reason as Error).message}`); }
    finally { setSharing(false); }
  }

  useEffect(() => {
    let stopped = false;
    let refreshTimer: number | undefined;
    const refresh = () => {
      api.results()
        .then((nextItems) => {
          if (stopped) return;
          setItems(nextItems);
          setItemsLoaded(true);
        })
        .catch((reason: Error) => {
          if (stopped) return;
          setItemsLoaded(true);
          setError(reason.message);
        })
        .finally(() => {
          if (!stopped) refreshTimer = window.setTimeout(refresh, RESULT_REFRESH_MS);
        });
    };
    refresh();
    return () => {
      stopped = true;
      if (refreshTimer) window.clearTimeout(refreshTimer);
    };
  }, []);
  const selectedItem = file ? items.find((item) => item.file === file) : undefined;
  const selectedStatus = selectedItem?.status;
  const selectedError = selectedItem?.error;
  useEffect(() => {
    if (!file) {
      setAnalysis(null);
      requestKeyRef.current = "";
      return;
    }
    if (!itemsLoaded) {
      setLoading(true);
      return;
    }
    if (selectedStatus === "running") {
      requestKeyRef.current = `${file}:running`;
      setAnalysis(null);
      setLoading(false);
      setError("");
      return;
    }
    if (selectedStatus === "failed") {
      requestKeyRef.current = `${file}:failed`;
      setAnalysis(null);
      setLoading(false);
      setError(selectedError ? `回测失败：${selectedError}` : "回测失败，结果工件未完成。");
      return;
    }
    const requestKey = `${file}:${revealEntities ? "original" : "masked"}`;
    requestKeyRef.current = requestKey;
    let cancelled = false;
    setLoading(true);
    setEvidenceLoading(false);
    setAnalysis(null);
    setError("");
    // Only the analysis dossier is loaded up front; the raw artifact can be
    // tens of MB (full trajectory) and is only needed when exporting.
    const request = revealEntities
      ? api.resultAnalysis(file, true)
      : api.resultAnalysis(file);
    request
      .then((payload) => {
        if (!cancelled && requestKeyRef.current === requestKey) setAnalysis(payload);
      })
      .catch((reason: Error) => {
        if (cancelled) return;
        setError(reason.message);
        if (revealEntities) setRevealedFile(null);
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [file, revealEntities, itemsLoaded, selectedStatus, selectedError]);

  async function loadFullEvidence() {
    if (!file || !analysis || analysis.detail !== "summary" || evidenceLoading) return;
    const requestKey = `${file}:${revealEntities ? "original" : "masked"}`;
    setEvidenceLoading(true);
    setError("");
    try {
      const payload = await api.resultAnalysis(file, revealEntities, "full");
      if (requestKeyRef.current === requestKey) setAnalysis(payload);
    } catch (reason) {
      if (requestKeyRef.current === requestKey) setError((reason as Error).message);
    } finally {
      if (requestKeyRef.current === requestKey) setEvidenceLoading(false);
    }
  }

  const visibleItems = useMemo(() => {
    const needle = filter.trim().toLowerCase();
    const filtered = needle
      ? items.filter((item) =>
          [item.file, item.start_date, item.end_date]
            .filter(Boolean)
            .some((text) => String(text).toLowerCase().includes(needle)),
        )
      : [...items];
    if (sort === "return") {
      filtered.sort(
        (a, b) => (b.metrics?.total_return_pct ?? -Infinity) - (a.metrics?.total_return_pct ?? -Infinity),
      );
    } else if (sort === "days") {
      filtered.sort((a, b) => b.trading_days - a.trading_days);
    } else {
      // Newest recorded artifact first — not newest backtest calendar window.
      filtered.sort((a, b) =>
        resultArtifactRecencyKey(b.file).localeCompare(resultArtifactRecencyKey(a.file)),
      );
    }
    return filtered;
  }, [items, filter, sort]);

  function toggleSelect(target: string) {
    setSelected((current) => {
      const next = new Set(current);
      if (next.has(target)) {
        next.delete(target);
      } else if (next.size >= MAX_COMPARE) {
        toast.info(`最多同时对比 ${MAX_COMPARE} 个工件`);
      } else {
        next.add(target);
      }
      return next;
    });
  }

  async function confirmDelete() {
    if (!pendingDelete) return;
    setDeleting(true);
    try {
      await api.deleteResult(pendingDelete);
      setItems((current) => current.filter((item) => item.file !== pendingDelete));
      setSelected((current) => {
        const next = new Set(current);
        next.delete(pendingDelete);
        return next;
      });
      toast.success(`已删除结果工件 ${pendingDelete}`);
      setPendingDelete(null);
    } catch (reason) {
      toast.error(`删除失败：${(reason as Error).message}`);
    } finally {
      setDeleting(false);
    }
  }

  const mode: "library" | "detail" | "compare" = compareFiles ? "compare" : file ? "detail" : "library";

  return (
    <section>
      <PageHeader
        eyebrow="研究档案"
        title={mode === "compare" ? "跨回测对比" : mode === "detail" ? "回测结果" : "结果资料库"}
        description={
          mode === "compare"
            ? "叠加多个已完成回测的权益曲线，横向对比关键指标。"
            : mode === "detail"
              ? undefined
              : "所有本地结果工件均可检查、复盘、对比和导出。"
        }
        actions={
          mode === "detail" && analysis ? (
            <>
              <button className="button secondary" onClick={() => setParams({})}><ChevronLeft size={16} /> 返回资料库</button>
              <details className="page-options"><summary className="button">显示与导出</summary><div className="page-options-body">{analysis.entity_view?.available ? (
                <label className={`entity-reveal-switch${revealEntities ? " active" : ""}`}>
                  <input
                    type="checkbox"
                    role="switch"
                    aria-label="显示原始股票名称"
                    checked={revealEntities}
                    disabled={loading}
                    onChange={(event) => setRevealedFile(event.target.checked ? file : null)}
                  />
                  {revealEntities ? <Eye size={16} /> : <EyeOff size={16} />}
                  <span>{revealEntities ? "已显示真实实体" : "显示真实实体"}</span>
                </label>
              ) : null}
              <button className="button secondary" disabled={sharing || !file} onClick={() => void shareSummary()}>
                <Download size={16} />{sharing ? "正在检查并打包…" : "导出分享页"}
              </button>
              <a
                className="button secondary"
                href={`/api/results/${encodeURIComponent(file ?? "")}`}
                download={file ?? "result.json"}
                onClick={() => toast.info("已开始导出完整工件")}
              >
                <Download size={16} />
                导出完整工件
              </a></div></details>
            </>
          ) : undefined
        }
      />
      {error ? <ErrorNotice message={error} /> : null}
      {mode === "detail" && selectedStatus === "running" ? (
        <div className="panel" role="status" aria-label="回测仍在运行">
          <span className="eyebrow">正在落盘</span>
          <h2>回测仍在运行</h2>
          <p>此页面会自动检查状态；主工件和分析摘要完成后将直接打开，无需刷新或手工处理。</p>
        </div>
      ) : null}
      {mode === "compare" ? (
        <ResultCompare files={compareFiles ?? []} onBack={() => setCompareFiles(null)} />
      ) : null}
      {mode === "detail" && loading && !analysis ? (
        <div role="status" aria-label="正在生成研究档案">
          <div className="metric-grid dossier-metrics" style={{ marginBottom: 16 }}>
            {Array.from({ length: 6 }, (_, index) => (
              <div key={index} className="skeleton skeleton-metric" />
            ))}
          </div>
          <div className="skeleton skeleton-panel" />
        </div>
      ) : null}
      {mode === "detail" && analysis ? (
        <ResultDetail
          analysis={analysis}
          resultFile={file ?? ""}
          initialAgentId={params.get("agent")}
          initialTab={params.get("tab")}
          evidenceLoading={evidenceLoading}
          onLoadEvidence={loadFullEvidence}
          onViewChange={(agentId, tab) => {
            const next = new URLSearchParams(params);
            if (agentId) next.set("agent", agentId);
            else next.delete("agent");
            next.set("tab", tab);
            setParams(next, { replace: true });
          }}
        />
      ) : null}
      {mode === "library" ? (
        <>
          <div className="library-toolbar">
            <input
              className="filter-input"
              type="search"
              placeholder="按文件名或日期筛选…"
              aria-label="筛选结果工件"
              value={filter}
              onChange={(event) => setFilter(event.target.value)}
            />
            <label>
              <span>排序</span>
              <select
                aria-label="结果排序方式"
                value={sort}
                onChange={(event) => setSort(event.target.value as SortMode)}
              >
                <option value="latest">最新优先</option>
                <option value="return">收益率</option>
                <option value="days">交易天数</option>
              </select>
            </label>
          </div>
          {selected.size ? (
            <div className="compare-selection-bar">
              <span>
                已选择 {selected.size} 个工件（最多 {MAX_COMPARE} 个）
                {selected.size < 2 ? "，再选 1 个即可对比" : ""}
              </span>
              <span style={{ display: "flex", gap: 8 }}>
                <button className="button secondary" onClick={() => setSelected(new Set())}>清空选择</button>
                <button
                  className="button primary"
                  disabled={selected.size < 2}
                  onClick={() => setCompareFiles([...selected])}
                >
                  <GitCompareArrows size={15} /> 对比所选 ({selected.size})
                </button>
              </span>
            </div>
          ) : null}
          <div className="result-library">
            {visibleItems.slice(0,libraryCount).map((item) => {
              const tone = statusTone(item.status);
              return (
                <article
                  className={`result-card${selected.has(item.file) ? " selected" : ""}`}
                  key={item.file}
                  role="button"
                  tabIndex={0}
                  onClick={() => setParams({ file: item.file })}
                  onKeyDown={(event) => {
                    if (event.key === "Enter" || event.key === " ") {
                      event.preventDefault();
                      setParams({ file: item.file });
                    }
                  }}
                >
                  <input
                    type="checkbox"
                    className="select-box"
                    aria-label={`选择 ${item.file} 用于对比`}
                    checked={selected.has(item.file)}
                    onClick={(event) => event.stopPropagation()}
                    onChange={() => toggleSelect(item.file)}
                  />
                  <span className={`result-cell-status result-status status-${tone}`}>
                    <i className={`status-dot ${tone}`} />
                    {statusLabel(item.status)}
                  </span>
                  <strong>{formatDate(item.start_date)} → {formatDate(item.end_date)}</strong>
                  <span className="result-cell-meta">{item.agent_count ?? 1} 个智能体 · {item.trading_days} 个交易日</span>
                  <b className={(item.metrics?.total_return_pct ?? 0) >= 0 ? "positive" : "negative"}>
                    {pct(item.metrics?.total_return_pct)}
                  </b>
                  <span className="result-card-actions">
                    <button
                      className="icon-button"
                      aria-label={`删除结果工件 ${item.file}`}
                      title="删除结果工件"
                      onClick={(event) => {
                        event.stopPropagation();
                        setPendingDelete(item.file);
                      }}
                    >
                      <Trash2 size={15} />
                    </button>
                    <ChevronRight size={18} />
                  </span>
                </article>
              );
            })}
            {visibleItems.length>libraryCount && <button className="button" onClick={()=>setLibraryCount(n=>n+48)}>加载更多结果（已显示 {libraryCount} / {visibleItems.length}）</button>}
            {!visibleItems.length ? (
              <div className="empty-state panel">
                {items.length ? "没有匹配筛选条件的结果工件。" : "尚无回测结果工件。"}
              </div>
            ) : null}
          </div>
        </>
      ) : null}
      {pendingDelete ? (
        <ConfirmDialog
          file={pendingDelete}
          busy={deleting}
          onCancel={() => (deleting ? undefined : setPendingDelete(null))}
          onConfirm={confirmDelete}
        />
      ) : null}
    </section>
  );
}

const COMPARISON_PALETTE = ["#48d597", "#5b8def", "#e0a63d", "#e2547a", "#8b6fe0", "#3dc7c0", "#d97757", "#6fd0e8"];

function ComparisonOverview({
  analysis,
  onSelectAgent,
}: {
  analysis: ResultAnalysis;
  onSelectAgent: (agentId: string) => void;
}) {
  const agentIds = Object.keys(analysis.agents);
  const rows = analysis.comparison?.agents ?? agentIds.map((id, index) => ({
    agent_id: id,
    rank: index + 1,
    total_return_pct: analysis.agents[id].metrics.total_return_pct ?? 0,
    annual_return_pct: analysis.agents[id].metrics.annual_return_pct ?? 0,
    sharpe_ratio: analysis.agents[id].metrics.sharpe_ratio ?? 0,
    max_drawdown_pct: analysis.agents[id].metrics.max_drawdown_pct ?? 0,
    win_rate: analysis.agents[id].metrics.win_rate ?? 0,
    final_value: analysis.agents[id].metrics.final_value ?? 0,
    trade_count: analysis.agents[id].trades.length,
  }));
  const hasBenchmarkComparison = rows.some((row) => recordedExcessReturn(analysis.agents[row.agent_id]) != null);
  const topReturn = Math.max(...rows.map((row) => row.total_return_pct));
  const leaders = rows.filter((row) => row.total_return_pct === topReturn);
  const series = useMemo(() => {
    const values = agentIds.map((id, index) => ({
      label: `${agentDisplayName(id, id)}（${id}）`,
      color: COMPARISON_PALETTE[index % COMPARISON_PALETTE.length],
      values: analysis.agents[id].daily.map((point) => [point.date, point.equity] as [string, number]),
    }));
    if (analysis.benchmark.daily.length) {
      values.push({
        label: benchmarkLabel(analysis.benchmark.name),
        color: "#778191",
        values: analysis.benchmark.daily.map((point) => [point.date, point.equity] as [string, number]),
      });
    }
    return values;
  }, [agentIds, analysis]);

  return (
    <>
      <div className="dossier-toolbar">
        <div className="run-identity">
          <span className="status-chip">{statusLabel(analysis.status)}</span>
          <div><strong>{formatDate(analysis.start_date)} → {formatDate(analysis.end_date)}</strong><small>{analysis.trading_days} 个交易日 · {agentIds.length} 个智能体横向对比</small></div>
        </div>
      </div>
      <article className="panel equity-panel">
        <div className="panel-heading"><div><span className="eyebrow">账户组合证据</span><h2>多智能体权益曲线叠加</h2></div></div>
        <EquityChart series={series} />
      </article>
      <article className="panel comparison-ranking">
        <div className="panel-heading">
          <div><span className="eyebrow">对比总览</span><h2>横向排名</h2></div>
          {leaders.length ? (
            <span className="status-chip"><Trophy size={13} /> {leaders.length > 1 ? `最高收益并列：${leaders.length} 个策略` : `区间收益最高：${agentDisplayName(leaders[0].agent_id, leaders[0].agent_id)}`}</span>
          ) : null}
        </div>
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>排名</th><th>智能体</th><th>累计收益</th>
                {hasBenchmarkComparison ? <th>相对 {benchmarkLabel(analysis.benchmark.name)}</th> : null}
                <th>夏普比率</th><th>最大回撤</th><th>胜率</th><th>成交次数</th><th />
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => {
                const excess = recordedExcessReturn(analysis.agents[row.agent_id]);
                const rank = 1 + rows.filter((other) => other.total_return_pct > row.total_return_pct).length;
                return (
                  <tr key={row.agent_id}>
                    <td>#{rank}</td>
                    <td><code>{agentDisplayName(row.agent_id, row.agent_id)}（{row.agent_id}）</code></td>
                    <td className={row.total_return_pct >= 0 ? "positive" : "negative"}>{pct(row.total_return_pct)}</td>
                    {hasBenchmarkComparison ? (
                      <td className={excess == null ? undefined : excess >= 0 ? "positive" : "negative"}>{excess == null ? "—" : `${excess >= 0 ? "+" : ""}${excess.toFixed(2)}%`}</td>
                    ) : null}
                    <td>{analysis.trading_days < 20 ? "样本较短" : row.sharpe_ratio.toFixed(2)}</td>
                    <td className="negative">{pct(row.max_drawdown_pct)}</td>
                    <td>{pct(row.win_rate)}</td>
                    <td>{row.trade_count}</td>
                    <td><button className="button secondary" onClick={() => onSelectAgent(row.agent_id)}>逐笔复盘 <ChevronRight size={14} /></button></td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </article>
    </>
  );
}

function ResultDetail({
  analysis,
  resultFile,
  initialAgentId,
  initialTab,
  evidenceLoading,
  onLoadEvidence,
  onViewChange,
}: {
  analysis: ResultAnalysis;
  resultFile: string;
  initialAgentId: string | null;
  initialTab: string | null;
  evidenceLoading: boolean;
  onLoadEvidence: () => void;
  onViewChange: (agentId: string | null, tab: "review" | "securities" | "overview" | "decisions" | "trades") => void;
}) {
  const agentIds = Object.keys(analysis.agents);
  const isMultiAgent = agentIds.length > 1;
  const resultTabs = useMemo(() => new Set(["review", "securities", "overview", "decisions", "trades"]), []);
  const initialAgent = initialAgentId && agentIds.includes(initialAgentId) ? initialAgentId : null;
  const normalizedInitialTab = resultTabs.has(initialTab ?? "")
    ? initialTab as "review" | "securities" | "overview" | "decisions" | "trades"
    : "review";
  const [agentId, setAgentId] = useState<string | null>(isMultiAgent ? initialAgent : agentIds[0] ?? null);
  const [tab, setTab] = useState<"review" | "securities" | "overview" | "decisions" | "trades">(normalizedInitialTab);
  const [selectedDate,setSelectedDate]=useState<string>();
  const [inspected,setInspected]=useState<ActionEvidence|null>(null);
  useEffect(()=>{setSelectedDate(undefined);setInspected(null);},[resultFile,agentId,analysis.entity_view?.mode]);
  const requestedEvidenceRef = useRef("");
  const evidenceKey = `${resultFile}:${analysis.entity_view?.mode ?? "masked"}`;
  const { setPageDetails } = useCodexPage();

  const activeAgentId = agentId ?? agentIds[0] ?? "";
  const agent = analysis.agents[activeAgentId] ?? analysis.agents[agentIds[0]];
  // Hooks must run unconditionally on every render, so the comparison-overview
  // and missing-agent early returns come after this, not before it.
  const series = useMemo(() => {
    if (!agent) return [];
    const values = [{
      label: `${agentDisplayName(activeAgentId, activeAgentId)}（${activeAgentId}）`,
      color: "#85d5bc",
      values: agent.daily.map((point) => [point.date, point.equity] as [string, number]),
    }];
    if (analysis.benchmark.daily.length) {
      values.push({
        label: benchmarkLabel(analysis.benchmark.name),
        color: "#778191",
        values: analysis.benchmark.daily.map((point) => [point.date, point.equity] as [string, number]),
      });
    }
    return values;
  }, [agent, activeAgentId, analysis.benchmark]);

  const markers = useMemo<EquityMarker[]>(() => {
    if (!agent) return [];
    return agent.trades.flatMap((trade) => {
      const date = trade.trade_date ?? trade.date;
      if (!date) return [];
      const side = (trade.side ?? trade.action ?? "").toLowerCase();
      return [{ date, side: side === "sell" ? ("sell" as const) : ("buy" as const) }];
    });
  }, [agent]);

  useEffect(() => {
    if (initialAgentId && agentIds.includes(initialAgentId)) setAgentId(initialAgentId);
  }, [agentIds, initialAgentId]);
  useEffect(() => {
    if (resultTabs.has(initialTab ?? "")) {
      setTab(initialTab as "review" | "securities" | "overview" | "decisions" | "trades");
    }
  }, [initialTab, resultTabs]);
  useEffect(() => {
    if (tab === "decisions" && analysis.detail === "summary" && !evidenceLoading && requestedEvidenceRef.current !== evidenceKey) {
      requestedEvidenceRef.current = evidenceKey;
      onLoadEvidence();
    }
  }, [tab, analysis.detail, evidenceLoading, evidenceKey, onLoadEvidence]);
  useEffect(() => {
    setPageDetails({
      view: "result_dossier",
      result_file: resultFile,
      run_id: analysis.codex?.run_id,
      agent_id: agentId,
      tab,
      status: analysis.status,
      start_date: analysis.start_date,
      end_date: analysis.end_date,
      trading_days: analysis.trading_days,
      entity_mode: analysis.entity_view?.mode ?? "masked",
      decision_provider: analysis.config.decision_provider,
    });
  }, [agentId, analysis, resultFile, setPageDetails, tab]);

  const chooseAgent = (next: string | null) => {
    setAgentId(next);
    onViewChange(next, tab);
  };
  const chooseTab = (next: "review" | "securities" | "overview" | "decisions" | "trades") => {
    setTab(next);
    onViewChange(agentId ?? activeAgentId, next);
  };
  if (isMultiAgent && !agentId) {
    return <ComparisonOverview analysis={analysis} onSelectAgent={(next) => chooseAgent(next)} />;
  }
  if (!agent) return <div className="empty-state panel">该工件不包含智能体结果。</div>;
  const excessReturn = recordedExcessReturn(agent);
  const fixedRuleReplay = (analysis.config.provenance as { decision_source?: string } | undefined)?.decision_source === "offline_fixed_rule";

  return (
    <div
      className="result-detail"
      data-codex-kind="result"
      data-codex-id={`result-${resultFile}`}
      data-codex-label={`回测结果 ${resultFile}`}
      data-codex-identifiers={JSON.stringify({ result_file: resultFile, run_id: analysis.codex?.run_id, agent_id: activeAgentId })}
    >
      {fixedRuleReplay ? (
        <p role="status" className="run-announcement">固定规则演示：真实历史行情上的录制回放，没有调用模型；以下收益不代表模型策略表现。</p>
      ) : null}
      {analysis.entity_view?.mode === "original" ? (
        <div className="entity-reveal-notice" role="status" aria-label="实体遮罩已解除">
          <Eye size={16} />
          <span><strong>实体遮罩已解除</strong>：当前页面显示本地映射还原后的真实证券代码和名称；原始 result、replay 与下载工件仍保持遮罩。</span>
        </div>
      ) : null}
      <div className="dossier-toolbar">
        <div className="run-identity">
          <span className="status-chip">{statusLabel(analysis.status)}</span>
          <div><strong>{formatDate(analysis.start_date)} → {formatDate(analysis.end_date)}</strong><small>{analysis.trading_days} 个交易日 · 抗污染可回放工件</small></div>
        </div>
        {isMultiAgent ? (
          <>
            <button className="button secondary" onClick={() => chooseAgent(null)}><ChevronLeft size={16} /> 返回对比总览</button>
            <label><span>智能体</span><select value={activeAgentId} onChange={(event) => chooseAgent(event.target.value)}>{agentIds.map((id) => <option key={id} value={id}>{agentDisplayName(id, id)}（{id}）</option>)}</select></label>
          </>
        ) : <code>{agentDisplayName(activeAgentId, activeAgentId)}（{activeAgentId}）</code>}
      </div>
      <div className="metric-grid dossier-metrics">
        <Metric label="累计收益" value={pct(agent.metrics.total_return_pct)} tone={(agent.metrics.total_return_pct ?? 0) >= 0 ? "positive" : "negative"} />
        <Metric label="最大回撤" value={pct(agent.metrics.max_drawdown_pct)} tone="negative" note="按日终净值采样" />
        <Metric label={`相对 ${benchmarkLabel(analysis.benchmark.name)}`} value={pct(excessReturn)} tone={excessReturn == null ? undefined : excessReturn >= 0 ? "positive" : "negative"} note={excessReturn == null ? "缺少同区间基准记录" : undefined} />
<Metric label="已确认成交" value={`${agent.trades.length} 笔`} note={agent.trades.length ? `胜率 ${pct(agent.metrics.win_rate)}` : "胜率不适用"} />
      </div>
      {analysis.config.metrics_contract_version !== 2 ? <p className="muted" role="note">旧版统计口径：回撤和连续亏损可能未计入初始资金至首日日终的变化。保留原始记录，请结合逐日净值复核，勿直接用于优化结论。</p> : null}
      {analysis.trading_days < 20 ? <p className="muted" role="note">少于 20 个交易日，仅突出区间表现；年化收益和夏普不作为本页结论。20 日是展示门槛，并不代表统计充分。</p> : null}
      <Workspace label="回测复盘工作区" defaultFocus rail={<ActionRail mode="review" name={agentDisplayName(activeAgentId,activeAgentId)} completed={agent.decisions.at(-1) ? {id:`decision-${activeAgentId}-${agent.decisions.length-1}`,title:'最后一条策略说明',detail:agent.decisions.at(-1)!.content,time:agent.decisions.at(-1)!.date,raw:agent.decisions.at(-1),identifiers:{result_file:resultFile,agent_id:activeAgentId}} : agent.reasoning_coverage.responses ? {id:`coverage-${activeAgentId}`,title:`${agent.reasoning_coverage.responses} 条策略说明已归档`,detail:'当前为绩效摘要。进入完整决策轨迹，按日期检查已保存的策略说明与工具返回。',raw:agent.reasoning_coverage,kind:'归档统计',identifiers:{result_file:resultFile,agent_id:activeAgentId}} : undefined} current={{title:analysis.codex?.replay_verified?'环境回放已验证':'环境回放尚未验证',detail:`${agent.trades.length} 笔成交 · ${agent.trade_reviews.filter(r=>r.evidence_status==='partial').length} 笔证据不完整。回放一致与策略合规分别判断。`}} next={{title:selectedDate?`正在复盘 ${formatDate(selectedDate)}`:'选择一个日期开始复盘',detail:'点击权益曲线或使用键盘定位，联动下方交易与决策记录。'}} selected={inspected} onSelect={setInspected} onClose={()=>setInspected(null)} footer={`${analysis.trading_days} 个交易日 · ${analysis.entity_view?.mode==='original'?'原始实体视图':'遮罩实体视图'}`}><a className="text-action" href="/experiments">提出优化假设 →</a></ActionRail>}>
        <article className="panel workspace-chart"><div className="panel-heading"><h3>权益曲线与基准</h3><span className="status-chip">{agent.daily.length} 个观测点</span></div><EquityChart key={`${resultFile}:${activeAgentId}:${analysis.entity_view?.mode}`} series={series} markers={markers} selectedDate={selectedDate} onDateSelect={date=>{setSelectedDate(date);setInspected(null);}}/><p className="workspace-chart-note">{selectedDate?`${formatDate(selectedDate)} · ${agent.trades.filter(t=>(t.trade_date ?? t.date)===selectedDate).length} 笔成交。`:'点击曲线锁定日期。'} 评估数据与智能体当时可见证据分别标注。{selectedDate && <button className="text-action" onClick={()=>setSelectedDate(undefined)}>清除日期定位</button>}</p></article>
      </Workspace>
<details className="progressive-panel extra-performance"><summary>更多绩效指标<span>夏普、年化收益与胜率</span></summary><div className="metric-grid"><Metric label="夏普比率" value={analysis.trading_days < 20 ? "样本较短" : agent.metrics.sharpe_ratio?.toFixed(2) ?? "—"}/><Metric label="年化收益" value={analysis.trading_days < 20 ? "样本较短" : pct(agent.metrics.annual_return_pct)}/><Metric label="胜率" value={agent.trades.length ? pct(agent.metrics.win_rate) : "不适用"}/></div></details>
      <div className="dossier-tabs" role="tablist">
        <button className={tab === "review" ? "active" : ""} onClick={() => chooseTab("review")}><ChartIcon size={15} /> 逐笔复盘 <span>{agent.trade_reviews.length}</span></button>
        <button className={tab === "securities" ? "active" : ""} onClick={() => chooseTab("securities")}><CircleDollarSign size={15} /> 证券收益 <span>{agent.security_performance?.length ?? 0}</span></button>
        <button className={tab === "overview" ? "active" : ""} onClick={() => chooseTab("overview")}><Activity size={15} /> 绩效总览</button>
        <button
          className={tab === "decisions" ? "active" : ""}
          onClick={() => chooseTab("decisions")}
        ><BrainCircuit size={15} /> 完整决策轨迹 <span>{agent.reasoning_coverage.responses}</span></button>
        <button className={tab === "trades" ? "active" : ""} onClick={() => chooseTab("trades")}><List size={15} /> 成交台账 <span>{agent.trades.length}</span></button>
      </div>
      <ZeroOrderNotice value={agent.zero_order_diagnosis} onReview={() => chooseTab('decisions')} />
      {tab === "review" ? <TradeReviewWorkbench agent={agent} resultFile={resultFile} agentId={activeAgentId} selectedDate={selectedDate} /> : null}
      {tab === "securities" ? <SecurityPerformancePanel agent={agent} resultFile={resultFile} agentId={activeAgentId} /> : null}
      {tab === "overview" ? <Overview agent={agent} /> : null}
      {tab === "decisions" ? (
        <article className="panel decision-panel">
          {evidenceLoading
             ? <div className="empty-state" role="status">正在按需加载完整决策与工具证据…</div>
             : analysis.detail === "summary"
               ? <div className="empty-state"><p>完整证据尚未载入。</p><button className="button secondary" onClick={onLoadEvidence}>重新加载完整证据</button></div>
              : <DecisionTimeline agent={agent} resultFile={resultFile} agentId={activeAgentId} selectedDate={selectedDate} onDateSelect={setSelectedDate} />}
        </article>
      ) : null}
      {tab === "trades" ? <TradeLedger agent={agent} resultFile={resultFile} agentId={activeAgentId} /> : null}
      {analysis.config.decision_provider === "codex_host" ? (
        <details className="progressive-panel provenance-disclosure"><summary>数据来源与验证<span>{analysis.codex?.replay_verified ? "环境回放已验证" : "环境回放尚未验证"}</span></summary><div className="entity-reveal-notice codex-provenance-notice" role="status" aria-label="Codex 托管决策">
          <BrainCircuit size={16} />
          <span>
            <strong>Codex 托管决策</strong>：行情、工具执行、撮合和组合状态均由 TraderHarness 控制
            {analysis.codex?.action_count != null ? ` · ${analysis.codex.action_count} 条审计动作` : ""}
            {analysis.codex?.replay_verified ? " · 无模型回放已验证（不代表策略合规）" : " · 无模型回放尚未验证"}
          </span>
        </div></details>
      ) : null}

    </div>
  );
}

function SecurityPerformancePanel({ agent, resultFile, agentId }: { agent: AnalyzedAgent; resultFile: string; agentId: string }) {
  const rows = agent.security_performance ?? [];
  const realizedPnl = rows.reduce((sum, row) => sum + row.realized_pnl, 0);
  const winners = rows.filter((row) => row.realized_pnl > 0).length;
  const losers = rows.filter((row) => row.realized_pnl < 0).length;
  const openPositions = rows.filter((row) => row.open_quantity > 0).length;

  return (
    <article className="panel security-performance-panel">
      <div className="panel-heading">
        <div><span className="eyebrow">按证券归并</span><h2>同一证券累计操作收益</h2></div>
        <span className="status-chip">{rows.length} 只证券</span>
      </div>
      <div className="metric-grid security-performance-summary">
        <Metric label="累计已实现盈亏" value={signedMoney(realizedPnl)} tone={realizedPnl >= 0 ? "positive" : "negative"} />
        <Metric label="盈利证券" value={`${winners} 只`} note={`亏损 ${losers} 只`} />
        <Metric label="仍有持仓" value={`${openPositions} 只`} note="不计期末浮动盈亏" />
        <Metric label="累计交易费用" value={`¥${rows.reduce((sum, row) => sum + row.fees, 0).toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`} />
      </div>
      <p className="security-performance-note">以成交 pnl 为基础，并按卖出比例计入买入佣金；收益率按已卖出仓位的完整成本计算，未平仓部分不计入浮动盈亏。</p>
      <div className="table-wrap">
        <table aria-label="按证券汇总收益">
          <thead><tr><th>证券</th><th>持仓状态</th><th>操作次数</th><th>买入 / 卖出</th><th>已实现盈亏</th><th>已实现收益率</th><th>费用</th><th>操作区间</th></tr></thead>
          <tbody>{rows.map((row) => {
            const tone = row.realized_pnl > 0 ? "positive" : row.realized_pnl < 0 ? "negative" : "";
            const returnTone = row.realized_return_pct != null && row.realized_return_pct > 0 ? "positive" : row.realized_return_pct != null && row.realized_return_pct < 0 ? "negative" : "";
            return (
              <tr
                key={row.code}
                data-codex-kind="security"
                data-codex-id={`security-${agentId}-${row.code}`}
                data-codex-label={`${securityLabel(row.code, row.name)} 累计操作收益`}
                data-codex-identifiers={JSON.stringify({ result_file: resultFile, agent_id: agentId, stock_code: row.code })}
                data-codex-payload={JSON.stringify({ realized_pnl: row.realized_pnl, realized_return_pct: row.realized_return_pct, trade_count: row.trade_count, status: row.status })}
              >
                <td><strong>{securityLabel(row.code, row.name)}</strong></td>
                <td><span className={`position-status ${row.status}`}>{row.open_quantity > 0 ? `持仓中 · ${row.open_quantity.toLocaleString("zh-CN")} 股` : "已清仓"}</span></td>
                <td>{row.trade_count} 笔<small>{row.buy_count} 买 · {row.sell_count} 卖</small></td>
                <td>¥{row.buy_amount.toLocaleString("zh-CN", { maximumFractionDigits: 2 })}<small>卖出 ¥{row.sell_amount.toLocaleString("zh-CN", { maximumFractionDigits: 2 })}</small></td>
                <td className={tone}>{signedMoney(row.realized_pnl)}</td>
                <td className={returnTone}>{signedPct(row.realized_return_pct)}</td>
                <td>¥{row.fees.toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}</td>
                <td>{formatDate(row.first_trade_date)}<small>至 {formatDate(row.last_trade_date)}</small></td>
              </tr>
            );
          })}</tbody>
        </table>
      </div>
      {!rows.length ? <div className="empty-state">该智能体在本次回测中没有可统计的证券操作。</div> : null}
    </article>
  );
}

function Overview({agent}: {agent: AnalyzedAgent}) {
  return (
    <div className="overview-grid">
      <article className="panel drawdown-panel">
        <div className="panel-heading"><div><span className="eyebrow">下行路径</span><h2>水下回撤曲线</h2></div></div>
        <DrawdownChart points={agent.daily} />
      </article>
      <article className="panel behavior-panel">
        <div className="panel-heading"><div><span className="eyebrow">智能体行为</span><h2>执行行为指纹</h2></div></div>
        <dl>
          {Object.entries(agent.behavior).map(([key, value]) => (
            <div key={key}><dt>{behaviorLabel(key)}</dt><dd>{value == null ? "未记录" : String(value)}</dd></div>
          ))}
        </dl>
      </article>
      <article className="panel tool-profile">
        <div className="panel-heading"><div><span className="eyebrow">研究过程</span><h2>工具使用情况</h2></div></div>
        <div className="usage-bars">
          {agent.tool_usage.map((item) => {
            const max = agent.tool_usage[0]?.count || 1;
            return <div key={item.name}><span>{toolLabel(item.name)}</span><i><b style={{ width: `${(item.count / max) * 100}%` }} /></i><strong>{item.count}</strong></div>;
          })}
          {!agent.tool_usage.length ? <div className="empty-state">没有记录工具调用。</div> : null}
        </div>
      </article>
      <article className="panel daily-tape">
        <div className="panel-heading"><div><span className="eyebrow">每日记录</span><h2>收益与回撤台账</h2></div></div>
        <div className="daily-grid">{agent.daily.map((point) => <div key={point.date}><span>{formatDate(point.date)}</span><b className={point.daily_return_pct >= 0 ? "positive" : "negative"}>{pct(point.daily_return_pct)}</b><small>回撤 {pct(point.drawdown_pct)}</small></div>)}</div>
      </article>
    </div>
  );
}

function TradeLedger({ agent, resultFile, agentId }: { agent: AnalyzedAgent; resultFile: string; agentId: string }) {
  const conditionalOrders = agent.conditional_orders ?? [];
  return (
    <>
    <article className="panel trade-panel">
      <div className="panel-heading"><div><span className="eyebrow">订单成交</span><h2>含决策理由的逐笔交易台账</h2></div><span className="status-chip">{agent.trades.length} 笔成交</span></div>
      <div className="table-wrap"><table><thead><tr><th>日期 / 窗口</th><th>证券代码</th><th>方向</th><th>数量</th><th>价格</th><th>成交额</th><th>决策理由</th></tr></thead>
        <tbody>{agent.trades.map((trade, index) => {
          const side = trade.side ?? trade.action ?? "—";
          const tradeId = `trade-${agentId}-${trade.trade_date ?? trade.date ?? "unknown"}-${trade.stock_code ?? "unknown"}-${index}`;
          return <tr
            key={`${trade.trade_date}-${trade.stock_code}-${index}`}
            data-codex-kind="trade"
            data-codex-id={tradeId}
            data-codex-label={`${formatDate(trade.trade_date ?? trade.date)} ${securityLabel(trade.stock_code, trade.stock_name)} ${sideLabel(side)}`}
            data-codex-identifiers={JSON.stringify({ result_file: resultFile, agent_id: agentId, trade_id: tradeId, stock_code: trade.stock_code, date: trade.trade_date ?? trade.date })}
            data-codex-payload={JSON.stringify({ side, quantity: trade.quantity, price: trade.price, amount: trade.amount, reasoning: trade.signal_reasoning ?? trade.reasoning })}
          ><td>{formatDate(trade.trade_date ?? trade.date)}<small>{windowLabel(trade.window)}</small></td><td>{securityLabel(trade.stock_code, trade.stock_name)}</td><td><span className={`side ${side.toLowerCase()}`}>{sideLabel(side)}</span></td><td>{trade.quantity ?? "—"}</td><td>{trade.price == null ? "—" : Number(trade.price).toFixed(2)}</td><td>{trade.amount == null ? "—" : Number(trade.amount).toLocaleString("zh-CN")}</td><td className="rationale-cell">{trade.signal_reasoning ?? trade.reasoning ?? "—"}</td></tr>;
        })}</tbody>
      </table></div>
      {!agent.trades.length ? <div className="empty-state">该智能体在本次回测中没有成交。</div> : null}
    </article>
    <article className="panel trade-panel">
      <div className="panel-heading"><div><span className="eyebrow">环境托管执行</span><h2>条件单及版本状态</h2></div><span className="status-chip">{conditionalOrders.length} 张</span></div>
      <div className="table-wrap"><table><thead><tr><th>订单 / 创建日</th><th>证券代码</th><th>方向</th><th>触发条件</th><th>数量</th><th>状态</th><th>修改 / 尝试</th><th>执行理由</th></tr></thead>
        <tbody>{conditionalOrders.map((order) => <tr key={order.order_id}>
          <td><code>{order.order_id}</code><small>{order.created_day_index == null ? "—" : `第 ${order.created_day_index + 1} 个交易日`}</small></td>
          <td>{securityLabel(order.stock_code)}</td>
          <td><span className={`side ${order.side}`}>{sideLabel(order.side)}</span></td>
          <td>{conditionSymbol(order.comparator)} {Number(order.trigger_price).toFixed(2)}{order.protective ? <small>只可上移的保护价</small> : null}</td>
          <td>{order.quantity === 0 ? "全部可卖" : order.quantity}</td>
          <td><span className="status-chip">{{ active: "活动", triggered: "已触发", cancelled: "已取消", expired: "已过期" }[order.status] ?? order.status}</span></td>
          <td>{order.revisions?.length ?? 0} 次修改<small>{order.attempts?.length ?? 0} 次触发尝试</small></td>
          <td className="rationale-cell">{order.reasoning ?? "—"}</td>
        </tr>)}</tbody>
      </table></div>
      {!conditionalOrders.length ? <div className="empty-state">本次回测没有创建条件单。</div> : null}
    </article>
    </>
  );
}
