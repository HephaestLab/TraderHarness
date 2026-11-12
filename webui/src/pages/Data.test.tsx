import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { MemoryRouter } from "react-router-dom";
import { Data } from "./Data";
import { api } from "../api";

vi.mock("../codex/PageBridge", () => ({
  useCodexPage: () => ({ setPageDetails: vi.fn() }),
}));
vi.mock("../components/DataPreflight", () => ({
  DataPreflight: () => <div>策略区间预检</div>,
}));
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});
function setup(route = "/data", jobs: Awaited<ReturnType<typeof api.dataJobs>> = []) {
  vi.spyOn(api, "dataInventory").mockResolvedValue({
    root: "local",
    as_of: "2026-09-13",
    target_session: "2026-09-11",
    scope: "实际文件",
    datasets: [
      {
        id: "benchmark",
        label: "沪深 300 基准",
        provider: "BaoStock",
        mode: "range",
        can_pull: true,
        status: "stale",
        first_date: "2026-01-01",
        last_date: "2026-07-31",
        rows: 100,
        bytes: 5000,
        file_count: 1,
        path: "index.parquet",
        detail: "可补齐",
      },
      {
        id: "business_segments",
        label: "历史主营构成",
        provider: "档案",
        mode: "archive",
        can_pull: false,
        status: "missing",
        first_date: null,
        last_date: null,
        rows: 0,
        bytes: 0,
        file_count: 0,
        path: "segments.parquet",
        detail: "不可伪造历史",
      },
    ],
  });
  vi.spyOn(api, "dataJobs").mockResolvedValue(jobs);
  Element.prototype.scrollIntoView = vi.fn();
  render(
    <MemoryRouter initialEntries={[route]}>
      <Data />
    </MemoryRouter>,
  );
}
const check = {
  start_date: "2026-09-11",
  end_date: "2026-09-11",
  codes: [],
  trading_days: 1,
  scope: "区间检查",
  checks: [
    {
      dataset: "benchmark",
      label: "沪深 300 基准",
      coverage: "gaps",
      ready: false,
      detail: "缺少 1 个交易日",
      missing_dates: ["2026-09-11"],
    },
  ],
};

function runningJob(id: string, datasets: string[], purpose?: string) {
  return {id, datasets, purpose, codes: [], start_date: "2026-09-11", end_date: "2026-09-11",
    status: "running", phase: "fetching", created_at: 1, updated_at: 1, current_dataset: null, results: {}};
}

it("allows independent dataset pulls while another source is running", async () => {
  setup("/data?datasets=benchmark", [runningJob("minutes", ["5min"])]);
  await screen.findByLabelText("选择沪深 300 基准");
  expect(screen.getByRole("button", {name: "准备拉取"})).toBeEnabled();
  expect(screen.getByRole("button", {name: "补齐所选到今日"})).toBeEnabled();
  expect(screen.getByText(/其他数据类型可同时补数/)).toBeVisible();
});

it("blocks overlapping dataset pulls with a concrete reason", async () => {
  setup("/data?datasets=benchmark", [runningJob("benchmark", ["benchmark"])]);
  await screen.findByLabelText("选择沪深 300 基准");
  expect(screen.getByRole("button", {name: "准备拉取"})).toBeDisabled();
  expect(screen.getByText(/所选数据已有任务运行/)).toBeVisible();
});

it("enforces four normal jobs while paper preparation uses its reserved slot", async () => {
  setup("/data?datasets=benchmark", [runningJob("a", ["news"]), runningJob("b", ["5min"]),
    runningJob("c", ["announcements"]), runningJob("p", ["daily"], "paper_preparation")]);
  await screen.findByLabelText("选择沪深 300 基准");
  expect(screen.getByRole("button", {name: "准备拉取"})).toBeEnabled();
});

it("blocks a fifth ordinary job even for a disjoint dataset", async () => {
  setup("/data?datasets=benchmark", [runningJob("a", ["news"]), runningJob("b", ["5min"]),
    runningJob("c", ["announcements"]), runningJob("d", ["daily"])]);
  await screen.findByLabelText("选择沪深 300 基准");
  expect(screen.getByRole("button", {name: "准备拉取"})).toBeDisabled();
  expect(screen.getByText(/已有 4 个补数任务运行/)).toBeVisible();
});

