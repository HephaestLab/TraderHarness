from __future__ import annotations

import asyncio
import faulthandler
import hashlib
import json
import multiprocessing
import os
import socket
import threading
import time
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from types import MethodType, SimpleNamespace
from urllib.request import Request, urlopen

import pytest
from fastapi.testclient import TestClient

from traderharness.codex.gateway import DecisionGateway, ExternalProtocolError
from traderharness.codex.runner import CodexBacktestRunner
from traderharness.codex.session import CodexSessionManager
from traderharness.core.lease import FileLease
from traderharness.core.runner import RunConfig


def _runner(tmp_path, *, recover=False):
    gateway = DecisionGateway(
        run_id="run_11111111111111111111111111111111", artifact_dir=tmp_path / "run", max_calls=80, recover=recover,
    )
    config = RunConfig(
        start_date=date(2024, 3, 4), end_date=date(2024, 3, 4),
        agents=[{"id": "a", "name": "A"}],
        codex_model="gpt-6-astra", codex_reasoning_effort="high", max_decision_calls=80,
    )
    runner = CodexBacktestRunner(config, run_id=gateway.run_id, gateway=gateway, artifact_dir=gateway.artifact_dir)

    async def pending(self):
        return await asyncio.to_thread(
            self.gateway.exchange, agent_id="a", messages=[{"role": "user", "content": "masked"}],
            tools=[], phase={"date": "D+0", "phase": "pre_market"},
        )

    runner._async_run = MethodType(pending, runner)
    return runner


@pytest.mark.parametrize("paused", [False, True])
def test_restart_interrupts_pending_exchange_without_cancelling_or_spending(tmp_path, monkeypatch, paused):
    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path / "home"))
    runner = _runner(tmp_path)
    runner.start()
    gateway = runner.gateway
    turn = gateway.wait_for_turn("a", timeout=3)
    if paused:
        gateway.pause()
    before = gateway.actions_path.read_bytes()
    try:
        runner.interrupt()
        runner._thread.join(3)
        assert not runner.running
        assert runner.error is None
        assert runner.result_path is None
        state = gateway.snapshot()
        assert state["status"] == ("paused" if paused else "interrupted")
        assert state["cancel_reason"] is None
        assert state["budget"] == {
            "max_calls": 80, "accepted_calls": 0, "remaining_calls": 80,
            "host_tokens": None, "host_cost": None,
        }
        assert gateway.actions_path.read_bytes().startswith(before)
        records = [json.loads(line) for line in gateway.actions_path.read_text(encoding="utf-8").splitlines()]
        assert records[-1]["type"] == "process_interrupted"
        assert not any(item["type"] in {"cancel_requested", "run_terminal", "response_accepted"} for item in records)
        with pytest.raises(ExternalProtocolError) as rejected:
            gateway.submit_response(
                agent_id="a", phase_token=turn["phase_token"], request_id="late",
                response={"role": "assistant", "content": "late"},
            )
        assert rejected.value.code == "process_interrupted"
        owner = FileLease(gateway.artifact_dir / "owner.lock")
        owner.acquire()
        owner.release()
        recovered = DecisionGateway(
            run_id=gateway.run_id, artifact_dir=gateway.artifact_dir, recover=True, max_calls=80,
        )
        assert recovered.snapshot()["budget"] == state["budget"]
        assert recovered.actions_path.read_bytes() == gateway.actions_path.read_bytes()
    finally:
        if runner.running:
            runner.stop()
            runner._thread.join(3)


def test_runtime_interrupts_before_server_drain_and_keeps_pause_intent(tmp_path, monkeypatch):
    from traderharness.codex.runtime import create_runtime_app

    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path / "home"))
    runner = _runner(tmp_path)
    runner.start()
    runner.gateway.wait_for_turn("a", timeout=3)
    runner.gateway.pause()
    sessions = CodexSessionManager()
    sessions._runs[runner.run_id] = SimpleNamespace(runner=runner, gateway=runner.gateway)
    seen = []
    app = create_runtime_app(
        token="fixture", base_url="http://127.0.0.1:8031", manager=sessions,
        on_shutdown=lambda: seen.append(runner.gateway.snapshot()["status"]),
    )
    try:
        with TestClient(app, base_url="http://127.0.0.1:8031") as client:
            result = client.post("/runtime/shutdown", headers={"Authorization": "Bearer fixture"})
            assert result.status_code == 200
            assert seen == ["paused"]
            runner._thread.join(3)
            assert not runner.running
            assert runner.gateway.snapshot()["cancel_reason"] is None
            assert sessions._shutting_down
            assert client.post(
                "/runtime/call", headers={"Authorization": "Bearer fixture"},
                json={"operation": "inspect_runtime", "arguments": {}},
            ).status_code == 503
        records = [json.loads(line) for line in runner.gateway.actions_path.read_text(encoding="utf-8").splitlines()]
        assert sum(item["type"] == "process_interrupted" for item in records) == 1
        assert not any(item["type"] == "cancel_requested" for item in records)
    finally:
        if runner.running:
            runner.stop()
            runner._thread.join(3)


