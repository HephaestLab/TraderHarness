import { render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, expect, it, vi } from "vitest";
import { api } from "../api";
import { Dashboard } from "./Dashboard";

vi.mock("../api", () => ({ api: { status: vi.fn(), agents: vi.fn(), results: vi.fn(), executionModels: vi.fn(), checkBacktestData: vi.fn(), paperAccounts: vi.fn(), runs: vi.fn() } }));
vi.mock("../components/RunForm", () => ({ RunForm: () => <div>Provider API form</div> }));

beforeEach(() => {
  vi.mocked(api.paperAccounts).mockResolvedValue([]);
  vi.mocked(api.runs).mockResolvedValue([]);
  vi.mocked(api.checkBacktestData).mockResolvedValue({ ready: true, checks: [], scope: '测试', start_date: '', end_date: '', trading_days: 1, history_sessions: 120 });
  vi.mocked(api.agents).mockResolvedValue([{ id: "trend-breakout" }] as Awaited<ReturnType<typeof api.agents>>);
  vi.mocked(api.results).mockResolvedValue([]);
  vi.mocked(api.executionModels).mockResolvedValue({ available: true, models: [{ id: "gpt-5.6-sol", name: "GPT-5.6-Sol", efforts: ["low"], default_effort: "low" }] });
});

it("offers a real background run with the connected Codex model", async () => {
  vi.mocked(api.status).mockResolvedValue({
    dataset: { daily: true, five_minute: true }, providers: { deepseek_configured: false, llm_source: "none", codex_host_available: true },
    security: { scope: "local-only", public_exposure_supported: false },
  });
  render(<MemoryRouter><Dashboard setup /></MemoryRouter>);
  expect(await screen.findByRole("heading", {name:"新建回测"})).toBeInTheDocument();
  await waitFor(() => expect(screen.getByLabelText("策略 1 执行模型")).toHaveValue("gpt-5.6-sol"));
  await waitFor(() => expect(screen.getByRole("button", { name: "开始后台回测" })).toBeEnabled());
  expect(screen.queryByText("仅可回放")).not.toBeInTheDocument();
  expect(screen.queryByText("Provider API form")).not.toBeInTheDocument();
});

it("preserves the standalone API workflow", async () => {
  vi.mocked(api.status).mockResolvedValue({
    dataset: {}, providers: { deepseek_configured: true, llm_source: "env" },
    security: { scope: "local-only", public_exposure_supported: false },
  });
  render(<MemoryRouter><Dashboard setup /></MemoryRouter>);
  expect(await screen.findByText("Provider API form")).toBeInTheDocument();
});

it("labels the no-key demo as a fixed-rule recording rather than model execution", async () => {
  vi.mocked(api.status).mockResolvedValue({
    dataset: { daily: true, five_minute: true }, providers: { deepseek_configured: false, llm_source: "none" },
    security: { scope: "local-only", public_exposure_supported: false },
  });
  render(<MemoryRouter><Dashboard /></MemoryRouter>);
  expect(await screen.findByText(/固定规则在真实历史行情上的录制，不调用模型/)).toBeInTheDocument();
});
