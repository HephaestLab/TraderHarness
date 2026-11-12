"""In-process localhost WebUI server shared with the Codex MCP session."""

from __future__ import annotations

import json
import os
import socket
import threading
import time
from typing import Any
from urllib.parse import quote, urlparse
from urllib.request import urlopen

from traderharness.codex.gateway import ExternalProtocolError


def configured_web_base_url() -> str:
    configured = os.environ.get("TRADERHARNESS_WEB_URL", "http://127.0.0.1:8000").rstrip("/")
    parsed = urlparse(configured)
    if parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
        raise ExternalProtocolError(
            "invalid_web_workbench_url",
            "TRADERHARNESS_WEB_URL must be an http:// localhost URL",
            retryable=False,
        )
    return configured


class CodexWebWorkbenchServer:
    """Serve the full React app from the MCP process so both surfaces share state."""

    def __init__(self, manager: Any, *, base_url: str | None = None) -> None:
        self._manager = manager
        self._configured_url = (base_url or configured_web_base_url()).rstrip("/")
        self._base_url: str | None = None
        self._server: Any | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.RLock()

    def describe(self, *, run_id: str = "", result_file: str = "") -> dict[str, Any]:
        base = self._base_url or self._configured_url
        return self._payload(
            base,
            ready=bool(self._base_url and self._healthy(base)),
            started=False,
            run_id=run_id,
            result_file=result_file,
        )

    def ensure_started(self, *, run_id: str = "", result_file: str = "") -> dict[str, Any]:
        with self._lock:
            if self._base_url and self._healthy(self._base_url):
                return self._payload(self._base_url, ready=True, started=False, run_id=run_id, result_file=result_file)
            try:
                import uvicorn
            except ImportError as exc:
                raise ExternalProtocolError(
                    "web_dependencies_missing",
                    "The full TraderHarness WebUI needs the optional UI dependencies.",
                    retryable=False,
                    details={"install": "pip install -e '.[ui,codex]'"},
                ) from exc
            from traderharness.server.app import create_app

            parsed = urlparse(self._configured_url)
            # Bind the managed server to IPv4 even when the configured URL uses ::1.
            # This keeps generated browser links valid and avoids unbracketed IPv6 URLs.
            host = "127.0.0.1"
            preferred_port = parsed.port or 8000
            port = self._available_port(host, preferred_port)
            app = create_app(codex_manager=self._manager)
            config = uvicorn.Config(
                app,
                host=host,
                port=port,
                log_level="warning",
                access_log=False,
            )
            self._server = uvicorn.Server(config)
            self._thread = threading.Thread(
                target=self._server.run,
                name=f"traderharness-codex-web-{port}",
                daemon=True,
            )
            self._thread.start()
            base = f"http://{host}:{port}"
            deadline = time.monotonic() + 15.0
            while time.monotonic() < deadline:
                if self._healthy(base):
                    self._base_url = base
                    return self._payload(base, ready=True, started=True, run_id=run_id, result_file=result_file)
                if self._thread and not self._thread.is_alive():
                    break
                time.sleep(0.1)
            raise ExternalProtocolError(
                "web_workbench_start_failed",
                "The localhost TraderHarness WebUI did not become ready within 15 seconds.",
                retryable=True,
                details={"base_url": base},
            )

    @staticmethod
    def _available_port(host: str, preferred: int) -> int:
        for port in range(preferred, preferred + 20):
            family = socket.AF_INET6 if host == "::1" else socket.AF_INET
            with socket.socket(family, socket.SOCK_STREAM) as candidate:
                candidate.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                try:
                    candidate.bind((host, port))
                except OSError:
                    continue
                return port
        raise ExternalProtocolError(
            "web_workbench_port_unavailable",
            f"No free localhost port was found in {preferred}-{preferred + 19}.",
            retryable=True,
        )

    @staticmethod
    def _healthy(base_url: str) -> bool:
        try:
            with urlopen(f"{base_url}/api/health", timeout=0.35) as response:  # noqa: S310 - localhost only
                payload = json.loads(response.read().decode("utf-8"))
            return payload.get("service") == "traderharness" and payload.get("status") == "ok"
        except (OSError, ValueError, json.JSONDecodeError):
            return False

    @staticmethod
    def _payload(
        base_url: str,
        *,
        ready: bool,
        started: bool,
        run_id: str,
        result_file: str,
    ) -> dict[str, Any]:
        url = f"{base_url}/"
        if result_file:
            url = f"{base_url}/results?file={quote(result_file)}"
        elif run_id:
            url = f"{base_url}/live?run={quote(run_id)}"
        return {
            "success": True,
            "ready": ready,
            "started": started,
            "surface": "codex_builtin_browser",
            "base_url": base_url,
            "url": url,
            "run_url": f"{base_url}/live?run={quote(run_id)}" if run_id else None,
            "result_url": f"{base_url}/results?file={quote(result_file)}" if result_file else None,
            "site_tools": [
                "lookup_traderharness_context",
                "list_traderharness_visible_context",
                "navigate_traderharness",
                "focus_traderharness_item",
            ],
        }
