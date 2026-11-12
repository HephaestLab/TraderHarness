"""Local Skill runtime: a persistent engine behind a small JSON command surface."""

from __future__ import annotations

import asyncio
import hmac
import inspect
import json
import os
import secrets
import socket
import subprocess
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from traderharness import __version__
from traderharness.core.checkpoint import atomic_write
from traderharness.paths import codex_dir

OPERATIONS = frozenset(
    {
        "inspect_runtime",
        "get_data_inventory",
        "check_data_coverage",
        "plan_data_pull",
        "plan_latest_data_pull",
        "start_data_pull",
        "list_data_jobs",
        "get_data_job",
        "control_data_job",
        "get_execution_models",
        "get_executor_state",
        "start_background_backtest",
        "control_executor_job",
        "get_workspace_state",
        "launch_full_workbench",
        "create_backtest",
        "check_backtest_data",
        "get_run_state",
        "get_current_phase",
        "call_agent_tool",
        "submit_decision_summary",
        "checkpoint_run",
        "resume_from_checkpoint",
        "pause_run",
        "resume_run",
        "cancel_run",
        "audit_run",
        "open_result",
        "create_agent_version",
        "get_agent_card",
        "compare_agent_versions",
        "list_agent_versions",
        "create_paper_account",
        "list_paper_accounts",
        "get_paper_account",
        "get_paper_execution_epochs",
        "stage_paper_execution_epoch",
        "get_paper_interruption_preview",
        "acknowledge_paper_interruption",
        "get_paper_review",
        "resume_paper_account",
        "recover_paper_account",
        "pause_paper_account",
        "get_paper_phase",
        "call_paper_tool",
        "create_experiment",
        "get_experiment",
        "list_experiments",
        "propose_experiment_candidate",
        "start_experiment_run",
        "finish_experiment_run",
        "build_run_review",
        "export_run_share",
        "record_experiment_review",
        "conclude_experiment",
    }
)


def create_runtime_app(*, token: str, base_url: str, manager=None, on_shutdown=None):
    from fastapi import FastAPI, HTTPException
    from fastapi import Request as APIRequest
    from starlette.concurrency import run_in_threadpool

    from traderharness.codex.gateway import ExternalProtocolError
    from traderharness.codex.session import CodexSessionManager
    from traderharness.codex.web_app import CodexWebWorkbenchServer
    from traderharness.server.app import create_app

    sessions = manager or CodexSessionManager()
    sessions._web_workbench = CodexWebWorkbenchServer(sessions, base_url=base_url)
    sessions._web_workbench._base_url = base_url

    def prepare_shutdown():
        # Share the creation/resume lock, so an in-flight operation cannot start
        # another runner after the shutdown snapshot has been collected.
        with sessions._lock:
            if sessions._shutting_down:
                return
            sessions._shutting_down = True
            active = list(sessions._runs.values())
        workbench_app.state.paper_accounts.shutdown()
        for run in active:
            if getattr(run.runner, "running", False):
                run.runner.interrupt()

    @asynccontextmanager
    async def lifespan(app):
        workbench_app.state.paper_accounts.recover_running()
        try:
            yield
        finally:
            prepare_shutdown()

    app = FastAPI(title="TraderHarness Skill Runtime", docs_url=None, redoc_url=None, lifespan=lifespan)
    app.state.codex_manager = sessions
    app.state.prepare_shutdown = prepare_shutdown

    @app.middleware("http")
    async def protect_runtime(request, call_next):
        from starlette.responses import JSONResponse

        if (sessions._shutting_down and request.method not in {"GET", "HEAD"}
                and request.url.path != "/runtime/shutdown"):
            return JSONResponse(
                {"success": False, "error": "Local runtime is stopping", "error_code": "runtime_stopping"},
                status_code=503,
            )
        if request.url.path.startswith("/runtime/"):
            if request.headers.get("origin") not in {None, base_url}:
                return JSONResponse({"success": False, "error": "Origin is not allowed"}, status_code=403)
            if not hmac.compare_digest(request.headers.get("authorization", ""), f"Bearer {token}"):
                return JSONResponse({"success": False, "error": "Local runtime token required"}, status_code=401)
        return await call_next(request)

    @app.get("/runtime/health")
    def health():
        from traderharness.tools.contracts import CURRENT_TOOL_CONTRACT_VERSION

        return {
            "success": True,
            "service": "traderharness-skill",
            "protocol_version": 1,
            "tool_contract_version": CURRENT_TOOL_CONTRACT_VERSION,
            "version": __version__,
            "pid": os.getpid(),
            "base_url": base_url,
        }

    @app.get("/runtime/operations")
    def operations():
        return {
            "success": True,
            "operations": {name: str(inspect.signature(getattr(sessions, name))) for name in sorted(OPERATIONS)},
        }

    # Set the annotation explicitly: FastAPI cannot resolve a local import under
    # postponed annotations when registering a nested route.
    async def call(request):
        raw = await request.body()
        if len(raw) > 2_000_000:
            raise HTTPException(413, "Request exceeds 2 MB")
        try:
            payload = json.loads(raw)
            operation = payload["operation"]
            arguments = payload.get("arguments", {})
            if operation not in OPERATIONS or not isinstance(arguments, dict):
                raise ValueError("Unknown operation or invalid arguments; read /runtime/operations")
            method = getattr(sessions, operation)
            inspect.signature(method).bind(**arguments)
        except (ValueError, KeyError, TypeError) as exc:
            raise HTTPException(400, str(exc)) from exc
        try:
            result = await run_in_threadpool(method, **arguments)
            return sessions._json_safe_value(result)
        except ExternalProtocolError as exc:
            return exc.to_dict()
        except (ValueError, OSError, RuntimeError) as exc:
            return {"success": False, "error": str(exc), "error_code": "runtime_error", "retryable": False}

    call.__annotations__["request"] = APIRequest
    app.post("/runtime/call")(call)

    @app.post("/runtime/shutdown")
    def shutdown():
        # Wake blocked engine and WebSocket waits before uvicorn drains tasks;
        # lifespan teardown is too late to break that dependency.
        prepare_shutdown()
        if on_shutdown:
            on_shutdown()
        return {"success": True, "status": "stopping"}

    workbench_app = create_app(codex_manager=sessions, paper_accounts=sessions.paper_accounts)
    app.mount("/", workbench_app)
    return app


