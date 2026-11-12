import { useEffect, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { Database, Download, RefreshCw } from "lucide-react";
import { api } from "../api";
import { PageHeader, ErrorNotice } from "../components/Metric";
import { DataPreflight } from "../components/DataPreflight";
import { MinutePullProgress } from "../components/MinutePullProgress";
import { DataGapDetails } from "../components/DataGapDetails";
import { useCodexPage } from "../codex/PageBridge";
import type {
  DataCheck,
  DataInventory,
  DataFieldQuality,
  DataJob,
  DataPlan,
  DataRange,
} from "../dataTypes";
import "./Data.css";

const statusName: Record<string, string> = {
  available: "已收录",
  missing: "未安装",
  on_demand: "可选归档",
  stale: "日期落后",
  unreadable: "需要修复",
  queued: "等待执行",
  running: "正在拉取",
  completed: "拉取完成",
  partial: "部分需处理",
  failed: "拉取失败",
  cancelled: "已停止",
  interrupted: "执行中断",
  incomplete: "仍有缺口",
};
const phaseName: Record<string, string> = {
  queued: "等待后台接手",
  fetching: "从数据源拉取",
  merging: "合并并去重",
  packing_shards: "汇总已验证分片",
  checking: "检查写入后的覆盖",
  checking_local: "核验并复用本地数据与断点",
  repairing_daily: "用官方历史整包修复已有日线",
  preparing_history: "准备官方历史整包和逐日证券范围",
  done: "处理结束",
  stopped: "已停止",
  parallel: "多个数据源正在处理",
  waiting_provider: "等待供应商通道",
  waiting_dependency: "等待日线准备完成",
  waiting_write: "等待安全写入",
  window_committed: "本月数据已安全保存",
  window_failed: "本月未完成，缺口保留",
  window_incomplete: "本月已保存部分数据，仍有缺口",
};
const active = (job: DataJob) => ["queued", "running"].includes(job.status);
const fieldNames: Record<string, string> = {
  revenue: "主营收入", revenue_pct: "收入比例", net_profit: "净利润", roe: "净资产收益率",
  net_profit_margin: "净利率", gross_margin: "毛利率", eps_ttm: "每股收益（TTM）",
  yoy_equity: "净资产同比", yoy_asset: "总资产同比", yoy_net_profit: "净利润同比",
  yoy_eps: "每股收益同比", yoy_pni: "归母净利润同比", segment_name: "主营构成名称",
};

function FieldQuality({quality}: {quality?: DataFieldQuality}) {
  if (!quality) return null;
  const missing = Object.entries(quality.missing_by_field ?? {}).filter(([, count]) => count > 0);
  const complete = quality.complete ?? (quality.status ? quality.status === "ready" : undefined);
  return <div className="data-field-quality">
    <p>{complete === false ? "字段仍有缺失，尚未齐全" : complete === true ? "已返回记录的字段检查通过" : "字段完整度待核验"}</p>
    {missing.length > 0 && <ul>{missing.map(([field, count]) =>
      <li key={field}>{fieldNames[field] || field}：{count.toLocaleString()} / {quality.rows.toLocaleString()} 条缺失</li>
    )}</ul>}
    {quality.rows === 0 && <p>本次查询未返回记录，无法据此证明字段齐全。</p>}
  </div>;
}
const size = (bytes: number) =>
  bytes < 1024 * 1024
    ? `${(bytes / 1024).toFixed(1)} KB`
    : bytes < 1024 ** 3
      ? `${(bytes / 1024 ** 2).toFixed(1)} MB`
      : `${(bytes / 1024 ** 3).toFixed(2)} GB`;

function CheckResults({ value }: { value: DataCheck }) {
  return (
    <section className="data-check-results" aria-label="数据覆盖检查结果">
      <h3>
        区间检查 · {value.start_date} — {value.end_date}
      </h3>
      {value.checks.map((row) => (
        <article
          key={row.dataset}
          className={row.ready === false ? "needs-attention" : ""}
        >
          <header>
            <strong>{row.label}</strong>
            <span>
              {row.ready === true
                ? "交易日覆盖通过"
                : row.ready === false
                  ? "需要处理"
                  : "按披露记录核验"}
            </span>
          </header>
          {row.start_date && (
            <small>
              {row.start_date} — {row.end_date}
            </small>
          )}
          <p>{row.detail}</p>
          <FieldQuality quality={row.field_quality} />
          {row.collection_complete !== undefined && <p className="muted">
            {row.collection_complete ? "所选区间已完成数据源分页采集；披露数量以源实际发布为准。" : "所选区间尚无完整分页采集证明，已有记录不代表全部收齐。"}
          </p>}
          {!!row.sparse_present_stock_days && <p className="muted">{row.sparse_present_stock_days.toLocaleString()} 个证券日少于 48 根；需结合成交核验，不能直接补造无成交分钟。</p>}
          {!!(
            row.missing_dates?.length ||
            row.missing_codes?.length ||
            row.missing_examples?.length
          ) && (
            <details>
              <summary>查看缺失日期与证券</summary>
              <p>{row.missing_dates?.join("、")}</p>
              {row.missing_codes?.length ? (
                <p>证券：{row.missing_codes.join("、")}</p>
              ) : null}
              {row.missing_examples?.map((x, i) => (
                <p key={i}>
                  {x.date} · {x.stock_code}
                </p>
              ))}
            </details>
          )}
        </article>
      ))}
      <p className="muted">{value.scope}</p>
    </section>
  );
}

export function Data() {
  const [params, setParams] = useSearchParams();
  const preflight = params.get("tab") === "preflight";
  const [inventory, setInventory] = useState<DataInventory>(),
    [jobs, setJobs] = useState<DataJob[]>([]);
  const [selected, setSelected] = useState<string[]>([]),
    [start, setStart] = useState(""),
    [end, setEnd] = useState(""),
    [codes, setCodes] = useState("");
  const [error, setError] = useState(""),
    [jobError, setJobError] = useState(""),
    [busy, setBusy] = useState(false),
    [planningLatest, setPlanningLatest] = useState(false),
    [loading, setLoading] = useState(true);
  const [result, setResult] = useState<DataCheck>(),
    [plan, setPlan] = useState<DataPlan>(),
    [submitted, setSubmitted] = useState("");
  const requestId = useRef("");
  const generation = useRef(0),
    mutation = useRef(0);
  const resultsRef = useRef<HTMLDivElement>(null),
    jobsRef = useRef<HTMLElement>(null),
    pullRef = useRef<HTMLElement>(null);
  const repairQuery = params.toString();
  const { setPageDetails } = useCodexPage();
  const names = Object.fromEntries(
    (inventory?.datasets || []).map((x) => [x.id, x.label]),
  );
  const historicalRepair = Object.values(plan?.repair_windows ?? {}).some((windows) => windows.length > 0);
  async function refresh() {
    setError("");
    setLoading(true);
    try {
      const value = await api.dataInventory();
      setInventory(value);
      setEnd((x) => x || value.target_session);
      setStart((x) => x || value.target_session);
    } catch (e) {
      setError(String(e));
    } finally {
      setLoading(false);
    }
  }
  useEffect(() => {
    void refresh();
  }, []);
  useEffect(() => {
    const query = new URLSearchParams(repairQuery);
    if (query.has("datasets")) {
      changed();
      setSelected(query.get("datasets")!.split(",").filter(Boolean));
      if (query.get("start")) setStart(query.get("start")!);
      if (query.get("end")) setEnd(query.get("end")!);
    }
  }, [repairQuery]);
  useEffect(() => {
    let disposed = false;
    let timer: ReturnType<typeof setTimeout>;
    let prior: string | undefined;
    async function poll() {
      const revision = mutation.current;
      try {
        const values = await api.dataJobs();
        if (disposed || revision !== mutation.current) return;
        setJobs(values);
        setJobError("");
        const terminal = values
          .filter((x) => !active(x))
          .map((x) => `${x.id}:${x.status}`)
          .join();
        if (prior !== undefined && terminal !== prior) void refresh();
        prior = terminal;
      } catch (e) {
        if (!disposed) setJobError(`任务状态同步失败：${String(e)}`);
      } finally {
        if (!disposed) timer = setTimeout(poll, 3000);
      }
    }
    void poll();
    return () => {
      disposed = true;
      clearTimeout(timer);
    };
  }, []);
  useEffect(() => {
    if (!preflight)
      setPageDetails({
        view: "data",
        module: "management",
        datasets: selected,
        start_date: start,
        end_date: end,
        inventory: inventory?.datasets,
        coverage: result,
        jobs: jobs.slice(0, 5),
      });
  }, [
    inventory,
    jobs,
    selected,
    start,
    end,
    result,
    preflight,
    setPageDetails,
  ]);
  function changed() {
    generation.current++;
    setPlan(undefined);
    setResult(undefined);
    setSubmitted("");
    requestId.current = "";
  }
  function toggle(id: string) {
    changed();
    setSelected((old) =>
      old.includes(id) ? old.filter((x) => x !== id) : [...old, id],
    );
  }
  const payload: DataRange = {
    datasets: selected,
    start_date: start,
    end_date: end,
    codes: codes.split(/[,，\s]+/).filter(Boolean),
  };
  const valid =
    selected.length > 0 && !!start && !!end && start <= end && !busy;
  const readOnly = selected.some(
    (id) => !inventory?.datasets.find((x) => x.id === id)?.can_pull,
  );
  function blocked(datasets: string[], purpose?: string): string {
    const running = jobs.filter(active);
    if (purpose === "paper_preparation") {
      return running.some(job => job.purpose === purpose) ? "已有模拟账户准备任务运行，请等待完成。" : "";
    }
    if (running.filter(job => job.purpose !== "paper_preparation").length >= 4) {
      return "已有 4 个补数任务运行，请等待其中一个完成。";
    }
    const overlap = datasets.filter(id => running.some(job => job.datasets.includes(id)));
    return overlap.length ? `所选数据已有任务运行：${overlap.map(id => names[id] || id).join("、")}。其他数据类型可同时补数。` : "";
  }
  const selectionBlock = blocked(selected);
  const latestBlock = blocked(selected.length ? selected : (inventory?.datasets ?? [])
    .filter(source => source.can_pull && source.mode === "range").map(source => source.id));
  async function inspect(makePlan: boolean) {
    const current = generation.current;
    setBusy(true);
    setError("");
    try {
      if (makePlan) {
        const p = await api.dataPlan(payload);
        if (current === generation.current) {
          setPlan(p);
          setResult(p.check);
          requestId.current = crypto.randomUUID();
        }
      } else {
        const p = await api.dataCheck(payload);
        if (current === generation.current) {
          setResult(p);
          requestAnimationFrame(() =>
            resultsRef.current?.scrollIntoView({
              block: "start",
              behavior: "smooth",
            }),
          );
        }
      }
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  }
  async function launch() {
    if (!plan || blocked(plan.datasets)) return;
    setBusy(true);
    setError("");
    mutation.current++;
    try {
      const job = await api.createDataJob({
        datasets: plan.datasets,
        start_date: plan.start_date,
        end_date: plan.end_date,
        codes: plan.codes,
        ...(plan.ranges ? { ranges: plan.ranges } : {}),
        request_id: requestId.current,
      });
      mutation.current++;
      setJobs((old) => [job, ...old.filter((x) => x.id !== job.id)]);
      setSubmitted("补数任务已创建，关闭页面后仍会继续。");
      setPlan(undefined);
      requestAnimationFrame(() =>
        jobsRef.current?.scrollIntoView({ block: "start", behavior: "smooth" }),
      );
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  }
  async function prepareLatest() {
    changed();
    const current = generation.current;
    setBusy(true);
    setPlanningLatest(true);
    setError("");
    try {
      const p = await api.dataLatestPlan({
        ...(selected.length ? { datasets: selected } : {}),
        codes: payload.codes,
      });
      if (current !== generation.current) return;
      setPlan(p);
      setResult(p.check);
      setSelected(p.datasets);
      setStart(p.start_date);
      setEnd(p.end_date);
      requestId.current = crypto.randomUUID();
      requestAnimationFrame(() =>
        pullRef.current?.scrollIntoView({ block: "start", behavior: "smooth" }),
      );
    } catch (e) {
      setError(String(e));
    } finally {
      setPlanningLatest(false);
      setBusy(false);
    }
  }
  async function control(id: string, action: "cancel" | "retry") {
    setBusy(true);
    setJobError("");
    mutation.current++;
    try {
      const job = await api.controlDataJob(id, action);
      mutation.current++;
      setJobs((old) => [job, ...old.filter((x) => x.id !== job.id)]);
    } catch (e) {
      setJobError(String(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <section className="data-manager">
      <PageHeader
        eyebrow="本地数据中心"
        title="数据管理"
        description="看清已有资料、定位缺口，再选择需要补齐的数据。"
        actions={
          <>
            {!preflight && (
              <button
                className="button primary"
                disabled={
                  loading || !inventory || busy || readOnly || !!latestBlock
                }
                onClick={() => void prepareLatest()}
                title="自动计算各类资料的续拉日期，先查看计划再启动"
              >
                <Download size={15} />
                {busy
                  ? "正在处理…"
                  : selected.length
                    ? "补齐所选到今日"
                    : "补齐到今日"}
              </button>
            )}
            <button
              className="button"
              onClick={() => void refresh()}
              disabled={loading}
            >
              <RefreshCw size={15} />
              刷新数据
            </button>
          </>
        }
      />
      <div
        className="data-module-tabs"
        role="tablist"
        aria-label="数据管理功能"
      >
        <button
          role="tab"
          aria-selected={!preflight}
          onClick={() => setParams({})}
        >
          数据总览与补齐
        </button>
        <button
          role="tab"
          aria-selected={preflight}
          onClick={() => setParams({ tab: "preflight" })}
        >
          回测预检
        </button>
      </div>
      {preflight ? (
        <DataPreflight />
      ) : (
        <>
          {error && <ErrorNotice message={error} />}
          {inventory ? (
            <div className="data-summary">
              <strong>
                {inventory.datasets.filter((x) => x.rows > 0).length}
                <span> / {inventory.datasets.length} 类已收录</span>
              </strong>
              <span>
                {
                  inventory.datasets.filter((x) =>
                    ["missing", "unreadable", "stale"].includes(x.status),
                  ).length
                }{" "}
                类需检查
              </span>
              <span>
                共{" "}
                {size(inventory.datasets.reduce((sum, x) => sum + x.bytes, 0))}
              </span>
              <span>参考交易日 {inventory.target_session}</span>
            </div>
          ) : (
            <p role="status">
              {loading
                ? "正在统计本地数据…"
                : "数据统计未取得，可点击刷新重试。"}
            </p>
          )}
          <div className="data-management-grid">
            <main>
              <section className="panel data-library">
                <header>
                  <h2>
                    <Database size={18} /> 全部数据
                  </h2>
                  <span>选择需要检查或补齐的类型</span>
                  <button
                    className="button data-pull-jump"
                    onClick={() =>
                      pullRef.current?.scrollIntoView({
                        block: "start",
                        behavior: "smooth",
                      })
                    }
                  >
                    检查 / 补齐所选 {selected.length} 项 ↓
                  </button>
                </header>
                <div className="data-table-scroll">
                  <table className="data-source-table">
                    <thead>
                      <tr>
                        <th>选择 / 数据类型</th>
                        <th>实际日期范围</th>
                        <th>数据量</th>
                        <th>状态</th>
                      </tr>
                    </thead>
                    <tbody>
                      {inventory?.datasets.map((row) => (
                        <tr
                          key={row.id}
                          className={
                            selected.includes(row.id) ? "selected" : ""
                          }
                          data-codex-kind="dataset"
                          data-codex-id={row.id}
                          data-codex-identifiers={JSON.stringify({
                            dataset: row.id,
                          })}
                        >
                          <td>
                            <label>
                              <input
                                type="checkbox"
                                aria-label={`选择${row.label}`}
                                checked={selected.includes(row.id)}
                                disabled={busy}
                                onChange={() => toggle(row.id)}
                              />
                              <strong>{row.label}</strong>
                            </label>
                            <small>
                              {row.provider}
                              {!row.can_pull ? " · 仅检查" : ""}
                            </small>
                            <details>
                              <summary>数据说明</summary>
                              <p>{row.detail}</p>
                              <FieldQuality quality={row.field_quality} />
                              <p>{row.file_count} 个文件</p>
                            </details>
                          </td>
                          <td>
                            {row.first_date ? (
                              <>
                                <time>{row.first_date}</time>
                                <small>至 {row.last_date}</small>
                              </>
                            ) : (
                              <span>尚无可读记录</span>
                            )}
                          </td>
                          <td>
                            {row.rows.toLocaleString()}
                            <small>{size(row.bytes)}</small>
                          </td>
                          <td>
                            <span className={`data-state ${row.status}`}>
                              {statusName[row.status] || row.status}
                            </span>
                            {(row.fields_complete === false || row.field_quality?.complete === false) &&
                              <small>字段仍有缺失</small>}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
                <p className="muted">
                  日期范围来自实际文件。财务、公告、分红等按披露发生，不要求每天都有一条记录。
                </p>
              </section>
              <div
                ref={resultsRef}
                className="data-result-anchor"
                aria-live="polite"
              >
                {result && <CheckResults value={result} />}
              </div>
            </main>
            <aside ref={pullRef} className="data-pull-panel panel">
              <h2>检查与补齐</h2>
              {planningLatest && <div className="data-plan-loading" role="status">
                <strong>正在逐证券核对历史缺口…</strong>
                <p>首次核对较慢，完成后会复用本地索引。此时尚未启动下载。</p>
              </div>}
              {!plan?.ranges && (
                <p className="muted">
                  {selected.length
                    ? `已选择 ${selected.map((x) => names[x] || x).join("、")}`
                    : `可直接点击「补齐到今日」续拉 ${inventory?.datasets.filter(x => x.mode === "range").length ?? 0} 类研究资料，也可选择类型和日期。`}
                </p>
              )}
              {!plan?.ranges && (
                <>
                  <label>
                    拉取开始日期
                    <input
                      aria-label="拉取开始日期"
                      type="date"
                      value={start}
                      max={end || inventory?.as_of}
                      disabled={busy}
                      onChange={(e) => {
                        changed();
                        setStart(e.target.value);
                      }}
                    />
                  </label>
                  <label>
                    拉取结束日期
                    <input
                      aria-label="拉取结束日期"
                      type="date"
                      value={end}
                      min={start}
                      max={inventory?.as_of}
                      disabled={busy}
                      onChange={(e) => {
                        changed();
                        setEnd(e.target.value);
                      }}
                    />
                  </label>
                  <details className="data-code-scope">
                    <summary>指定证券（可选）</summary>
                    <label>
                      证券代码
                      <input
                        aria-label="拉取证券代码"
                        placeholder="000001, 300663；留空使用名录"
                        value={codes}
                        disabled={busy}
                        onChange={(e) => {
                          changed();
                          setCodes(e.target.value);
                        }}
                      />
                    </label>
                    <p>
                      只影响按证券采集的数据。新闻、公告和基准仍按数据源范围拉取。
                    </p>
                  </details>
                  <button
                    className="button"
                    disabled={!valid}
                    onClick={() => void inspect(false)}
                  >
                    {busy ? "正在处理…" : "检查所选区间"}
                  </button>
                  <button
                    className="button primary"
                    disabled={!valid || readOnly || !!selectionBlock}
                    onClick={() => void inspect(true)}
                  >
                    <Download size={15} />
                    准备拉取
                  </button>
                  {readOnly && (
                    <p className="muted">
                      历史主营档案和一分钟缓存可检查；补齐前请取消选择它们，管理方式见数据说明。
                    </p>
                  )}
                  {jobs.some(active) && (
                    <p className="muted">{selectionBlock || "已有任务运行中，其他数据类型可同时补数。可在下方查看进度。"}</p>
                  )}
                </>
              )}
              {plan && (
                <section className="data-pull-plan" aria-label="拉取计划">
                  <h3>{historicalRepair ? "历史数据修复计划" : "本次拉取计划"}</h3>
                  {historicalRepair && <p className="data-repair-intro">本次包含历史回溯，按月校验并保存，可能需要较长时间。可随时请求停止，已保存月份与下载断点会保留。</p>}
                  {!plan.ranges && (
                    <>
                      <p>
                        {plan.datasets.map((x) => names[x] || x).join("、")}
                      </p>
                      <p>
                        {plan.start_date} — {plan.end_date}
                      </p>
                    </>
                  )}
                  {plan.ranges && (
                    <dl className="data-source-ranges">
                      {Object.entries(plan.ranges).map(([key, range]) => (
                        <div key={key}>
                          <dt>{names[key] || key}</dt>
                          <dd>
                            {range.start_date} — {range.end_date}
                          </dd>
                        </div>
                      ))}
                    </dl>
                  )}
                  <p>{plan.scope}</p>
                  {Object.entries(plan.repair_windows ?? {}).filter(([, windows]) => windows.length).map(([key, windows]) => {
                    const missing = windows.reduce((sum, window) => sum + (window.missing_stock_days ?? 0), 0);
                    const invalid = windows.reduce((sum, window) => sum + (window.invalid_daily_rows ?? 0), 0);
                    const invalidMinutes = windows.reduce((sum, window) => sum + (window.invalid_minute_stock_days ?? 0), 0);
                    const sessions = windows.reduce((sum, window) => sum + (window.missing_session_count ?? 0), 0);
                    const months = new Set(windows.map((window) => window.start_date.slice(0, 7))).size;
                    return <section className="data-repair-windows" key={key} aria-label={`${names[key] || key}历史修复范围`}>
                      <strong>{names[key] || plan.check.checks.find((row) => row.dataset === key)?.label || key} · {months} 个有缺口的月份</strong>
                      {missing > 0 && <p>{missing.toLocaleString()} 个证券交易日缺失</p>}
                      {invalid > 0 && <p>{invalid.toLocaleString()} 条日线需重新校验</p>}
                      {invalidMinutes > 0 && <p>{invalidMinutes.toLocaleString()} 个证券交易日的分钟数据需重新校验</p>}
                      {sessions > 0 && <p>{sessions.toLocaleString()} 个交易日整日日线缺失</p>}
                      <small>{windows[0].start_date} — {windows[windows.length - 1].end_date}</small>
                      <details><summary>查看逐月修复范围</summary>
                        <ul>{windows.map((window, index) => <li key={`${window.start_date}-${index}`}>
                          {window.start_date} — {window.end_date}
                          {!!window.missing_stock_days && <span> · {window.missing_stock_days.toLocaleString()} 个证券日</span>}
                          {!!window.invalid_daily_rows && <span> · {window.invalid_daily_rows.toLocaleString()} 条需校验</span>}
                          {!!window.invalid_minute_stock_days && <span> · {window.invalid_minute_stock_days.toLocaleString()} 个证券日分钟数据需校验</span>}
                          {!!window.invalid_minute_stock_count && <span>（涉及 {window.invalid_minute_stock_count.toLocaleString()} 只证券）</span>}
                          {!!window.missing_session_count && <span> · {window.missing_session_count} 个完整交易日缺失</span>}
                        </li>)}</ul>
                      </details>
                    </section>;
                  })}
                  {plan.ranges && <p>{plan.warnings[0]}</p>}
                  <details className="data-plan-notes">
                    <summary>查看范围与数据源说明</summary>
                    {plan.warnings.slice(plan.ranges ? 1 : 0).map((w, i) => (
                      <p key={i}>{w}</p>
                    ))}
                  </details>
                  <button
                    className="button primary"
                    disabled={busy || !!blocked(plan.datasets)}
                    onClick={() => void launch()}
                  >
                    {busy ? "正在创建…" : historicalRepair ? "确认按月修复" : "确认拉取"}
                  </button>
                  {blocked(plan.datasets) && <p className="muted">{blocked(plan.datasets)}</p>}
                  <button className="button" disabled={busy} onClick={changed}>
                    调整范围
                  </button>
                </section>
              )}
              {submitted && <p role="status">{submitted}</p>}
            </aside>
          </div>
          <section ref={jobsRef} className="panel data-jobs">
            <header>
              <h2>补数任务</h2>
              <span>独立后台执行 · 关闭页面可继续</span>
            </header>
            {jobError && <ErrorNotice message={jobError} />}
            {!jobs.length && !jobError && (
              <p className="muted">
                还没有补数任务。选好类型和区间后，在拉取计划中启动。
              </p>
            )}
            {jobs.slice(0, 10).map((job) => (
              <article key={job.id} className="data-job">
                <div className="data-job-heading">
                  <strong>
                    {job.datasets.map((x) => names[x] || x).join("、")}
                  </strong>
                  <span className={`data-state ${job.status}`}>
                    {statusName[job.status] || job.status}
                  </span>
                </div>
                <p>
                  {job.start_date} — {job.end_date} ·{" "}
                  {job.codes.length
                    ? `${job.codes.length} 只指定证券`
                    : "数据源 / 本地名录范围"}
                </p>
                {active(job) && (
                  <div role="status">
                    <p className="muted">
                      {job.scheduler === "supplier_parallel_v2"
                        ? "不同供应商分担采集 · 分片保存与质量校验 · BaoStock 单连接"
                        : job.scheduler === "supplier_parallel_v1"
                        ? "不同供应商并行 · 同一供应商共用限速通道"
                        : job.status === "queued"
                        ? "正在等待后台接手，供应商进度将在启动后显示。"
                        : "此任务使用旧版串行调度；新建或重试任务将使用供应商并行调度。"}
                    </p>
                    <strong>
                      {job.current_dataset
                        ? `${names[job.current_dataset] || job.current_dataset} · `
                        : ""}
                      {phaseName[job.phase] || job.phase}
                    </strong>
                    <p>
                      已处理 {Object.keys(job.results).length} /{" "}
                      {job.datasets.length} 类
                      {!job.sources && job.total_units != null
                        ? ` · 证券 ${job.completed_units ?? 0} / ${job.total_units}`
                        : ""}
                    </p>
                    {job.cancel_requested ? (
                      <p>
                        已请求停止，正在进行的采集批次返回后将在安全边界退出。
                      </p>
                    ) : (
                      <button
                        className="button"
                        disabled={busy}
                        onClick={() => void control(job.id, "cancel")}
                      >
                        请求停止
                      </button>
                    )}
                  </div>
                )}
                {job.sources && (
                  <div
                    className="data-source-progress"
                    aria-label="各数据源进度"
                  >
                    {Object.entries(job.sources).map(([key, source]) => (
                      <div key={key}>
                      <div className="data-source-progress-row">
                        <div>
                          <strong>{names[key] || key}</strong>
                          <small>
                            {source.active_supplier || source.supplier}
                            {source.waiting_for
                              ? ` · 等待 ${source.waiting_for}`
                              : ""}
                          </small>
                        </div>
                        <div>
                          <span className={`data-state ${source.status}`}>
                            {source.status === "running" ||
                            source.status === "queued"
                              ? key === '5min' && source.status === 'running' && source.phase === 'fetching' && source.total_units == null
                                ? '检查本地 K 线与下载断点'
                                : phaseName[source.phase] || phaseName.queued
                              : statusName[source.status] || source.status}
                          </span>
                          {source.total_units != null && (
                            <small>
                              {source.completed_units ?? 0} /{" "}
                              {source.total_units} {source.unit === 'shards' ? '个分片' : source.unit === 'page' ? '页' : '只证券'}
                            </small>
                          )}
                          {source.started_at && (
                            <small>
                              {source.finished_at ? "用时" : "已用"}{" "}
                              {Math.max(
                                0,
                                Math.floor(
                                  ((source.finished_at || Date.now() / 1000) -
                                    source.started_at) /
                                    60,
                                ),
                              )}{" "}
                              分钟
                            </small>
                          )}
                        </div>
                       </div>
                       {source.total_windows != null && <div className="data-window-progress">
                         <strong>已保存 {source.completed_windows ?? 0} / {source.total_windows} 个按月区间</strong>
                         {source.processed_windows != null && source.processed_windows > (source.completed_windows ?? 0) && <small>已处理 {source.processed_windows} 个，其中 {source.processed_windows - (source.completed_windows ?? 0)} 个仍需修复</small>}
                         {source.window_start && <small>当前区间 {source.window_start} — {source.window_end}</small>}
                       </div>}
                       {source.checkpointed_units != null && <p className="data-batch-checkpoint">已保存 {source.checkpointed_units.toLocaleString()} {source.unit === 'page' ? '页下载断点' : '只证券的下载断点'} · 本轮复用 {(source.reused_units ?? 0).toLocaleString()} {source.unit === 'page' ? '页' : '只'}。点击“重试未完成数据”可复用这些批次；保存断点不代表覆盖已通过。</p>}
                       {source.phase === 'packing_shards' && source.merge_input_total != null && <p className="data-batch-checkpoint" role="status">已汇总 {(source.merge_input_done ?? 0).toLocaleString()} / {source.merge_input_total.toLocaleString()} 个已验证分片。数据仍在本地处理，无需重复下载；正式入库后继续检查覆盖。</p>}
                       {source.phase === 'merging' && source.merge_stage && <div className="data-window-progress" role="status">
                         <strong>{source.merge_stage === 'partitioning' ? '准备分批入库' : '分批正式入库'}</strong>
                         <small>{source.merge_year} 年 · 已完成 {source.merge_buckets_done ?? 0} / {source.merge_buckets_total ?? 64} 批</small>
                         {source.merge_rows_total != null && <small>已处理 {(source.merge_rows_processed ?? 0).toLocaleString()} / {source.merge_rows_total.toLocaleString()} 条</small>}
                         <small>正在处理本地数据，无需重新下载。入库结束后继续核验覆盖。</small>
                       </div>}
                       <MinutePullProgress source={source} />
                      </div>
                    ))}
                  </div>
                )}
                {job.error && <p role="alert">{job.error}</p>}
                {["partial", "failed", "cancelled", "interrupted"].includes(
                  job.status,
                ) && (
                  <button
                    className="button"
                    disabled={busy || !!blocked(job.datasets.filter(id => job.results[id]?.status !== "completed"), job.purpose)}
                    onClick={() => void control(job.id, "retry")}
                  >
                    重试未完成数据
                  </button>
                )}
                {!!Object.keys(job.results).length && (
                  <details open={["partial", "failed"].includes(job.status) || Object.values(job.results)
                    .some(row => row.data_complete === false || row.field_quality?.complete === false)}>
                    <summary>查看各类数据的处理结果</summary>
                    {Object.entries(job.results).map(([key, row]) => (
                      <div className="data-job-result" key={key}>
                        <strong>
                          {names[key] || key} ·{" "}
                          {statusName[row.status] || row.status}
                        </strong>
                        {job.ranges?.[key] && (
                          <small>
                            {job.ranges[key].start_date} —{" "}
                            {job.ranges[key].end_date}
                          </small>
                        )}
                        <p>{row.error || row.detail}</p>
                        {row.acquisition_complete !== undefined && <p>
                          {row.acquisition_complete ? "来源查询已完成" : "来源查询尚未完成"}
                        </p>}
                        <FieldQuality quality={row.field_quality ?? row.query_receipt?.field_quality} />
                        {row.rows_added != null && (
                          <p>
                            收到 {row.rows_received?.toLocaleString()} 条 ·
                            合并后净增 {row.rows_added.toLocaleString()} 条
                          </p>
                        )}
                         {row.check && <p>{row.check.detail}</p>}
                         <DataGapDetails gaps={row.missing_shards} total={row.failed_shards} />
                      </div>
                    ))}
                  </details>
                )}
                <small>
                  创建于 {new Date(job.created_at * 1000).toLocaleString()} ·
                  任务 {job.id.slice(0, 8)}
                </small>
              </article>
            ))}
          </section>
          <details className="data-local-path">
            <summary>本地存储与数据约定</summary>
            <p>{inventory?.root}</p>
            <p>
              资料保存在本机，由应用直接查询，无需单独启动数据库。连续模拟账户每日研究前会检查并补齐上一已收盘交易日的日线与基准；盘中即时行情和快讯用于当前决策，不会自动补齐全市场历史分钟线。
            </p>
            <p>
                「补齐到今日」会核对实际证券日缺口与日线量额，先展示需要回溯的月份再启动。历史区间按月保存；行情截至最近已收盘交易日，其他资料截至今日。数据源可能延迟发布，任务完成后仍会检查覆盖。
            </p>
            <p>
              更新会去重合并已有资料；不会代替策略预检，也不会给正在运行的历史回测注入新数据。电脑关机中断后，可在任务中重试未完成项。
            </p>
          </details>
        </>
      )}
    </section>
  );
}
