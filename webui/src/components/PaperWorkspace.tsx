import { useEffect, useState } from "react";
import { ChevronRight, RefreshCw } from "lucide-react";
import { api } from "../api";
import { conditionSymbol } from "../conditionalOrders";
import {
  hasConfirmedReturn,
  paperActionState,
  projectEvidence,
} from "../activityProjection";
import type {
  ContinuousPaperAccount as Account,
  PaperReviewPage,
  PaperReviewSection,
} from "../types";
import { ActionRail, Workspace, type ActionEvidence } from "./Workspace";
import { EquityChart } from "./EquityChart";
import { ExecutorJobPanel, useExecutorState } from "./Execution";
import { OfficeFloor } from "./OfficeFloor";
import { PaperDecisionReview } from './PaperDecisionReview';

const money = (v: unknown) =>
  typeof v === "number" && Number.isFinite(v)
    ? v.toLocaleString("zh-CN", {
        minimumFractionDigits: 2,
        maximumFractionDigits: 2,
      })
    : "—";
const sections: Array<[PaperReviewSection | "positions", string]> = [
  ["decisions", "决策与证据"],
  ["positions", "持仓"],
  ["trades", "全部成交"],
  ["orders", "条件单记录"],
  ["memory", "策略记忆"],
  ["coverage", "执行覆盖"],
];
function itemEvidence(
  item: PaperReviewPage["items"][number],
  account: Account,
  section: PaperReviewSection,
  revision: number,
): ActionEvidence {
  const row = item.data;
  const value = projectEvidence(item.id, row, {
    paper_account_id: account.id,
    record_id: item.id,
    section,
    revision,
  });
  if (section === "trades") {
    value.title = `${row.stock_code} · ${row.action === "buy" ? "买入" : "卖出"} ${row.quantity} 股`;
    value.detail = `成交价 ¥ ${money(Number(row.price))} · 成交记录已保存`;
    value.kind = "已确认成交";
  }
  if (section === "coverage") {
    value.title = `${Array.isArray(row.expired_phases) ? row.expired_phases.length : 0} 个窗口超时`;
    value.detail = row.agent_summary_received
      ? "已收到策略总结"
      : "缺少策略总结，环境结算已保存";
  }
  if (section === "memory") {
    value.title = "策略记忆更新";
    value.kind = "memory";
  }
  return value;
}
export function PaperWorkspace({
  account,
  syncedAt,
  syncError,
}: {
  account: Account;
  syncedAt?: string;
  syncError?: string;
}) {
  const [section, setSection] = useState<PaperReviewSection | "positions">(
    "decisions",
  );
  const [page, setPage] = useState<PaperReviewPage>();
  const [latest, setLatest] = useState<ActionEvidence>();
  const [selected, setSelected] = useState<ActionEvidence | null>(null);
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState("all");
  const [offset, setOffset] = useState<number | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const [pendingTotal, setPendingTotal] = useState(0);
  const [actionError, setActionError] = useState("");
  const executor = useExecutorState(account.execution_mode === "background");
  const job = executor.state?.jobs.find(
    (j) => j.kind === "paper" && j.target_id === account.id,
  );
  // The oldest-first API is retained for old clients. Read its bounded tail at a
  // single acknowledged revision; a conflict retries rather than mixing snapshots.
  async function tail(
    kind: PaperReviewSection,
    at: number | null,
  ): Promise<PaperReviewPage> {
    const first = await api.paperReview(account.id, kind, at ?? 0);
    if (at !== null || first.total <= 20) return first;
    return api.paperReview(
      account.id,
      kind,
      Math.max(0, first.total - 20),
      first.revision,
    );
  }
  useEffect(() => {
    if (section === "positions" || section === "decisions") return;
    let closed = false;
    setBusy(true);
    setError("");
    setPage(undefined);
    void tail(section, offset)
      .then((p) => {
        if (!closed) {
          setPage(p);
          setPendingTotal(p.total);
        }
      })
      .catch((e) => {
        if (!closed) setError(String(e));
      })
      .finally(() => {
        if (!closed) setBusy(false);
      });
    return () => {
      closed = true;
    };
    // Polling discovers new records without replacing what the reader is reading.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [account.id, section, offset, refresh]);
  useEffect(() => {
    let closed = false;
    let timer: ReturnType<typeof setTimeout>;
    async function sync() {
      try {
        const p = await tail("decisions", null);
        if (closed) return;
        const last = [...p.items]
          .reverse()
          .find(
            (i) =>
              hasConfirmedReturn(i.data) &&
              [
                "llm_response",
                "assistant",
                "tool_call",
                "tool_result",
                "sanitized_decision",
                "day_end",
              ].includes(String(i.data.type)),
          );
        setLatest(
          last
            ? itemEvidence(last, account, "decisions", p.revision)
            : undefined,
        );
        setActionError("");
        if (section === "decisions") setPendingTotal(p.total);
        else if (section !== "positions") {
          const meta = await api.paperReview(account.id, section);
          if (!closed) setPendingTotal(meta.total);
        }
      } catch (e) {
        if (!closed)
          setActionError(`动作同步中断，以下为最近保存记录：${String(e)}`);
      } finally {
        if (!closed) timer = setTimeout(sync, 5000);
      }
    }
    void sync();
    return () => {
      closed = true;
      clearTimeout(timer);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [account.id, section]);
  const state = paperActionState(account, job);
  const equity =
    account.snapshot?.account?.equity ??
    account.equity_curve?.at(-1)?.[1] ??
    (Object.keys(account.positions ?? {}).length === 0
      ? account.cash
      : undefined);
  const returns =
    equity !== undefined && account.initial_cash > 0
      ? (equity / account.initial_cash - 1) * 100
      : undefined;
  const positions = Object.entries(account.positions ?? {});
  const conditions = Object.values(account.conditional_orders ?? {}).filter(
    (o) => o.status === "active",
  );
  const points: Array<[string, number]> = [
    ["初始资金", account.initial_cash],
    ...(account.equity_curve ?? []),
  ];
  const rows = page
    ? [...page.items]
        .reverse()
        .map((i) =>
          itemEvidence(
            i,
            account,
            section as PaperReviewSection,
            page.revision,
          ),
        )
        .filter(
          (i) =>
            (!query ||
              `${i.title} ${i.detail} ${JSON.stringify(i.raw).slice(0, 20000)}`
                .toLowerCase()
                .includes(query.toLowerCase())) &&
            (filter === "all" ||
              (filter === "errors" &&
                /失败|错误|缺少|超时/.test(i.title + i.detail)) ||
              (filter === "tools" &&
                ["tool_call", "tool_result"].includes(i.kind ?? "")) ||
              (filter === "decisions" &&
                ["llm_response", "sanitized_decision", "assistant"].includes(
                  i.kind ?? "",
                ))),
        )
    : [];
  function choose(item: ActionEvidence) {
    setSelected(item);
    if (window.innerWidth < 761)
      document
        .querySelector(".action-rail")
        ?.scrollIntoView({ block: "start" });
  }
  const health = account.snapshot?.quote_health;
  const missingQuotes = new Set([
    ...(health?.missing_codes ?? []),
    ...(health?.stale_codes ?? []),
    ...(health?.incomplete_codes ?? []),
  ]);
  const [officeOpen, setOfficeOpen] = useState(false);
  const missed = account.decision_coverage?.expired_phases.length ?? 0;
  const researchGaps = account.research_data?.filter(x=>x.status!=='available') ?? [];
  return (
    <div className="paper-workspace">
      <div className="workspace-stats">
        <div>
          <small>账户总资产</small>
          <strong>{money(equity)}</strong>
          <em>
            {account.snapshot?.observed_at
              ? `估值截至 ${new Date(account.snapshot.observed_at).toLocaleString("zh-CN")}`
              : "最近已保存估值"}
          </em>
        </div>
        <div>
          <small>累计收益</small>
          <strong
            className={
              returns === undefined
                ? ""
                : returns >= 0
                  ? "positive"
                  : "negative"
            }
          >
            {returns === undefined
              ? "—"
              : `${returns >= 0 ? "+" : ""}${returns.toFixed(2)}%`}
          </strong>
          <em>相对初始资金</em>
        </div>
        <div>
          <small>可用现金</small>
          <strong>{money(account.cash)}</strong>
          <em>
            {positions.length} 只持仓 · {conditions.length} 个活动条件单
          </em>
        </div>
        <div>
          <small>已确认成交</small>
          <strong>
            {account.trades?.length ?? 0} <em>笔</em>
          </strong>
          <em>最近结算 {account.completed_date ?? "尚无"}</em>
        </div>
      </div>
      <div className="paper-operation-summary" aria-label="模拟盘当前执行"><section><small>现在</small><strong>{state.current.title}</strong><span>{state.current.detail}</span>{account.clock?.state === 'preparing_data' && account.desired === 'running' && <a className="text-action" href="/data">查看补数进度{account.clock.data_job_id ? ` · ${account.clock.data_job_id.slice(0, 8)}` : ''} →</a>}</section><section><small>接下来</small><strong>{state.next.title}</strong><span>{state.next.detail}</span></section></div>
      {researchGaps.length>0 && <div className="paper-data-warning" role="status"><strong>部分研究资料未更新，决策信息不足</strong><p>{researchGaps.map(x=>`${x.label} ${x.latest || '未取得'}`).join(' · ')}。实时分钟行情不会自动补齐研究资料。</p><button className="text-action" onClick={()=>{setSection('decisions');requestAnimationFrame(()=>document.querySelector('.paper-decision-review')?.scrollIntoView({block:'start'}));}}>查看当天结论与数据缺口 →</button></div>}
      <Workspace
        rail={
          <ActionRail
            name={account.agent_name || account.agent_id}
            completed={latest}
            completedLabel="最近已保存记录"
            showCompletedDate
            current={state.current}
            next={state.next}
            selected={selected}
            onSelect={choose}
            onClose={() => setSelected(null)}
            footer={
              syncError || actionError
                ? "页面同步中断，后台是否运行请查看执行状态"
                : `页面同步 ${syncedAt ? new Date(syncedAt).toLocaleTimeString("zh-CN") : "等待确认"} · 状态 #${account.revision}`
            }
            model={
              <>
                <span>请求配置</span>
                <strong>
                  {account.codex_model || "策略 API / 当前 Codex"} ·{" "}
                  {account.codex_reasoning_effort || "随执行环境"}
                </strong>
                <p>
                  {job?.last_provenance
                    ? `已确认 ${job.last_provenance.resolved_model} · ${job.last_provenance.resolved_reasoning_effort || "强度尚无回执"}`
                    : "尚无模型与强度确认回执"}
                </p>
                {executor.error && (
                  <p role="alert">执行状态连接中断，确认配置为上次回执。</p>
                )}
                <span>
                  每日预算 {account.max_decision_calls_per_day ?? "—"} 次
                </span>
              </>
            }
          />
        }
      >
        <article className="panel workspace-chart">
          <div className="panel-heading">
            <h3>账户权益</h3>
            <span className="status-chip">日终结算</span>
          </div>
          <EquityChart
            series={[{ label: account.name, color: "#85d5bc", values: points }]}
          />
          <p className="workspace-chart-note">
            盘中估值与已结算曲线分开记录。
            {!account.equity_curve?.length ? "首个交易日结算后追加净值。" : ""}
          </p>
        </article>
        {missingQuotes.size > 0 && (
          <details className="quote-quality">
            <summary>
              最近行情快照：{missingQuotes.size} 只关注证券有缺失或过期数据
            </summary>
            <p>
              快照截至{" "}
              {health?.as_of
                ? new Date(health.as_of).toLocaleString("zh-CN")
                : "未记录时间"}{" "}
              · 数据源 {health?.source ?? "未记录"}。关注证券不等同于账户持仓。
            </p>
            <p>{[...missingQuotes].join("、")}</p>
            <p>账户估值时间见上方，缺失行情不作为可成交价格。</p>
          </details>
        )}
        {missed > 0 && (
          <div className="notice-error">
            最近结算有 {missed} 个窗口超时，请先检查执行覆盖，再判断策略表现。
          </div>
        )}
        {actionError && (
          <p className="notice-error" role="alert">
            {actionError}
          </p>
        )}
        <article className="panel workspace-records">
          <div className="activity-toolbar">
            <div
              className="workspace-tabs"
              role="tablist"
              aria-label="账户记录类型"
            >
              {sections.map(([key, title]) => (
                <button
                  key={key}
                  role="tab"
                  aria-selected={section === key}
                  onClick={() => {
                    setSection(key);
                    setOffset(null);
                    setQuery("");
                    setFilter("all");
                    setSelected(null);
                  }}
                >
                  {title}
                </button>
              ))}
            </div>
          </div>
          {section === "decisions" ? <PaperDecisionReview key={account.id} accountId={account.id} onSelect={choose}/> : section === "positions" ? (
            positions.length ? (
              <div className="table-scroll">
                <table>
                  <thead>
                    <tr>
                      <th>证券</th>
                      <th>数量</th>
                      <th>平均成本</th>
                      <th>保护条件</th>
                    </tr>
                  </thead>
                  <tbody>
                    {positions.map(([code, p]) => (
                      <tr key={code}>
                        <td>
                          <button
                            className="text-action"
                            onClick={() =>
                              choose({
                                id: `position-${account.id}-${code}`,
                                title: `${code} · 持仓`,
                                detail: `持有 ${p.quantity} 股，成本 ¥ ${money(p.avg_cost)}。`,
                                raw: p,
                                identifiers: {
                                  paper_account_id: account.id,
                                  stock_code: code,
                                },
                              })
                            }
                          >
                            {code}
                          </button>
                        </td>
                        <td>{p.quantity}</td>
                        <td>{money(p.avg_cost)}</td>
                        <td>
                          {conditions
                            .filter((o) => o.stock_code === code)
                            .map(
                              (o) =>
                                `${conditionSymbol(o.comparator)} ${money(o.trigger_price)}`,
                            )
                            .join(" / ") || "未登记"}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <div className="workspace-empty">
                <h3>当前没有持仓</h3>
                <p>
                  尚无已确认成交时，查看决策与工具回执判断原因。空仓本身不能说明策略为什么等待。
                </p>
              </div>
            )
          ) : (
            <>
              <div className="activity-toolbar">
                <input
                  type="search"
                  aria-label="搜索账户记录"
                  placeholder="搜索证券、判断、工具…"
                  value={query}
                  onChange={(e) => setQuery(e.target.value)}
                />
              </div>
              {pendingTotal > (page?.total ?? pendingTotal) && (
                <button
                  className="button compact"
                  onClick={() => {
                    setOffset(null);
                    setRefresh((x) => x + 1);
                  }}
                >
                  新增 {pendingTotal - (page?.total ?? 0)} 条 · 查看最新
                </button>
              )}
              {busy ? (
                <div className="workspace-empty" role="status">
                  正在读取已保存记录…
                </div>
              ) : error ? (
                <div className="workspace-empty" role="alert">
                  {error}
                  <button
                    className="button"
                    onClick={() => {
                      setOffset(null);
                      setRefresh((x) => x + 1);
                    }}
                  >
                    重新载入
                  </button>
                </div>
              ) : (
                <div className="activity-list">
                  {rows.map((item) => (
                    <button
                      className={`activity-row${selected?.id === item.id ? " selected" : ""}`}
                      key={item.id}
                      onClick={() => choose(item)}
                    >
                      <time>{item.time || "已保存"}</time>
                      <span>
                        <strong>{item.title}</strong>
                        <small>{item.detail}</small>
                      </span>
                      <ChevronRight size={14} />
                    </button>
                  ))}
                  {!rows.length && (
                    <div className="workspace-empty">
                      {query || filter !== "all"
                        ? "当前页没有匹配记录，可加载其他页继续查看。"
                        : "尚无此类已保存记录。"}
                    </div>
                  )}
                </div>
              )}
              {page && (
                <div className="workspace-pagination">
                  <span>
                    第 {page.total ? page.offset + 1 : 0}–
                    {page.offset + page.items.length} 条 / 共 {page.total} 条
                  </span>
                  <button
                    className="button compact"
                    disabled={busy || page.offset === 0}
                    onClick={() => setOffset(Math.max(0, page.offset - 20))}
                  >
                    更早记录
                  </button>
                  <button
                    className="button compact"
                    disabled={busy || page.next_offset === null}
                    onClick={() => setOffset(page.next_offset)}
                  >
                    更新记录
                  </button>
                  <button
                    className="button compact"
                    disabled={busy}
                    onClick={() => {
                      setOffset(null);
                      setRefresh((x) => x + 1);
                    }}
                  >
                    <RefreshCw size={13} />
                    刷新记录
                  </button>
                </div>
              )}
            </>
          )}
        </article>
        <details className="progressive-panel office-disclosure" onToggle={e=>setOfficeOpen(e.currentTarget.open)}><summary>像素办公室<span>查看执行者的状态动画</span></summary>{officeOpen && <OfficeFloor
          agents={[{ id: account.agent_id, name: account.agent_name }]}
          activity={state.current.title}
          onAgentClick={() => latest && choose(latest)}
        />}</details>
      </Workspace>
      <details className="account-runtime-details">
        <summary>后台执行、恢复与模型确认</summary>
        <p>
          暂停期间不执行交易或条件单。恢复后按当前行情继续，离线期间不补成交。
        </p>
        {account.execution_mode === "background" ? (
          <ExecutorJobPanel kind="paper" targetId={account.id} />
        ) : (
          <p>
            当前由
            {account.decision_provider === "codex" ? " Codex 对话" : "策略 API"}
            执行。账户编号 <code>{account.id}</code>。
          </p>
        )}
      </details>
    </div>
  );
}
