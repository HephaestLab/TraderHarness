import { ArrowLeft, ArrowRight, BrainCircuit, CheckCircle2, Info, TerminalSquare } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import {
  formatDate,
  phaseLabel,
  sideLabel,
  statusLabel,
  toolLabel,
  windowLabel,
} from "../locale";
import type { AnalyzedAgent } from "../types";
import { CandlestickChart } from "./CandlestickChart";

function sideOf(review: AnalyzedAgent["trade_reviews"][number]) {
  return review.marker.side || review.trade.side || review.trade.action || "trade";
}

function json(value: unknown) {
  return JSON.stringify(value, null, 2);
}

function securityLabel(code: string, name?: string) {
  const actualName = name?.trim();
  return actualName && actualName !== code && !actualName.startsWith("公司-")
    ? `${actualName}（${code}）`
    : code;
}

export function TradeReviewWorkbench({
  agent,
  resultFile,
  agentId,
  selectedDate,
}: {
  agent: AnalyzedAgent;
  resultFile: string;
  agentId: string;
  selectedDate?:string;
}) {
  const reviews=useMemo(()=>selectedDate?agent.trade_reviews.filter(r=>r.marker.date===selectedDate):agent.trade_reviews,[agent.trade_reviews,selectedDate]);
  const [selectedId, setSelectedId] = useState(reviews[0]?.id ?? "");
  useEffect(()=>{if(selectedDate){const item=reviews.find(r=>r.marker.date===selectedDate);if(item)setSelectedId(item.id);}},[selectedDate,reviews]);
  useEffect(() => {
    if (!reviews.some((review) => review.id === selectedId)) {
      setSelectedId(reviews[0]?.id ?? "");
    }
  }, [reviews, selectedId]);

  const selectedIndex = Math.max(
    0,
    reviews.findIndex((review) => review.id === selectedId),
  );
  const review = reviews[selectedIndex];
  const decisions = useMemo(
    () => review?.decisions
      ?? review?.decision_indices.map((index) => agent.decisions[index]).filter(Boolean)
      ?? [],
    [agent.decisions, review],
  );
  const order = review?.order_tool
    ?? (review?.order_tool_index == null ? undefined : agent.tools[review.order_tool_index]);
  const origin = review?.origin_tool
    ?? (review?.origin_tool_index == null ? undefined : agent.tools[review.origin_tool_index]);

  if (!review) {
    return <div className="panel empty-state">{selectedDate?`${formatDate(selectedDate)} 没有已成交订单。可选择其他日期，或清除日期定位。`:"本次回测没有可复盘的已成交订单。"}</div>;
  }

  const side = sideOf(review).toLowerCase();
  const rationale = review.marker.reasoning || review.trade.signal_reasoning || review.trade.reasoning;
  return (
    <div className="trade-review-workbench">
      <aside className="trade-review-rail" aria-label="已成交订单">
        <div className="rail-heading">
          <span>成交记录</span>
          <strong>{reviews.length}</strong>
        </div>
        <div className="fill-list">
          {reviews.map((item, index) => {
            const itemSide = sideOf(item).toLowerCase();
            const itemLabel = securityLabel(item.code, item.trade.stock_name);
            return (
              <button
                key={item.id}
                className={item.id === review.id ? "active" : ""}
                onClick={() => setSelectedId(item.id)}
                aria-label={`交易 ${index + 1} ${itemLabel} ${sideLabel(itemSide)}`}
                data-codex-kind="trade"
                data-codex-id={item.id}
                data-codex-label={`${formatDate(item.marker.date)} ${itemLabel} ${sideLabel(itemSide)}`}
                data-codex-identifiers={JSON.stringify({ result_file: resultFile, agent_id: agentId, trade_id: item.id, stock_code: item.code, date: item.marker.date })}
                data-codex-payload={JSON.stringify({ side: itemSide, price: item.marker.price, quantity: item.marker.quantity, evidence_status: item.evidence_status })}
              >
                <span className={`fill-sequence ${itemSide}`}>{String(index + 1).padStart(2, "0")}</span>
                <span>
                  <strong>{itemLabel}</strong>
                  <small>{formatDate(item.marker.date)} · {windowLabel(item.marker.window)}</small>
                </span>
                <b className={`side ${itemSide}`}>{sideLabel(itemSide)}</b>
              </button>
            );
          })}
        </div>
      </aside>

      <div
        className="trade-review-main"
        data-codex-kind="trade"
        data-codex-id={`trade-review-${review.id}`}
        data-codex-label={`逐笔复盘 ${securityLabel(review.code, review.trade.stock_name)}`}
        data-codex-identifiers={JSON.stringify({ result_file: resultFile, agent_id: agentId, trade_id: review.id, stock_code: review.code })}
      >
        <header className="trade-review-header">
          <div>
            <span className="eyebrow">第 {selectedIndex + 1} / {reviews.length} 笔交易</span>
            <h2>{securityLabel(review.code, review.trade.stock_name)} <span className={`side ${side}`}>{sideLabel(side)}</span></h2>
            <p>{formatDate(review.marker.date)} · {windowLabel(review.marker.window)}</p>
          </div>
          <div className="fill-facts">
            <span><small>成交</small><strong>{review.marker.quantity.toLocaleString("zh-CN")} 股 @ {review.marker.price.toFixed(2)}</strong></span>
            <span><small>证据</small><strong className={review.evidence_status === "complete" ? "success" : "warning"}>{statusLabel(review.evidence_status)}</strong></span>
          </div>
          <nav className="review-stepper" aria-label="交易切换">
            <button
              aria-label="上一笔交易"
              disabled={selectedIndex === 0}
              onClick={() => setSelectedId(reviews[selectedIndex - 1].id)}
            ><ArrowLeft size={16} /></button>
            <button
              aria-label="下一笔交易"
              disabled={selectedIndex === reviews.length - 1}
              onClick={() => setSelectedId(reviews[selectedIndex + 1].id)}
            ><ArrowRight size={16} /></button>
          </nav>
        </header>

        <section className="trade-market-pane">
          <div className="pane-heading">
            <div><span className="eyebrow">价格上下文</span><h3>成交时 K 线</h3></div>
            {review.bars_source === "evaluation" ? (
              <span className="evidence-label evaluation-only">
                <Info size={12} /> 评估视图 · 智能体当时未查看该 K 线，仅供回测后复盘参考
              </span>
            ) : review.bars.length ? (
              <span className="evidence-label">已记录市场证据 · 仅显示当前成交</span>
            ) : (
              <span className="evidence-label">未提取到可绘图 K 线；请结合下方决策与工具原文复核</span>
            )}
          </div>
          <CandlestickChart bars={review.bars} markers={[review.marker]} />
        </section>

        <section className="trade-reasoning-pane">
          <div className={`reasoning-coverage ${agent.reasoning_coverage.with_reasoning ? "" : "legacy"}`}>
            <Info size={15} />
            <span>
              共 <strong>{agent.reasoning_coverage.responses}</strong> 条模型回复，其中{" "}
              <strong>{agent.reasoning_coverage.with_reasoning}</strong> 条包含独立推理记录。
              {agent.reasoning_coverage.with_reasoning === 0
                ? " 当前工件仅保存了可见回复与下单理由；系统不会伪造缺失的隐藏推理。"
                : ""}
            </span>
          </div>
          <div className="execution-thesis">
            <span className="evidence-icon"><CheckCircle2 size={17} /></span>
            <div>
              <span className="eyebrow">已记录的下单理由</span>
              <p>{rationale || "该成交记录没有保存明确的交易信号理由。"}</p>
            </div>
          </div>

          <div className="reasoning-chain">
            <div className="pane-heading">
              <div><span className="eyebrow">决策链</span><h3>智能体决策依据</h3></div>
              <span className="evidence-label">关联 {decisions.length} 条回复</span>
            </div>
            {decisions.map((decision, index) => (
              <article className="reasoning-step" key={`${decision.date}-${decision.step}-${index}`}>
                <span className="reasoning-index"><BrainCircuit size={15} /> {index + 1}</span>
                <div>
                  <header><code>{formatDate(decision.date)} · {phaseLabel(decision.phase)}{decision.sub_window ? ` · ${windowLabel(decision.sub_window)}` : ""}</code><small>步骤 {decision.step ?? "—"}</small></header>
                  {decision.reasoning ? <p className="reasoning-content">{decision.reasoning}</p> : <small className="trace-missing">未记录独立推理内容</small>}
                  {decision.content ? <p>{decision.content}</p> : null}
                </div>
              </article>
            ))}
            {!decisions.length ? <div className="evidence-empty">无法将智能体回复关联到该笔成交。</div> : null}
          </div>

          <div className="order-proof">
            {review.conditional_order ? (
              <section aria-label="条件单执行证据">
                <h3>由已冻结条件单自动执行</h3>
                <p>决策链对应保护条件的原始登记，成交由环境按触发条件执行。</p>
                <details><summary>保护条件与触发记录</summary><pre>{json({ order: review.conditional_order, events: review.conditional_events })}</pre></details>
                {origin ? <details><summary>查看原始登记</summary><pre>{json(origin)}</pre></details> : <p>缺少原始登记工具记录，需进一步核对。</p>}
              </section>
            ) : null}
            <div className="pane-heading">
              <div><span className="eyebrow">执行证据</span><h3><TerminalSquare size={16} /> {order ? toolLabel(order.name) : review.conditional_order ? "条件单触发成交" : "未记录下单工具"}</h3></div>
            </div>
            {order ? (
              <div className="order-proof-grid">
                <div><span>调用参数</span><pre>{json(order.args)}</pre></div>
                <div><span>执行结果</span><pre>{json(order.result)}</pre></div>
              </div>
            ) : !review.conditional_order ? <div className="evidence-empty">该工件有成交记录，但没有可匹配的下单（place_order）步骤。</div> : null}
          </div>
        </section>
      </div>
    </div>
  );
}