@pytest.mark.asyncio
async def test_idle_web_events_exit_when_runtime_is_stopping(tmp_path):
    sessions = CodexSessionManager()
    gateway = DecisionGateway(run_id="idle", artifact_dir=tmp_path)
    sessions._runs["idle"] = SimpleNamespace(gateway=gateway)
    sessions._shutting_down = True
    stream = sessions.web_events("idle")
    with pytest.raises(StopAsyncIteration):
        await asyncio.wait_for(anext(stream), timeout=1)


def test_stopping_session_cannot_start_or_restore_another_engine():
    sessions = CodexSessionManager()
    sessions._shutting_down = True
    with pytest.raises(ExternalProtocolError) as create_error:
        sessions.create_backtest(agent_ids=[], start_date="2024-03-04", end_date="2024-03-04")
    assert create_error.value.code == "runtime_stopping"
    with pytest.raises(ExternalProtocolError) as resume_error:
        sessions.resume_run(run_id="run_11111111111111111111111111111111")
    assert resume_error.value.code == "runtime_stopping"


def test_interruption_preserves_accepted_sanitized_prefix_and_deduplication(tmp_path):
    gateway = DecisionGateway(run_id="accepted", artifact_dir=tmp_path, max_calls=80)
    output = {"role": "assistant", "content": "frozen masked decision"}
    messages = [{"role": "user", "content": "masked observation"}]
    worker = threading.Thread(target=lambda: gateway.exchange(
        agent_id="a", messages=messages, tools=[], phase={"phase": "pre_market", "date": "D+0"},
    ))
    worker.start()
    turn = gateway.wait_for_turn("a", timeout=3)
    receipt = gateway.submit_response(
        agent_id="a", phase_token=turn["phase_token"], request_id="accepted-one", response=output,
    )
    worker.join(3)
    assert not worker.is_alive()
    gateway.record_sanitized_exchange(agent_id="a", messages=messages, tools=[], output=output)
    prior = gateway.actions_path.read_bytes()
    gateway.interrupt()
    gateway.interrupt()
    assert gateway.actions_path.read_bytes().startswith(prior)
    restored = DecisionGateway(run_id="accepted", artifact_dir=tmp_path, recover=True, max_calls=80)
    assert restored.snapshot()["budget"]["accepted_calls"] == 1
    assert restored.recovery_decisions()[0]["output"] == output
    assert restored.submit_response(
        agent_id="a", phase_token=turn["phase_token"], request_id="accepted-one", response=output,
    ) == {**receipt, "deduplicated": True}
    assert not any(
        json.loads(line)["type"] == "cancel_requested" for line in gateway.actions_path.read_text().splitlines()
    )


def test_explicit_user_stop_still_cancels(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path / "home"))
    runner = _runner(tmp_path)
    runner.start()
    runner.gateway.wait_for_turn("a", timeout=3)
    runner.stop()
    runner.interrupt()  # Process shutdown must not erase an explicit user cancellation.
    runner._thread.join(3)
    assert not runner.running
    assert runner.gateway.snapshot()["status"] == "cancelled"
    records = [json.loads(line) for line in runner.gateway.actions_path.read_text().splitlines()]
    assert any(item["type"] == "cancel_requested" for item in records)
    assert not any(item["type"] == "process_interrupted" for item in records)


def test_interrupted_engine_never_serializes_partial_day_as_result(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path / "home"))
    runner = _runner(tmp_path)
    del runner._async_run  # Exercise the production implementation, not the pending fixture coroutine.

    class CooperativelyStoppedEngine:
        def __init__(self, **kwargs):
            pass

        async def run(self, **kwargs):
            from traderharness.codex.gateway import ProcessInterrupted
            try:
                await asyncio.to_thread(
                    runner.gateway.exchange, agent_id="a", messages=[], tools=[], phase={"phase": "pre_market"},
                )
            except ProcessInterrupted:
                return SimpleNamespace()  # An engine may complete its cooperative stop path.

    monkeypatch.setattr("traderharness.codex.runner.BacktestEngine", CooperativelyStoppedEngine)
    monkeypatch.setattr(runner, "_build_agents", lambda: [])
    monkeypatch.setattr(runner, "_save_replay_bundle", lambda: pytest.fail("Interrupted day must not be finalized"))
    runner.start()
    runner.gateway.wait_for_turn("a", timeout=3)
    runner.interrupt()
    runner._thread.join(3)
    assert not runner.running
    assert runner.result_path is None
    assert runner.error is None
    assert runner.gateway.snapshot()["status"] == "interrupted"


