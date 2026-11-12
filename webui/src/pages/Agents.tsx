import { Copy, GitBranch, Plus, Save, ShieldCheck, Trash2, Wrench, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { api } from "../api";
import { ErrorNotice, PageHeader } from "../components/Metric";
import {
  agentDisplayName,
  riskLabel,
  strategyTagLabel,
} from "../locale";
import type { AgentCard, StrategyChange, ToolCatalogEntry } from "../types";

const EMPTY: AgentCard = {
  id: "",
  name: "",
  description: "",
  persona: "",
  strategy_tags: ["custom"],
  risk_profile: "balanced",
  holding_period: "3-10 trading days",
  allowed_tools: [],
  model: "deepseek-v4-pro",
  initial_cash: 1_000_000,
  max_positions: 4,
  max_position_pct: 25,
};

const MODEL_OPTIONS = [
  { value: "deepseek-v4-pro", label: "DeepSeek V4 Pro", note: "支持 thinking 深度推理，适合复杂决策" },
  { value: "deepseek-v4-flash", label: "DeepSeek V4 Flash", note: "响应更快，无独立推理过程" },
];

const CATEGORY_LABELS: Record<ToolCatalogEntry["category"], string> = {
  market: "市场研究",
  fundamental: "基本面研究",
  information: "新闻与事件",
  portfolio: "账户控制",
  execution: "交易执行",
  workflow: "研究流程",
  quant: "量化工作区",
};

const RULE_LABELS: Record<string, string> = {
  description: '策略摘要', name: '名称', persona: '角色与决策指令', model: 'API 默认模型',
  max_position_pct: '单票最大仓位', max_positions: '最大持仓数量', initial_cash: '初始资金',
  strategy_spec: '策略规则', entry: '入场', exit: '退出', sizing: '仓位', research: '研究',
  retest_confirmation: '回踩确认条件', retest_required: '需要回踩确认',
  retest_window_trading_days: '回踩等待交易日', trigger: '触发条件', breakout_definition: '突破定义',
  abstention: '空仓条件', invalidation: '失效条件', assumptions: '初始假设', review: '复盘要求', universe: '交易范围',
};

function ruleLabel(field: string) {
  return field.split('.').map((part) => RULE_LABELS[part] || part).join(' / ');
}

function ChangeValue({ value }: { value: unknown }) {
  const text = typeof value === 'boolean' ? (value ? '是' : '否')
    : typeof value === 'string' ? value : JSON.stringify(value) ?? '未设置';
  return text.length > 500 ? <details><summary>{text.slice(0, 150)}… 查看完整内容</summary><p>{text}</p></details> : <>{text}</>;
}

function StrategyRulesEditor({ rules, onChange }: { rules: Record<string, unknown>; onChange: (rules: Record<string, unknown>) => void }) {
  const fields: Array<{ path: string[]; value: unknown }> = [];
  function visit(value: unknown, path: string[]) {
    if (value && typeof value === 'object' && !Array.isArray(value)) {
      Object.entries(value).forEach(([key, child]) => visit(child, [...path, key]));
    } else fields.push({ path, value });
  }
  visit(rules, []);
  function update(path: string[], value: unknown) {
    const next = structuredClone(rules);
    let target = next;
    for (const part of path.slice(0, -1)) target = target[part] as Record<string, unknown>;
    target[path[path.length - 1]] = value;
    onChange(next);
  }
  return <details className="structured-rules" open><summary>策略规则 · {fields.length} 项</summary>
    <p>这些规则优先于角色描述；账户硬约束仍由环境检查。保存后可以逐项比较变化。</p>
    {fields.map(({ path, value }) => {
      const label = ruleLabel(['strategy_spec', ...path].join('.'));
      return <label key={path.join('.')}><span>{label}</span>{typeof value === 'boolean'
        ? <select aria-label={label} value={String(value)} onChange={(event) => update(path, event.target.value === 'true')}><option value="true">是</option><option value="false">否</option></select>
        : typeof value === 'number'
          ? <input type="number" step="any" required aria-label={label} value={value} onChange={(event) => { if (event.target.value !== '') update(path, Number(event.target.value)); }} />
          : typeof value === 'string'
            ? <textarea rows={3} aria-label={label} value={value} onChange={(event) => update(path, event.target.value)} />
            : <ChangeValue value={value} />}</label>;
    })}
  </details>;
}

function draftFrom(agent?: AgentCard, tools: ToolCatalogEntry[] = []): AgentCard {
  if (agent) {
    const next = structuredClone(agent);
    delete next.version_metadata;
    delete next.builtin;
    return next;
  }
  const defaults = new Set(["get_kline", "get_stock_price", "get_stock_info", "get_market_overview"]);
  tools.filter((tool) => tool.required).forEach((tool) => defaults.add(tool.name));
  return { ...EMPTY, strategy_tags: [...EMPTY.strategy_tags], allowed_tools: [...defaults] };
}

export function Agents() {
  const [agents, setAgents] = useState<AgentCard[]>([]);
  const [tools, setTools] = useState<ToolCatalogEntry[]>([]);
  const [draft, setDraft] = useState<AgentCard>(() => draftFrom());
  const [editing, setEditing] = useState(false);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [hypothesis, setHypothesis] = useState("");
  const [saving, setSaving] = useState(false);
  const [query, setQuery] = useState("");
  const [comparison, setComparison] = useState<{ id: string; changes: StrategyChange[] } | null>(null);
  const comparisonRef = useRef<HTMLElement>(null);
  useEffect(() => { comparisonRef.current?.scrollIntoView?.({ block: "start" }); }, [comparison]);

  const refresh = () =>
    Promise.all([api.agents(), api.tools()])
      .then(([cards, catalog]) => {
        setAgents(cards);
        setTools(catalog);
      })
      .catch((reason: Error) => setError(reason.message));
  useEffect(() => {
    void refresh();
  }, []);

  const openCreate = (template?: AgentCard) => {
    const next = draftFrom(template, tools);
    if (template) {
      next.id = `${template.id}-custom`;
      next.name = `${agentDisplayName(template.id, template.name)}（自定义）`;
    }
    setDraft(next);
    setError("");
    setHypothesis("");
    setEditingId(null);
    setEditing(true);
  };

  const openEdit = (agent: AgentCard) => {
    setDraft(draftFrom(agent, tools));
    setError("");
    setHypothesis("");
    setEditingId(agent.id);
    setEditing(true);
  };

  const toggleTool = (tool: ToolCatalogEntry) => {
    if (tool.required) return;
    setDraft((current) => ({
      ...current,
      allowed_tools: current.allowed_tools.includes(tool.name)
        ? current.allowed_tools.filter((name) => name !== tool.name)
        : [...current.allowed_tools, tool.name],
    }));
  };

  const builtinTemplates = agents.filter((agent) => agent.builtin);
  const groupedTools = Object.entries(
    tools.reduce<Record<string, ToolCatalogEntry[]>>((groups, tool) => {
      (groups[tool.category] ??= []).push(tool);
      return groups;
    }, {}),
  );

  return (
    <section>
      <PageHeader
        eyebrow="策略工作区"
        title="策略与版本"
        description="选择要验证的策略，或创建一个新版本。"
        actions={
          <button className="button primary" onClick={() => openCreate()}>
            <Plus size={16} />
            新建智能体
          </button>
        }
      />
      {error ? <ErrorNotice message={error} /> : null}
      <label className="strategy-search"><span>查找策略</span><input type="search" value={query} onChange={(event) => setQuery(event.target.value)} placeholder="搜索名称、规则或版本标识" /></label>
      {comparison ? <section ref={comparisonRef} className="strategy-comparison panel" aria-label="版本差异">
        <div className="strategy-comparison-heading"><h2>{comparison.id} · 与父版本的差异</h2><button className="icon-button" aria-label="关闭版本差异" onClick={() => setComparison(null)}><X size={16} /></button></div>
        {comparison.changes.length ? <div className="table-scroll"><table><thead><tr><th>变化项</th><th>父版本</th><th>当前版本</th></tr></thead><tbody>{comparison.changes.map((change) => <tr key={change.field}><th title={change.field}>{ruleLabel(change.field)}</th><td><ChangeValue value={change.before} /></td><td><ChangeValue value={change.after} /></td></tr>)}</tbody></table></div> : <p>规则相同，未发现内容变化。</p>}
      </section> : null}
      <div className="agent-grid">
        {[...agents].filter((agent) => `${agent.name} ${agent.id} ${agent.description} ${agent.strategy_tags.join(' ')}`.toLowerCase().includes(query.toLowerCase()))
          .sort((a, b) => Number(Boolean(a.builtin)) - Number(Boolean(b.builtin)) || (b.version_metadata?.number || 0) - (a.version_metadata?.number || 0))
          .map((agent, index) => (
          <article className="agent-card" key={agent.id}>
            <div className={`agent-portrait palette-${index % 4}`}>
              <span>{agentDisplayName(agent.id, agent.name).slice(0, 2).toUpperCase()}</span>
              <small>{riskLabel(agent.risk_profile)}</small>
            </div>
            <div className="agent-card-main">
              <div className="agent-card-kicker"><span className="eyebrow">{agent.builtin ? "内置策略" : agent.version_metadata ? `版本 ${agent.version_metadata.number} · 已固化` : "本地策略"}</span></div>
              <h2>{agentDisplayName(agent.id, agent.name)}</h2>

              <p>{agent.description || agent.persona}</p>
              <div className="strategy-tags">{agent.strategy_tags.map((tag) => <span key={tag}>{strategyTagLabel(tag)}</span>)}</div>
              <details className="strategy-specification"><summary>规则、风险与版本</summary>{agent.version_metadata ? <div className="strategy-version-meta"><code>{agent.id}</code><p>{agent.version_metadata.hypothesis || "策略初版"}</p>{agent.version_metadata.parent_id ? <button className="text-link" onClick={async () => { try { const result = await api.compareAgentVersions(agent.version_metadata!.parent_id!, agent.id); setComparison({ id: agent.id, changes: result.changes }); } catch (reason) { setError((reason as Error).message); } }}>查看与 {agent.version_metadata.parent_id} 的差异</button> : <small>初始版本</small>}</div> : null}<p>{agent.description || agent.persona}</p><p className="muted">API 默认模型：{agent.model}。后台 Codex 模型在创建运行时选择。</p><dl>
                <div><dt>风险档位</dt><dd>{riskLabel(agent.risk_profile)}</dd></div>
                <div><dt>持仓周期</dt><dd>{agent.holding_period.replace("trading days", "个交易日")}</dd></div>
                <div><dt>工具数量</dt><dd>{agent.allowed_tools.length}</dd></div>
                <div><dt>单票上限</dt><dd>{agent.max_position_pct}%</dd></div>
              </dl></details>
            </div>
            <div className="agent-card-actions">
              <a className="button primary" href={`/backtests/new?agent=${encodeURIComponent(agent.id)}`}>验证策略</a>
              <a className="button" href={`/paper/accounts?new=1&agent=${encodeURIComponent(agent.id)}`}>模拟观察</a>
              <button className="icon-button" aria-label={`复制 ${agentDisplayName(agent.id, agent.name)}`} onClick={() => openCreate(agent)}><Copy size={16} /></button>
              <button className="button secondary" aria-label={`改进 ${agentDisplayName(agent.id, agent.name)}`} onClick={() => openEdit(agent)}><GitBranch size={16} />创建新版本</button>
              {!agent.builtin && !agent.version_metadata ? <button className="icon-button danger-text" aria-label={`删除 ${agentDisplayName(agent.id, agent.name)}`} onClick={async () => { if (window.confirm(`确定删除 ${agentDisplayName(agent.id, agent.name)}？`)) { try { await api.deleteAgent(agent.id); void refresh(); } catch (reason) { setError((reason as Error).message); } } }}><Trash2 size={16} /></button> : null}
            </div>
          </article>
        ))}
      </div>
      {editing ? (
        <div className="modal-backdrop" role="dialog" aria-modal="true" aria-labelledby="agent-editor-title">
          <form
            className="agent-editor"
            onSubmit={async (event) => {
              event.preventDefault();
              if (saving) return;
              setSaving(true);
              try {
                await api.createAgentVersion(draft, editingId || "", hypothesis);
                setEditing(false);
                void refresh();
              } catch (reason) {
                setError((reason as Error).message);
              } finally {
                setSaving(false);
              }
            }}
          >
            <header className="agent-editor-header">
              <div><span className="eyebrow">{editingId ? `改进 ${editingId}` : "智能体构建器"}</span><h2 id="agent-editor-title">定义交易职责</h2><p>{editingId ? "保存后生成新版本，原规则和已有实验继续保留。" : "保存策略初版，再用同一组条件检验每次改进。"}</p></div>
              <button type="button" className="icon-button" aria-label="关闭智能体编辑器" onClick={() => setEditing(false)}><X /></button>
            </header>
            <div className="agent-editor-body">
              <aside className="strategy-template-rail">
                <span className="section-label">从策略风格开始</span>
                {builtinTemplates.map((template) => (
                  <button type="button" key={template.id} onClick={() => openCreate(template)}>
                    <strong>{agentDisplayName(template.id, template.name)}</strong><small>{template.description}</small>
                  </button>
                ))}
              </aside>
              <div className="agent-builder-main">
                {error ? <ErrorNotice message={error} /> : null}
                <label><span>改进假设</span><textarea required={Boolean(editingId)} rows={2} maxLength={5000} value={hypothesis} onChange={(event) => setHypothesis(event.target.value)} placeholder="改变什么规则，预计改善什么，可能有什么代价？" /></label>
                <section className="builder-section">
                  <div className="builder-section-heading"><span>01</span><div><h3>身份与模型</h3><p>使用稳定元数据保证实验可复现。</p></div></div>
                  <div className="form-row identity-fields">
                    <label><span>技术 ID</span><input disabled={Boolean(editingId)} required pattern="[a-z0-9-]+" value={draft.id} onChange={(event) => setDraft({ ...draft, id: event.target.value })} /></label>
                    <label><span>名称</span><input required value={draft.name} onChange={(event) => setDraft({ ...draft, name: event.target.value })} /></label>
                    <label>
                      <span>API 默认模型</span>
                      <select aria-label="API 默认模型" value={draft.model} onChange={(event) => setDraft({ ...draft, model: event.target.value })}>
                        {MODEL_OPTIONS.map((option) => <option key={option.value} value={option.value}>{option.label}</option>)}
                        {!MODEL_OPTIONS.some((option) => option.value === draft.model) ? <option value={draft.model}>{draft.model}（旧版本，即将废弃）</option> : null}
                      </select>
                    </label>
                  </div>
                  <small className="model-thinking-note">{MODEL_OPTIONS.find((option) => option.value === draft.model)?.note ?? "该模型为旧版命名，DeepSeek Chat / DeepSeek Reasoner 即将废弃，建议迁移到 DeepSeek V4 系列。"}</small>
                  <label><span>策略摘要</span><textarea rows={2} maxLength={500} required value={draft.description} onChange={(event) => setDraft({ ...draft, description: event.target.value })} /></label>
                </section>

                <section className="builder-section">
                  <div className="builder-section-heading"><span>02</span><div><h3>风险边界</h3><p>账户硬约束由回测环境强制执行。</p></div></div>
                  <fieldset className="risk-selector"><legend>风险档位</legend>{(["conservative", "balanced", "aggressive"] as const).map((risk) => <label key={risk}><input type="radio" name="risk-profile" checked={draft.risk_profile === risk} onChange={() => setDraft({ ...draft, risk_profile: risk })} /><span>{riskLabel(risk)}</span></label>)}</fieldset>
                  <div className="form-row">
                    <label><span>持仓周期</span><input value={draft.holding_period} required onChange={(event) => setDraft({ ...draft, holding_period: event.target.value })} /></label>
                    <label><span>初始资金</span><input type="number" min="10000" value={draft.initial_cash} onChange={(event) => setDraft({ ...draft, initial_cash: Number(event.target.value) })} /></label>
                  </div>
                  <div className="range-grid">
                    <label><span>最大持仓数量 <b>{draft.max_positions}</b></span><input type="range" min="1" max="12" value={draft.max_positions} onChange={(event) => setDraft({ ...draft, max_positions: Number(event.target.value) })} /></label>
                    <label><span>单票最大仓位 <b>{draft.max_position_pct}%</b></span><input type="range" min="5" max="50" step="5" value={draft.max_position_pct} onChange={(event) => setDraft({ ...draft, max_position_pct: Number(event.target.value) })} /></label>
                  </div>
                </section>

                <section className="builder-section">
                  <div className="builder-section-heading"><span>03</span><div><h3>研究工具箱</h3><p>核心控制工具始终启用，其他能力可按策略选择。</p></div></div>
                  <div className="tool-groups">
                    {groupedTools.map(([category, entries]) => (
                      <fieldset key={category}><legend>{CATEGORY_LABELS[category as ToolCatalogEntry["category"]]}</legend>{entries.map((tool) => {
                        const checked = tool.required || draft.allowed_tools.includes(tool.name);
                        return <label className={checked ? "checked" : ""} key={tool.name}><input type="checkbox" checked={checked} disabled={tool.required} onChange={() => toggleTool(tool)} /><span><strong>{tool.label}（{tool.name}）{tool.required ? <ShieldCheck size={12} /> : null}</strong><small>{tool.description}</small></span></label>;
                      })}</fieldset>
                    ))}
                  </div>
                </section>

                <section className="builder-section">
                  <div className="builder-section-heading"><span>04</span><div><h3>决策协议</h3><p>以下高级指令会追加到环境规则之后。</p></div></div>
                  {draft.strategy_spec && Object.keys(draft.strategy_spec).length ? <StrategyRulesEditor rules={draft.strategy_spec} onChange={(rules) => setDraft({ ...draft, strategy_spec: rules })} /> : null}
                  <label><span>角色设定与交易职责</span><textarea required rows={10} value={draft.persona} onChange={(event) => setDraft({ ...draft, persona: event.target.value })} /></label>
                  <div className="decision-contract"><Wrench size={16} /><span>每笔订单必须记录信号、证据、风险、失效条件、仓位依据和退出计划。</span></div>
                </section>
              </div>
            </div>
            <footer className="agent-editor-footer"><span>已启用 {draft.allowed_tools.length} 个工具 · {riskLabel(draft.risk_profile)}风险</span><div><button type="button" className="button secondary" disabled={saving} onClick={() => setEditing(false)}>取消</button><button className="button primary" disabled={saving}><Save size={16} />{saving ? "正在保存…" : editingId ? "保存新版本" : "保存策略初版"}</button></div></footer>
          </form>
        </div>
      ) : null}
    </section>
  );
}
