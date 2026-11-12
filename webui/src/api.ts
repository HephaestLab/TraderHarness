import type {
  AgentCard,
  StrategyChange,
  LLMConfig,
  LLMTestResult,
  MaskingShowcase,
  PaperSession,
  ContinuousPaperAccount,
  ResultAnalysis,
  ResultDocument,
  ResultSummary,
  RunState,
  RuntimeStatus,
  ToolCatalogEntry,
} from "./types";

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, {
    headers: {
      "Content-Type": "application/json",
      ...init?.headers,
    },
    ...init,
  });
  if (!response.ok) {
    const body = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(body.detail || `请求失败（${response.status}）`);
  }
  if (response.status === 204) return undefined as T;
  return response.json() as Promise<T>;
}

export const api = {
  dataInventory: () => request<import('./dataTypes').DataInventory>('/api/data/inventory'),
  dataCheck: (payload:import('./dataTypes').DataRange) => request<import('./dataTypes').DataCheck>('/api/data/check',{method:'POST',body:JSON.stringify(payload)}),
  dataPlan: (payload:import('./dataTypes').DataRange) => request<import('./dataTypes').DataPlan>('/api/data/plan',{method:'POST',body:JSON.stringify(payload)}),
  dataLatestPlan: (payload:{datasets?:string[];codes?:string[]}) => request<import('./dataTypes').DataPlan>('/api/data/latest-plan',{method:'POST',body:JSON.stringify(payload)}),
  dataJobs: () => request<import('./dataTypes').DataJob[]>('/api/data/jobs'),
  createDataJob: (payload:import('./dataTypes').DataRange & {request_id:string;ranges?:import('./dataTypes').DataRanges}) => request<import('./dataTypes').DataJob>('/api/data/jobs',{method:'POST',body:JSON.stringify(payload)}),
  controlDataJob: (id:string,action:'cancel'|'retry') => request<import('./dataTypes').DataJob>(`/api/data/jobs/${encodeURIComponent(id)}/${action}`,{method:'POST'}),
  businessCoverage: (asOf?: string) => request<import('./types').BusinessCoverageState>(`/api/data/business-coverage${asOf ? `?as_of=${encodeURIComponent(asOf)}` : ''}`),
  checkBacktestData: (payload: { agent_ids: string[]; start_date: string; end_date: string }) => request<import('./types').BacktestDataCheck>('/api/data/preflight', { method: 'POST', body: JSON.stringify(payload) }),
  executionModels: (refresh = false) => request<import("./types").ExecutionCatalog>(`/api/executor/models?refresh=${refresh}`),
  executorState: () => request<import("./types").ExecutorState>("/api/executor/status"),
  controlExecutor: (id: string, action: "pause" | "resume" | "cancel") => request<import("./types").ExecutorJob>(`/api/executor/jobs/${encodeURIComponent(id)}/${action}`, { method: "POST" }),
  executorPower: (action: "start" | "stop") => request(`/api/executor/${action}`, { method: "POST" }),
  executorStartup: (enabled: boolean) => request("/api/executor/startup", { method: "PUT", body: JSON.stringify({ enabled }) }),
  executorNotifications: (enabled: boolean) => request("/api/executor/notifications/settings", { method: "PUT", body: JSON.stringify({ enabled }) }),
  testExecutorNotification: () => request<{ delivery: { detail: string } }>("/api/executor/notifications/test", { method: "POST" }),
  readExecutorNotice: (id: string) => request(`/api/executor/notifications/${encodeURIComponent(id)}/read`, { method: "POST" }),
  startBackgroundRun: (payload: { agent_ids: string[]; models: Record<string, import("./types").ModelSelection>; start_date: string; end_date: string; initial_cash: number; max_decision_calls: number; max_trading_days: number; request_id: string }) => request<{ id: string; executor: import("./types").ExecutorJob }>("/api/executor/backtests", { method: "POST", body: JSON.stringify(payload) }),
  status: () => request<RuntimeStatus>("/api/status"),
  maskingShowcase: () => request<MaskingShowcase>("/api/showcase/masking-ab"),
  tools: () => request<ToolCatalogEntry[]>("/api/tools"),
  agents: () => request<AgentCard[]>("/api/agents"),
  paperAccounts: () => request<ContinuousPaperAccount[]>("/api/paper/accounts"),
  paperAnalysis: (id:string, date='', offset=0, revision?:number) => request<import('./types').PaperAnalysis>(`/api/paper/accounts/${encodeURIComponent(id)}/analysis?date=${encodeURIComponent(date)}&offset=${offset}${revision===undefined?'':`&revision=${revision}`}`),
  paperReview: (id: string, section: import("./types").PaperReviewSection, offset = 0, revision?: number) =>
    request<import("./types").PaperReviewPage>(`/api/paper/accounts/${encodeURIComponent(id)}/review?${new URLSearchParams({ section, offset: String(offset), limit: "20", ...(revision === undefined ? {} : { revision: String(revision) }) })}`),
  createPaperAccount: (payload: { name: string; agent_id: string; initial_cash: number; max_attention_codes: number; decision_provider?: "codex" | "api"; max_decision_calls_per_day?: number; execution_mode?: "manual" | "background"; codex_model?: string; codex_reasoning_effort?: string }) =>
    request<ContinuousPaperAccount>("/api/paper/accounts", { method: "POST", body: JSON.stringify(payload) }),
  controlPaperAccount: (id: string, action: "pause" | "resume") =>
    request<ContinuousPaperAccount>(`/api/paper/accounts/${encodeURIComponent(id)}/${action}`, { method: "POST" }),
  createAgentVersion: (card: AgentCard, parentId: string, hypothesis: string) =>
    request<{ success: boolean; card: AgentCard; changes: StrategyChange[] }>("/api/strategies/versions", {
      method: "POST", body: JSON.stringify({ card_data: card, parent_id: parentId, hypothesis }),
    }),
  compareAgentVersions: (leftId: string, rightId: string) =>
    request<{ changes: StrategyChange[] }>(`/api/strategies/compare?${new URLSearchParams({ left_id: leftId, right_id: rightId })}`),
  createAgent: (card: AgentCard) =>
    request<AgentCard>("/api/agents", {
      method: "POST",
      body: JSON.stringify(card),
    }),
  updateAgent: (card: AgentCard) =>
    request<AgentCard>(`/api/agents/${encodeURIComponent(card.id)}`, {
      method: "PUT",
      body: JSON.stringify(card),
    }),
  deleteAgent: (id: string) =>
    request<void>(`/api/agents/${encodeURIComponent(id)}`, { method: "DELETE" }),
  results: () => request<ResultSummary[]>("/api/results"),
  result: (file: string) =>
    request<ResultDocument>(`/api/results/${encodeURIComponent(file)}`),
  resultAnalysis: (
    file: string,
    revealEntities = false,
    detail: "summary" | "full" = "summary",
  ) => {
    const params = new URLSearchParams({ detail });
    if (revealEntities) params.set("reveal_entities", "true");
    return request<ResultAnalysis>(
      `/api/results/${encodeURIComponent(file)}/analysis?${params.toString()}`,
    );
  },
  deleteResult: (file: string) =>
    request<void>(`/api/results/${encodeURIComponent(file)}`, { method: "DELETE" }),
  startRun: (payload: {
    agents: string[];
    start_date: string;
    end_date: string;
    initial_cash: number;
    mask_dates: boolean;
    mask_entities: boolean;
    entity_mask_seed: number;
  }) =>
    request<RunState>("/api/runs", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  startDemo: () => request<RunState>("/api/demo", { method: "POST" }),
  runs: () => request<RunState[]>("/api/runs"),
  run: (id: string) => request<RunState>(`/api/runs/${encodeURIComponent(id)}`),
  runActivity: (id: string, agent: string, before?: number) => request<{items: Array<Record<string, unknown> & {sequence:number;type:string}>;next_before:number|null}>(`/api/runs/${encodeURIComponent(id)}/activity?${new URLSearchParams({agent_id:agent,...(before == null ? {} : {before:String(before)})})}`),
  cancelRun: (id: string) =>
    request<RunState>(`/api/runs/${encodeURIComponent(id)}`, { method: "DELETE" }),
  startPaper: (payload: {
    agent_ids: string[];
    session_date: string;
    initial_cash: number;
    mode: "live" | "accelerated";
    poll_seconds?: number;
    max_attention_codes?: number;
  }) =>
    request<PaperSession>("/api/paper/sessions", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  paperSessions: () => request<PaperSession[]>("/api/paper/sessions"),
  paperSession: (id: string) =>
    request<PaperSession>(`/api/paper/sessions/${encodeURIComponent(id)}`),
  cancelPaper: (id: string) =>
    request<{ id: string; status: string }>(`/api/paper/sessions/${encodeURIComponent(id)}`, {
      method: "DELETE",
    }),
  getLLMConfig: () => request<LLMConfig>("/api/config/llm"),
  saveLLMConfig: (payload: { api_key?: string; base_url?: string; clear?: boolean }) =>
    request<LLMConfig>("/api/config/llm", {
      method: "PUT",
      body: JSON.stringify(payload),
    }),
  testLLMConfig: (payload: { api_key?: string; base_url?: string; model?: string }) =>
    request<LLMTestResult>("/api/config/llm/test", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
};

export function eventSocketUrl(runId: string): string {
  const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
  return `${protocol}//${window.location.host}/api/runs/${encodeURIComponent(runId)}/events`;
}

export function paperEventSocketUrl(sessionId: string): string {
  const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
  return `${protocol}//${window.location.host}/api/paper/sessions/${encodeURIComponent(sessionId)}/events`;
}
