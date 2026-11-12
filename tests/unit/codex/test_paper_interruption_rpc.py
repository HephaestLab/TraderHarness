"""Authenticated recovery operations seal evidence without executing a paper day."""
import importlib.util
import socket
import subprocess
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from traderharness.codex.runtime import create_runtime_app
from traderharness.codex.session import CodexSessionManager


def _fixture(tmp_path):
    # Share the real account/gateway fixture, not a second implementation of
    # interruption validation. Loading a test helper does not replace a source module.
    source = Path(__file__).parents[1] / "core" / "test_paper_interruption.py"
    spec = importlib.util.spec_from_file_location("interruption_rpc_fixture", source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.fixture(tmp_path), module.fingerprint


@pytest.fixture
def recovery_client(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path / "home"))
    (epochs, _, store, key, job, clock), fingerprint = _fixture(tmp_path)
    sessions = CodexSessionManager()
    sessions.paper_accounts.store = store

    def no_execution(*args, **kwargs):
        pytest.fail("Inspecting or acknowledging an interruption must not execute, resume or settle")

    sessions._executor = SimpleNamespace(start_paper=no_execution, pause_paper=no_execution)
    monkeypatch.setattr(sessions.paper_accounts, "resume", no_execution)
    monkeypatch.setattr(socket, "create_connection", no_execution)
    monkeypatch.setattr(subprocess, "Popen", no_execution)

    def selected_epochs(account_id):
        # Preserve the production account-id/path validation before fixture injection.
        store.directory(account_id)
        if account_id != key:
            raise ValueError("No acknowledged account exists for this id")
        return epochs

    monkeypatch.setattr(sessions, "_paper_execution_epochs", selected_epochs)
    app = create_runtime_app(token="private-test-token", base_url="http://127.0.0.1:8031", manager=sessions)
    with TestClient(app, base_url="http://127.0.0.1:8031",
                    headers={"Authorization": "Bearer private-test-token"}) as client:
        yield client, epochs, store, key, job, clock, fingerprint


def _call(client, operation, arguments):
    return client.post("/runtime/call", json={"operation": operation, "arguments": arguments})


def test_recovery_operations_are_discoverable_with_exact_argument_contract(recovery_client):
    client, _, _, _, _, _, _ = recovery_client
    available = client.get("/runtime/operations").json()["operations"]
    assert "get_paper_interruption_preview" in available
    assert "acknowledge_paper_interruption" in available
    assert "account_id" in available["get_paper_interruption_preview"]
    assert "expected_preview_sha256" in available["acknowledge_paper_interruption"]
    assert "resume_session" not in available["acknowledge_paper_interruption"]


def test_preview_is_authenticated_and_cannot_claim_an_unclosed_session(recovery_client):
    client, _, store, key, job, clock, fingerprint = recovery_client
    clock[0] = datetime.fromisoformat("2026-10-22T13:00:00+08:00")
    before = fingerprint(store.directory(key)), fingerprint(job)
    payload = {"operation": "get_paper_interruption_preview", "arguments": {"account_id": key}}
    assert client.post("/runtime/call", headers={"Authorization": ""}, json=payload).status_code == 401
    origin = {"Origin": "https://untrusted.example"}
    assert client.post("/runtime/call", headers=origin, json=payload).status_code == 403
    result = _call(client, "get_paper_interruption_preview", {"account_id": key}).json()
    assert result["success"] is True
    preview = result["preview"]
    assert preview["write_performed"] is False and preview["activated"] is False
    assert preview["binding"]["ready"] is False
    assert preview["binding"]["closed_gap_sessions"] == ["2026-10-19", "2026-10-20", "2026-10-21"]
    assert preview["binding"]["resume_session"] == "2026-10-23"
    denied = _call(client, "acknowledge_paper_interruption", {
        "account_id": key, "expected_preview_sha256": preview["expected_preview_sha256"]})
    assert denied.status_code == 200 and denied.json()["success"] is False
    assert before == (fingerprint(store.directory(key)), fingerprint(job))


def test_acknowledgment_only_adds_sidecar_and_keeps_failed_day_and_budget(recovery_client):
    client, _, store, key, job, _, fingerprint = recovery_client
    before_account, before_job = fingerprint(store.directory(key)), fingerprint(job)
    before = store.read(key)
    preview = _call(client, "get_paper_interruption_preview", {"account_id": key}).json()["preview"]
    stale = _call(client, "acknowledge_paper_interruption", {
        "account_id": key, "expected_preview_sha256": "0" * 64})
    assert stale.status_code == 200 and stale.json()["success"] is False
    assert before_account == fingerprint(store.directory(key))
    response = _call(client, "acknowledge_paper_interruption", {
        "account_id": key, "expected_preview_sha256": preview["expected_preview_sha256"]})
    result = response.json()
    assert response.status_code == 200 and result["success"] is True
    assert result["activated"] is False and result["resumed"] is False and result["settled"] is False
    assert result["proof"]["settlement_performed"] is False
    assert result["proof"]["summary_created"] is False
    after_account = fingerprint(store.directory(key))
    assert {name: after_account[name] for name in before_account} == before_account
    assert set(after_account) - set(before_account) == {"interruptions/2026-10-19-to-2026-10-23.json"}
    assert fingerprint(job) == before_job
    assert store.read(key) == before
    assert before["revision"] == 5 and before["desired"] == "paused"
    assert before["state"]["current_date"] == date(2026, 10, 19)
    assert before["state"]["completed_date"] == date(2026, 10, 16)
    assert not (store.directory(key) / "days/2026-10-23").exists()


@pytest.mark.parametrize("operation,arguments", [
    ("get_paper_interruption_preview", {}),
    ("get_paper_interruption_preview", {"account_id": "placeholder", "codex_model": "other"}),
    ("acknowledge_paper_interruption", {"account_id": "placeholder"}),
    ("acknowledge_paper_interruption", {
        "account_id": "placeholder", "expected_preview_sha256": "0" * 64, "resume_session": "2026-10-20"}),
])
def test_recovery_rpc_rejects_missing_or_extra_arguments(recovery_client, operation, arguments):
    client, _, _, key, _, _, _ = recovery_client
    arguments = {k: key if v == "placeholder" else v for k, v in arguments.items()}
    assert _call(client, operation, arguments).status_code == 400


@pytest.mark.parametrize("account_id", ["../another-account", "0" * 32])
def test_recovery_rpc_rejects_unsafe_or_unknown_account_without_creating_it(recovery_client, account_id):
    client, _, store, key, _, _, fingerprint = recovery_client
    before = fingerprint(store.root)
    response = _call(client, "get_paper_interruption_preview", {"account_id": account_id})
    assert response.status_code == 200 and response.json()["success"] is False
    assert fingerprint(store.root) == before
    assert store.read(key)["desired"] == "paused"
