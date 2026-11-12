import { useEffect, useState } from "react";
import { api } from "../api";
import type { PaperReviewPage, PaperReviewSection } from "../types";

const sections: Array<[PaperReviewSection, string]> = [["trades", "全部成交"], ["orders", "条件单记录"], ["decisions", "决策与证据"], ["memory", "策略记忆"], ["coverage", "执行覆盖"]];
const label = (value: unknown) => typeof value === "string" || typeof value === "number" ? String(value) : "";
function summary(section: PaperReviewSection, row: Record<string, unknown>) {
  if (section === "trades") return `${label(row.stock_code)} · ${row.action === "buy" ? "买入" : "卖出"} ${label(row.quantity)} 股 · ¥ ${label(row.price)}`;
  if (section === "memory") return label(row.summary ?? row.content) || `记忆更新 · ${label(row.event)}`;
  if (section === "coverage") return `${Array.isArray(row.expired_phases) ? row.expired_phases.length : 0} 个窗口超时 · ${row.agent_summary_received ? "已收到策略总结" : "缺少策略总结"}`;
  const detail = row.data && typeof row.data === "object" ? row.data as Record<string, unknown> : row;
  return [label(row.type ?? row.event), label(detail.name ?? detail.tool ?? row.stock_code), label(detail.reasoning ?? detail.summary ?? detail.error)].filter(Boolean).join(" · ") || "已保存环境记录";
}

export function PaperAccountReview({ accountId }: { accountId: string }) {
  const [opened, setOpened] = useState(false);
  const [section, setSection] = useState<PaperReviewSection>("trades");
  const [offset, setOffset] = useState(0);
  const [revision, setRevision] = useState<number>();
  const [page, setPage] = useState<PaperReviewPage>();
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const [refresh, setRefresh] = useState(0);
  useEffect(() => {
    if (!opened) return;
    let cancelled = false;
    setLoading(true); setError(""); setPage(undefined);
    void api.paperReview(accountId, section, offset, revision).then((result) => {
      if (!cancelled) setPage(result);
    }).catch((reason) => {
      if (!cancelled) setError(`复盘记录加载失败：${String(reason)}`);
    }).finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, [accountId, opened, section, offset, revision, refresh]);
  function restart() { setOffset(0); setRevision(undefined); setRefresh((value) => value + 1); }
  return <div className="panel account-review">
    <div className="account-review-heading"><div><h3>账户完整复盘</h3><p className="account-runtime-note">按已保存记录检查成交、条件单、决策和跨日记忆。</p></div><button className="button" aria-expanded={opened} onClick={() => setOpened(!opened)}>{opened ? "收起复盘" : "打开完整复盘"}</button></div>
    {opened && <>
      <div className="account-review-tabs" role="tablist" aria-label="复盘记录类型">{sections.map(([key, title]) => <button key={key} role="tab" aria-selected={section === key} onClick={() => { setSection(key); restart(); }}>{title}</button>)}</div>
      {loading && <p role="status">正在读取已保存记录…</p>}
      {error && <div role="alert"><p>{error}</p><p className="account-runtime-note">账户若仍在执行，保存状态可能已经更新。重新载入将从第一页开始。</p><button className="button" onClick={restart}>重新载入</button></div>}
      {page && <>
        <p className="account-runtime-note">已保存状态 #{page.revision} · 第 {page.total ? page.offset + 1 : 0}–{page.offset + page.items.length} 条 / 共 {page.total} 条</p>
        {!page.items.length && <p className="account-runtime-note">尚无此类已保存记录。</p>}
        <div className="account-review-records">{page.items.map((item) => <details key={item.id} data-codex-kind={section === "trades" ? "trade" : "event"} data-codex-id={`${item.id}-review`} data-codex-identifiers={JSON.stringify({ paper_account_id: accountId, record_id: item.id, section, record_index: item.index, revision: page.revision })} data-codex-payload={JSON.stringify(item.data)}>
          <summary><small>{label(item.data.date ?? item.data.trade_date ?? item.data.submitted_at)}</small><span>{summary(section, item.data)}</span></summary>
          <p className="account-runtime-note">记录编号：{item.id} · 以下为已保存的证据原文</p><pre>{JSON.stringify(item.data, null, 2)}</pre>
        </details>)}</div>
        <div className="account-review-pagination"><button className="button" disabled={page.offset === 0} onClick={() => { setRevision(page.revision); setOffset(Math.max(0, page.offset - 20)); }}>上一页</button><button className="button" disabled={page.next_offset === null} onClick={() => { setRevision(page.revision); setOffset(page.next_offset!); }}>下一页</button><button className="button" onClick={restart}>刷新记录</button></div>
      </>}
    </>}
  </div>;
}
