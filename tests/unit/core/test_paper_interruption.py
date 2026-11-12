"""Interruption recovery preserves history and rejects unacknowledged live actions."""
import asyncio
import json
import socket
import subprocess
from datetime import date, datetime
from decimal import Decimal
from hashlib import sha256

import pytest

from traderharness.codex.gateway import DecisionGateway
from traderharness.core import paper_execution_epoch as candidate
from traderharness.core.checkpoint import read_checkpoint, state_digest, write_checkpoint
from traderharness.core.continuous_paper import ContinuousPaperRunner
from traderharness.core.live_feed import LiveFeed
from traderharness.core.paper_account import PaperAccountStore
from traderharness.core.paper_interruption import PaperInterruptionStore


@pytest.fixture(autouse=True)
def no_external_process_or_network(monkeypatch, request):
    # Windows creates a loopback socket pair for the event loop's wake-up pipe.
    # Create that local IPC before forbidding every connection in the test body.
    loop = (
        asyncio.new_event_loop()
        if request.node.name == "test_normal_continuous_runner_preparation_can_bind_reviewed_forward_pin"
        else None
    )
    def denied(*args, **kwargs):
        raise AssertionError("Private recovery fixtures may not use network, Codex or subprocesses")
    monkeypatch.setattr(socket.socket, "connect", denied)
    monkeypatch.setattr(socket, "create_connection", denied)
    monkeypatch.setattr(subprocess, "Popen", denied)
    try:
        yield loop
    finally:
        if loop is not None:
            loop.close()


def fingerprint(directory):
    return {p.relative_to(directory).as_posix(): sha256(p.read_bytes()).hexdigest()
            for p in directory.rglob("*") if p.is_file() and p.suffix != ".lock"}


def fixture(tmp_path, *, revisions=5):
    store = PaperAccountStore(tmp_path / "accounts")
    created = store.create(name="PRIVATE SYNTHETIC contract fixture", card={"id": "strategy"}, initial_cash=1000,
        execution_mode="background", decision_provider="codex", codex_model="gpt-6-astra",
        codex_reasoning_effort="high", max_decision_calls_per_day=150)
    key = created["id"]
    base = {"current_date": date(2026, 10, 16), "completed_date": date(2026, 10, 16),
            "bus": {"portfolio": {"cash": Decimal(1000), "positions": {}},
                    "conditional_orders": {}, "trade_history": []}, "day_trades": []}
    owner = store.claim(key)
    for _ in range(revisions - 4):
        owner.commit(base, operation={"type": "settlement"}, events=[], status="waiting")
    owner.release()
    definition = tmp_path / "job/definition.json"
    definition.parent.mkdir()
    definition.write_text(json.dumps({"kind": "paper", "target_id": key,
        "package_version": "1.2.0rc18", "tool_contract": "v13",
        "config": {"models": {"strategy": {"model": "gpt-6-astra", "reasoning_effort": "high"}}, "max_calls": 150}}))
    clock = [datetime.fromisoformat("2026-10-16T15:10:00+08:00")]
    epochs = candidate.PaperExecutionEpochStore(
        store, key, definition_path=definition, now=lambda: clock[0])
    document = store.read(key)
    epochs.stage(policies=candidate.CURRENT_POLICIES, effective_session="2026-10-19",
        expected_predecessor_head_sha256=document["head_sha256"],
        expected_predecessor_state_sha256=state_digest(document["state"]))
    clock[0] = datetime.fromisoformat("2026-10-19T09:00:00+08:00")
    epochs.bind_session("2026-10-19")
    owner = store.claim(key)
    for index in range(4):
        owner.commit({**base, "current_date": date(2026, 10, 19)},
            operation={"type": "day_started" if index == 0 else "phase_ready", "date": date(2026, 10, 19)},
            events=[], status="paused")
    owner.release()
    job = definition.parent
    (job / "control.json").write_text(json.dumps({"desired": "paused"}))
    (job / "state.json").write_text(json.dumps({"status": "blocked", "error_code": "codex_timeout",
        "pending": None, "attempts": {"2026-10-16": 13, "2026-10-19": 4}, "tokens": {"totalTokens": 1234}}))
    for index in range(4):
        attempt = job / "attempts" / f"{index:032x}"
        attempt.mkdir(parents=True)
        (attempt / "request.json").write_text(json.dumps({"agent_id": "strategy",
            "selection": {"model": "gpt-6-astra", "reasoning_effort": "high"},
            "phase": {"date": "2026-10-19", "stage": "pre_market"},
            "created_at": "2026-10-19T09:05:00+08:00"}))
        (attempt / "codex-input.json").write_text(json.dumps({"synthetic_private_fixture": True}))
    gateway = failed_gateway(store, key)
    gateway.mark_terminal("failed", error="Fixture transport timeout")
    clock[0] = datetime.fromisoformat("2026-10-22T15:03:00+08:00")
    return epochs, PaperInterruptionStore(epochs), store, key, job, clock


