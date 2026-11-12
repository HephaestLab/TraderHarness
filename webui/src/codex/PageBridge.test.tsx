import { render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, useLocation } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  CodexPageProvider,
  type RegisteredSiteTool,
} from "./PageBridge";

function Probe() {
  const location = useLocation();
  return (
    <main>
      <span data-testid="route">{location.pathname}{location.search}</span>
      <article
        data-codex-kind="trade"
        data-codex-id="trade-7"
        data-codex-label="D18 公司-031 买入"
        data-codex-identifiers={JSON.stringify({
          result_file: "demo_result.json",
          agent_id: "dragon",
          trade_id: "trade-7",
        })}
        data-codex-payload={JSON.stringify({ side: "buy", price: 12.35 })}
      >
        交易证据：12.35 元买入
      </article>
    </main>
  );
}

describe("CodexPageProvider", () => {
  const tools = new Map<string, RegisteredSiteTool>();

  beforeEach(() => {
    tools.clear();
    Object.defineProperty(document, "modelContext", {
      configurable: true,
      value: {
        registerTool: vi.fn(async (tool: RegisteredSiteTool) => {
          tools.set(tool.name, tool);
        }),
      },
    });
  });

  afterEach(() => {
    Reflect.deleteProperty(document, "modelContext");
    vi.restoreAllMocks();
  });

  it("registers the native-annotation semantic tools and lists bounded visible objects", async () => {
    render(
      <MemoryRouter initialEntries={["/results?file=demo_result.json"]}>
        <CodexPageProvider><Probe /></CodexPageProvider>
      </MemoryRouter>,
    );
    const trade = screen.getByText("交易证据：12.35 元买入");
    trade.getBoundingClientRect = () => ({
      x: 120,
      y: 180,
      left: 120,
      top: 180,
      right: 540,
      bottom: 228,
      width: 420,
      height: 48,
      toJSON: () => ({}),
    });

    await waitFor(() => expect(tools.has("list_traderharness_visible_context")).toBe(true));
    expect([...tools.keys()]).toEqual([
      "lookup_traderharness_context",
      "list_traderharness_visible_context",
      "navigate_traderharness",
      "focus_traderharness_item",
    ]);

    const context = await tools.get("lookup_traderharness_context")!.execute({});
    expect(context).toMatchObject({
      route: "/results",
      query: { file: "demo_result.json" },
      visible_context_count: 1,
      integration: { interaction: "codex_native_annotation" },
    });

    const visible = await tools.get("list_traderharness_visible_context")!.execute({});
    expect(visible).toMatchObject({
      success: true,
      count: 1,
      items: [{
        kind: "trade",
        id: "trade-7",
        identifiers: {
          result_file: "demo_result.json",
          agent_id: "dragon",
          trade_id: "trade-7",
        },
        payload: { side: "buy", price: 12.35 },
        visible_text: "交易证据：12.35 元买入",
        rect: { x: 120, y: 180, width: 420, height: 48 },
      }],
    });
    expect(screen.queryByLabelText("Codex 页面选择")).not.toBeInTheDocument();
  });

  it("lets Codex navigate the same live page and focus an auditable item", async () => {
    const scrollIntoView = vi.fn();
    Object.defineProperty(Element.prototype, "scrollIntoView", {
      configurable: true,
      value: scrollIntoView,
    });
    render(
      <MemoryRouter initialEntries={["/"]}>
        <CodexPageProvider><Probe /></CodexPageProvider>
      </MemoryRouter>,
    );

    await waitFor(() => expect(tools.has("navigate_traderharness")).toBe(true));
    await tools.get("navigate_traderharness")!.execute({
      view: "results",
      result_file: "demo_result.json",
      agent_id: "dragon",
      tab: "trades",
    });
    await waitFor(() => expect(screen.getByTestId("route")).toHaveTextContent(
      "/results?file=demo_result.json&agent=dragon&tab=trades",
    ));

    const focused = await tools.get("focus_traderharness_item")!.execute({ item_id: "trade-7" });
    expect(focused).toMatchObject({
      success: true,
      item_id: "trade-7",
      kind: "trade",
      identifiers: { trade_id: "trade-7" },
      payload: { side: "buy", price: 12.35 },
    });
    expect(scrollIntoView).toHaveBeenCalled();
    expect(screen.queryByLabelText("Codex 页面选择")).not.toBeInTheDocument();
  });
});
