import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, expect, it, vi } from "vitest";
import { api } from "../api";
import type { ContinuousPaperAccount as PaperAccount, AgentCard } from "../types";
import { PaperAccounts } from "./PaperAccounts";

vi.mock("../api", () => ({ api: { agents: vi.fn(), paperAccounts: vi.fn(), createPaperAccount: vi.fn(), controlPaperAccount: vi.fn(), executionModels: vi.fn(), paperReview: vi.fn(),paperAnalysis:vi.fn() } }));
const mocked = vi.mocked(api);
const account = { id: "a", name: "我的账户", agent_id: "price-v001", agent_name: "量价策略", initial_cash: 1000000, cash: 850000, status: "paused", desired: "paused", process_active: false, positions: {}, trades: [], conditional_orders: {}, equity_curve: [] } as unknown as PaperAccount;
beforeEach(() => {
  vi.clearAllMocks();
  mocked.paperReview.mockResolvedValue({account_id:"a",revision:0,section:"decisions",offset:0,total:0,next_offset:null,items:[]});
  mocked.paperAnalysis.mockResolvedValue({account_id:'a',revision:0,date:'',dates:[],summary:'',items:[],offset:0,total:0,next_offset:null,data_sources:[],data_scope:''});
  mocked.agents.mockResolvedValue([{ id: "price-v001", name: "量价策略", max_positions: 4 } as AgentCard]);
  mocked.paperAccounts.mockResolvedValue([account]);
  mocked.executionModels.mockResolvedValue({ available: true, models: [{ id: "gpt-5.6-sol", name: "GPT-5.6-Sol", efforts: ["low"], default_effort: "low" }] });
});
it("preserves the selected account and shows an actionable pause failure", async () => {
  mocked.paperAccounts.mockResolvedValue([{ ...account, desired: "running", process_active: true, status: "running" }]);
  mocked.controlPaperAccount.mockRejectedValue(new Error("storage unavailable"));
  render(<MemoryRouter><PaperAccounts /></MemoryRouter>);
  fireEvent.click(await screen.findByRole("button", { name: "暂停账户" }));
  await screen.findByText(/暂停失败.*storage unavailable/);
  expect(mocked.controlPaperAccount).toHaveBeenCalledWith("a", "pause");
  expect(screen.getByRole("button", { name: "暂停账户" })).toBeEnabled();
  expect(screen.getAllByText("850,000.00").length).toBeGreaterThan(0);
});
it("creates a paused account with a frozen strategy and does not start it implicitly", async () => {
  mocked.paperAccounts.mockResolvedValue([]);
  mocked.createPaperAccount.mockResolvedValue(account);
  render(<MemoryRouter><PaperAccounts /></MemoryRouter>);
  fireEvent.click(await screen.findByRole("button", { name: "创建第一个账户" }));
  fireEvent.change(screen.getByLabelText("账户名称"), { target: { value: "我的账户" } });
  await waitFor(() => expect(screen.getByLabelText("策略版本")).toHaveValue("price-v001"));
  fireEvent.click(screen.getByRole("button", { name: "创建账户" }));
  await screen.findByRole("button", { name: "启动 / 恢复" });
  expect(mocked.createPaperAccount).toHaveBeenCalledWith({ name: "我的账户", agent_id: "price-v001", initial_cash: 1000000, max_attention_codes: 8, decision_provider: "codex", max_decision_calls_per_day: 150, execution_mode: "background", codex_model: "gpt-5.6-sol", codex_reasoning_effort: "low" });
  expect(mocked.controlPaperAccount).not.toHaveBeenCalled();
});
