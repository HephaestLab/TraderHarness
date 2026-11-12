import { eventTypeLabel, phaseLabel, toolLabel, windowLabel } from "./locale";
import type { ContinuousPaperAccount, ExecutorJob, LiveEvent } from "./types";
import type { ActionEvidence, ActionState } from "./components/Workspace";
import { describeTool } from './toolDisclosure';
export const objectValue = (v: unknown): Record<string, unknown> =>
  v && typeof v === "object" && !Array.isArray(v)
    ? (v as Record<string, unknown>)
    : {};
const text = (v: unknown) => (typeof v === "string" ? v : "");
function resultObject(value: unknown) {
  if (typeof value === "string") {
    try {
      return objectValue(JSON.parse(value));
    } catch {
      return {};
    }
  }
  return objectValue(value);
}
export function hasConfirmedReturn(row: Record<string, unknown>): boolean {
  const payload = Object.keys(objectValue(row.data)).length
    ? objectValue(row.data)
    : row;
  return (
    !["tool_call", "tool_result"].includes(String(row.type)) ||
    payload.result !== undefined
  );
}
export function projectEvidence(
  id: string,
  row: Record<string, unknown>,
  identifiers: Record<string, unknown> = {},
): ActionEvidence {
  const data = objectValue(row.data);
  const payload = Object.keys(data).length ? data : row;
  const output = objectValue(payload.output);
  const result = resultObject(payload.result);
  const kind = String(row.type ?? row.event ?? "record");
  const tool = text(payload.name ?? payload.tool ?? row.name);
  const error = text(result.error ?? payload.error);
  let title = eventTypeLabel(kind);
  let detail = text(
    output.content ??
      payload.content ??
      payload.summary ??
      payload.reasoning ??
      payload.decision_summary ??
      row.summary ??
      row.content,
  );
  if (
    kind === "llm_response" ||
    kind === "sanitized_decision" ||
    kind === "assistant"
  )
    title = "策略说明已保存";
  if (kind === "llm_exchange") title = "模型交互记录";
  if (kind === "tool_call" || kind === "tool_result") {
    title = `${toolLabel(tool)} · ${error ? "返回失败" : payload.result === undefined ? "返回未记录" : "已返回"}`;
    detail =
      error ||
      text(result.content ?? result.summary ?? result.message) ||
      (payload.result !== undefined
        ? "工具返回已保存，展开查看查询条件与返回内容。"
        : "此记录未保存工具返回内容。");
  }
  if (kind === "order_placed") {
    title = "委托已提交";
    detail = detail || "查看环境回执核实状态；提交委托不代表成交。";
  }
  if (kind === "trade" || kind === "order_filled") title = "成交已确认";
  if (kind === "phase_start" || kind === "phase_change") {
    title = `进入${phaseLabel(String(payload.phase ?? ""))}`;
    detail = "环境已推进到此决策阶段。";
  }
  if (kind === "morning_brief") title = "市场晨报已准备";
  if (kind === "day_end" || kind === "finish_day") title = "交易日结算已保存";
  if (kind === "memory") title = "策略记忆已保存";
  const disclosure = (kind==='tool_call' || kind==='tool_result')
    ? describeTool(tool, objectValue(payload.args ?? payload.arguments), payload.displayed_content ?? payload.result) : undefined;
  return {
    id,
    title,
    detail: detail || "展开核对已保存记录。",
    time: String(
      row.date ?? payload.date ?? row.trade_date ?? row.submitted_at ?? "",
    ),
    kind,
    raw: row,
    identifiers,
    ...(disclosure ?? {}),
  };
}
export function liveEvidence(
  event: LiveEvent,
  runId?: string,
): ActionEvidence | null {
  if (
    event.data.discarded ||
    event.data.codex_action_type === "response_accepted"
  )
    return null;
  if (
    ![
      "tool_call",
      "llm_response",
      "order_placed",
      "order_filled",
      "trade",
      "day_end",
      "error",
      "run_error",
    ].includes(event.type)
  )
    return null;
  return projectEvidence(
    `live-${runId}-${event.sequence}`,
    event as unknown as Record<string, unknown>,
    { run_id: runId, sequence: event.sequence, agent_id: event.data.agent_id },
  );
}
export function paperActionState(account: ContinuousPaperAccount, job?: Pick<ExecutorJob, 'status' | 'error'>): {
  current: ActionState;
  next: ActionState;
} {
  const clock = account.clock;
  const manual = {
    title: "未排程",
    detail:
      "启动或恢复同一账户后，按有效交易窗口继续。暂停期间不执行交易或条件单。",
  };
  if (job?.status === 'blocked' && account.desired === 'paused')
    return {
      current: {
        title: '账户因执行故障暂停',
        detail: /Permission denied|拒绝访问|WinError (5|32|33)/i.test(job.error || '')
          ? '上次文件访问失败导致后台自动暂停；资金与已确认记录已保留。修复后需恢复同一账户。'
          : job.error || '后台执行中断，请展开下方“后台执行、恢复与模型确认”查看原因。',
        tone: 'warning',
      },
      next: manual,
    };
  if (account.error || account.status === "failed")
    return {
      current: {
        title: "运行需要处理",
        detail: account.error || "执行中断，请检查后台记录。",
        tone: "warning",
      },
      next: manual,
    };
  if (account.desired === "paused")
    return {
      current: {
        title: account.process_active ? "正在安全暂停" : "账户已暂停",
        detail: "已保存的持仓、现金与策略记忆会保留。",
      },
      next: manual,
    };
  if (account.recovery_required)
    return {
      current: {
        title: "等待恢复执行",
        detail: "账户保留运行意图，但执行进程尚未恢复。",
        tone: "warning",
      },
      next: manual,
    };
  if (clock?.state === 'preparing_data')
    return {
      current: {
        title: '正在准备研究数据',
        detail: clock.message || `正在检查并补齐${clock.as_of ? `截至 ${clock.as_of} 的` : '上一已收盘交易日的'}日线与基准。`,
      },
      next: {
        title: '数据检查通过后进入策略研究',
        detail: '后台完成补齐后继续同一账户；不会使用缺失行情进入策略研究或撮合。',
      },
    };
  const title =
    clock?.state === "quotes_delayed"
      ? "等待完整行情"
      : account.executor_status === "waiting_for_decision"
        ? "等待 Codex 返回决策"
        : clock?.state === "waiting_next_day" || account.status === "waiting"
          ? "等待下一交易窗口"
          : clock?.state === "starting"
            ? "正在准备市场数据"
            : "账户执行中";
  const detail =
    clock?.state === "quotes_delayed"
      ? "报价不完整时不会用缺失行情撮合。"
      : account.executor_status === "waiting_for_decision"
        ? "已发出决策请求，尚未收到可确认的回复。"
        : clock?.state === 'waiting_next_day'
          ? '当前没有开放的决策窗口，后台等待下一交易日。'
          : clock?.message || "以调度状态与已保存工具结果为准。";
  const nextTime = clock?.next_start ?? clock?.cutoff;
  return {
    current: {
      title,
      detail,
      tone: clock?.state === "quotes_delayed" ? "warning" : "normal",
    },
    next: nextTime
      ? {
          title: `已排程 · ${new Date(nextTime).toLocaleString("zh-CN", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" })}`,
          detail: clock?.next_start
            ? "下一交易日启动。策略的下一笔买卖尚未声明，满足条件后才可能提交。"
            : `${clock?.phase?.includes("_") && clock.phase !== "pre_market" ? windowLabel(clock.phase) : phaseLabel(clock?.phase ?? "")} · 到达窗口后检查可用数据与决策。`,
        }
      : {
          title: "等待调度确认",
          detail: "尚未收到下一窗口时间；没有已声明的下一笔交易计划。",
        },
  };
}
