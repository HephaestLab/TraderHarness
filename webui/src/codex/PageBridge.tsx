import {
  createContext,
  type ReactNode,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
} from "react";
import { useLocation, useNavigate } from "react-router-dom";

type JsonObject = Record<string, unknown>;

export interface CodexPageSnapshot {
  schema_version: 1;
  product: "TraderHarness";
  title: string;
  route: string;
  href: string;
  query: Record<string, string>;
  page: JsonObject;
  integration: {
    surface: "codex_builtin_browser" | "web_browser";
    site_tools_available: boolean;
    interaction: "codex_native_annotation";
  };
}

export interface RegisteredSiteTool {
  name: string;
  description: string;
  inputSchema: JsonObject;
  annotations?: JsonObject;
  execute: (input: JsonObject) => unknown | Promise<unknown>;
}

interface ModelContextHost {
  registerTool: (tool: RegisteredSiteTool) => void | Promise<void>;
}

declare global {
  interface Document {
    modelContext?: ModelContextHost;
  }
}

interface CodexPageContextValue {
  siteToolsAvailable: boolean;
  setPageDetails: (details: JsonObject) => void;
}

interface VisibleContextItem {
  id: string;
  kind: string;
  label: string;
  identifiers: JsonObject;
  payload: unknown;
  visible_text: string;
  rect: {
    x: number;
    y: number;
    width: number;
    height: number;
    page_x: number;
    page_y: number;
  };
}

const VIEW_PATHS = {
  dashboard: "/",
  agents: "/agents",
  live: "/live",
  paper: "/paper",
  paper_accounts: "/paper/accounts",
  experiments: "/experiments",
  results: "/results",
  compare: "/compare",
  showcase: "/showcase",
  settings: "/settings",
  data: "/data",
} as const;

const RESULT_TABS = new Set(["review", "securities", "overview", "decisions", "trades"]);
const FALLBACK_CONTEXT: CodexPageContextValue = {
  siteToolsAvailable: false,
  setPageDetails: () => undefined,
};
const CodexPageContext = createContext<CodexPageContextValue>(FALLBACK_CONTEXT);
let latestSnapshot: CodexPageSnapshot | null = null;
let navigateOnPage: ((href: string) => void) | null = null;
let registeredHost: ModelContextHost | null = null;

function bounded(value: unknown, depth = 0): unknown {
  if (depth > 5) return "[depth limit]";
  if (typeof value === "string") return value.slice(0, 4_000);
  if (value == null || typeof value === "number" || typeof value === "boolean") return value;
  if (Array.isArray(value)) return value.slice(0, 100).map((item) => bounded(item, depth + 1));
  if (typeof value === "object") {
    return Object.fromEntries(
      Object.entries(value as JsonObject)
        .slice(0, 100)
        .map(([key, item]) => [key, bounded(item, depth + 1)]),
    );
  }
  return String(value).slice(0, 4_000);
}

function dataObject(element: Element, name: string): JsonObject {
  const value = element.getAttribute(name);
  if (!value) return {};
  try {
    const parsed = JSON.parse(value);
    return parsed && typeof parsed === "object" && !Array.isArray(parsed) ? parsed : {};
  } catch {
    return {};
  }
}

function elementContext(element: Element): Omit<VisibleContextItem, "rect" | "visible_text"> {
  const kind = element.getAttribute("data-codex-kind") || "custom";
  const id = element.getAttribute("data-codex-id") || `${kind}-visible`;
  const label = element.getAttribute("data-codex-label") || element.textContent?.trim().slice(0, 240) || id;
  return {
    kind,
    id,
    label,
    identifiers: dataObject(element, "data-codex-identifiers"),
    payload: bounded(dataObject(element, "data-codex-payload")),
  };
}