def failed_gateway(store, key):
    return DecisionGateway(
        run_id=f"{key}-failed-fixture",
        artifact_dir=store.directory(key) / "executors/2026-10-19/failed-fixture",
        max_calls=150,
    )


def seal(sealer):
    preview = sealer.preview()
    return sealer.acknowledge(expected_preview_sha256=preview["expected_preview_sha256"])


def test_reviewed_empty_interruption_binds_v2_without_forging_settlement(tmp_path):
    epochs, sealer, store, key, job, clock = fixture(tmp_path, revisions=182)
    original = fingerprint(store.directory(key))
    result = seal(sealer)
    assert result["activated"] is False
    for name, digest in original.items():
        assert fingerprint(store.directory(key))[name] == digest
    assert store.read(key)["revision"] == 182
    assert store.read(key)["state"]["completed_date"] == date(2026, 10, 16)
    clock[0] = datetime.fromisoformat("2026-10-23T09:00:00+08:00")
    pin = epochs.bind_session("2026-10-23")
    assert pin["schema"] == "paper-session-execution-epoch-v2"
    assert pin["missed_sessions"] == ["2026-10-19", "2026-10-20", "2026-10-21", "2026-10-22"]
    assert store.read(key)["revision"] == 182
    assert epochs.bind_session("2026-10-23") == pin
    owner = store.claim(key)
    owner.commit({**owner.document["state"], "current_date": date(2026, 10, 23)},
        operation={"type": "day_started", "date": date(2026, 10, 23)}, events=[])
    owner.release()
    assert epochs.restore_session_pin() == pin
    assert epochs.bind_session("2026-10-23") == pin
    assert store.read(key)["state"]["completed_date"] == date(2026, 10, 16)
    for name, digest in original.items():
        if name.startswith("receipts/") or name.startswith("execution_epochs/") or "2026-10-19/" in name:
            assert fingerprint(store.directory(key))[name] == digest


def test_midday_preview_does_not_claim_unclosed_today_or_activate(tmp_path):
    epochs, sealer, store, key, job, clock = fixture(tmp_path)
    clock[0] = datetime.fromisoformat("2026-10-22T11:30:00+08:00")
    preview = sealer.preview()
    assert preview["binding"]["ready"] is False
    assert preview["binding"]["resume_session"] == "2026-10-23"
    assert preview["binding"]["closed_gap_sessions"] == ["2026-10-19", "2026-10-20", "2026-10-21"]
    assert preview["binding"]["proposed_gap_sessions"][-1] == "2026-10-22"
    with pytest.raises(ValueError, match="not actually closed"):
        sealer.acknowledge(expected_preview_sha256=preview["expected_preview_sha256"])
    assert not (store.directory(key) / "interruptions").exists()


@pytest.mark.parametrize("moment", ["08:59:59", "09:25:00", "11:30:00", "15:02:00"])
def test_first_binding_is_not_late_or_early(tmp_path, moment):
    epochs, sealer, store, key, job, clock = fixture(tmp_path)
    seal(sealer)
    clock[0] = datetime.fromisoformat("2026-10-23T" + moment + "+08:00")
    with pytest.raises(ValueError, match="actual09:00"):
        epochs.bind_session("2026-10-23")
    assert not (store.directory(key) / "days/2026-10-23").exists()


def test_without_reviewed_proof_continuation_stays_rejected(tmp_path):
    epochs, sealer, store, key, job, clock = fixture(tmp_path)
    clock[0] = datetime.fromisoformat("2026-10-23T09:00:00+08:00")
    with pytest.raises(ValueError, match="explicit reviewed"):
        epochs.bind_session("2026-10-23")


