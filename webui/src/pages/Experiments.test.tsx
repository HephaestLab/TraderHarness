import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { MemoryRouter } from "react-router-dom";
import { Experiments } from "./Experiments";

vi.mock("../codex/PageBridge", () => ({ useCodexPage: () => ({ setPageDetails: vi.fn() }) }));
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

it("distinguishes completed partial review from a pending review and exposes the missing evidence", async () => {
  const experiment = {
    id: "fixture", reserved_decision_calls: 300, holdout_opened: false, validation_fresh: true,
    plan: { baseline: { id: "baseline", name: "Test strategy" }, discovery: ["2024-03-14", "2024-03-15"], validation: ["2024-03-20", "2024-03-21"], metrics_contract_version: 2,
      budget: { total_calls: 900, max_runs: 3, max_candidates: 1 }, acceptance: { min_validation_days: 20, min_completed_exits: 5 } },
    candidates: [], verdict: null,
    runs: [{ run_id: "run-a", stage: "baseline", assessment: { audit_passed: true, review_complete: false,
      actual_decision_calls: 85, agents: {}, review_coverage: { reviewed_trades: 2, total_trades: 2, complies: 1 },
      review: { reviews: [{ trade_id: "trade-1", classification: "complies", reason: "Complete evidence" },
        { trade_id: "trade-2", classification: "partial", reason: "缺少触发前的完整五分钟路径，无法独立确认首次跌破。" }] } } }],
  };
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: true, json: async () => [experiment] }));
  render(<MemoryRouter><Experiments /></MemoryRouter>);
  expect(await screen.findByText("已复盘 2 / 2 笔 · 1 笔符合 · 1 笔需要继续核对")).toBeInTheDocument();
  expect(screen.getByText("缺少触发前的完整五分钟路径，无法独立确认首次跌破。")).toBeInTheDocument();
  expect(screen.getByText("实际使用 85 次决策调用")).toBeInTheDocument();
  expect(screen.queryByText(/合规复盘尚未通过/)).not.toBeInTheDocument();
});
