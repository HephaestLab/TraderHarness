import { expect, test } from "@playwright/test";

test("工作台展示运行环境状态", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "工作台" })).toBeVisible();
  await page.getByText("环境与快速体验", {exact:false}).click();
  await expect(page.getByText(/历史行情已安装/)).toBeVisible();
  await page.getByRole("link", { name: "策略库", exact: true }).click();
  await expect(page.getByRole("heading", { name: "策略与版本" })).toBeVisible();
  await page.getByRole("link", { name: "策略对比", exact: true }).click();
  await expect(page.getByRole("heading", { name: "策略对比" })).toBeVisible();
  await page.getByRole("link", { name: "回测结果", exact: true }).click();
  await expect(page.getByRole("heading", { name: "结果资料库" })).toBeVisible();
});

test("preloaded fonts resolve to packaged font assets", async ({ page, request }) => {
  await page.goto("/");
  const urls = await page.locator('link[rel="preload"][as="font"]').evaluateAll((links) => links.map((link) => link.href));
  expect(urls).toHaveLength(2);
  for (const url of urls) {
    const response = await request.get(url);
    expect(response.ok()).toBe(true);
    expect(response.headers()["content-type"]).toMatch(/font/);
    expect((await response.body()).subarray(0, 4).toString()).toBe("wOF2");
  }
});

test("免密演示可回放事件并保存结果", async ({ page }) => {
  // Includes canonical-data preload and sandbox replay on ordinary local machines.
  test.setTimeout(300_000);
  test.skip(Boolean(process.env.CI), "full replay test requires the real local dataset");
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "工作台" })).toBeVisible();
  await page.getByText("环境与快速体验", {exact:false}).click();
  await expect(page.getByText(/历史行情已安装/)).toBeVisible();

  await expect(page.getByText(/固定规则在真实历史行情上的录制/)).toBeVisible();
  await page.getByRole("button", { name: /运行免密演示/i }).click();
  await expect(page).toHaveURL(/\/live\?run=/);
  await expect(page.getByRole("heading", { name: "回测运行" })).toBeVisible();
  await page.getByText(/运行日志与连接/).click();
  await expect(page.getByText("决策事件流")).toBeVisible();
  // LiveRun no longer auto-navigates; once the run reaches a terminal state a
  // "查看研究档案 →" button appears and opens the completed dossier on demand.
  const openDossier = page.getByRole("button", { name: /查看研究档案/ });
  await expect(openDossier).toBeVisible({ timeout: 240_000 });
  await openDossier.click();
  await expect(page).toHaveURL(/\/results\?file=/);
  await expect(page.getByRole("heading", { name: "回测结果", level: 1 })).toBeVisible();
  await expect(page.locator(".dossier-tabs button", { hasText: "逐笔复盘" })).toBeVisible();

  await page.getByRole("link", { name: "回测结果", exact: true }).click();
  await expect(page.getByRole("heading", { name: "结果资料库" })).toBeVisible();
  await expect(page.getByRole("button", { name: /2022\/03\/14/ }).first()).toBeVisible();
});

test("one-click masking showcase works without credentials or a dataset action", async ({ page }) => {
  await page.goto("/showcase");
  await expect(page.getByRole("heading", { name: "遮罩对照" })).toBeVisible();
  await expect(page.getByText("Recorded experiment — not a live backtest")).toBeVisible();
  await expect(page.getByRole("tab", { name: "Masked", exact: true })).toHaveAttribute(
    "aria-selected",
    "true",
  );
  await expect(page.locator(".showcase-config")).toContainText("Date masking ON");
  await expect(page.locator(".showcase-config")).toContainText("Entity masking ON");

  await page.getByRole("tab", { name: "Unmasked control" }).click();
  await expect(page.getByRole("tab", { name: "Unmasked control" })).toHaveAttribute(
    "aria-selected",
    "true",
  );
  await expect(page.locator(".showcase-config")).toContainText("Date masking OFF");
  await expect(page.locator(".showcase-config")).toContainText("Entity masking OFF");
});

test("one-click masking showcase remains usable on a narrow viewport", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/showcase");
  await expect(page.getByRole("heading", { name: "遮罩对照" })).toBeVisible();
  await page.getByRole("tab", { name: "Unmasked control" }).click();
  await expect(page.locator(".showcase-condition")).toBeVisible();
});

test("paper arena supports multi-agent selection and responsive audit navigation", async ({ page }) => {
  await page.route('**/api/paper/sessions', route => route.fulfill({ json: [] }));
  await page.goto("/paper");
  await expect(page.getByRole("heading", { name: "单日模拟" })).toBeVisible();
  await page.getByText("运行数据与记录", {exact:false}).click();
  await expect(page.getByText("市场播报台")).toBeVisible();
  await expect(page.getByRole("heading", { name: "可解释工作轨迹" })).toBeVisible();

  const candidates = page.locator(".arena-agent-options button");
  await expect(candidates.first()).toBeVisible();
  expect(await candidates.count()).toBeGreaterThanOrEqual(2);
  for (let index = 2; index < await candidates.count(); index += 1) {
    if (await candidates.nth(index).getAttribute("aria-pressed") === "true") {
      await candidates.nth(index).click();
    }
  }
  for (let index = 0; index < 2; index += 1) {
    if (await candidates.nth(index).getAttribute("aria-pressed") !== "true") {
      await candidates.nth(index).click();
    }
  }
  await expect(candidates.nth(0)).toHaveAttribute("aria-pressed", "true");
  await expect(candidates.nth(1)).toHaveAttribute("aria-pressed", "true");
  await expect(page.getByRole("button", { name: /启动 [2-4] 个 Agent/ })).toBeVisible();
  await page.getByRole("button", { name: /工具与代码/ }).click();

  await page.setViewportSize({ width: 390, height: 844 });
  await expect(page.getByRole("heading", { name: "单日模拟" })).toBeVisible();
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  expect(overflow).toBeLessThanOrEqual(1);
});
