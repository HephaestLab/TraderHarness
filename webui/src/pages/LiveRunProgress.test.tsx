import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { MemoryRouter } from "react-router-dom";
import { api } from "../api";
import { LiveRun } from "./LiveRun";

vi.mock("../api", () => ({
  api: { agents: vi.fn(), runs: vi.fn(), run: vi.fn() },
  eventSocketUrl: () => "ws://localhost/events",
}));
vi.mock("../components/OfficeFloor", () => ({ OfficeFloor: ({ runContext }: { runContext: { returnsPct?: Record<string, number> } }) => <div>Office return {runContext.returnsPct?.a ?? "unknown"}</div> }));

afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.clearAllMocks(); localStorage.clear(); });

it("shows settled Codex equity and refreshes call budgets even without lifecycle socket events", async () => {
  vi.stubGlobal("WebSocket", class { close() {} });
  const state = {
    id: "codex-run", status: "running", created_at: "", agents: ["a"],
    decision_provider: "codex_host", phase_state: "waiting_agent",
    budget: { accepted_calls: 42, max_calls: 300, remaining_calls: 258 },
    current_phases: { a: { phase: "close_window", sub_window: "close_1" } },
    progress: { completed_days: 1, total_days: 2, date: "2024-03-14", equity: { a: [["2024-03-14", 990000]] }, returns_pct: { a: -1 } },
  };
  vi.mocked(api.agents).mockResolvedValue([]);
  vi.mocked(api.runs).mockResolvedValue([state] as never);
  vi.mocked(api.run).mockResolvedValueOnce(state as never).mockResolvedValue({
    ...state, budget: { ...state.budget, accepted_calls: 44, remaining_calls: 256 },
  } as never);
  render(<MemoryRouter initialEntries={["/live?run=codex-run"]}><LiveRun /></MemoryRouter>);
  expect(await screen.findByText("第 1 / 2 个交易日")).toBeInTheDocument();
  expect(screen.getByText("990,000")).toBeInTheDocument();
  expect(screen.getByText("-1.00%")).toBeInTheDocument();
  fireEvent.click(screen.getByText("像素办公室"));
  expect(await screen.findByText("Office return -1")).toBeInTheDocument();
  expect(screen.queryByText("等待回测启动")).not.toBeInTheDocument();
  await waitFor(() => expect(screen.getByText("44 / 300")).toBeInTheDocument(), { timeout: 3500 });
});

it("clears a transient run request error after polling recovers", async () => {
  vi.stubGlobal("WebSocket", class { close() {} });
  const state = { id: "recovered-run", status: "running", agents: [], created_at: "" };
  vi.mocked(api.agents).mockResolvedValue([]);
  vi.mocked(api.runs).mockResolvedValue([state] as never);
  vi.mocked(api.run).mockRejectedValueOnce(new Error("Temporary run connection failure")).mockResolvedValue(state as never);
  render(<MemoryRouter initialEntries={["/live?run=recovered-run"]}><LiveRun /></MemoryRouter>);
  expect(await screen.findByText("Temporary run connection failure")).toBeInTheDocument();
  await waitFor(() => expect(screen.queryByText("Temporary run connection failure")).not.toBeInTheDocument(), { timeout: 3500 });
});
