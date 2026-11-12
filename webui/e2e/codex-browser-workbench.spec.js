import { expect, test } from "@playwright/test";

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => {
    window.__traderharnessSiteTools = {};
    Object.defineProperty(document, "modelContext", {
      configurable: true,
      value: {
        registerTool: async (tool) => {
          window.__traderharnessSiteTools[tool.name] = tool;
        },
      },
    });
  });
});

test("full WebUI exposes live WebMCP context, navigation and focus tools", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByText("Codex 已连接")).toBeVisible();

  await expect.poll(async () => page.evaluate(() => Object.keys(window.__traderharnessSiteTools))).toEqual([
    "lookup_traderharness_context",
    "list_traderharness_visible_context",
    "navigate_traderharness",
    "focus_traderharness_item",
  ]);

  const initial = await page.evaluate(() =>
    window.__traderharnessSiteTools.lookup_traderharness_context.execute({}),
  );
  expect(initial).toMatchObject({
    product: "TraderHarness",
    route: "/",
    integration: { interaction: "codex_native_annotation" },
  });

  await page.evaluate(() =>
    window.__traderharnessSiteTools.navigate_traderharness.execute({ view: "results" }),
  );
  await expect(page).toHaveURL(/\/results$/);

  const focused = await page.evaluate(() =>
    window.__traderharnessSiteTools.focus_traderharness_item.execute({ item_id: "navigation-results" }),
  );
  expect(focused).toMatchObject({
    success: true,
    item_id: "navigation-results",
    kind: "custom",
    identifiers: { view: "results", route: "/results" },
  });

  const visible = await page.evaluate(() =>
    window.__traderharnessSiteTools.list_traderharness_visible_context.execute({}),
  );
  expect(visible.count).toBeGreaterThan(0);
  expect(visible.items).toContainEqual(expect.objectContaining({
    id: "navigation-results",
    kind: "custom",
    identifiers: { view: "results", route: "/results" },
    rect: expect.objectContaining({ width: expect.any(Number), height: expect.any(Number) }),
  }));

  // TraderHarness must not compete with Codex's native Annotation composer.
  await page.evaluate(() => {
    const target = document.querySelector('[data-codex-id="navigation-results"]');
    const range = document.createRange();
    range.selectNodeContents(target);
    const selection = window.getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
    target.dispatchEvent(new MouseEvent("mouseup", { bubbles: true }));
  });
  await expect(page.getByLabel("Codex 页面选择")).toHaveCount(0);
  await expect(page.locator(".codex-selection-dock")).toHaveCount(0);
});
