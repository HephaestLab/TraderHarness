import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, expect, it, vi } from "vitest";
import { api } from "../api";
import type { AgentCard } from "../types";
import { CodexRunForm } from "./CodexRunForm";

vi.mock("../api", () => ({ api: { executionModels: vi.fn(), startBackgroundRun: vi.fn(), checkBacktestData: vi.fn() } }));
const models = [{ id: "gpt-5.6-sol", name: "Sol", default_effort: "low", efforts: ["low", "high"] }, { id: "gpt-6-astra", name: "Astra", default_effort: "medium", efforts: ["medium", "high"] }];
const agents = [{ id: "aa", name: "策略 A" }, { id: "bb", name: "策略 B" }] as AgentCard[];
beforeEach(() => { vi.clearAllMocks(); vi.mocked(api.executionModels).mockResolvedValue({ available: true, models });
  vi.mocked(api.checkBacktestData).mockResolvedValue({ ready: true, checks: [], scope: '测试数据', start_date: '', end_date: '', trading_days: 1, history_sessions: 120 });
});

it('starts comparison configuration with two distinct strategies and refuses a single strategy',async()=>{
  const view=render(<MemoryRouter><CodexRunForm agents={agents} minimumAgents={2} dataReady onStarted={vi.fn()}/></MemoryRouter>);
  await waitFor(()=>expect(screen.getByLabelText('策略 2')).toHaveValue('bb'));
  expect(screen.getByLabelText('策略 1')).toHaveValue('aa');
  expect(screen.queryByRole('button',{name:'移除策略 2'})).not.toBeInTheDocument();
  view.unmount();
  render(<MemoryRouter><CodexRunForm agents={agents.slice(0,1)} minimumAgents={2} dataReady onStarted={vi.fn()}/></MemoryRouter>);
  await screen.findByText('横向对比至少需要两张策略卡片。');
  fireEvent.submit(screen.getByRole('form',{name:'Codex 后台回测'}));
  expect(api.startBackgroundRun).not.toHaveBeenCalled();
  expect(screen.getByRole('button',{name:'开始后台回测'})).toBeDisabled();
});

it('blocks a run when required historical business data is missing', async () => {
  vi.mocked(api.checkBacktestData).mockResolvedValue({ ready: false, checks: [{ dataset: 'business_segments', label: '主营构成', ready: false, detail: '缺少当时的主营披露', missing_dates: ['2024-03-14'] }], scope: '逐数据源检查', start_date: '', end_date: '', trading_days: 1, history_sessions: 120 });
  render(<MemoryRouter><CodexRunForm agents={agents} dataReady onStarted={vi.fn()} /></MemoryRouter>);
  await screen.findByText(/缺少当时的主营披露/);
  expect(screen.getByRole('button', { name: '开始后台回测' })).toBeDisabled();
  fireEvent.submit(screen.getByRole('form', { name: 'Codex 后台回测' }));
  expect(api.startBackgroundRun).not.toHaveBeenCalled();
});

it('invalidates previous approval immediately on date changes and allows retry after failure', async () => {
  render(<MemoryRouter><CodexRunForm agents={agents} dataReady onStarted={vi.fn()} /></MemoryRouter>);
  await waitFor(() => expect(screen.getByRole('button', { name: '开始后台回测' })).toBeEnabled());
  vi.mocked(api.checkBacktestData).mockRejectedValueOnce(new Error('校验连接中断'));
  fireEvent.change(screen.getByLabelText('结束日期'), { target: { value: '2024-03-15' } });
  expect(screen.getByRole('button', { name: '开始后台回测' })).toBeDisabled();
  await screen.findByText('校验连接中断');
  fireEvent.click(screen.getByRole('button', { name: '重新检查数据' }));
  await waitFor(() => expect(screen.getByRole('button', { name: '开始后台回测' })).toBeEnabled());
});

