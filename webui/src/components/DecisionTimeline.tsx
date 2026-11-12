import { BrainCircuit, Search, Wrench } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { formatDate, phaseLabel, toolLabel, windowLabel } from "../locale";
import type { AnalysisDay, AnalyzedAgent, DecisionEvidence, ToolEvidence } from "../types";
import { ExpandableText, StructuredPayload } from "./StructuredPayload";

function searchPreview(value: unknown, budget = 12_000, depth = 0): string {
  if (budget <= 0 || depth > 4 || value == null) return "";
  if (typeof value !== "object") return String(value).slice(0, budget);
  const entries = Array.isArray(value)
    ? value.slice(0, 80).map((item, index) => [String(index), item] as const)
    : Object.entries(value as Record<string, unknown>).slice(0, 80);
  let result = "";
  for (const [key, item] of entries) {
    const chunk = `${key} ${searchPreview(item, budget - result.length, depth + 1)} `;
    result += chunk.slice(0, budget - result.length);
    if (result.length >= budget) break;
  }
  return result;
}

function DaySummary({ day }: { day: AnalysisDay }) {
  return (
    <div className="day-summary">
      <span>{day.decision_indices.length} 条决策</span>
      <span>{day.tool_indices.length} 次工具调用</span>
      <span>{day.trades.length} 笔成交</span>
    </div>
  );
}

function DecisionCard({
  decision,
  index,
  resultFile,
  agentId,
}: {
  decision: DecisionEvidence;
  index: number;
  resultFile: string;
  agentId: string;
}) {
  const evidenceId = `decision-${agentId}-${index}`;
  return (
    <article
      className="evidence-card decision-evidence"
      data-codex-kind="decision"
      data-codex-id={evidenceId}
      data-codex-label={`${formatDate(decision.date)} ${phaseLabel(decision.phase)} 决策`}
      data-codex-identifiers={JSON.stringify({ result_file: resultFile, agent_id: agentId, decision_index: index, date: decision.date, phase: decision.phase })}
      data-codex-payload={JSON.stringify({ content: decision.content.slice(0, 1_500), reasoning: decision.reasoning.slice(0, 1_500), step: decision.step, sub_window: decision.sub_window })}
    >
      <div className="evidence-icon"><BrainCircuit size={15} /></div>
      <div className="evidence-body">
        <header>
          <div>
            <span className="evidence-kind">决策 {String(index + 1).padStart(2, "0")}</span>
            <strong>{phaseLabel(decision.phase)}</strong>
          </div>
          <code>步骤 {decision.step ?? "—"}{decision.sub_window ? ` · ${windowLabel(decision.sub_window)}` : ""}</code>
        </header>
        {decision.reasoning ? (
          <section className="reasoning-block">
            <span>模型推理记录</span>
            <ExpandableText text={decision.reasoning} />
          </section>
        ) : null}
        <section className="response-block">
          <span>智能体回复</span>
          <ExpandableText text={decision.content || "未记录文本回复。"} />
        </section>
        {decision.tool_calls.length ? (
          <details>
            <summary>请求了 {decision.tool_calls.length} 次工具调用</summary>
            <StructuredPayload value={decision.tool_calls} />
          </details>
        ) : null}
      </div>
    </article>
  );
}

function ToolCard({ tool, index, resultFile, agentId }: { tool: ToolEvidence; index: number; resultFile: string; agentId: string }) {
  const evidenceId = `tool-${agentId}-${index}`;
  return (
    <article
      className="evidence-card tool-evidence"
      data-codex-kind="tool"
      data-codex-id={evidenceId}
      data-codex-label={`${formatDate(tool.date)} ${toolLabel(tool.name)} 工具证据`}
      data-codex-identifiers={JSON.stringify({ result_file: resultFile, agent_id: agentId, tool_index: index, date: tool.date, tool_name: tool.name })}
      data-codex-payload={JSON.stringify({ name: tool.name, step: tool.step, phase: tool.phase, sub_window: tool.sub_window })}
    >
      <div className="evidence-icon"><Wrench size={14} /></div>
      <div className="evidence-body">
        <header>
          <div><span className="evidence-kind">工具证据</span><strong>{toolLabel(tool.name)}</strong></div>
          <code>步骤 {tool.step ?? "—"}</code>
        </header>
        <details>
          <summary>调用参数</summary>
          <StructuredPayload value={tool.args} />
        </details>
        <details>
          <summary>完整结果</summary>
          <StructuredPayload value={tool.result} />
        </details>
      </div>
    </article>
  );
}

