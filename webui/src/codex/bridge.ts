import type { WorkspaceSnapshot } from "./types";

type Subscriber = (snapshot: WorkspaceSnapshot) => void;
type Pending = { resolve: (value: unknown) => void; reject: (error: Error) => void };

const subscribers = new Set<Subscriber>();
const pending = new Map<number, Pending>();
let nextRequestId = 1;
let latestSnapshot = window.openai?.toolOutput;

function isSnapshot(value: unknown): value is WorkspaceSnapshot {
  return Boolean(value && typeof value === "object" && "schema_version" in value);
}

function structuredContent(value: unknown): unknown {
  if (!value || typeof value !== "object") return value;
  const envelope = value as Record<string, unknown>;
  return envelope.structuredContent ?? envelope.structured_content ?? value;
}

function publish(value: unknown) {
  const candidate = structuredContent(value);
  if (!isSnapshot(candidate)) return;
  latestSnapshot = candidate;
  subscribers.forEach((subscriber) => subscriber(candidate));
}

window.addEventListener(
  "message",
  (event: MessageEvent) => {
    if (event.source !== window.parent) return;
    const message = event.data as Record<string, unknown> | null;
    if (!message || message.jsonrpc !== "2.0") return;
    if (typeof message.id === "number" && pending.has(message.id)) {
      const request = pending.get(message.id)!;
      pending.delete(message.id);
      if (message.error) request.reject(new Error(JSON.stringify(message.error)));
      else request.resolve(message.result);
      return;
    }
    if (message.method === "ui/notifications/tool-result") {
      publish(message.params);
    }
  },
  { passive: true },
);

function request(method: string, params: Record<string, unknown>): Promise<unknown> {
  const id = nextRequestId++;
  window.parent.postMessage({ jsonrpc: "2.0", id, method, params }, "*");
  return new Promise((resolve, reject) => {
    const timeout = window.setTimeout(() => {
      pending.delete(id);
      reject(new Error(`Host request timed out: ${method}`));
    }, 30_000);
    pending.set(id, {
      resolve: (value) => {
        window.clearTimeout(timeout);
        resolve(value);
      },
      reject: (error) => {
        window.clearTimeout(timeout);
        reject(error);
      },
    });
  });
}

export function subscribeSnapshots(subscriber: Subscriber): () => void {
  subscribers.add(subscriber);
  if (latestSnapshot) subscriber(latestSnapshot);
  return () => subscribers.delete(subscriber);
}

export function getInitialSnapshot(): WorkspaceSnapshot | undefined {
  return latestSnapshot;
}

export async function callTool(
  name: string,
  arguments_: Record<string, unknown>,
): Promise<unknown> {
  const result = window.openai?.callTool
    ? await window.openai.callTool(name, arguments_)
    : await request("tools/call", { name, arguments: arguments_ });
  publish(result);
  return structuredContent(result);
}

export async function sendFollowUp(prompt: string): Promise<void> {
  if (window.openai?.sendFollowUpMessage) {
    await window.openai.sendFollowUpMessage({ prompt, scrollToBottom: true });
    return;
  }
  await request("ui/message", {
    content: [{ type: "text", text: prompt }],
  });
}

export async function requestFullscreen(): Promise<void> {
  if (window.openai?.requestDisplayMode) {
    await window.openai.requestDisplayMode({ mode: "fullscreen" });
  }
}

export async function requestPictureInPicture(): Promise<void> {
  if (window.openai?.requestDisplayMode) {
    await window.openai.requestDisplayMode({ mode: "pip" });
  }
}

export function persistUiState(state: Record<string, unknown>): void {
  window.openai?.setWidgetState?.(state);
}