it("allows retry when only completed datasets overlap a running job", async () => {
  setup("/data", [runningJob("active", ["news"]),
    {...runningJob("partial", ["news", "benchmark"]), status: "partial", phase: "done",
      results: {news: {status: "completed"}, benchmark: {status: "failed"}}}]);
  expect(await screen.findByRole("button", {name: "重试未完成数据"})).toBeEnabled();
});

it("distinguishes completed acquisition from missing financial fields", async () => {
  setup("/data", [{...runningJob("financial", ["fundamentals"]), status: "completed", phase: "done",
    results: {fundamentals: {status: "completed", acquisition_complete: true, data_complete: false,
      rows_received: 3, rows_added: 3, field_quality: {rows: 3, complete: false,
        missing_by_field: {revenue: 3, net_profit: 0}}}}}]);
  expect(await screen.findByText("来源查询已完成")).toBeVisible();
  expect(screen.getByText("字段仍有缺失，尚未齐全")).toBeVisible();
  expect(screen.getByText(/主营收入：3 \/ 3 条缺失/)).toBeVisible();
});

it('shows readable missing stock-day reasons and resumable per-security batch progress', async () => {
  setup('/data', [{id:'gaps',datasets:['5min','dividends'],start_date:'2026-09-21',end_date:'2026-09-24',codes:[],status:'partial',phase:'done',created_at:1,updated_at:1,current_dataset:null,
    sources:{dividends:{status:'interrupted',phase:'stopped',supplier:'东方财富',checkpointed_units:50,reused_units:25,total_units:100,completed_units:50}},
    results:{'5min':{status:'incomplete',failed_shards:4,missing_shards:[
      {code:'000001',start:'2026-09-21',end:'2026-09-21',status:'quality_failed',error:'VWAP outside OHLC'},
      {code:'600519',start:'2026-09-22',end:'2026-09-22',status:'provider_unavailable',error:'timeout'},
      {code:'300750',start:'2026-09-24',end:'2026-09-24',status:'range_unavailable',error:'window does not cover requested date'},
    ]}},
  }]);
  expect(await screen.findByText(/已保存 50 只证券的下载断点/)).toBeVisible();
  expect(screen.getByText(/本轮复用 25 只/)).toBeVisible();
  expect(screen.getByText('质量检查未通过')).toBeVisible();
  expect(screen.getByText('供应商暂不可用')).toBeVisible();
  expect(screen.getByText('本次未覆盖该历史区间')).toBeVisible();
  expect(screen.getByText(/展示 3 项，共 4 项/)).toBeVisible();
  expect(screen.getByText(/盲目重试不会扩大/)).toBeVisible();
  expect(screen.getByText(/VWAP outside OHLC/)).not.toBeVisible();
  fireEvent.click(screen.getAllByText('技术记录')[0]);
  expect(screen.getByText(/VWAP outside OHLC/)).toBeVisible();
});

it("checks and launches only the selected dataset and dates, and exposes the background job", async () => {
  const inspect = vi.spyOn(api, "dataCheck").mockResolvedValue(check);
  vi.spyOn(api, "dataPlan").mockResolvedValue({
    ...check,
    datasets: ["benchmark"],
    warnings: ["保留旧数据"],
    scope: "基准数据源",
    check,
  });
  const create = vi.spyOn(api, "createDataJob").mockResolvedValue({
    id: "a".repeat(32),
    status: "queued",
    datasets: ["benchmark"],
    start_date: "2026-09-11",
    end_date: "2026-09-11",
    codes: [],
    created_at: 1,
    updated_at: 1,
    results: {},
    phase: "queued",
    current_dataset: null,
  });
  setup();
  fireEvent.click(await screen.findByLabelText("选择沪深 300 基准"));
  fireEvent.click(screen.getByRole("button", { name: "检查所选区间" }));
  expect(await screen.findByText("缺少 1 个交易日")).toBeVisible();
  expect(inspect).toHaveBeenCalledWith({
    datasets: ["benchmark"],
    start_date: "2026-09-11",
    end_date: "2026-09-11",
    codes: [],
  });
  fireEvent.click(screen.getByRole("button", { name: "准备拉取" }));
  fireEvent.click(await screen.findByRole("button", { name: "确认拉取" }));
  await waitFor(() =>
    expect(create).toHaveBeenCalledWith(
      expect.objectContaining({
        datasets: ["benchmark"],
        start_date: "2026-09-11",
        end_date: "2026-09-11",
        request_id: expect.any(String),
      }),
    ),
  );
  expect(await screen.findByText("等待后台接手")).toBeVisible();
});

