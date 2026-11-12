import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";
import { Shell } from "./components/Shell";
import { ToastProvider } from "./components/Toast";
import { CodexPageProvider } from "./codex/PageBridge";
import { Agents } from "./pages/Agents";
import { Compare } from "./pages/Compare";
import { Dashboard } from "./pages/Dashboard";
import { LiveRun } from "./pages/LiveRun";
import { PaperTrading } from "./pages/PaperTrading";
import { PaperAccounts } from "./pages/PaperAccounts";
import { Experiments } from "./pages/Experiments";
import { Results } from "./pages/Results";
import { Settings } from "./pages/Settings";
import { Showcase } from "./pages/Showcase";
import { Data } from "./pages/Data";

export default function App() {
  return (
    <BrowserRouter>
      <CodexPageProvider>
        <ToastProvider>
          <Routes>
            <Route element={<Shell />}>
              <Route index element={<Dashboard />} />
              <Route path="backtests/new" element={<Dashboard setup />} />
              <Route path="live" element={<LiveRun />} />
              <Route path="paper" element={<PaperTrading />} />
              <Route path="paper/accounts" element={<PaperAccounts />} />
              <Route path="paper/daily" element={<PaperTrading />} />
              <Route path="experiments" element={<Experiments />} />
              <Route path="results" element={<Results />} />
              <Route path="compare" element={<Compare />} />
              <Route path="agents" element={<Agents />} />
              <Route path="settings" element={<Settings />} />
              <Route path="data" element={<Data />} />
              <Route path="showcase" element={<Showcase />} />
              <Route path="*" element={<Navigate to="/" replace />} />
            </Route>
          </Routes>
        </ToastProvider>
      </CodexPageProvider>
    </BrowserRouter>
  );
}
