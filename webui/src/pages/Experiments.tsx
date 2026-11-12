import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { ArrowUpRight, FlaskConical } from "lucide-react";
import { ErrorNotice, Metric, PageHeader } from "../components/Metric";
import { useCodexPage } from "../codex/PageBridge";
import "./PaperAccounts.css";

type Experiment = {
  id: string; status: string; reserved_decision_calls: number; holdout_opened: boolean;
  validation_fresh: boolean | null;
  plan: { baseline: { id: string; name: string }; discovery: string[]; validation: string[];
    metrics_contract_version?: number;
    budget: { max_candidates: number; max_runs: number; total_calls: number };
    acceptance: { min_validation_days: number; min_completed_exits: number } };
  candidates: Array<{ card: { id: string; name: string }; hypothesis: string; changes: Array<{ field: string }> }>;
  runs: Array<{ stage: string; candidate_id: string; run_id: string | null;
    assessment?: { audit_passed: boolean; review_complete: boolean; result_file?: string; actual_decision_calls?: number | null;
      review_coverage?: { reviewed_trades: number; total_trades: number; complies: number };
      review?: { reviews: Array<{ trade_id: string; classification: string; reason: string }> };
      agents: Record<string, { return_pct: number; drawdown_pct: number; completed_exits: number }> } }>;
  verdict: { verdict: string; reasons: string[]; return_improvement_pct?: number; drawdown_change_pct?: number } | null;
};
const stages: Record<string, string> = { baseline: "基线验证", candidate: "改进版本对照", validation: "样本外验证" };
const verdicts: Record<string, string> = { insufficient_evidence: "证据不足，暂不采用", do_not_adopt: "未达到标准，不采用", adopt_for_further_paper_validation: "达到门槛，进入模拟观察" };
const reasons: Record<string, string> = {
  "Validation overlaps a previously exposed period in this workspace": "验证区间已有本地暴露记录，不能当作独立样本外验证。",
  "Validation is incomplete": "样本外验证尚未完成。",
  "Audit, control matching, or complete per-order compliance review is missing": "审计、对照条件或完整逐笔合规复盘尚未全部通过。",
  "Too few validation trading days": "样本外交易日不足，不能据此判断改进是否有效。",
  "Too few completed exits to assess both strategies": "两个策略的完整退出样本不足。",
};

function ReviewStatus({ assessment }: { assessment: NonNullable<Experiment["runs"][number]["assessment"]> }) {
  const coverage = assessment.review_coverage;
  const unresolved = assessment.review?.reviews.filter((review) => review.classification !== "complies") ?? [];
  const labels: Record<string, string> = { partial: "部分可证", violates: "违反策略", insufficient_evidence: "证据不足" };
  return <>
    <p className="account-runtime-note">{assessment.audit_passed ? "重放与审计通过" : "审计未通过"} · {assessment.review_complete ? "逐笔合规复盘通过" : assessment.review ? "复盘已完成，仍有待核对交易" : "等待逐笔合规复盘"}</p>
    <p className="account-runtime-note">{assessment.actual_decision_calls != null ? `实际使用 ${assessment.actual_decision_calls} 次决策调用` : "实际决策调用数不可用"}</p>
    {coverage && <p className="account-runtime-note">已复盘 {coverage.reviewed_trades} / {coverage.total_trades} 笔 · {coverage.complies} 笔符合 · {unresolved.length} 笔需要继续核对</p>}
    {unresolved.length > 0 && <details className="experiment-review-issues"><summary>查看待核对交易（{unresolved.length}）</summary>{unresolved.map((review) => <div key={review.trade_id}><strong>{labels[review.classification] ?? review.classification} · <code>{review.trade_id}</code></strong><p>{review.reason}</p></div>)}</details>}
  </>;
}