function collectVisibleContext(): VisibleContextItem[] {
  const viewportWidth = window.innerWidth;
  const viewportHeight = window.innerHeight;
  const seen = new Set<string>();
  const items: VisibleContextItem[] = [];
  for (const element of document.querySelectorAll<HTMLElement>("[data-codex-id]")) {
    const context = elementContext(element);
    if (seen.has(context.id)) continue;
    const rect = element.getBoundingClientRect();
    const visible = rect.width > 0
      && rect.height > 0
      && rect.right > 0
      && rect.bottom > 0
      && rect.left < viewportWidth
      && rect.top < viewportHeight;
    if (!visible) continue;
    seen.add(context.id);
    items.push({
      ...context,
      visible_text: (element.innerText || element.textContent || "").trim().slice(0, 500),
      rect: {
        x: Math.round(rect.left),
        y: Math.round(rect.top),
        width: Math.round(rect.width),
        height: Math.round(rect.height),
        page_x: Math.round(rect.left + window.scrollX),
        page_y: Math.round(rect.top + window.scrollY),
      },
    });
    if (items.length >= 100) break;
  }
  return items;
}

function visibleContextResponse() {
  const items = collectVisibleContext();
  return {
    success: true,
    route: latestSnapshot?.route ?? window.location.pathname,
    href: window.location.href,
    viewport: {
      width: window.innerWidth,
      height: window.innerHeight,
      scroll_x: Math.round(window.scrollX),
      scroll_y: Math.round(window.scrollY),
    },
    count: items.length,
    items: bounded(items),
    annotation_guidance: "Codex native Annotation is the authoritative visual selection. Match its element or dragged area to these currently visible structured objects using label, visible_text, identifiers, and viewport rect.",
  };
}

function buildNavigation(input: JsonObject): string {
  const view = String(input.view || "dashboard") as keyof typeof VIEW_PATHS;
  const path = VIEW_PATHS[view] ?? VIEW_PATHS.dashboard;
  const query = new URLSearchParams();
  const resultFile = String(input.result_file || "");
  const runId = String(input.run_id || "");
  const paperSession = String(input.paper_session_id || "");
  const paperAccount = String(input.paper_account_id || "");
  const experiment = String(input.experiment_id || "");
  const agentId = String(input.agent_id || "");
  const tab = String(input.tab || "");
  if (view === "results" && resultFile) query.set("file", resultFile);
  if (view === "live" && runId) query.set("run", runId);
  if (view === "paper" && paperSession) query.set("session", paperSession);
  if (view === "paper_accounts" && paperAccount) query.set("account", paperAccount);
  if (view === "experiments" && experiment) query.set("experiment", experiment);
  if (view === "results" && agentId) query.set("agent", agentId);
  if (view === "results" && RESULT_TABS.has(tab)) query.set("tab", tab);
  return `${path}${query.size ? `?${query.toString()}` : ""}`;
}

