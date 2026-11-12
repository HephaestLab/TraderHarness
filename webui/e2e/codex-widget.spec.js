import { expect, test } from "@playwright/test";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";

const dist = resolve(process.cwd(), "../traderharness/codex/ui/dist");
const widgetHtml = `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><style>${readFileSync(resolve(dist, "style.css"), "utf8")}</style></head><body data-traderharness-codex-ui="v1"><div id="root"></div><script>${readFileSync(resolve(dist, "widget.js"), "utf8").replaceAll("</script", "<\\/script")}</script></body></html>`;

function snapshot(detail = "summary") {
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
    runs: [{
      run_id: "run_e2e",
      status: "complete",
      created_at: "2026-08-26T08:00:00Z",
      agents: ["dragon", "rotation"],
      current_turns: {},
      action_count: 45,
      result_file: "20260826_160000_result.json",
    }],
    selected_run: {
      run_id: "run_e2e",
      status: "complete",
      created_at: "2026-08-26T08:00:00Z",
      agents: ["dragon", "rotation"],
      current_turns: {},
      action_count: 45,
      result_file: "20260826_160000_result.json",
    },
    results: [{
      file: "20260826_160000_result.json",
      status: "done",
      start_date: "2026-03-02",
      end_date: "2026-08-03",
      trading_days: 106,
      agent_count: 2,
      best_return: 12.4,
    }],
    selected_result: {
      file: "20260826_160000_result.json",
      detail,
      status: "done",
      start_date: "2026-03-02",
      end_date: "2026-08-03",
      trading_days: 106,
      config: { decision_provider: "codex_host", mask_dates: true, mask_entities: true },
      codex: { run_id: "run_e2e", decision_provider: "codex_host", action_count: 45, replay_verified: true },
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
          reasoning_coverage: {},
          tool_usage: [{ name: "execute_code", count: 14 }, { name: "get_news", count: 9 }],
          security_performance: [],
          ...(detail === "trajectory" ? {
            decisions: [{ date: "D18", phase: "open_2", content: "龙头逻辑、主营契合与市场容量同时成立。" }],
            tools: [{ date: "D18", name: "execute_code", args: { code: "score = volume_ratio * trend_strength\nprint(score)" }, result: { success: true, stdout: "2.71" } }],
          } : {}),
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
          ...(detail === "trajectory" ? { decisions: [], tools: [] } : {}),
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
      base_url: "http://127.0.0.1:8766",
      url: "http://127.0.0.1:8766/results?file=20260826_160000_result.json",
      result_url: "http://127.0.0.1:8766/results?file=20260826_160000_result.json",
      site_tools: ["lookup_traderharness_context"],
    },
    refresh_after_ms: 15_000,
  };
}

async function mountInHost(page) {
  const summary = snapshot("summary");
  const trajectory = snapshot("trajectory");
  await page.setContent("<style>html,body{margin:0}iframe{width:100%;height:900px;border:0}</style><iframe title='TraderHarness MCP App'></iframe>");
  await page.evaluate(({ summaryState, trajectoryState }) => {
    window.hostCalls = [];
    window.addEventListener("message", (event) => {
      const message = event.data;
      if (!message || message.jsonrpc !== "2.0" || typeof message.id !== "number") return;
      window.hostCalls.push({ method: message.method, params: message.params });
      const result = message.method === "tools/call"
        ? { structuredContent: message.params?.arguments?.result_detail === "trajectory" ? trajectoryState : summaryState }
        : {};
      event.source?.postMessage({ jsonrpc: "2.0", id: message.id, result }, "*");
    });
  }, { summaryState: summary, trajectoryState: trajectory });
  await page.locator("iframe").evaluate((element, html) => element.setAttribute("srcdoc", html), widgetHtml);
  const frame = page.frameLocator("iframe");
  await expect(frame.getByText("正在连接 TraderHarness")).toBeVisible();
  await page.evaluate((state) => {
    document.querySelector("iframe")?.contentWindow?.postMessage({
      jsonrpc: "2.0",
      method: "ui/notifications/tool-result",
      params: { structuredContent: state },
    }, "*");
  }, summary);
  return frame;
}

test("Codex host renders a compact control card linked to the full WebUI", async ({ page }) => {
  const frame = await mountInHost(page);

  await expect(frame.getByRole("heading", { name: "完整研究台在 Codex 浏览器中运行" })).toBeVisible();
  await expect(frame.getByRole("link", { name: /打开完整工作台/ })).toHaveAttribute(
    "href",
    "http://127.0.0.1:8766/results?file=20260826_160000_result.json",
  );
  await expect(frame.getByText("run_e2e")).toBeVisible();
  await expect(frame.getByText("+12.40%")).toBeVisible();

  await frame.getByRole("button", { name: "刷新控制卡片" }).click();

  const calls = await page.evaluate(() => window.hostCalls);
  expect(calls.some((call) => call.method === "tools/call" && call.params?.name === "get_workspace_state")).toBeTruthy();
});

test("embedded workbench stays usable at a narrow Codex card width", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const frame = await mountInHost(page);

  await expect(frame.getByRole("heading", { name: "完整研究台在 Codex 浏览器中运行" })).toBeVisible();
  const overflow = await frame.locator("html").evaluate((element) => element.scrollWidth - element.clientWidth);
  expect(overflow).toBeLessThanOrEqual(1);
  await expect(frame.getByRole("link", { name: /打开完整工作台/ })).toBeVisible();
});
