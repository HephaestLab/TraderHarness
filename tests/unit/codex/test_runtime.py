import pytest
from fastapi.testclient import TestClient


def test_runtime_requires_token_and_limits_callable_operations(tmp_path, monkeypatch):
    from traderharness.codex.runtime import create_runtime_app

    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path))
    app = create_runtime_app(token="secret", base_url="http://127.0.0.1:8031")
    with TestClient(app, base_url="http://127.0.0.1:8031") as client:
        assert client.post("/runtime/call", json={"operation": "inspect_runtime", "arguments": {}}).status_code == 401
        headers = {"Authorization": "Bearer secret"}
        response = client.post("/runtime/call", headers=headers, json={"operation": "inspect_runtime", "arguments": {}})
        assert response.status_code == 200
        assert response.json()["llm_api_key_required"] is False
        assert (
            client.post(
                "/runtime/call", headers=headers, json={"operation": "_require_run", "arguments": {}}
            ).status_code
            == 400
        )
        assert (
            client.post(
                "/runtime/call",
                headers={**headers, "Origin": "https://untrusted.example"},
                json={"operation": "inspect_runtime", "arguments": {}},
            ).status_code
            == 403
        )
        assert client.get("/runtime/health", headers=headers).json()["protocol_version"] == 1
def test_new_package_does_not_silently_reuse_older_service_with_same_tool_contract(monkeypatch):
    from traderharness.codex import runtime
    from traderharness.tools.contracts import CURRENT_TOOL_CONTRACT_VERSION

    monkeypatch.setattr(runtime, "runtime_status", lambda: {
        "success": True, "version": "old-release", "tool_contract_version": CURRENT_TOOL_CONTRACT_VERSION,
    })
    with pytest.raises(RuntimeError, match="still running"):
        runtime.ensure_runtime()


@pytest.mark.parametrize("held_lock", ["runtime.lock", "runtime-start.lock"])
def test_slow_owned_or_starting_runtime_is_reused_without_spawning(tmp_path, monkeypatch, held_lock):
    from traderharness import __version__
    from traderharness.codex import runtime
    from traderharness.core.lease import FileLease
    from traderharness.tools.contracts import CURRENT_TOOL_CONTRACT_VERSION

    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path))
    owner = FileLease(runtime.codex_dir() / held_lock)
    owner.acquire()
    states = iter([
        {"success": False}, {"success": False},
        {"success": True, "pid": 123, "version": __version__,
         "tool_contract_version": CURRENT_TOOL_CONTRACT_VERSION},
    ])
    monkeypatch.setattr(runtime, "runtime_status", lambda: next(states))
    monkeypatch.setattr(runtime.time, "sleep", lambda _: None)
    def duplicate(*args, **kwargs):
        pytest.fail("A slow owned service must not spawn a competing runtime")
    monkeypatch.setattr(runtime.subprocess, "Popen", duplicate)
    try:
        assert runtime.ensure_runtime()["pid"] == 123
    finally:
        owner.release()