def _isolated_runtime_process(root_text, ready_text, reset_on_shutdown=False, force_proactor=False):
    """Actual uvicorn + runner + WS, with a pending fixture decision, no model/data access."""
    import uvicorn

    from traderharness.codex.runtime import create_runtime_app, run_server
    from traderharness.codex.session import _ManagedCodexRun

    root = Path(root_text)
    os.environ["TRADERHARNESS_HOME"] = str(root / "home")
    runner = _runner(root, recover=(root / "run" / "state.json").is_file())
    config_path = root / "run" / "frozen-fixture-config.json"
    if not config_path.exists():
        config_path.write_text(json.dumps(runner._persisted_config(), default=str, sort_keys=True), encoding="utf-8")
    runner.start()
    runner.gateway.wait_for_turn("a", timeout=3)
    runner.gateway.pause()
    sessions = CodexSessionManager()
    sessions._runs[runner.run_id] = _ManagedCodexRun(
        id=runner.run_id, runner=runner, gateway=runner.gateway, artifact_dir=runner.artifact_dir,
        agents=["a"], created_at="2026-10-15T00:00:00+00:00",
    )
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(16)
        base_url = f"http://127.0.0.1:{listener.getsockname()[1]}"
        server = None
        loop = None
        stopping = threading.Event()
        if reset_on_shutdown and os.name == "nt":
            from asyncio.proactor_events import _ProactorBasePipeTransport

            original_connection_lost = _ProactorBasePipeTransport._call_connection_lost

            class ResetOnShutdownSocket:
                def __init__(self, wrapped):
                    self.wrapped = wrapped

                def __getattr__(self, name):
                    return getattr(self.wrapped, name)

                def shutdown(self, how):
                    (root / "injected-socket-reset.txt").write_text("WinError 10054", encoding="utf-8")
                    raise ConnectionResetError(10054, "Injected peer reset during socket shutdown")

            def reset_connection_lost(transport, error):
                if stopping.is_set() and transport._server is not None and transport._sock is not None:
                    transport._sock = ResetOnShutdownSocket(transport._sock)
                listener_server = transport._server
                before = getattr(listener_server, "_active_count", None)
                try:
                    return original_connection_lost(transport, error)
                except ConnectionResetError:
                    (root / "reset-detach-proof.json").write_text(json.dumps({
                        "active_before": before, "active_after": getattr(listener_server, "_active_count", None),
                        "server_still_attached": transport._server is listener_server,
                        "socket_still_open": transport._sock is not None and transport._sock.fileno() != -1,
                        "called_connection_lost": transport._called_connection_lost,
                    }), encoding="utf-8")
                    raise

            _ProactorBasePipeTransport._call_connection_lost = reset_connection_lost

        def dump_waits():
            rows = []
            for task in asyncio.all_tasks():
                chain, current = [], task.get_coro()
                while current is not None:
                    chain.append(str(current))
                    current = getattr(current, "cr_await", getattr(current, "gi_yieldfrom", None))
                rows.append({"task": str(task), "awaits": chain})
            (root / "shutdown-awaits.json").write_text(json.dumps(rows, indent=2), encoding="utf-8")

        def stop():
            stopping.set()
            server.should_exit = True
            loop.call_soon_threadsafe(lambda: loop.call_later(3, dump_waits))

        app = create_runtime_app(token="isolated-fixture", base_url=base_url, manager=sessions, on_shutdown=stop)
        original_lifespan = app.router.lifespan_context

        @asynccontextmanager
        async def monitored_lifespan(application):
            nonlocal loop
            loop = asyncio.get_running_loop()
            (root / "runtime-loop.txt").write_text(type(loop).__name__, encoding="utf-8")
            async with original_lifespan(application):
                yield

        app.router.lifespan_context = monitored_lifespan
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning", access_log=False))
        Path(ready_text).write_text(json.dumps({"url": base_url}), encoding="utf-8")
        with (root / "shutdown-threads.txt").open("w", encoding="utf-8") as diagnostic:
            faulthandler.dump_traceback_later(6, repeat=False, file=diagnostic)
            try:
                if force_proactor:
                    server.run(sockets=[listener])  # Reproduce the original upstream teardown in isolation.
                else:
                    policy = asyncio.get_event_loop_policy()
                    run_server(server, sockets=[listener])
                    assert asyncio.get_event_loop_policy() is policy
            finally:
                faulthandler.cancel_dump_traceback_later()
    runner._thread.join(3)
    if runner.running:
        raise RuntimeError("Fixture engine did not release its exchange wait")