function toolDefinitions(): RegisteredSiteTool[] {
  return [
    {
      name: "lookup_traderharness_context",
      description: "Read the current TraderHarness route, filters, active run or result, page state, and Codex integration state. Use this before answering a question about the live workbench.",
      inputSchema: { type: "object", properties: {}, additionalProperties: false },
      annotations: { readOnlyHint: true },
      execute: async () => ({
        ...bounded(latestSnapshot) as JsonObject,
        visible_context_count: collectVisibleContext().length,
      }),
    },
    {
      name: "list_traderharness_visible_context",
      description: "List the currently visible TraderHarness trades, securities, decisions, tool calls, events, results, and navigation objects with canonical identifiers, bounded evidence, and viewport rectangles. Use this to correlate a Codex native Annotation with exact auditable objects.",
      inputSchema: { type: "object", properties: {}, additionalProperties: false },
      annotations: { readOnlyHint: true },
      execute: async () => visibleContextResponse(),
    },
    {
      name: "navigate_traderharness",
      description: "Navigate the current TraderHarness page to an existing workbench view. This changes only the local UI route and never starts a run or places an order.",
      inputSchema: {
        type: "object",
        properties: {
          view: { type: "string", enum: Object.keys(VIEW_PATHS) },
          result_file: { type: "string", description: "Result filename from the visible result catalog." },
          run_id: { type: "string", description: "Backtest run id from the visible run catalog." },
          paper_session_id: { type: "string", description: "Paper-session id from the visible session catalog." },
          paper_account_id: { type: "string", description: "Continuous paper account id from the visible account catalog." },
          experiment_id: { type: "string", description: "Optimization experiment id from the visible experiment catalog." },
          agent_id: { type: "string", description: "Agent id to focus inside a result." },
          tab: { type: "string", enum: [...RESULT_TABS] },
        },
        required: ["view"],
        additionalProperties: false,
      },
      annotations: { readOnlyHint: false, destructiveHint: false, idempotentHint: true },
      execute: async (input) => {
        const href = buildNavigation(input);
        if (!navigateOnPage) return { success: false, error: "TraderHarness navigation is not mounted." };
        navigateOnPage(href);
        return { success: true, href, verification: "The current SPA route was updated." };
      },
    },
    {
      name: "focus_traderharness_item",
      description: "Scroll to and temporarily highlight a currently rendered TraderHarness trade, security, decision, tool call, event, or result using an exact id from list_traderharness_visible_context.",
      inputSchema: {
        type: "object",
        properties: { item_id: { type: "string", minLength: 1, maxLength: 256 } },
        required: ["item_id"],
        additionalProperties: false,
      },
      annotations: { readOnlyHint: false, destructiveHint: false, idempotentHint: true },
      execute: async (input) => {
        const itemId = String(input.item_id || "");
        const element = [...document.querySelectorAll<HTMLElement>("[data-codex-id]")]
          .find((candidate) => candidate.dataset.codexId === itemId);
        if (!element) {
          return {
            success: false,
            error: `No rendered TraderHarness item has data-codex-id '${itemId}'.`,
            correction: "Navigate to the relevant result tab, call list_traderharness_visible_context, then retry with an exact returned id.",
          };
        }
        element.scrollIntoView({ behavior: "smooth", block: "center", inline: "nearest" });
        element.classList.add("codex-focus-highlight");
        window.setTimeout(() => element.classList.remove("codex-focus-highlight"), 3_000);
        const context = elementContext(element);
        return { success: true, item_id: itemId, ...context };
      },
    },
  ];
}

async function registerSiteTools(host: ModelContextHost): Promise<void> {
  if (registeredHost === host) return;
  registeredHost = host;
  for (const tool of toolDefinitions()) await host.registerTool(tool);
}

export function useCodexPage(): CodexPageContextValue {
  return useContext(CodexPageContext);
}

export function CodexPageProvider({ children }: { children: ReactNode }) {
  const location = useLocation();
  const navigate = useNavigate();
  const [pageDetails, setPageDetailsState] = useState<JsonObject>({});
  const [siteToolsAvailable, setSiteToolsAvailable] = useState(false);

  const setPageDetails = useCallback((details: JsonObject) => setPageDetailsState(bounded(details) as JsonObject), []);
  const query = useMemo(
    () => Object.fromEntries(new URLSearchParams(location.search).entries()),
    [location.search],
  );
  latestSnapshot = {
    schema_version: 1,
    product: "TraderHarness",
    title: document.title,
    route: location.pathname,
    href: window.location.href,
    query,
    page: pageDetails,
    integration: {
      surface: document.modelContext ? "codex_builtin_browser" : "web_browser",
      site_tools_available: siteToolsAvailable,
      interaction: "codex_native_annotation",
    },
  };
  navigateOnPage = navigate;

  useEffect(() => {
    const host = document.modelContext;
    if (!host?.registerTool) return;
    setSiteToolsAvailable(true);
    void registerSiteTools(host).catch(() => setSiteToolsAvailable(false));
  }, []);

  useEffect(() => {
    setPageDetailsState({});
  }, [location.pathname]);

  const value = useMemo<CodexPageContextValue>(
    () => ({ siteToolsAvailable, setPageDetails }),
    [setPageDetails, siteToolsAvailable],
  );

  return <CodexPageContext.Provider value={value}>{children}</CodexPageContext.Provider>;
}