it("shows parallel source progress and explains dependency and supplier waits", async () => {
  setup("/data", [{ id:"parallel", datasets:["benchmark","news","5min"], codes:[],
    start_date:"2026-09-08", end_date:"2026-09-08", status:"running", phase:"parallel",
    scheduler:"supplier_parallel_v1", created_at:1, updated_at:1, results:{}, current_dataset:null,
    sources:{ benchmark:{status:"running",phase:"fetching",supplier:"BaoStock"},
      news:{status:"running",phase:"waiting_provider",supplier:"财联社",waiting_for:"财联社"},
      "5min":{status:"queued",phase:"waiting_dependency",supplier:"东方财富",waiting_for:"日线行情"}},
  }]);
  expect(await screen.findByText("多个数据源正在处理")).toBeVisible();
  expect(screen.getByLabelText("各数据源进度")).toHaveTextContent("等待日线准备完成");
  expect(screen.getByLabelText("各数据源进度")).toHaveTextContent("等待供应商通道");
  expect(screen.getByRole("button", {name:"请求停止"})).toBeEnabled();
});

it("can inspect archival data but does not offer historical snapshot backfill", async () => {
  setup();
  fireEvent.click(await screen.findByLabelText("选择历史主营构成"));
  expect(screen.getByRole("button", { name: "检查所选区间" })).toBeEnabled();
  expect(screen.getByRole("button", { name: "准备拉取" })).toBeDisabled();
});

it("invalidates the pull plan when dates change and accepts a repair deep link", async () => {
  vi.spyOn(api, "dataPlan").mockResolvedValue({
    ...check,
    datasets: ["benchmark"],
    warnings: [],
    scope: "基准数据源",
    check,
  });
  setup("/data?datasets=benchmark&start=2026-09-07&end=2026-09-11");
  expect(await screen.findByLabelText("选择沪深 300 基准")).toBeChecked();
  expect(screen.getByLabelText("拉取开始日期")).toHaveValue("2026-09-07");
  fireEvent.click(screen.getByRole("button", { name: "准备拉取" }));
  expect(await screen.findByRole("button", { name: "确认拉取" })).toBeVisible();
  fireEvent.change(screen.getByLabelText("拉取开始日期"), {
    target: { value: "2026-09-08" },
  });
  expect(
    screen.queryByRole("button", { name: "确认拉取" }),
  ).not.toBeInTheDocument();
});

it("keeps strategy preflight available as a separate tab", async () => {
  setup("/data?tab=preflight");
  expect(await screen.findByText("策略区间预检")).toBeVisible();
  expect(screen.getByRole("tab", { name: "回测预检" })).toHaveAttribute(
    "aria-selected",
    "true",
  );
});

it("prepares a latest-data plan without manual dates and preserves separate source ranges on launch", async () => {
  const ranges = {
    benchmark: { start_date: "2026-07-31", end_date: "2026-09-11" },
  };
  const latest = vi.spyOn(api, "dataLatestPlan").mockResolvedValue({
    ...check,
    start_date: "2026-07-31",
    datasets: ["benchmark"],
    ranges,
    warnings: ["行情截至最近已收盘交易日"],
    scope: "按类型续拉",
    check,
  });
  const create = vi.spyOn(api, "createDataJob").mockResolvedValue({
    ...check,
    start_date: "2026-07-31",
    datasets: ["benchmark"],
    ranges,
    id: "latest",
    status: "queued",
    created_at: 1,
    updated_at: 1,
    results: {},
    phase: "queued",
    current_dataset: null,
  });
  setup();
  await screen.findByLabelText("选择沪深 300 基准");
  fireEvent.change(screen.getByLabelText("拉取开始日期"), {
    target: { value: "" },
  });
  fireEvent.click(screen.getByRole("button", { name: "补齐到今日" }));
  expect(
    await screen.findByRole("region", { name: "拉取计划" }),
  ).toHaveTextContent("2026-07-31");
  expect(latest).toHaveBeenCalledWith({ codes: [] });
  expect(create).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "确认拉取" }));
  await waitFor(() =>
    expect(create).toHaveBeenCalledWith(expect.objectContaining({ ranges })),
  );
});