@pytest.mark.parametrize("change", ["positions", "cash", "conditional_orders", "trade_history", "day_trades"])
def test_nonempty_accounts_need_separate_financial_recovery_contract(tmp_path, change):
    epochs, sealer, store, key, job, clock = fixture(tmp_path)
    owner = store.claim(key)
    state = owner.document["state"]
    if change == "positions":
        state["bus"]["portfolio"]["positions"] = {"600000": {"quantity": 100}}
    elif change == "cash":
        state["bus"]["portfolio"]["cash"] -= Decimal(1)
    elif change == "day_trades":
        state[change] = [{"quantity": 1}]
    else:
        state["bus"][change] = {"pending": True} if change == "conditional_orders" else [{"quantity": 1}]
    owner.commit(state, operation={"type": "phase_ready"}, events=[])
    owner.release()
    with pytest.raises(ValueError, match="narrow contract"):
        sealer.preview()


@pytest.mark.parametrize("change", ["desired", "pending", "accepted", "missing_input", "budget", "wrong_error"])
def test_unsafe_or_unresolved_native_failure_never_becomes_interruption_proof(tmp_path, change):
    epochs, sealer, store, key, job, clock = fixture(tmp_path)
    state = json.loads((job / "state.json").read_text())
    if change == "desired":
        store.set_desired(key, "running")
    elif change == "pending":
        state["pending"] = {"action": "unknown"}
    elif change == "accepted":
        (job / "attempts" / f"{0:032x}" / "codex-output.json").write_text("{}")
    elif change == "missing_input":
        (job / "attempts" / f"{0:032x}" / "codex-input.json").unlink()
    elif change == "budget":
        state["attempts"]["2026-10-19"] = 3
    else:
        state["error_code"] = "network_maybe"
    (job / "state.json").write_text(json.dumps(state))
    with pytest.raises(ValueError):
        sealer.preview()


@pytest.mark.parametrize(
    "change", ["budget", "attempt_file", "failed_pin", "head", "proof_range", "future_observation"]
)
def test_changed_sources_or_proof_are_rejected_before_pin(tmp_path, change):
    epochs, sealer, store, key, job, clock = fixture(tmp_path)
    seal(sealer)
    proof_path = store.directory(key) / "interruptions/2026-10-19-to-2026-10-23.json"
    if change == "budget":
        state = json.loads((job / "state.json").read_text())
        state["attempts"]["2026-10-19"] += 1
        (job / "state.json").write_text(json.dumps(state))
    elif change == "attempt_file":
        (job / "attempts" / f"{0:032x}" / "codex-input.json").write_text("{\"changed\":true}")
    elif change == "failed_pin":
        pin_path = store.directory(key) / "days/2026-10-19/execution-epoch.json"
        pin = read_checkpoint(pin_path)
        pin["bound_at"] = "2026-10-19T09:01:00+08:00"
        write_checkpoint(pin_path, pin)
    elif change == "head":
        owner = store.claim(key)
        owner.commit(owner.document["state"], operation={"type": "phase_ready"}, events=[])
        owner.release()
    else:
        proof = read_checkpoint(proof_path)
        if change == "proof_range":
            proof["binding"]["closed_gap_sessions"] = ["2026-10-19"]
            proof["binding_sha256"] = state_digest(proof["binding"])
        else:
            proof["created_at"] = "2026-10-24T16:00:00+08:00"
        write_checkpoint(proof_path, proof)
    clock[0] = datetime.fromisoformat("2026-10-23T09:00:00+08:00")
    with pytest.raises(ValueError):
        epochs.bind_session("2026-10-23")
    assert not (store.directory(key) / "days/2026-10-23/execution-epoch.json").exists()


def test_staging_and_settled_gate_unchanged_and_still_reject_interrupted_state(tmp_path):
    epochs, sealer, store, key, job, clock = fixture(tmp_path)
    seal(sealer)
    document = store.read(key)
    with pytest.raises(ValueError, match="fully settled"):
        epochs.stage(policies=candidate.CURRENT_POLICIES, effective_session="2026-10-23",
            expected_predecessor_head_sha256=document["head_sha256"],
            expected_predecessor_state_sha256=state_digest(document["state"]))


