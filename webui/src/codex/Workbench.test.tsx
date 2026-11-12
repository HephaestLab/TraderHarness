import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { CodexWorkbench } from "./Workbench";
import type { WorkspaceSnapshot } from "./types";

function snapshot(): WorkspaceSnapshot {
  return {
    success: true,
    schema_version: 1,
    generated_at: "2026-08-26T08:00:00Z",
    initial_view: "overview",
    runtime: {
      traderharness_version: "1.1.0",
      llm_api_key_required: false,
      dataset: { daily_ready: true, intraday_ready: true },
      agents: [
        { id: "dragon", name: "龙头行为 Agent" },
        { id: "rotation", name: "高低切 Agent" },
      ],
      capabilities: { mcp_ui: true },
    },
    runs: [
      {
        run_id: "run_demo",
        status: "complete",
        created_at: "2026-08-26T08:00:00Z",
        agents: ["dragon", "rotation"],
        current_turns: {},
        action_count: 36,
        result_file: "20260826_160000_result.json",
      },
    ],
    selected_run: {
      run_id: "run_demo",
      status: "complete",
      created_at: "2026-08-26T08:00:00Z",
      agents: ["dragon", "rotation"],
      current_turns: {},
      action_count: 36,
      result_file: "20260826_160000_result.json",
    },
    results: [
      {
        file: "20260826_160000_result.json",
        status: "done",
        start_date: "2026-03-02",
        end_date: "2026-08-03",
        trading_days: 106,
        agent_count: 2,
        best_return: 12.4,
      },
    ],
    selected_result: {
      file: "20260826_160000_result.json",
      detail: "trajectory",
      status: "done",
      start_date: "2026-03-02",
      end_date: "2026-08-03",
      trading_days: 106,
      config: { decision_provider: "codex_host", mask_dates: true, mask_entities: true },
      codex: { run_id: "run_demo", decision_provider: "codex_host", action_count: 36, replay_verified: true },
      benchmark: { name: "沪深 300" },
      agents: {
        dragon: {
          metrics: { total_return_pct: 12.4, sharpe_ratio: 1.52, max_drawdown_pct: -4.3, win_rate: 61, total_trades: 8, final_value: 1_124_000 },
          behavior: {},
          vs_benchmark: {},
          daily: [
            { date: "2026-03-02", equity: 1_000_000 },
            { date: "2026-08-03", equity: 1_124_000 },
          ],
          trades: [{ trade_date: "D18", stock_code: "公司-031", side: "buy", quantity: 10_000, price: 12.35, pnl: 8_500 }],
          conditional_orders: [],
          reasoning_coverage: { responses: 10, with_reasoning: 10 },
          tool_usage: [{ name: "execute_code", count: 14 }, { name: "get_news", count: 9 }],
          security_performance: [],
          decisions: [{ date: "D18", phase: "open_2", content: "板块逻辑与主营业务契合，容量允许试仓。" }],
          tools: [{ date: "D18", name: "execute_code", args: { code: "score = volume_ratio * trend_strength\nprint(score)" }, result: { success: true, stdout: "2.71" } }],
        },
        rotation: {
          metrics: { total_return_pct: 4.2, sharpe_ratio: 0.61, max_drawdown_pct: -6.1, win_rate: 48, total_trades: 5, final_value: 1_042_000 },
          behavior: {},
          vs_benchmark: {},
          daily: [
            { date: "2026-03-02", equity: 1_000_000 },
            { date: "2026-08-03", equity: 1_042_000 },
          ],
          trades: [],
          conditional_orders: [],
          reasoning_coverage: {},
          tool_usage: [],
          security_performance: [],
          decisions: [],
          tools: [],
        },
      },
      comparison: { best_agent_id: "dragon" },
    },
    audit: { passed: true, finding_count: 0, findings: [], artifacts: { actions: "actions.jsonl" } },
    workspace: {
      success: true,
      ready: true,
      started: true,
      surface: "codex_builtin_browser",
      base_url: "http://127.0.0.1:8000",
      url: "http://127.0.0.1:8000/results?file=20260826_160000_result.json",
      result_url: "http://127.0.0.1:8000/results?file=20260826_160000_result.json",
      site_tools: ["lookup_traderharness_context"],
    },
    refresh_after_ms: 15_000,
  };
}

describe("CodexWorkbench", () => {
  it("renders a lightweight control card with a full WebUI Browser entry", () => {
    render(<CodexWorkbench initialSnapshot={snapshot()} />);

    expect(screen.getByRole("heading", { name: "完整研究台在 Codex 浏览器中运行" })).toBeVisible();
    expect(screen.getByRole("link", { name: /打开完整工作台/ })).toHaveAttribute(
      "href",
      "http://127.0.0.1:8000/results?file=20260826_160000_result.json",
    );
    expect(screen.getByText("run_demo")).toBeVisible();
    expect(screen.getByText("无需额外 LLM Key")).toBeVisible();
    expect(screen.getByText("+12.40%")).toBeVisible();
  });

  it("sends the selected run back to the conversation for analysis", () => {
    const sendFollowUpMessage = vi.fn<(input: { prompt: string; scrollToBottom?: boolean }) => Promise<void>>(
      async () => undefined,
    );
    window.openai = { sendFollowUpMessage };
    render(<CodexWorkbench initialSnapshot={snapshot()} />);

    fireEvent.click(screen.getByRole("button", { name: /让 Codex 分析/ }));
    expect(sendFollowUpMessage).toHaveBeenCalledTimes(1);
    expect(sendFollowUpMessage.mock.calls[0][0].prompt).toContain("20260826_160000_result.json");
  });
});