it("limits latest-data planning to the user's selection and rejects read-only archives", async () => {
  const latest = vi
    .spyOn(api, "dataLatestPlan")
    .mockRejectedValue(new Error("暂不可用"));
  setup();
  fireEvent.click(await screen.findByLabelText("选择沪深 300 基准"));
  fireEvent.click(screen.getByRole("button", { name: "补齐所选到今日" }));
  await waitFor(() =>
    expect(latest).toHaveBeenCalledWith({ datasets: ["benchmark"], codes: [] }),
  );
  await screen.findByText(/暂不可用/);
  fireEvent.click(screen.getByLabelText("选择历史主营构成"));
  expect(screen.getByRole("button", { name: "补齐所选到今日" })).toBeDisabled();
});

it("shows historical monthly repair scope before starting any download", async () => {
  const create = vi.spyOn(api, "createDataJob");
  vi.spyOn(api, "dataLatestPlan").mockResolvedValue({
    ...check, datasets: ["5min", "daily"], start_date: "2021-08-06", end_date: "2026-09-11", codes: [],
    ranges: {"5min": {start_date: "2021-08-06", end_date: "2026-09-11"}, daily: {start_date: "2023-01-03", end_date: "2026-09-11"}},
    repair_windows: {
      "5min": [{start_date: "2021-08-06", end_date: "2021-08-27", missing_stock_days: 1200, missing_stock_count: 25}],
      daily: [{start_date: "2023-01-03", end_date: "2023-01-31", invalid_daily_rows: 52000, missing_session_count: 5}],
    },
    warnings: ["按月份处理"], scope: "全市场", check,
  });
  setup();
  await screen.findByLabelText("选择沪深 300 基准");
  fireEvent.click(screen.getByRole("button", {name: "补齐到今日"}));
  expect(await screen.findByRole("heading", {name: "历史数据修复计划"})).toBeVisible();
  expect(screen.getByText(/1,200 个证券交易日缺失/)).toBeVisible();
  expect(screen.getByText(/52,000 条日线需重新校验/)).toBeVisible();
  expect(screen.getByText(/5 个交易日整日日线缺失/)).toBeVisible();
  expect(screen.getByRole("button", {name: "确认按月修复"})).toBeEnabled();
  expect(create).not.toHaveBeenCalled();
});

it("shows minute quality repairs and counts overlapping repair windows as one month", async () => {
  const create = vi.spyOn(api, "createDataJob");
  vi.spyOn(api, "dataLatestPlan").mockResolvedValue({
    ...check, datasets: ["5min"], start_date: "2026-07-01", end_date: "2026-09-11", codes: [],
    ranges: {"5min": {start_date: "2026-07-01", end_date: "2026-09-11"}},
    repair_windows: {"5min": [
      {start_date: "2026-07-01", end_date: "2026-07-31", missing_stock_days: 4},
      {start_date: "2026-07-01", end_date: "2026-07-31", invalid_minute_stock_days: 1200,
        invalid_minute_stock_count: 12, missing_stock_days: 0},
      {start_date: "2026-08-01", end_date: "2026-08-31", invalid_minute_stock_days: 50,
        invalid_minute_stock_count: 3},
    ]},
    warnings: ["按月份处理"], scope: "全市场", check,
  });
  setup();
  await screen.findByLabelText("选择沪深 300 基准");
  fireEvent.click(screen.getByRole("button", {name: "补齐到今日"}));

  const repairs = within(await screen.findByRole("region", {name: "5min历史修复范围"}));
  expect(repairs.getByText(/2 个有缺口的月份/)).toBeVisible();
  expect(repairs.getByText("1,250 个证券交易日的分钟数据需重新校验")).toBeVisible();
  expect(repairs.getByText("4 个证券交易日缺失")).toBeVisible();
  fireEvent.click(repairs.getByText("查看逐月修复范围"));
  expect(repairs.getByText(/1,200 个证券日分钟数据需校验/)).toBeVisible();
  expect(repairs.getByText(/12 只证券/)).toBeVisible();
  expect(repairs.getByText(/50 个证券日分钟数据需校验/)).toBeVisible();
  expect(repairs.getByText(/3 只证券/)).toBeVisible();
  expect(repairs.queryByText(/ · 0 个证券日/)).not.toBeInTheDocument();
  expect(create).not.toHaveBeenCalled();
});