def test_legacy_pin_still_uses_original_v1_contract(tmp_path):
    epochs, sealer, store, key, job, clock = fixture(tmp_path)
    pin = epochs.restore_session_pin()
    assert pin["schema"] == "paper-session-execution-epoch-v1"
    assert pin["session_date"] == "2026-10-19"


def test_empty_environment_phase_marker_is_not_mislabelled_an_accepted_return(tmp_path):
    epochs, sealer, store, key, job, clock = fixture(tmp_path)
    owner = store.claim(key)
    owner.commit(owner.document["state"], operation={"type": "phase_completed", "phase": "open_1"}, events=[])
    owner.release()
    preview = sealer.preview()
    assert preview["binding"]["accepted_returns"] == 0
    assert preview["binding"]["accepted_agent_actions"] == 0
    assert preview["binding"]["environment_phase_markers"] == [{"revision": 6, "phase": "open_1"}]


@pytest.mark.parametrize("change", ["unknown_phase", "financial_event"])
def test_phase_marker_with_unknown_phase_or_events_is_not_an_empty_interruption(tmp_path, change):
    epochs, sealer, store, key, job, clock = fixture(tmp_path)
    owner = store.claim(key)
    owner.commit(owner.document["state"],
        operation={"type": "phase_completed", "phase": "unknown" if change == "unknown_phase" else "open_1"},
        events=[{"type": "order_submitted", "data": {}}] if change == "financial_event" else [])
    owner.release()
    with pytest.raises(ValueError):
        sealer.preview()


def test_naive_clock_is_rejected(tmp_path):
    epochs, sealer, store, key, job, clock = fixture(tmp_path)
    clock[0] = datetime(2026, 10, 22, 16)
    with pytest.raises(ValueError, match="timezone"):
        sealer.preview()


def test_unreviewed_attempts_in_a_skipped_day_block_single_interruption_proof(tmp_path):
    epochs, sealer, store, key, job, clock = fixture(tmp_path)
    state = json.loads((job / "state.json").read_text())
    state["attempts"]["2026-10-20"] = 1
    (job / "state.json").write_text(json.dumps(state))
    with pytest.raises(ValueError, match="skipped session"):
        sealer.preview()


def test_pin_cannot_refer_to_a_differently_named_sidecar(tmp_path):
    epochs, sealer, store, key, job, clock = fixture(tmp_path)
    seal(sealer)
    clock[0] = datetime.fromisoformat("2026-10-23T09:00:00+08:00")
    pin = epochs.bind_session("2026-10-23")
    pin["interruption_proof"] = "interruptions/2026-10-19-extra-to-2026-10-23.json"
    path = store.directory(key) / "days/2026-10-23/execution-epoch.json"
    write_checkpoint(path, pin)
    with pytest.raises(ValueError, match="exact canonical"):
        epochs.bind_session("2026-10-23")


def test_normal_continuous_runner_preparation_can_bind_reviewed_forward_pin(tmp_path, no_external_process_or_network):
    epochs, sealer, store, key, job, clock = fixture(tmp_path, revisions=182)
    seal(sealer)
    frozen = store.read(key)
    clock[0] = datetime.fromisoformat("2026-10-23T09:00:00+08:00")
    store.set_desired(key, "running")
    owner = store.claim(key)
    statuses = []
    pins = []

    async def prepare(dataset_root, target, *, stopped, progress):
        assert target == date(2026, 10, 23)
        assert store.read(key)["status"] == "waiting"
        statuses.append("waiting")
        progress(state="ready", latest_closed_session="2026-10-22")
        assert store.read(key)["data_preparation"]["state"] == "ready"
        return {"ready": True}

    class PinOnlyDay:
        def __init__(self, config, *, account_day, client_factory):
            self.feed = LiveFeed()
            self._fatal_error = None
            assert client_factory is not None

        async def _async_run(self):
            current = store.read(key)
            assert current["status"] == "running"
            statuses.append("running")
            assert current["revision"] == frozen["revision"] == 182
            assert current["state"] == frozen["state"]
            pins.append(epochs.bind_session(date(2026, 10, 23)))
            runner._cancel.set()

    runner = ContinuousPaperRunner(
        owner, dataset_root=tmp_path / "unused-dataset",
        runner_factory=PinOnlyDay, data_preparer=prepare,
    )
    runner.now = lambda: clock[0]
    try:
        no_external_process_or_network.run_until_complete(runner._run_days())
    finally:
        owner.release()
    assert statuses == ["waiting", "running"]
    assert pins[0]["schema"] == "paper-session-execution-epoch-v2"
    assert store.read(key)["revision"] == 182
    assert store.read(key)["state"]["completed_date"] == date(2026, 10, 16)


