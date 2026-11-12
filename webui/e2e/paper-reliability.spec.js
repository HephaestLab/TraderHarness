import { test, expect } from "@playwright/test";

test("mobile navigation exposes settings within the visible screen", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/paper");
  const settings = page.getByRole("link", { name: "设置", exact: true });
  await expect(settings).toBeInViewport();
  await settings.click();
  await expect(page).toHaveURL(/\/settings$/);
});

function session(id, equity) {
  return {
    id, status: "running", created_at: "2026-08-21T01:00:00Z", agent_id: "momentum-dragon", agent_name: id,
    agent_ids: ["momentum-dragon"], session_date: "2026-08-21", mode: "accelerated", initial_cash: 1000000,
    clock_state: "agent_working", phase: "open_1", event_count: 0, error: null,
    account: { cash: equity, equity, return_pct: (equity / 1000000 - 1) * 100 },
    positions: [], trades: [], equity_curve: [], quote_health: {}, broadcasts: [], last_event: null,
  };
}

test("late responses cannot change the account targeted by stop", async ({ page }) => {
  const a = session("audit-a", 1100000), b = session("audit-b", 900000);
  let stoppedId;
  await page.route("**/api/paper/sessions", route => route.fulfill({ json: [a, b] }));
  await page.route("**/api/paper/sessions/audit-a", async route => {
    if (route.request().method() === "DELETE") stoppedId = "audit-a";
    await new Promise(resolve => setTimeout(resolve, 1100));
    await route.fulfill({ json: a });
  });
  await page.route("**/api/paper/sessions/audit-b", route => {
    if (route.request().method() === "DELETE") stoppedId = "audit-b";
    return route.fulfill({ json: b });
  });
  await page.routeWebSocket("**/api/paper/sessions/*/events", () => {});
  await page.goto("/paper?session=audit-a");
  await page.getByLabel("切换模拟盘").selectOption("audit-b");
  await expect(page.getByText("¥ 900,000", { exact: true })).toBeVisible();
  await page.waitForTimeout(1300);
  await expect(page.getByText("¥ 900,000", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "安全停止", exact: true }).click();
  await expect.poll(() => stoppedId).toBe("audit-b");
});

test("a failed stop is actionable and polling reconnects", async ({ page }) => {
  let reads = 0;
  const current = session("audit-poll", 900000);
  await page.route("**/api/paper/sessions", route => route.fulfill({ json: [current] }));
  await page.route("**/api/paper/sessions/audit-poll", route => {
    if (route.request().method() === "DELETE") return route.fulfill({ status: 500, json: { detail: "停止请求失败，请重试" } });
    reads += 1;
    if (reads === 2) return route.fulfill({ status: 503, json: { detail: "状态连接暂时中断" } });
    return route.fulfill({ json: current });
  });
  await page.routeWebSocket("**/api/paper/sessions/*/events", () => {});
  await page.goto("/paper?session=audit-poll");
  await page.getByRole("button", { name: "安全停止", exact: true }).click();
  await expect(page.getByText("停止请求失败，请重试", { exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "安全停止", exact: true })).toBeEnabled();
  await expect.poll(() => reads, { timeout: 10000 }).toBeGreaterThanOrEqual(3);
  await expect(page.getByText("状态连接暂时中断", { exact: true })).toHaveCount(0);
});