it("explains first-time coverage scanning while the latest plan is loading", async () => {
  vi.spyOn(api, "dataLatestPlan").mockImplementation(() => new Promise(() => {}));
  setup();
  await screen.findByLabelText("选择沪深 300 基准");
  fireEvent.click(screen.getByRole("button", {name: "补齐到今日"}));
  expect(await screen.findByText(/正在逐证券核对历史缺口/)).toBeVisible();
  expect(screen.getByText(/首次核对较慢/)).toBeVisible();
});

it("shows committed monthly windows and the current repair dates", async () => {
  setup("/data", [{id: "monthly", datasets: ["5min"], codes: [], start_date: "2021-08-06", end_date: "2026-09-11",
    status: "running", phase: "window_committed", current_dataset: "5min", created_at: 1, updated_at: 1, results: {},
    sources: {"5min": {status: "running", phase: "window_committed", supplier: "通达信", completed_windows: 3,
      total_windows: 62, window_start: "2021-10-01", window_end: "2021-10-31"}},
  }]);
  expect((await screen.findAllByText("本月数据已安全保存"))[0]).toBeVisible();
  expect(screen.getByText(/已保存 3 \/ 62 个按月区间/)).toBeVisible();
  expect(screen.getByText(/当前区间 2021-10-01 — 2021-10-31/)).toBeVisible();
});

it("labels disclosure checkpoints as pages rather than securities", async () => {
  setup("/data", [{id: "bulk", datasets: ["dividends"], codes: [], start_date: "2026-09-01", end_date: "2026-09-28",
    status: "completed", phase: "done", current_dataset: null, created_at: 1, updated_at: 1, results: {},
    sources: {dividends: {status: "completed", phase: "done", supplier: "东方财富", unit: "page",
      checkpointed_units: 2, reused_units: 1}},
  }]);
  expect(await screen.findByText(/已保存 2 页下载断点/)).toBeVisible();
  expect(screen.queryByText(/2 只证券的下载断点/)).not.toBeInTheDocument();
});

it("shows local packing progress separately from acquired minute shards", async () => {
  setup("/data", [{id: "packing", datasets: ["5min"], codes: [], start_date: "2026-09-14", end_date: "2026-09-28",
    status: "running", phase: "packing_shards", current_dataset: "5min", created_at: 1, updated_at: 1, results: {},
    sources: {"5min": {status: "running", phase: "packing_shards", supplier: "本地断点", unit: "shards",
      completed_units: 38162, total_units: 52084, merge_input_done: 12000, merge_input_total: 38162}},
  }]);
  expect((await screen.findAllByText("汇总已验证分片"))[0]).toBeVisible();
  expect(screen.getByText(/已汇总 12,000 \/ 38,162 个已验证分片/)).toBeVisible();
  expect(screen.getByText(/数据仍在本地处理，无需重复下载/)).toBeVisible();
});

it("shows bounded canonical merge progress without claiming the dataset is ready", async () => {
  setup("/data", [{id: "merge", datasets: ["5min"], codes: [], start_date: "2026-09-14", end_date: "2026-09-28",
    status: "running", phase: "merging", current_dataset: "5min", created_at: 1, updated_at: 1, results: {},
    sources: {"5min": {status: "running", phase: "merging", supplier: "本地断点",
      merge_stage: "deduplicating", merge_year: 2026, merge_rows_processed: 4500000,
      merge_rows_total: 36000000, merge_buckets_done: 8, merge_buckets_total: 64}},
  }]);
  expect(await screen.findByText(/分批正式入库/)).toBeVisible();
  expect(screen.getByText(/2026 年 · 已完成 8 \/ 64 批/)).toBeVisible();
  expect(screen.getByText(/4,500,000 \/ 36,000,000 条/)).toBeVisible();
  expect(screen.getByText(/入库结束后继续核验覆盖/)).toBeVisible();
});
