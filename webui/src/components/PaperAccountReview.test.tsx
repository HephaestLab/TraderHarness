import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { api } from "../api";
import { PaperAccountReview } from "./PaperAccountReview";

vi.mock("../api", () => ({ api: { paperReview: vi.fn() } }));
const mock = vi.mocked(api.paperReview);
beforeEach(() => mock.mockReset());
const first = { account_id: "a", revision: 12, section: "trades" as const, offset: 0, total: 21, next_offset: 20, items: [{ id: "paper-a-trade-0", index: 0, data: { stock_code: "600519", action: "buy", quantity: 100, price: 10 } }] };
it("pages using the acknowledged revision and recovers after the account changes", async () => {
  mock.mockResolvedValueOnce(first).mockRejectedValueOnce(new Error("Account revision changed")).mockResolvedValueOnce({ ...first, revision: 13 });
  render(<PaperAccountReview accountId="a" />);
  expect(mock).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "打开完整复盘" }));
  await screen.findByText(/600519 · 买入 100 股/);
  fireEvent.click(screen.getByRole("button", { name: "下一页" }));
  await screen.findByRole("alert");
  expect(mock).toHaveBeenLastCalledWith("a", "trades", 20, 12);
  expect(screen.queryByText(/600519 · 买入 100 股/)).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "重新载入" }));
  await screen.findByText(/已保存状态 #13/);
  expect(mock).toHaveBeenLastCalledWith("a", "trades", 0, undefined);
});
it("does not replace a new account's evidence with a late response from the previous account", async () => {
  let finish!: (value: typeof first) => void;
  mock.mockReturnValueOnce(new Promise((resolve) => { finish = resolve; }));
  mock.mockResolvedValueOnce({ ...first, account_id: "b", items: [], total: 0, next_offset: null });
  const view = render(<PaperAccountReview accountId="a" />);
  fireEvent.click(screen.getByRole("button", { name: "打开完整复盘" }));
  await waitFor(() => expect(mock).toHaveBeenCalledTimes(1));
  view.rerender(<PaperAccountReview accountId="b" />);
  await screen.findByText("尚无此类已保存记录。");
  finish(first);
  await waitFor(() => expect(mock).toHaveBeenCalledTimes(2));
  expect(screen.queryByText(/600519 · 买入 100 股/)).not.toBeInTheDocument();
});