def descriptor_path() -> Path:
    return codex_dir() / "runtime.json"


def read_descriptor() -> dict:
    data = json.loads(descriptor_path().read_text(encoding="utf-8"))
    parsed = urlparse(data["base_url"])
    if parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or not parsed.port or parsed.username:
        raise ValueError("Runtime descriptor must point to an IPv4 localhost service")
    return data


def request_runtime(path: str, payload: dict | None = None, *, timeout: float = 40) -> dict:
    descriptor = read_descriptor()
    request = Request(
        descriptor["base_url"] + path,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None,
        headers={"Authorization": f"Bearer {descriptor['token']}", "Content-Type": "application/json"},
    )
    try:
        with urlopen(request, timeout=timeout) as response:  # noqa: S310 - validated localhost descriptor
            return json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        raise RuntimeError(f"Local runtime returned HTTP {exc.code}") from exc


def runtime_status() -> dict:
    try:
        state = request_runtime("/runtime/health", timeout=0.5)
        if state.get("service") != "traderharness-skill" or state.get("protocol_version") != 1:
            raise ValueError("Incompatible runtime protocol")
        return state
    except (OSError, ValueError, KeyError, RuntimeError):
        return {"success": False, "status": "not_running"}


def _require_matching_service(state: dict) -> None:
    from traderharness.tools.contracts import CURRENT_TOOL_CONTRACT_VERSION

    if (state.get("tool_contract_version") != CURRENT_TOOL_CONTRACT_VERSION
            or state.get("version") != __version__):
        raise RuntimeError(
            "A different local runtime version is still running. Preserve its runs and stop it before "
            "starting this version, or use a separate TRADERHARNESS_HOME for an isolated test."
        )