export function DecisionTimeline({ agent, resultFile, agentId, selectedDate, onDateSelect }: { agent: AnalyzedAgent; resultFile: string; agentId: string; selectedDate?:string;onDateSelect?:(date:string)=>void }) {
  const [date, setDate] = useState(agent.days.at(-1)?.date ?? "");
  useEffect(()=>{if(selectedDate && agent.days.some(day=>day.date===selectedDate))setDate(selectedDate);},[selectedDate,agent.days]);
  const [query, setQuery] = useState("");
  const [phase, setPhase] = useState("all");
  const current = selectedDate ? agent.days.find(day=>day.date===selectedDate) : agent.days.find((day) => day.date === date) ?? agent.days[0];
  const phases = useMemo(
    () => [...new Set(agent.decisions.map((decision) => decision.phase).filter(Boolean))],
    [agent.decisions],
  );
  if (!current) return <div className="empty-state">{selectedDate?`${formatDate(selectedDate)} 没有保存决策轨迹，可选择其他日期或清除日期定位。`:'本次回测没有记录决策轨迹。'}</div>;

  const decisions = current.decision_indices
    .map((index) => ({ item: agent.decisions[index], index }))
    .filter(({ item }) => {
      const matchesPhase = phase === "all" || item.phase === phase;
      const corpus = `${item.content} ${item.reasoning}`.toLowerCase();
      return matchesPhase && corpus.includes(query.toLowerCase());
    });
  const normalizedQuery = query.trim().toLowerCase();
  const tools = current.tool_indices
    .map((index) => ({ item: agent.tools[index], index }))
    .filter(({ item }) => (phase==='all'||item.phase===phase) && (!normalizedQuery || `${item.name} ${searchPreview(item.args)} ${searchPreview(item.result)}`.toLowerCase().includes(normalizedQuery)));

  return (
    <div className="decision-workbench">
      <aside className="day-rail">
        <span className="rail-label">交易日期</span>
        {agent.days.map((day) => (
          <button key={day.date} className={day.date === current.date ? "active" : ""} onClick={() => {setDate(day.date);onDateSelect?.(day.date);}}>
            <strong>{formatDate(day.date)}</strong>
            <small>{day.decision_indices.length} 条决策 · {day.trades.length} 笔成交</small>
          </button>
        ))}
      </aside>
      <div className="decision-main">
        <div className="evidence-toolbar">
          <div>
            <span className="eyebrow">轨迹证据</span>
            <h2>{formatDate(current.date)}</h2>
            <DaySummary day={current} />
          </div>
          <label className="evidence-search">
            <Search size={14} />
            <input value={query} onChange={(event) => setQuery(event.target.value)} placeholder="搜索推理内容或工具" />
          </label>
        </div>
        <div className="phase-filter">
          {["all", ...phases].map((value) => (
            <button key={value} className={phase === value ? "active" : ""} onClick={() => setPhase(value)}>
              {phaseLabel(value)}
            </button>
          ))}
        </div>
        {current.brief ? (
          <details className="brief-evidence">
            <summary>发送给智能体的盘前晨报</summary>
            <pre>{current.brief}</pre>
          </details>
        ) : null}
        <div className="evidence-stream">
          {decisions.map(({ item, index }) => <DecisionCard key={`decision-${index}`} decision={item} index={index} resultFile={resultFile} agentId={agentId} />)}
          {tools.map(({ item, index }) => <ToolCard key={`tool-${item.step}-${index}`} tool={item} index={index} resultFile={resultFile} agentId={agentId} />)}
          {!decisions.length && !tools.length ? <div className="empty-state">没有符合当前筛选条件的证据。</div> : null}
        </div>
      </div>
    </div>
  );
}
