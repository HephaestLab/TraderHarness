"""Explicit paper upgrade acceptance preserves acknowledged state and budgets."""

import copy
import errno
import json
import threading
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest

from traderharness.agents.agent_card import AgentCard
from traderharness.codex.executor import ExecutorWorker
from traderharness.codex.executor_service import ExecutorService
from traderharness.codex.executor_store import ExecutorStore, write_json
from traderharness.core import checkpoint
from traderharness.core.paper_account import PaperAccountStore


def legacy(tmp_path):
    accounts = PaperAccountStore(tmp_path / "paper/accounts")
    account = accounts.create(
        name="Existing account", card=AgentCard(id="frozen", name="Frozen").to_dict(), initial_cash=10000,
        decision_provider="codex", execution_mode="background", codex_model="gpt-6-astra",
        codex_reasoning_effort="high", max_decision_calls_per_day=150,
    )
    owner = accounts.claim(account["id"])
    owner.commit(
        {"current_date": date(2026, 9, 15), "completed_date": date(2026, 9, 14),
         "bus": {"portfolio": {"cash": Decimal("9050.25"), "positions": {"600519": {"quantity": 100}}}},
         "agent": {"budget": None, "memory_events": [{"summary": "Keep the original plan"}]}},
        operation={"type": "day_started"}, events=[], status="paused",
    )
    owner.release()
    store = ExecutorStore(tmp_path / "codex/executor")
    config = {"models": {"frozen": {"model": "gpt-6-astra", "reasoning_effort": "high"}}, "max_calls": 150}
    job = store.create("paper", account["id"], config, desired="paused")
    definition = store.directory(job["id"]) / "definition.json"
    frozen = json.loads(definition.read_text(encoding="utf-8"))
    frozen.update(package_version="1.2.0rc18", tool_contract="v13")
    write_json(definition, frozen)
    store.update(job["id"], status="blocked", error_code="runtime_error", attempts={"2026-09-15": 14})
    store.save_settings(desktop_notifications=False)
    def public(account_id):
        return {
            "id": account_id, "agent_id": "frozen", "execution_mode": "background", "codex_model": "gpt-6-astra",
            "codex_reasoning_effort": "high", "max_decision_calls_per_day": 150, "process_active": False,
        }
    calls = []
    manager = SimpleNamespace(paper_accounts=SimpleNamespace(store=accounts, get=public,
                              resume=lambda account_id: calls.append(account_id) or public(account_id)))
    service = ExecutorService(manager, store=store, launcher=lambda: calls.append("daemon"))
    service.validate_models = lambda models: models
    return service, accounts, store.get(job["id"]), calls


def test_preview_and_acceptance_do_not_edit_original_definition_account_or_budget(tmp_path):
    service, accounts, job, calls = legacy(tmp_path)
    directory = accounts.directory(job["target_id"])
    original = {str(path): path.read_bytes() for path in directory.rglob("*.json")}
    definition = (service.store.directory(job["id"]) / "definition.json").read_bytes()
    before = service.store.get(job["id"])
    preview = service.paper_recovery(job["target_id"])
    assert preview["requires_acceptance"] and preview["can_accept"]
    assert preview["account_revision"] == 1
    accepted = service.paper_recovery(job["target_id"], apply=True, expected_digest=preview["preview_digest"])
    assert accepted["accepted"] and accepted["write_probe"]["preserved_bytes"]
    assert calls == []
    assert {str(path): path.read_bytes() for path in directory.rglob("*.json")} == original
    assert (service.store.directory(job["id"]) / "definition.json").read_bytes() == definition
    after = service.store.get(job["id"])
    assert after["attempts"] == before["attempts"]
    assert after["config"] == before["config"]
    assert after["desired"] == "paused"
    assert service.store.paper_recovery_accepted(job["id"])


def test_actual_worker_can_reach_rpc_after_acceptance_and_normal_account_progress(tmp_path):
    service, accounts, job, _ = legacy(tmp_path)
    preview = service.paper_recovery(job["target_id"])
    service.paper_recovery(job["target_id"], apply=True, expected_digest=preview["preview_digest"])
    owner = accounts.claim(job["target_id"])
    state = copy.deepcopy(owner.document["state"])
    state["current_date"] = date(2026, 10, 15)
    owner.commit(state, operation={"type": "day_started"}, events=[])
    owner.release()
    assert service.store.paper_recovery_accepted(job["id"])
    service.store.control(job["id"], "running")
    stopped, calls = threading.Event(), []

    def rpc(operation, arguments):
        calls.append(operation)
        stopped.set()
        return {"phase_ready": False}

    worker = ExecutorWorker(service.store, job["id"], rpc=rpc, stop=stopped,
                            client_factory=lambda *args: pytest.fail("No model may be started"))
    worker.run()
    assert calls == ["get_paper_phase"]
    assert service.store.get(job["id"]).get("error_code") != "executor_version_mismatch"