def _actual_runtime_cycle(tmp_path, *, reset_on_shutdown=False, force_proactor=False):
    from websockets.sync.client import connect

    root = tmp_path / "isolated"
    ready = tmp_path / "ready.json"
    ready.unlink(missing_ok=True)
    process = multiprocessing.get_context("spawn").Process(
        target=_isolated_runtime_process, args=(str(root), str(ready), reset_on_shutdown, force_proactor),
    )
    process.start()
    try:
        deadline = time.monotonic() + 10
        url = None
        while time.monotonic() < deadline:
            if ready.exists():
                url = json.loads(ready.read_text(encoding="utf-8"))["url"]
                try:
                    request = Request(url + "/runtime/health", headers={"Authorization": "Bearer isolated-fixture"})
                    with urlopen(request, timeout=0.5) as response:
                        if response.status == 200:
                            break
                except OSError:
                    pass
            time.sleep(0.05)
        else:
            pytest.fail(f"Isolated service failed to start; process exit={process.exitcode}")
        journal = root / "run" / "actions.jsonl"
        prior = journal.read_bytes()
        events_url = url.replace("http://", "ws://") + "/api/runs/run_11111111111111111111111111111111/events"
        with connect(events_url) as websocket:
            assert json.loads(websocket.recv(timeout=2))["type"] == "phase_change"
            request = Request(
                url + "/runtime/shutdown", data=b"{}", method="POST",
                headers={"Authorization": "Bearer isolated-fixture", "Content-Type": "application/json"},
            )
            started = time.monotonic()
            with urlopen(request, timeout=3) as response:
                assert json.loads(response.read())["status"] == "stopping"
            process.join(8)
            assert not process.is_alive(), "Actual runtime must exit without waiting on its idle WebSocket"
            elapsed = time.monotonic() - started
            assert elapsed < 8
        assert process.exitcode == 0
        assert journal.read_bytes().startswith(prior)
        state = json.loads((root / "run" / "state.json").read_text(encoding="utf-8"))
        assert state["status"] == "paused"
        assert state["budget"]["accepted_calls"] == 0
        assert state["cancel_reason"] is None
        assert not any(json.loads(line)["type"] == "cancel_requested" for line in journal.read_text().splitlines())
        return {
            "scope": "isolated fixture with actual uvicorn, HTTP, WebSocket, runner thread and gateway",
            "market_or_model_requests": 0, "child_pid": process.pid, "exit_code": process.exitcode,
            "shutdown_seconds": elapsed, "state": state, "action_prefix_preserved": True,
            "frozen_config_sha256": hashlib.sha256(
                (root / "run" / "frozen-fixture-config.json").read_bytes(),
            ).hexdigest(),
            "explicitly_not_proof_of": "a real multi-day online trading account or model inference",
        }
    finally:
        if process.is_alive():
            process.terminate()
            process.join(3)


def test_real_runtime_process_exits_with_paused_exchange_and_idle_websocket(tmp_path):
    first = _actual_runtime_cycle(tmp_path)
    journal = tmp_path / "isolated" / "run" / "actions.jsonl"
    prefix = journal.read_bytes()
    second = _actual_runtime_cycle(tmp_path)
    assert second["frozen_config_sha256"] == first["frozen_config_sha256"]
    assert second["state"]["budget"] == first["state"]["budget"]
    assert journal.read_bytes().startswith(prefix)
    assert second["state"]["agents"]["a"]["revision"] > first["state"]["agents"]["a"]["revision"]
    (tmp_path / "actual-process-proof.json").write_text(
        json.dumps({"initial": first, "same_run_restart": second}, ensure_ascii=False, indent=2), encoding="utf-8",
    )


@pytest.mark.skipif(os.name != "nt", reason="Windows Proactor shutdown/reset regression")
def test_real_runtime_shutdown_avoids_proactor_reset_that_prevents_listener_detach(tmp_path):
    receipt = _actual_runtime_cycle(tmp_path, reset_on_shutdown=True)
    assert receipt["exit_code"] == 0
    assert (tmp_path / "isolated/runtime-loop.txt").read_text(encoding="utf-8") == "_WindowsSelectorEventLoop"
