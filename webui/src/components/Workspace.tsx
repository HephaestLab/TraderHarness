import {
  CheckCircle2,
  Clock3,
  Copy,
  Focus,
  PanelRightOpen,
  X,
} from "lucide-react";
import { useEffect, useState, type ReactNode } from "react";
import {
  setWorkspacePreferences,
  useWorkspacePreferences,
} from "../workspacePreferences";
import { ExpandableText, StructuredPayload } from "./StructuredPayload";
export interface ActionEvidence {
  id: string;
  title: string;
  detail: string;
  time?: string;
  kind?: string;
  raw?: unknown;
  identifiers?: Record<string, unknown>;
  facts?: {label:string;value:string}[];
  table?: import('../toolDisclosure').EvidenceTable;
}
export interface ActionState {
  title: string;
  detail: string;
  tone?: "warning" | "normal";
}
export function EvidencePanel({
  item,
  onClose,
}: {
  item: ActionEvidence;
  onClose: () => void;
}) {
  const [copied, setCopied] = useState("");
  const context = JSON.stringify(
    {
      record_id: item.id,
      ...item.identifiers,
      title: item.title,
      recorded_text: item.detail,
    },
    null,
    2,
  );
  return (
    <div
      className="evidence-inspector"
      data-codex-kind="event"
      data-codex-id={item.id}
      data-codex-label={item.title}
      data-codex-identifiers={JSON.stringify(item.identifiers ?? {})}
    >
      <header>
        <span>动作与证据</span>
        <button className="icon-button" aria-label="关闭证据" onClick={onClose}>
          <X size={16} />
        </button>
      </header>
      <span className="eyebrow">{item.time || "已保存记录"}</span>
      <h3>{item.title}</h3>
      <ExpandableText text={item.detail || "此记录没有保存文字说明。"} />
      {item.facts?.length ? <dl>{item.facts.map((fact,i)=><div key={i}><dt>{fact.label}</dt><dd>{fact.value}</dd></div>)}</dl>:null}
      {item.table && <div className="table-scroll"><table><thead><tr>{item.table.columns.map(c=><th key={c}>{c}</th>)}</tr></thead><tbody>{item.table.rows.map((r,i)=><tr key={i}>{r.map((c,j)=><td key={j}>{c}</td>)}</tr>)}</tbody></table></div>}
      <dl>
        <div>
          <dt>记录编号</dt>
          <dd>
            <code>{item.id}</code>
          </dd>
        </div>
        <div>
          <dt>证据来源</dt>
          <dd>{item.kind || "环境已保存记录"}</dd>
        </div>
      </dl>
      {item.raw !== undefined && (
        <details>
          <summary>核对原始记录</summary>
          <StructuredPayload value={item.raw} />
        </details>
      )}
      <details>
        <summary>预览提供给 Codex 的上下文</summary>
        <pre>{context}</pre>
      </details>
      <button
        className="button compact"
        onClick={async () => {
          try {
            await navigator.clipboard.writeText(context);
            setCopied("已复制，可粘贴到 Codex");
          } catch {
            setCopied("复制失败，请展开上下文手动复制");
          }
        }}
      >
        <Copy size={14} />
        复制研究上下文
      </button>
      {copied && <p role="status">{copied}</p>}
    </div>
  );
}
export function ActionRail({
  name,
  completed,
  current,
  next,
  model,
  footer,
  selected,
  onSelect,
  onClose,
  children,
  mode = "live",
  currentLabel = "正在做",
  completedLabel = "刚完成",
  showCompletedDate = false,
}: {
  name: string;
  completed?: ActionEvidence;
  current: ActionState;
  next: ActionState;
  model?: ReactNode;
  footer?: ReactNode;
  selected?: ActionEvidence | null;
  onSelect?: (item: ActionEvidence) => void;
  onClose?: () => void;
  children?: ReactNode;
  mode?: "live" | "review";
  currentLabel?: string;
  completedLabel?: string;
  showCompletedDate?: boolean;
}) {
  useEffect(() => {
    if (selected) setWorkspacePreferences({ layout: "monitor" });
  }, [selected]);
  return (
    <aside className="action-rail" aria-label="Agent 行动与证据">
      <header className="action-agent">
        <span className="agent-monogram">{name.slice(0, 2) || "AG"}</span>
        <div>
          <strong>{name}</strong>
          <small>实际动作 · 已保存证据</small>
        </div>
      </header>
      {selected ? (
        <EvidencePanel
          key={selected.id}
          item={selected}
          onClose={() => onClose?.()}
        />
      ) : (
        <div className="action-rail-body">
          <section className={`action-state current ${current.tone ?? ""}`}>
            <span>
              <span
                className={
                  mode === "review" || currentLabel === "当前状态"
                    ? "status-dot"
                    : "pulse-dot"
                }
              />
              {mode === "review" ? "记录校验" : currentLabel}
            </span>
            <h3>{current.title}</h3>
            <p>{current.detail}</p>
          </section>
          <section className="action-state">
            <span>
              <Clock3 size={14} />
              {mode === "review" ? "复盘定位" : "下一步"}
            </span>
            <h3>{next.title}</h3>
            <p>{next.detail}</p>
          </section>
          <section className="action-state last-action">
            <span>
              <CheckCircle2 size={14} />
              {mode === "review" ? "策略依据" : completedLabel}
            </span>
            <h3>{completed?.title || "尚无已确认动作"}</h3>
            {showCompletedDate && completed && (
              <small>记录日期：{completed.time || "未记录"}</small>
            )}
            <p>
              {completed?.detail.slice(0, 180) ||
                "等待工具返回或策略说明被保存。"}
            </p>
            {completed && onSelect && (
              <button
                className="text-action"
                onClick={() => onSelect(completed)}
              >
                查看依据 →
              </button>
            )}
          </section>
          {model && (
            <details className="action-model">
              <summary>模型、强度与预算</summary>
              {model}
            </details>
          )}
          {children}
        </div>
      )}
      <footer>{footer || "动作、订单与成交分别记录"}</footer>
    </aside>
  );
}
export function Workspace({
  children,
  rail,
  label = "研究工作区",
  defaultFocus = false,
}: {
  children: ReactNode;
  rail: ReactNode;
  label?: string;
  defaultFocus?: boolean;
}) {
  const preferences = useWorkspacePreferences();
  const [localLayout, setLocalLayout] = useState<"focus" | "monitor">("focus");
  const layout = defaultFocus ? localLayout : preferences.layout;
  return (
    <section className={`research-workspace ${layout}`} aria-label={label}>
      <div className="workspace-layout-control">
        <button
          className="button compact"
          aria-pressed={layout === "focus"}
          onClick={() => {
            const next = layout === "focus" ? "monitor" : "focus";
            if (defaultFocus) setLocalLayout(next);
            else setWorkspacePreferences({ layout: next });
          }}
        >
          {layout === "focus" ? (
            <PanelRightOpen size={14} />
          ) : (
            <Focus size={14} />
          )}{" "}
          {layout === "focus"
            ? defaultFocus
              ? "显示复盘依据"
              : "显示行动栏"
            : "专注图表"}
        </button>
      </div>
      <div className="workspace-main">{children}</div>
      {rail}
    </section>
  );
}