@pytest.mark.parametrize("change", ["name", "card", "options", "initial_cash", "extra_field"])
def test_sealed_initial_account_identity_cannot_change(tmp_path, change):
    epochs, sealer, store, key, job, clock = fixture(tmp_path)
    seal(sealer)
    account_path = store.directory(key) / "account.json"
    document = read_checkpoint(account_path)
    if change == "name":
        document["name"] = "Unexpected replacement label"
    elif change == "card":
        document["card"]["name"] = "Replacement strategy"
        document["card_sha256"] = state_digest(document["card"])
    elif change == "options":
        document["options"]["max_decision_calls_per_day"] = 151
    elif change == "initial_cash":
        document["initial_cash"] += Decimal(1)
    else:
        document["unacknowledged"] = "unknown"
    write_checkpoint(account_path, document)
    clock[0] = datetime.fromisoformat("2026-10-23T09:00:00+08:00")
    with pytest.raises(ValueError):
        epochs.bind_session("2026-10-23")


@pytest.mark.parametrize("kind", ["accepted", "malformed", "pending", "missing", "orphan_output"])
def test_gateway_accepted_or_unclassified_native_evidence_prevents_seal(tmp_path, kind):
    epochs, sealer, store, key, job, clock = fixture(tmp_path)
    root = store.directory(key) / "executors/2026-10-19/failed-fixture"
    state_path = root / "state.json"
    actions = root / "actions.jsonl"
    if kind == "accepted":
        gateway = DecisionGateway(run_id=f"{key}-failed-fixture", artifact_dir=root, recover=True)
        gateway._append_action({"type": "response_accepted", "agent_id": "strategy", "revision": 1})
        gateway._write_state()
    elif kind == "malformed":
        with actions.open("a", encoding="utf-8") as stream:
            stream.write("truncated-not-json")
    elif kind == "pending":
        state = json.loads(state_path.read_text(encoding="utf-8"))
        state["status"] = "waiting_agent"
        state["agents"] = {"strategy": {"revision": 1, "expired": False}}
        state_path.write_text(json.dumps(state), encoding="utf-8")
    elif kind == "missing":
        state_path.unlink()
    else:
        (root / "unknown-response.json").write_text('{"role":"assistant"}', encoding="utf-8")
    with pytest.raises(ValueError):
        sealer.preview()
    assert not (store.directory(key) / "interruptions").exists()


def test_sealed_gateway_artifacts_remain_immutable_before_forward_pin(tmp_path):
    epochs, sealer, store, key, job, clock = fixture(tmp_path)
    seal(sealer)
    root = store.directory(key) / "executors/2026-10-19/failed-fixture"
    (root / "late-native-output.json").write_text('{"unknown":true}', encoding="utf-8")
    clock[0] = datetime.fromisoformat("2026-10-23T09:00:00+08:00")
    with pytest.raises(ValueError):
        epochs.bind_session("2026-10-23")


def test_new_pending_epoch_cannot_use_an_old_interruption_seal(tmp_path):
    epochs, sealer, store, key, job, clock = fixture(tmp_path)
    seal(sealer)
    path = store.directory(key) / "execution_epochs/00000001.json"
    epoch = read_checkpoint(path)
    second = {
        **epoch, "sequence": 2, "id": "epoch_" + "b" * 32,
        "previous_epoch_sha256": state_digest(epoch), "effective_session": "2026-10-20",
        "settled_predecessor": {**epoch["settled_predecessor"], "settled_session": "2026-10-19"},
    }
    write_checkpoint(path.parent / "00000002.json", second)
    clock[0] = datetime.fromisoformat("2026-10-23T09:00:00+08:00")
    with pytest.raises(ValueError):
        epochs.bind_session("2026-10-23")

