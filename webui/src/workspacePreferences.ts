import { useSyncExternalStore } from "react";
export interface WorkspacePreferences {
  collapsed: boolean;
  layout: "monitor" | "focus";
  office: "small" | "full" | "off";
  colors: "cn" | "global";
  motion: boolean;
}
const defaults: WorkspacePreferences = {
  collapsed: false,
  layout: "monitor",
  office: "small",
  colors: "cn",
  motion: true,
};
const key = "traderharness.workspace.v2";
let cached = "";
let snapshot = defaults;
function read() {
  let raw = "";
  try {
    raw = localStorage.getItem(key) ?? "";
  } catch {
    /* Storage may be unavailable. */
  }
  if (raw !== cached) {
    cached = raw;
    try {
      const value = JSON.parse(raw);
      snapshot = {
        collapsed: value.collapsed === true,
        layout: value.layout === "focus" ? "focus" : "monitor",
        office: ["small", "full", "off"].includes(value.office)
          ? value.office
          : "small",
        colors: value.colors === "global" ? "global" : "cn",
        motion: value.motion !== false,
      };
    } catch {
      snapshot = defaults;
    }
  }
  return snapshot;
}
const subscribe = (notify: () => void) => {
  window.addEventListener("storage", notify);
  window.addEventListener("workspace-preferences", notify);
  return () => {
    window.removeEventListener("storage", notify);
    window.removeEventListener("workspace-preferences", notify);
  };
};
export function setWorkspacePreferences(next: Partial<WorkspacePreferences>) {
  const value = { ...read(), ...next };
  try {
    localStorage.setItem(key, JSON.stringify(value));
  } catch {
    snapshot = value;
  }
  window.dispatchEvent(new Event("workspace-preferences"));
}
export const useWorkspacePreferences = () =>
  useSyncExternalStore(subscribe, read);