export function Experiments() {
  const { setPageDetails } = useCodexPage();
  const [params, setParams] = useSearchParams();
  const [items, setItems] = useState<Experiment[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => {
    let closed = false;
    let timer: ReturnType<typeof setTimeout>;
    let failures = 0;
    const refresh = async () => {
      try {
        const response = await fetch("/api/experiments");
        if (!response.ok) throw new Error(`读取失败 (${response.status})`);
        const data = await response.json() as Experiment[];
        if (!closed) { setItems(data.reverse()); setLoaded(true); setError(""); }
        failures = 0;
      } catch (reason) { if (!closed) setError(String(reason)); failures++; }
      finally { if (!closed) timer = setTimeout(refresh, Math.min(15000, 3000 * 2 ** failures)); }
    };
    void refresh();
    return () => { closed = true; clearTimeout(timer); };
  }, []);
  const selected = items.find((item) => item.id === params.get("experiment")) ?? items[0];
  useEffect(() => {
    setPageDetails({ view: "experiments", experiment_id: selected?.id ?? null, selected_experiment: selected ?? null });
  }, [selected, setPageDetails]);
  return <section className="paper-accounts-page">
    <PageHeader eyebrow="独立对照验证" title="优化实验" description="先看改进是否成立，再逐步核对验证证据。" />
    {error && <ErrorNotice message={`实验同步失败，正在重试：${error}`} />}
    {!loaded && !error && <div className="panel account-empty">正在读取优化实验…</div>}
    {loaded && !items.length && <div className="panel account-empty"><FlaskConical size={34} /><h2>从一次完整复盘开始</h2><p>在 Codex 中使用 TraderHarness Skill，说出要优化的策略、验证区间和预算。Codex 会完成对照流程，实验进展会出现在这里。</p><blockquote>优化我的策略：先复盘基线，每个版本只验证一个改动假设，保留独立样本外区间；证据不足时不要建议采用。</blockquote><Link className="button" to="/agents">查看策略版本 <ArrowUpRight size={15} /></Link></div>}
    {selected && <div className="account-layout">
      <div className="account-tabs-header"><label htmlFor="experiment-choice">当前实验</label><select id="experiment-choice" value={selected.id} onChange={e=>setParams({experiment:e.target.value})}>{items.map(item=><option value={item.id} key={item.id}>{item.plan.baseline.name} · {item.id}</option>)}</select></div>
      <aside className="account-list" aria-label="优化实验列表">{items.map((item) => <button className={`panel account-choice ${selected.id === item.id ? "selected" : ""}`} key={item.id} onClick={() => setParams({ experiment: item.id })}><span className="eyebrow">{item.verdict ? verdicts[item.verdict.verdict] : "正在积累验证证据"}</span><strong>{item.plan.baseline.name}</strong><small>{item.plan.discovery.join(" — ")}</small><span>{item.runs.length} 次运行 · {item.candidates.length} 个候选版本</span></button>)}</aside>
      <div className="account-detail">
        {selected.verdict && <div className="panel account-positions"><h3>{verdicts[selected.verdict.verdict]}</h3>{selected.verdict.return_improvement_pct !== undefined && <p>样本外收益变化 {selected.verdict.return_improvement_pct.toFixed(2)} 个百分点；回撤变化 {selected.verdict.drawdown_change_pct?.toFixed(2)} 个百分点。</p>}{selected.verdict.reasons.map((reason) => <p key={reason}>{reasons[reason] ?? reason}</p>)}<p className="account-runtime-note">达到预设门槛只支持继续模拟观察，不能据此保证未来表现。</p></div>}
        <ol className="experiment-stages" aria-label="优化实验阶段">{[['baseline','基线复盘'],['candidate','候选对照'],['validation','样本外验证']].map(([stage,title])=>{const runs=selected.runs.filter(r=>r.stage===stage);return <li key={stage} className={runs.some(r=>r.assessment)?'recorded':''}><span>{title}</span><strong>{runs.length ? runs.every(r=>r.assessment)?'结果已记录':'进行中':'尚未开始'}</strong></li>;})}<li className={selected.verdict?'recorded':''}><span>采用判断</span><strong>{selected.verdict?verdicts[selected.verdict.verdict]:'等待证据'}</strong></li></ol>
        <div className="panel account-overview"><div><span className="eyebrow">{selected.verdict ? verdicts[selected.verdict.verdict] : "实验进行中"}</span><h2>{selected.plan.baseline.name}</h2><p>冻结基线 <code>{selected.plan.baseline.id}</code></p></div><Link className="button" to="/agents">查看策略</Link></div>
        <details className="progressive-panel"><summary>验证区间、预算与采用门槛</summary><div className="account-metrics"><Metric label="发现区间" value={selected.plan.discovery[0]} note={`至 ${selected.plan.discovery[1]}`} /><Metric label="样本外区间" value={selected.plan.validation[0]} note={`至 ${selected.plan.validation[1]}`} /><Metric label="已预留决策调用" value={`${selected.reserved_decision_calls} / ${selected.plan.budget.total_calls}`} note={`最多 ${selected.plan.budget.max_runs} 次运行 · ${selected.plan.budget.max_candidates} 个候选`} /></div>
        <p className="account-runtime-note">预留预算是调用上限，实际使用量以运行记录为准。采用门槛至少包含 {selected.plan.acceptance.min_validation_days} 个验证交易日、两个策略各 {selected.plan.acceptance.min_completed_exits} 次退出，以及完整审计和逐笔合规复盘。</p></details>
        {selected.plan.metrics_contract_version !== 2 && <ErrorNotice message="这是旧版统计口径的实验记录，首日回撤与基准起点可能不完整。保留原始结果；使用新版重新验证后再评价策略。" />}
        {selected.validation_fresh === false && <ErrorNotice message="样本外区间在本地已有暴露记录，本次只能作为补充研究，不能宣称独立验证通过。" />}
        {selected.holdout_opened && <p className="account-runtime-note">样本外验证已开启，本实验的候选版本已冻结。后续调参需要新实验和新的验证区间。</p>}
        <details className="progressive-panel"><summary>改动假设 · {selected.candidates.length} 个候选版本</summary>{selected.candidates.length ? selected.candidates.map((item) => <article key={item.card.id}><strong>{item.card.id}</strong><p>{item.hypothesis}</p><small>{item.changes.length} 项字段变化</small></article>) : <p className="account-runtime-note">先完成并审计基线，再提出改进版本。</p>}</details>
        <div className="panel account-positions"><h3>验证进展</h3>{selected.runs.map((run, index) => <article key={index} data-codex-kind="custom" data-codex-id={`${selected.id}-${index}`}>
          <div className="account-context"><strong>{stages[run.stage]}</strong>{run.run_id && <Link to={run.assessment?.result_file ? `/results?file=${encodeURIComponent(run.assessment.result_file)}` : `/live?run=${encodeURIComponent(run.run_id)}`}>{run.assessment?.result_file ? "查看结果" : "查看运行"} <ArrowUpRight size={14} /></Link>}</div>
          {run.assessment ? <ReviewStatus assessment={run.assessment} /> : <p className="account-runtime-note">等待 Codex 执行并审阅</p>}
          {run.assessment && <div className="account-table-wrap"><table><thead><tr><th>版本</th><th>收益</th><th>最大回撤</th><th>退出笔数</th></tr></thead><tbody>{Object.entries(run.assessment.agents).map(([id, result]) => <tr key={id}><td>{id}</td><td>{result.return_pct.toFixed(2)}%</td><td>{result.drawdown_pct.toFixed(2)}%</td><td>{result.completed_exits}</td></tr>)}</tbody></table></div>}
        </article>)}</div>

      </div>
    </div>}
  </section>;
}