def test_runtime_http_execution_epochs_inspect_stage_and_reject_unsafe_arguments(tmp_path, monkeypatch):
    import json
    from datetime import date, datetime
    from hashlib import sha256
    from pathlib import Path

    from traderharness.codex.runtime import create_runtime_app
    from traderharness.codex.session import CodexSessionManager
    from traderharness.core.paper_execution_epoch import PaperExecutionEpochStore, executor_definition_path

    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path))
    sessions = CodexSessionManager()
    store = sessions.paper_accounts.store
    account_id = store.create(name="Epoch HTTP", card={"id": "strategy"}, initial_cash=1000,
        execution_mode="background", decision_provider="codex", codex_model="gpt-6-astra",
        codex_reasoning_effort="high", max_decision_calls_per_day=150)["id"]
    owner = store.claim(account_id)
    owner.commit({"current_date": date(2026, 10, 16), "completed_date": date(2026, 10, 16),
                  "bus": {"portfolio": {"cash": 1000, "positions": {}}}},
                 operation={"type": "settlement"}, events=[], status="waiting")
    owner.release()
    definition = executor_definition_path(account_id)
    definition.parent.mkdir(parents=True)
    definition.write_text(json.dumps({"kind": "paper", "target_id": account_id,
        "package_version": "1.2.0rc18", "tool_contract": "v13",
        "config": {"models": {"strategy": {"model": "gpt-6-astra", "reasoning_effort": "high"}},
                   "max_calls": 150}}), "utf-8")
    epochs = PaperExecutionEpochStore(store, account_id, definition_path=definition,
        now=lambda: datetime.fromisoformat("2026-10-16T15:10:00+08:00"))
    monkeypatch.setattr(sessions, "_paper_execution_epochs", lambda _: epochs)
    protected = [path for path in store.directory(account_id).rglob("*") if path.is_file()] + [definition]
    before = {str(path): sha256(path.read_bytes()).hexdigest() for path in protected}
    app = create_runtime_app(token="secret", base_url="http://127.0.0.1:8031", manager=sessions)
    with TestClient(app, base_url="http://127.0.0.1:8031", headers={"Authorization": "Bearer secret"}) as client:
        available = client.get("/runtime/operations").json()["operations"]
        assert "get_paper_execution_epochs" in available
        assert "stage_paper_execution_epoch" in available
        assert "expected_predecessor_head_sha256" in available["stage_paper_execution_epoch"]
        inspected = client.post("/runtime/call", json={"operation": "get_paper_execution_epochs",
            "arguments": {"account_id": account_id}}).json()
        assert inspected["success"] is True and inspected["epochs"] == []
        assert not epochs.root.exists()
        args = {key: inspected[key] for key in (
            "expected_predecessor_head_sha256", "expected_predecessor_state_sha256")}
        args.update(account_id=account_id, effective_session="2026-10-19",
            security_resolution_policy="unmasked_exchange_suffix_v2", phase_input_policy="phase_visible_context_v2")
        missing = dict(args)
        missing.pop("expected_predecessor_head_sha256")
        assert client.post("/runtime/call", json={"operation": "stage_paper_execution_epoch",
            "arguments": missing}).status_code == 400
        assert client.post("/runtime/call", json={"operation": "stage_paper_execution_epoch",
            "arguments": {**args, "codex_model": "another-model"}}).status_code == 400
        for invalid in ({"effective_session": "2026-10-16"}, {"phase_input_policy": "unknown"},
                        {"expected_predecessor_head_sha256": "0" * 64}):
            response = client.post("/runtime/call", json={"operation": "stage_paper_execution_epoch",
                "arguments": {**args, **invalid}})
            assert response.status_code == 200 and response.json()["success"] is False
        result = client.post("/runtime/call", json={"operation": "stage_paper_execution_epoch",
            "arguments": args}).json()
        assert result["success"] and result["staged"] and result["activated"] is False
        assert result["epoch"]["settled_predecessor"]["revision"] == 1
        assert client.post("/runtime/call", json={"operation": "get_paper_execution_epochs",
            "arguments": {"account_id": account_id}}).json()["epochs"] == [
                {"epoch": result["epoch"], "epoch_sha256": result["epoch_sha256"]}]
        assert before == {path: sha256(Path(path).read_bytes()).hexdigest() for path in before}
        assert store.read(account_id)["revision"] == 1
        assert not (store.directory(account_id) / "days").exists()


def test_runtime_http_new_account_has_explicit_genesis_and_unmarked_old_account_stays_legacy(tmp_path, monkeypatch):
    from traderharness.agents.agent_card import AgentCard, save_card
    from traderharness.codex.runtime import create_runtime_app
    from traderharness.codex.session import CodexSessionManager
    from traderharness.core.paper_execution_epoch import PaperExecutionEpochStore

    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path))
    save_card(AgentCard(id="price-v001", name="Price"), tmp_path / "agents")
    sessions = CodexSessionManager()
    old = sessions.paper_accounts.store.create(name="Unmarked untouched account", card={"id": "old"}, initial_cash=1000)
    app = create_runtime_app(token="secret", base_url="http://127.0.0.1:8031", manager=sessions)
    with TestClient(app, base_url="http://127.0.0.1:8031", headers={"Authorization": "Bearer secret"}) as client:
        response = client.post("/runtime/call", json={"operation": "create_paper_account", "arguments": {
            "agent_id": "price-v001", "name": "Current explicit account", "initial_cash": 1000,
            "execution_mode": "background", "codex_model": "gpt-6-astra", "codex_reasoning_effort": "high",
        }})
        created = response.json()
        assert created["success"] and created["account"]["revision"] == 0
        account_id = created["account"]["id"]
        inspected = client.post("/runtime/call", json={"operation": "get_paper_execution_epochs",
            "arguments": {"account_id": account_id}}).json()
        assert inspected["genesis"]["epoch"]["policies"] == {
            "security_resolution_policy": "unmasked_exchange_suffix_v2",
            "phase_input_policy": "phase_visible_context_v2"}
        assert inspected["epochs"] == [] and inspected["account_revision"] == 0
        assert inspected["expected_predecessor_head_sha256"] is None
        previous = client.post("/runtime/call", json={"operation": "get_paper_execution_epochs",
            "arguments": {"account_id": old["id"]}}).json()
        assert previous["genesis"] is None and previous["epochs"] == []
        assert PaperExecutionEpochStore(sessions.paper_accounts.store, old["id"]).bind_session("2026-10-16") is None
        operations = client.get("/runtime/operations").json()["operations"]
        assert "initialize_genesis" not in operations