def ensure_runtime() -> dict:
    from traderharness.core.lease import FileLease

    state = runtime_status()
    if state.get("success"):
        _require_matching_service(state)
        return state
    root = codex_dir()
    root.mkdir(parents=True, exist_ok=True)
    log_path = root / "runtime.log"
    starter = FileLease(root / "runtime-start.lock")
    owns_start = False
    process = None
    deadline = time.monotonic() + 20
    try:
        while time.monotonic() < deadline:
            state = runtime_status()
            if state.get("success"):
                _require_matching_service(state)
                return {**state, "started": process is not None}
            if not owns_start:
                try:
                    starter.acquire()
                    owns_start = True
                except RuntimeError:
                    # A concurrent helper owns startup; wait for its service.
                    pass
            if owns_start and process is None:
                service_lease = FileLease(root / "runtime.lock")
                try:
                    service_lease.acquire()
                except RuntimeError:
                    # A short health timeout does not mean the owner is dead.
                    # In particular a heavy replay must not launch a rival.
                    pass
                else:
                    service_lease.release()
                    kwargs = ({"creationflags": subprocess.CREATE_NO_WINDOW}
                              if os.name == "nt" else {"start_new_session": True})
                    env = {**os.environ, "PYTHONHASHSEED": "0", "PYTHONIOENCODING": "utf-8"}
                    with log_path.open("ab") as log:
                        process = subprocess.Popen(
                            [sys.executable, "-m", "traderharness.codex.runtime"],
                            cwd=Path.home(), stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                            env=env, **kwargs,
                        )
            if process is not None and process.poll() is not None:
                # The next health check may find a service started externally.
                state = runtime_status()
                if state.get("success"):
                    _require_matching_service(state)
                    return {**state, "started": False}
                break
            time.sleep(0.1)
    finally:
        starter.release()
    raise RuntimeError(f"Local runtime did not become ready; existing state was preserved. Retry or inspect {log_path}")


def runtime_listener():
    """Keep the local browser address across recovery whenever its port is free."""
    listener = socket.socket()
    reuse_option = socket.SO_EXCLUSIVEADDRUSE if os.name == "nt" else socket.SO_REUSEADDR
    listener.setsockopt(socket.SOL_SOCKET, reuse_option, 1)
    try:
        port = urlparse(read_descriptor()["base_url"]).port
    except (OSError, ValueError, KeyError, RuntimeError):
        port = 0
    try:
        listener.bind(("127.0.0.1", port or 0))
        listener.listen(128)
    except OSError:
        listener.close()
        listener = socket.socket()
        listener.setsockopt(socket.SOL_SOCKET, reuse_option, 1)
        try:
            listener.bind(("127.0.0.1", 0))
            listener.listen(128)
        except BaseException:
            listener.close()
            raise
    return listener


def run_server(server, *, sockets):
    """Serve on a process-local loop without changing the global loop policy.

    CPython's Windows Proactor transport can skip Server._detach() when a
    peer reset makes socket.shutdown() raise during connection_lost. Uvicorn
    then waits forever for its listener to close, even after all ASGI tasks
    have exited. Selector transports avoid that teardown path. This service
    uses Popen plus threads for Codex and owned subprocesses for Playwright;
    it does not require asyncio's Windows subprocess support on this loop.
    """
    if os.name != "nt":
        return server.run(sockets=sockets)
    loop = asyncio.SelectorEventLoop()
    try:
        asyncio.set_event_loop(loop)
        return loop.run_until_complete(server.serve(sockets=sockets))
    finally:
        try:
            # Match asyncio.run's cleanup using public APIs supported by 3.10.
            pending = asyncio.all_tasks(loop)
            for task in pending:
                task.cancel()
            if pending:
                loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            loop.run_until_complete(loop.shutdown_asyncgens())
            loop.run_until_complete(loop.shutdown_default_executor())
        finally:
            asyncio.set_event_loop(None)
            loop.close()


def serve() -> None:
    import uvicorn

    from traderharness._hashseed import ensure_fixed_hash_seed
    from traderharness.core.lease import FileLease

    ensure_fixed_hash_seed()
    lease = FileLease(codex_dir() / "runtime.lock")
    lease.acquire()
    try:
        with runtime_listener() as listener:
            port = listener.getsockname()[1]
            base_url = f"http://127.0.0.1:{port}"
            token = secrets.token_urlsafe(32)
            server = None

            def stop():
                if server is not None:
                    server.should_exit = True

            app = create_runtime_app(token=token, base_url=base_url, on_shutdown=stop)
            class RuntimeServer(uvicorn.Server):
                def handle_exit(self, sig, frame):
                    app.state.prepare_shutdown()
                    super().handle_exit(sig, frame)

            server = RuntimeServer(uvicorn.Config(app, log_level="warning", access_log=False))
            atomic_write(
                descriptor_path(),
                json.dumps({"base_url": base_url, "token": token, "pid": os.getpid(), "protocol_version": 1}).encode(),
            )
            run_server(server, sockets=[listener])
    finally:
        lease.release()


if __name__ == "__main__":
    serve()
