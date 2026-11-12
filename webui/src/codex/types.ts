export type WorkspaceView = "overview" | "run" | "results" | "trajectory" | "audit";

export interface MetricSet {
  total_return_pct?: number;
  annual_return_pct?: number;
  sharpe_ratio?: number;
  max_drawdown_pct?: number;
  win_rate?: number;
  total_trades?: number;
  final_value?: number;
}

export interface DailyPoint {
  date: string;
  equity: number;
  daily_return_pct?: number;
  drawdown_pct?: number;
}

export interface WorkspaceAgentResult {
  metrics: MetricSet;
  behavior: Record<string, unknown>;
  vs_benchmark: Record<string, unknown>;
  daily: DailyPoint[];
  trades: Array<Record<string, unknown>>;
  conditional_orders: Array<Record<string, unknown>>;
  reasoning_coverage: Record<string, number>;
  tool_usage: Array<{ name: string; count: number }>;
  security_performance: Array<Record<string, unknown>>;
  days?: Array<Record<string, unknown>>;
  decisions?: Array<Record<string, unknown>>;
  tools?: Array<Record<string, unknown>>;
}

export interface SelectedResult {
  file: string;
  detail: "summary" | "trajectory";
  status: string;
  start_date?: string;
  end_date?: string;
  trading_days: number;
  config: Record<string, unknown>;
  codex?: {
    run_id?: string;
    decision_provider?: string;
    action_count?: number;
    replay_verified?: boolean;
  } | null;
  benchmark: { name?: string; daily?: DailyPoint[] };
  agents: Record<string, WorkspaceAgentResult>;
  comparison?: {
    best_agent_id?: string;
    agents?: Array<Record<string, unknown>>;
  } | null;
}

export interface RunState {
  run_id: string;
  status: string;
  created_at: string;
  agents: string[];
  current_turns: Record<string, Record<string, unknown>>;
  action_count: number;
  error?: string | null;
  result_file?: string | null;
  waiting_reason?: string | null;
}

export interface ResultCatalogRow {
  file: string;
  status: string;
  start_date?: string;
  end_date?: string;
  trading_days: number;
  agent_count: number;
  metrics?: MetricSet;
  best_return?: number;
}

export interface WorkspaceSnapshot {
  success: boolean;
  schema_version: number;
  generated_at: string;
  initial_view?: string;
  runtime: {
    traderharness_version: string;
    llm_api_key_required: boolean;
    dataset: {
      daily_ready: boolean;
      intraday_ready: boolean;
    };
    agents: Array<{ id: string; name: string; description?: string }>;
    capabilities: Record<string, unknown>;
  };
  runs: RunState[];
  selected_run: RunState | null;
  results: ResultCatalogRow[];
  selected_result: SelectedResult | null;
  audit: {
    passed?: boolean;
    finding_count?: number;
    findings?: Array<Record<string, unknown>>;
    replay_verification?: { passed?: boolean } | null;
    artifacts?: Record<string, unknown>;
  } | null;
  workspace?: {
    success: boolean;
    ready: boolean;
    started: boolean;
    surface: string;
    base_url: string;
    url: string;
    run_url?: string | null;
    result_url?: string | null;
    site_tools?: string[];
    error?: string;
    error_code?: string;
  };
  refresh_after_ms: number;
  error?: string;
  error_code?: string;
}

export interface OpenAIHostBridge {
  toolOutput?: WorkspaceSnapshot;
  callTool?: (name: string, arguments_: Record<string, unknown>) => Promise<unknown>;
  sendFollowUpMessage?: (input: { prompt: string; scrollToBottom?: boolean }) => Promise<void>;
  requestDisplayMode?: (input: { mode: "inline" | "fullscreen" | "pip" }) => Promise<unknown>;
  notifyIntrinsicHeight?: (height: number) => void;
  widgetState?: Record<string, unknown>;
  setWidgetState?: (state: Record<string, unknown>) => void;
  theme?: "light" | "dark";
  displayMode?: string;
}

declare global {
  interface Window {
    openai?: OpenAIHostBridge;
  }
}