it("submits each selected agent's real model and preserves the request id after a connection failure", async () => {
  const opened = vi.fn();
  vi.mocked(api.startBackgroundRun).mockRejectedValueOnce(new Error("连接中断")).mockResolvedValueOnce({ id: "run_1" } as Awaited<ReturnType<typeof api.startBackgroundRun>>);
  render(<MemoryRouter><CodexRunForm agents={agents} dataReady onStarted={opened} /></MemoryRouter>);
  await waitFor(() => expect(screen.getByRole("button", { name: "开始后台回测" })).toBeEnabled());
  fireEvent.click(screen.getByRole("button", { name: /添加对比策略/ }));
  fireEvent.change(await screen.findByLabelText("策略 2 执行模型"), { target: { value: "gpt-6-astra" } });
  fireEvent.change(screen.getByLabelText("策略 2 执行模型推理强度"), { target: { value: "high" } });
  await waitFor(() => expect(screen.getByRole('button', { name: '开始后台回测' })).toBeEnabled());
  fireEvent.click(screen.getByRole("button", { name: "开始后台回测" }));
  await screen.findByText("连接中断");
  fireEvent.click(screen.getByRole("button", { name: "开始后台回测" }));
  await waitFor(() => expect(opened).toHaveBeenCalledWith("run_1"));
  const calls = vi.mocked(api.startBackgroundRun).mock.calls;
  expect(calls[0][0].models).toEqual({ aa: { model: "gpt-5.6-sol", reasoning_effort: "low" }, bb: { model: "gpt-6-astra", reasoning_effort: "high" } });
  expect(calls[1][0].request_id).toBe(calls[0][0].request_id);
});

it("keeps launch disabled when the local login is unavailable", async () => {
  vi.mocked(api.executionModels).mockResolvedValue({ available: false, models: [], error: "请登录 Codex" });
  render(<MemoryRouter><CodexRunForm agents={agents} dataReady onStarted={vi.fn()} /></MemoryRouter>);
  await screen.findByText("请登录 Codex");
  expect(screen.getByRole("button", { name: "开始后台回测" })).toBeDisabled();
  expect(api.startBackgroundRun).not.toHaveBeenCalled();
});

it("preserves high effort when changing the strategy after choosing execution settings", async () => {
  vi.mocked(api.startBackgroundRun).mockResolvedValue({ id: "run_high" } as Awaited<ReturnType<typeof api.startBackgroundRun>>);
  render(<MemoryRouter><CodexRunForm agents={agents} dataReady onStarted={vi.fn()} /></MemoryRouter>);
  await waitFor(() => expect(screen.getByRole("button", { name: "开始后台回测" })).toBeEnabled());
  fireEvent.change(screen.getByLabelText("策略 1 执行模型推理强度"), { target: { value: "high" } });
  fireEvent.change(screen.getByLabelText("策略 1"), { target: { value: "bb" } });
  await waitFor(() => expect(screen.getByLabelText("策略 1 执行模型推理强度")).toHaveValue("high"));
  await waitFor(() => expect(screen.getByRole('button', { name: '开始后台回测' })).toBeEnabled());
  fireEvent.click(screen.getByRole("button", { name: "开始后台回测" }));
  await waitFor(() => expect(api.startBackgroundRun).toHaveBeenCalled());
  expect(vi.mocked(api.startBackgroundRun).mock.calls[0][0].models).toEqual({ bb: { model: "gpt-5.6-sol", reasoning_effort: "high" } });
});

it("preserves a supported effort across model changes and shows the final selection", async () => {
  render(<MemoryRouter><CodexRunForm agents={agents} dataReady onStarted={vi.fn()} /></MemoryRouter>);
  await waitFor(() => expect(screen.getByRole("button", { name: "开始后台回测" })).toBeEnabled());
  fireEvent.change(screen.getByLabelText("策略 1 执行模型推理强度"), { target: { value: "high" } });
  fireEvent.change(screen.getByLabelText("策略 1 执行模型"), { target: { value: "gpt-6-astra" } });
  expect(screen.getByLabelText("策略 1 执行模型推理强度")).toHaveValue("high");
  expect(screen.getByLabelText("本次执行配置")).toHaveTextContent("gpt-6-astra / high");
});
