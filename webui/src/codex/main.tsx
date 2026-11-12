import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { CodexWorkbench } from "./Workbench";
import "./styles.css";

const root = document.getElementById("root");
if (!root) throw new Error("TraderHarness Codex UI root is missing");

createRoot(root).render(
  <StrictMode>
    <CodexWorkbench />
  </StrictMode>,
);
