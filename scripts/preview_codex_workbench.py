"""Preview the bundled MCP Apps workbench in a tiny local host simulator."""

from __future__ import annotations

import argparse
import base64
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from traderharness.codex.session import CodexSessionManager
from traderharness.codex.workbench import load_workbench_html


def _encoded(value: object) -> str:
    payload = json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    ).encode()
    return base64.b64encode(payload).decode("ascii")


def build_preview(*, result_file: str = "") -> bytes:
    """Return a browser page with the same host globals used by Codex-compatible clients."""
    manager = CodexSessionManager()
    summary = manager.get_workspace_state(result_file=result_file, result_detail="summary")
    selected_file = str((summary.get("selected_result") or {}).get("file") or "")
    trajectory = manager.get_workspace_state(
        result_file=selected_file,
        result_detail="trajectory",
    ) if selected_file else summary
    bridge = f"""
<script>
const decodePreview = (value) => JSON.parse(new TextDecoder().decode(
  Uint8Array.from(atob(value), character => character.charCodeAt(0))
));
const previewSummary = decodePreview("{_encoded(summary)}");
const previewTrajectory = decodePreview("{_encoded(trajectory)}");
window.openai = {{
  toolOutput: previewSummary,
  widgetState: {{}},
  async callTool(name, args) {{
    const value = name === "get_workspace_state" && args?.result_detail === "trajectory"
      ? previewTrajectory : previewSummary;
    return {{ structuredContent: value }};
  }},
  async sendFollowUpMessage(input) {{
    window.__previewFollowUp = input;
    return {{}};
  }},
  async requestDisplayMode(input) {{
    window.__previewDisplayMode = input;
    return input;
  }},
  setWidgetState(state) {{ this.widgetState = state; }},
  notifyIntrinsicHeight() {{}},
}};
</script>
"""
    html = load_workbench_html().replace("</head>", f"{bridge}</head>", 1)
    return html.encode("utf-8")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", default=8013, type=int)
    parser.add_argument("--result-file", default="")
    args = parser.parse_args()
    page = build_preview(result_file=args.result_file)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 - stdlib handler contract
            if self.path.rstrip("/"):
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(page)))
            self.end_headers()
            self.wfile.write(page)

        def log_message(self, format: str, *values: object) -> None:
            return

    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"TraderHarness Codex workbench preview: http://{args.host}:{args.port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