@pytest.mark.parametrize("mutation", ["budget", "model", "contract", "version", "backtest", "damaged_receipt"])
def test_recovery_rejects_unknown_versions_or_mismatched_frozen_state(tmp_path, mutation):
    service, accounts, job, calls = legacy(tmp_path)
    definition = service.store.directory(job["id"]) / "definition.json"
    document = json.loads(definition.read_text(encoding="utf-8"))
    if mutation == "budget":
        document["config"]["max_calls"] = 151
    elif mutation == "model":
        document["config"]["models"]["frozen"]["reasoning_effort"] = "low"
    elif mutation == "contract":
        document["tool_contract"] = "v12"
    elif mutation == "version":
        document["package_version"] = "1.2.0rc17"
    elif mutation == "backtest":
        document["kind"] = "backtest"
    else:
        receipt = accounts.directory(job["target_id"]) / "receipts/00000001.json"
        receipt.write_text("corrupt", encoding="utf-8")
    write_json(definition, document)
    with pytest.raises((ValueError, OSError), match="."):
        service.paper_recovery(job["target_id"])
    assert calls == []
    assert not service.store.paper_recovery_accepted(job["id"])


def test_recovery_rejects_changed_preview_before_writing_acceptance(tmp_path):
    service, accounts, job, _ = legacy(tmp_path)
    preview = service.paper_recovery(job["target_id"])
    owner = accounts.claim(job["target_id"])
    owner.commit(owner.document["state"], operation={"type": "changed"}, events=[], status="paused")
    owner.release()
    with pytest.raises(ValueError, match="changed|变化"):
        service.paper_recovery(job["target_id"], apply=True, expected_digest=preview["preview_digest"])
    assert not service.store.paper_recovery_accepted(job["id"])


def test_persistent_io_error_keeps_old_bytes_and_never_records_acceptance(tmp_path, monkeypatch):
    service, accounts, job, _ = legacy(tmp_path)
    preview = service.paper_recovery(job["target_id"])
    path = accounts.directory(job["target_id"]) / "account.json"
    original = path.read_bytes()
    replace = checkpoint.os.replace

    def denied(source, destination):
        if str(destination) == str(path):
            error = PermissionError(errno.EACCES, "held by Windows", str(path))
            error.winerror = 32
            raise error
        return replace(source, destination)

    monkeypatch.setattr(checkpoint.os, "replace", denied)
    monkeypatch.setattr(checkpoint.time, "sleep", lambda _: None)
    with pytest.raises(PermissionError):
        service.paper_recovery(job["target_id"], apply=True, expected_digest=preview["preview_digest"])
    assert path.read_bytes() == original
    assert not service.store.paper_recovery_accepted(job["id"])
    owner = accounts.claim(job["target_id"])
    owner.release()  # A failed probe must also release the runner lease.


def test_existing_resume_button_records_acceptance_before_starting_account(tmp_path):
    service, accounts, job, calls = legacy(tmp_path)
    service.start_paper(job["target_id"])
    assert service.store.paper_recovery_accepted(job["id"])
    assert calls == ["daemon", job["target_id"]]
    assert service.store.get(job["id"])["attempts"] == {"2026-09-15": 14}


def test_executor_resume_button_uses_the_same_recorded_recovery(tmp_path):
    service, _, job, calls = legacy(tmp_path)
    service.control(job["id"], "resume")
    assert service.store.paper_recovery_accepted(job["id"])
    assert calls == ["daemon", job["target_id"]]


def test_acceptance_rejects_modified_definition_and_source_binding(tmp_path, monkeypatch):
    service, _, job, _ = legacy(tmp_path)
    preview = service.paper_recovery(job["target_id"])
    service.paper_recovery(job["target_id"], apply=True, expected_digest=preview["preview_digest"])
    binding = service.store.paper_recovery_binding(job["id"])
    changed = copy.deepcopy(binding)
    changed["source_sha256"]["codex/executor.py"] = "f" * 64
    monkeypatch.setattr(service.store, "paper_recovery_binding", lambda key: changed)
    assert not service.store.paper_recovery_accepted(job["id"])


def test_transient_windows_replace_error_recovers_without_changing_account_bytes(tmp_path, monkeypatch):
    service, accounts, job, _ = legacy(tmp_path)
    preview = service.paper_recovery(job["target_id"])
    path = accounts.directory(job["target_id"]) / "account.json"
    original, attempts = path.read_bytes(), []
    replace = checkpoint.os.replace

    def busy(source, destination):
        if str(destination) == str(path):
            attempts.append(1)
            if len(attempts) < 3:
                error = PermissionError(errno.EACCES, "Windows sharing violation", str(path))
                error.winerror = 32
                raise error
        return replace(source, destination)

    monkeypatch.setattr(checkpoint.os, "replace", busy)
    monkeypatch.setattr(checkpoint.time, "sleep", lambda _: None)
    service.paper_recovery(job["target_id"], apply=True, expected_digest=preview["preview_digest"])
    assert len(attempts) == 3 and path.read_bytes() == original
    assert service.store.paper_recovery_accepted(job["id"])


def test_accepted_history_is_rechecked_even_below_the_accepted_head(tmp_path):
    service, accounts, job, _ = legacy(tmp_path)
    owner = accounts.claim(job["target_id"])
    owner.commit(owner.document["state"], operation={"type": "old_second_revision"}, events=[], status="paused")
    owner.release()
    preview = service.paper_recovery(job["target_id"])
    service.paper_recovery(job["target_id"], apply=True, expected_digest=preview["preview_digest"])
    assert service.store.paper_recovery_accepted(job["id"])
    origin = accounts.directory(job["target_id"]) / "receipts/00000001.json"
    origin.write_text("damaged after acceptance", encoding="utf-8")
    assert not service.store.paper_recovery_accepted(job["id"])
