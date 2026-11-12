"""An execution policy epoch is separate from immutable strategy/account history."""
import json
from datetime import date, datetime
from hashlib import sha256
from pathlib import Path

import pytest

from traderharness.core.checkpoint import state_digest
from traderharness.core.paper_account import PaperAccountStore

POLICIES = {
    "security_resolution_policy": "unmasked_exchange_suffix_v2",
    "phase_input_policy": "phase_visible_context_v2",
}


def make_settled_account(tmp_path):
    home = tmp_path / "home"
    store = PaperAccountStore(home / "paper/accounts")
    account = store.create(
        name="Epoch fixture",
        card={"id": "strategy", "name": "Frozen strategy"},
        initial_cash=1000,
        execution_mode="background", decision_provider="codex",
        codex_model="gpt-6-astra", codex_reasoning_effort="high",
        max_decision_calls_per_day=150,
    )
    owner = store.claim(account["id"])
    owner.commit(
        {"current_date": date(2026, 10, 16), "completed_date": date(2026, 10, 16),
         "bus": {"portfolio": {"cash": 1000, "positions": {}}}},
        operation={"type": "settlement"}, events=[], status="waiting",
    )
    owner.release()
    definition = home / "codex/executor/jobs/paper/definition.json"
    definition.parent.mkdir(parents=True)
    definition.write_text(json.dumps({
        "kind": "paper", "target_id": account["id"],
        "package_version": "1.2.0rc18", "tool_contract": "v13",
        "config": {"models": {"strategy": {"model": "gpt-6-astra", "reasoning_effort": "high"}}, "max_calls": 150},
    }), "utf-8")
    return store, account["id"], definition


def epoch_store(tmp_path):
    from traderharness.core.paper_execution_epoch import PaperExecutionEpochStore

    store, account_id, definition = make_settled_account(tmp_path)
    epochs = PaperExecutionEpochStore(
        store, account_id, definition_path=definition,
        now=lambda: datetime.fromisoformat("2026-10-16T15:10:00+08:00"),
    )
    return epochs, store, account_id, definition


def stage(epochs, store, account_id, **kwargs):
    document, _ = store.recovery_manifest(account_id)
    return epochs.stage(
        policies=POLICIES, effective_session="2026-10-19",
        expected_predecessor_head_sha256=document["head_sha256"],
        expected_predecessor_state_sha256=state_digest(document["state"]), **kwargs,
    )


def test_stage_future_epoch_preserves_account_definition_and_receipts(tmp_path):
    epochs, store, account_id, definition = epoch_store(tmp_path)
    protected = [path for path in store.directory(account_id).rglob("*") if path.is_file()]
    before = {str(path): sha256(path.read_bytes()).hexdigest() for path in protected + [definition]}
    result = stage(epochs, store, account_id)
    assert result["epoch"]["effective_session"] == "2026-10-19"
    assert result["epoch"]["policies"] == POLICIES
    assert before == {path: sha256(Path(path).read_bytes()).hexdigest() for path in before}
    assert store.read(account_id)["revision"] == 1


def test_same_session_activation_and_wrong_settled_head_are_rejected(tmp_path):
    epochs, store, account_id, _ = epoch_store(tmp_path)
    document = store.read(account_id)
    with pytest.raises(ValueError, match="next|future"):
        epochs.stage(policies=POLICIES, effective_session="2026-10-16",
            expected_predecessor_head_sha256=document["head_sha256"],
            expected_predecessor_state_sha256=state_digest(document["state"]))
    with pytest.raises(ValueError, match="predecessor"):
        epochs.stage(policies=POLICIES, effective_session="2026-10-19",
            expected_predecessor_head_sha256="0" * 64,
            expected_predecessor_state_sha256=state_digest(document["state"]))


def test_stage_is_idempotent_but_cannot_replace_a_frozen_future_epoch(tmp_path):
    epochs, store, account_id, _ = epoch_store(tmp_path)
    first = stage(epochs, store, account_id)
    assert stage(epochs, store, account_id) == first
    document = store.read(account_id)
    with pytest.raises(ValueError, match="already frozen"):
        epochs.stage(policies={**POLICIES, "phase_input_policy": "recorded_messages_v1"},
            effective_session="2026-10-19", expected_predecessor_head_sha256=document["head_sha256"],
            expected_predecessor_state_sha256=state_digest(document["state"]))
    assert len(epochs.describe()["epochs"]) == 1


@pytest.mark.parametrize("policies", [{**POLICIES, "model": "another-model"},
    {**POLICIES, "phase_input_policy": "unknown"}, {**POLICIES, "security_resolution_policy": []}])
def test_only_versioned_policy_selectors_can_be_staged(tmp_path, policies):
    epochs, store, account_id, _ = epoch_store(tmp_path)
    document = store.read(account_id)
    with pytest.raises(ValueError, match="policy"):
        epochs.stage(policies=policies, effective_session="2026-10-19",
            expected_predecessor_head_sha256=document["head_sha256"],
            expected_predecessor_state_sha256=state_digest(document["state"]))
    assert not list(epochs.root.glob("*.json"))


def test_epoch_pins_once_and_resumes_the_same_policy_after_legitimate_day_started(tmp_path):
    epochs, store, account_id, _ = epoch_store(tmp_path)
    staged = stage(epochs, store, account_id)
    epochs.now = lambda: datetime.fromisoformat("2026-10-19T09:00:00+08:00")
    pinned = epochs.bind_session(date(2026, 10, 19))
    assert pinned["epoch_sha256"] == staged["epoch_sha256"]
    assert pinned["policies"] == POLICIES
    path = store.directory(account_id) / "days/2026-10-19/execution-epoch.json"
    before = path.read_bytes()
    owner = store.claim(account_id)
    owner.commit({**owner.document["state"], "current_date": date(2026, 10, 19)},
        operation={"type": "day_started"}, events=[])
    owner.release()
    assert epochs.bind_session("2026-10-19") == pinned
    assert path.read_bytes() == before


def test_epoch_cannot_activate_mid_session_without_an_existing_daily_pin(tmp_path):
    epochs, store, account_id, _ = epoch_store(tmp_path)
    stage(epochs, store, account_id)
    epochs.now = lambda: datetime.fromisoformat("2026-10-19T09:40:00+08:00")
    owner = store.claim(account_id)
    owner.commit({**owner.document["state"], "current_date": date(2026, 10, 19)},
        operation={"type": "day_started"}, events=[])
    owner.release()
    with pytest.raises(ValueError, match="settled|already started"):
        epochs.bind_session("2026-10-19")
    assert not (store.directory(account_id) / "days/2026-10-19/execution-epoch.json").exists()


def test_stage_rejects_unsettled_head_and_non_next_session(tmp_path):
    epochs, store, account_id, _ = epoch_store(tmp_path)
    document = store.read(account_id)
    with pytest.raises(ValueError, match="next future"):
        epochs.stage(policies=POLICIES, effective_session="2026-10-20",
            expected_predecessor_head_sha256=document["head_sha256"],
            expected_predecessor_state_sha256=state_digest(document["state"]))
    owner = store.claim(account_id)
    owner.commit(owner.document["state"], operation={"type": "phase_ready"}, events=[])
    owner.release()
    with pytest.raises(ValueError, match="settlement"):
        stage(epochs, store, account_id)


def test_modified_policy_digest_and_definition_are_rejected_before_activation(tmp_path):
    from traderharness.core.checkpoint import read_checkpoint, write_checkpoint

    epochs, store, account_id, definition = epoch_store(tmp_path)
    stage(epochs, store, account_id)
    path = epochs.root / "00000001.json"
    original = path.read_bytes()
    value = read_checkpoint(path)
    value["policies"]["phase_input_policy"] = "recorded_messages_v1"
    write_checkpoint(path, value)
    with pytest.raises(ValueError, match="digest"):
        epochs.describe()
    path.write_bytes(original)
    definition.write_text(definition.read_text("utf-8") + "\n", "utf-8")
    epochs.now = lambda: datetime.fromisoformat("2026-10-19T09:00:00+08:00")
    with pytest.raises(ValueError, match="definition"):
        epochs.bind_session("2026-10-19")


def test_original_152_receipt_prefix_is_bound_without_rewriting_it(tmp_path):
    epochs, store, account_id, _ = epoch_store(tmp_path)
    owner = store.claim(account_id)
    for _ in range(152):
        owner.commit(owner.document["state"], operation={"type": "settlement"}, events=[], status="waiting")
    owner.release()
    value = stage(epochs, store, account_id)["epoch"]["settled_predecessor"]
    assert value["revision"] == 153
    assert value["protected_prefix_revision"] == 152
    assert len(value["protected_receipt_prefix"]) == 152
    assert value["protected_receipt_prefix_sha256"] == state_digest(value["protected_receipt_prefix"])
    assert value["source_package_version"] == "1.2.0rc18" and value["tool_contract"] == "v13"


def test_no_sidecar_keeps_legacy_and_does_not_create_daily_artifacts(tmp_path):
    epochs, store, account_id, _ = epoch_store(tmp_path)
    assert epochs.bind_session("2026-10-19") is None
    assert not epochs.root.exists()
    assert not (store.directory(account_id) / "days").exists()


@pytest.mark.parametrize("changed_identity", [None, "system_prompt", "mask_dates", "policy"])
def test_saved_legacy_agent_is_strictly_restored_before_future_policy_is_applied(
    tmp_path, monkeypatch, changed_identity,
):
    from types import SimpleNamespace

    import traderharness.core.paper_execution_epoch as epoch_module
    from traderharness.core.paper_account import PaperAccountDay
    from traderharness.core.paper_runner import PaperRunConfig, PaperTradingRunner

    epochs, store, account_id, _ = epoch_store(tmp_path)
    cfg = PaperRunConfig(session_id="legacy", agents=[{"id": "strategy"}], session_date=date(2026, 10, 16))
    legacy = PaperTradingRunner(cfg, client_factory=lambda _: SimpleNamespace())._build_agents()[0]
    saved_agent = legacy.export_state()
    if changed_identity == "system_prompt":
        saved_agent["identity"]["system_prompt"] += " unauthorized policy"
    elif changed_identity == "mask_dates":
        saved_agent["identity"]["mask_dates"] = True
    elif changed_identity == "policy":
        saved_agent["identity"]["policy"]["max_positions"] += 1
    owner = store.claim(account_id)
    owner.commit({**owner.document["state"], "agent": saved_agent, "bus": {"saved": "unchanged"}},
        operation={"type": "settlement"}, events=[])
    owner.release()
    stage(epochs, store, account_id)
    epochs.now = lambda: datetime.fromisoformat("2026-10-19T09:00:00+08:00")
    owner = store.claim(account_id)
    day = PaperAccountDay(owner)
    cfg = PaperRunConfig(session_id="current", agents=[{"id": "strategy"}], session_date=date(2026, 10, 19))
    runner = PaperTradingRunner(cfg, account_day=day, client_factory=lambda _: SimpleNamespace())
    monkeypatch.setattr(epoch_module, "PaperExecutionEpochStore", lambda *args: epochs)
    current = runner._build_agents()[0]
    assert current.checkpoint_identity() == legacy.checkpoint_identity()
    restored = []
    bus = SimpleNamespace(restore_state=restored.append)
    try:
        if changed_identity:
            with pytest.raises(ValueError, match="configuration changed"):
                runner._account_for_engine().attach(current, bus)
            assert current.security_resolution_policy == "exact_v1"
            assert current.phase_input_policy == "recorded_messages_v1"
            return
        runner._account_for_engine().attach(current, bus)
        assert restored == [{"saved": "unchanged"}]
        assert current.phase_input_policy == POLICIES["phase_input_policy"]
        assert current.security_resolution_policy == POLICIES["security_resolution_policy"]
        assert current._loop.phase_input_policy == current.phase_input_policy
        assert current._loop.system_prompt == current._system_prompt
        assert runner._execution_epoch["epoch_id"] in current._system_prompt
        assert store.read(account_id)["revision"] == 2
        owner.commit({**owner.document["state"], "current_date": date(2026, 10, 19),
                      "agent": current.export_state()}, operation={"type": "day_started"}, events=[])
        resumed = PaperTradingRunner(
            cfg, account_day=PaperAccountDay(owner), client_factory=lambda _: SimpleNamespace())
        restored_agent = resumed._build_agents()[0]
        assert restored_agent.checkpoint_identity() == current.checkpoint_identity()
        resumed._account_for_engine().attach(restored_agent, bus)
        assert restored_agent.checkpoint_identity() == current.checkpoint_identity()
        assert store.read(account_id)["revision"] == 3
    finally:
        owner.release()


def test_future_binding_and_missed_activation_are_rejected(tmp_path):
    epochs, store, account_id, _ = epoch_store(tmp_path)
    stage(epochs, store, account_id)
    with pytest.raises(ValueError, match="actual current"):
        epochs.bind_session("2026-10-19")
    owner = store.claim(account_id)
    owner.commit({**owner.document["state"], "current_date": date(2026, 10, 19),
                  "completed_date": date(2026, 10, 19)}, operation={"type": "settlement"}, events=[])
    owner.release()
    epochs.now = lambda: datetime.fromisoformat("2026-10-20T09:00:00+08:00")
    with pytest.raises(ValueError, match="missed initial"):
        epochs.bind_session("2026-10-20")


def test_epoch_carries_forward_and_appends_a_new_policy_chain_after_real_settlement(tmp_path):
    epochs, store, account_id, _ = epoch_store(tmp_path)
    first = stage(epochs, store, account_id)
    first_bytes = (epochs.root / "00000001.json").read_bytes()
    epochs.now = lambda: datetime.fromisoformat("2026-10-19T09:00:00+08:00")
    monday = epochs.bind_session("2026-10-19")
    owner = store.claim(account_id)
    owner.commit({**owner.document["state"], "current_date": date(2026, 10, 19),
                  "completed_date": date(2026, 10, 19)}, operation={"type": "settlement"}, events=[])
    owner.release()
    assert epochs.restore_session_pin() == monday
    epochs.now = lambda: datetime.fromisoformat("2026-10-19T15:10:00+08:00")
    document = store.read(account_id)
    second = epochs.stage(policies={**POLICIES, "security_resolution_policy": "exact_v1"},
        effective_session="2026-10-20", expected_predecessor_head_sha256=document["head_sha256"],
        expected_predecessor_state_sha256=state_digest(document["state"]))
    assert second["epoch"]["previous_epoch_sha256"] == first["epoch_sha256"]
    assert (epochs.root / "00000001.json").read_bytes() == first_bytes
    epochs.now = lambda: datetime.fromisoformat("2026-10-20T09:00:00+08:00")
    tuesday = epochs.bind_session("2026-10-20")
    assert tuesday["epoch_sha256"] == second["epoch_sha256"]
    assert epochs.restore_session_pin() == monday  # Strict restore still uses Monday's acknowledged identity.


def test_tampered_daily_pin_and_original_receipt_prefix_are_rejected(tmp_path):
    from traderharness.core.checkpoint import read_checkpoint, write_checkpoint

    epochs, store, account_id, _ = epoch_store(tmp_path)
    stage(epochs, store, account_id)
    epochs.now = lambda: datetime.fromisoformat("2026-10-19T09:00:00+08:00")
    epochs.bind_session("2026-10-19")
    pin_path = store.directory(account_id) / "days/2026-10-19/execution-epoch.json"
    pin_bytes = pin_path.read_bytes()
    pin = read_checkpoint(pin_path)
    pin["policies"]["phase_input_policy"] = "recorded_messages_v1"
    write_checkpoint(pin_path, pin)
    with pytest.raises(ValueError, match="Pinned"):
        epochs.bind_session("2026-10-19")
    pin_path.write_bytes(pin_bytes)
    receipt_path = store.directory(account_id) / "receipts/00000001.json"
    # A valid checkpoint envelope still cannot authorize a changed original receipt.
    receipt = read_checkpoint(receipt_path)
    receipt["operation"]["changed"] = True
    write_checkpoint(receipt_path, receipt)
    with pytest.raises(ValueError, match="receipt|chain"):
        epochs.bind_session("2026-10-19")


def test_natural_account_change_during_staging_is_rejected_without_policy_write(tmp_path, monkeypatch):
    epochs, store, account_id, _ = epoch_store(tmp_path)
    read_manifest = store.recovery_manifest
    calls = []

    def changing_manifest(key):
        calls.append(key)
        if len(calls) == 2:
            owner = store.claim(account_id)
            owner.commit(owner.document["state"], operation={"type": "settlement"}, events=[])
            owner.release()
        return read_manifest(key)

    document = store.read(account_id)
    monkeypatch.setattr(store, "recovery_manifest", changing_manifest)
    with pytest.raises(ValueError, match="changed while staging"):
        epochs.stage(policies=POLICIES, effective_session="2026-10-19",
            expected_predecessor_head_sha256=document["head_sha256"],
            expected_predecessor_state_sha256=state_digest(document["state"]))
    assert store.read(account_id)["revision"] == 2
    assert not list(epochs.root.glob("*.json"))


def fresh_genesis(tmp_path):
    from traderharness.core.paper_execution_epoch import PaperExecutionEpochStore

    store = PaperAccountStore(tmp_path / "accounts")
    created = store.create(name="New policy", card={"id": "strategy"}, initial_cash=1000,
        execution_mode="background", decision_provider="codex", codex_model="gpt-6-astra",
        codex_reasoning_effort="high", max_decision_calls_per_day=150)
    epochs = PaperExecutionEpochStore(store, created["id"],
        now=lambda: datetime.fromisoformat("2026-10-16T08:30:00+08:00"))
    return epochs, store, created


@pytest.mark.parametrize("changed", ["state", "head", "desired", "receipt", "pin", "identity", "settled"])
def test_genesis_refuses_existing_or_changed_accounts_and_any_existing_artifacts(tmp_path, changed):
    from traderharness.core.checkpoint import write_checkpoint

    epochs, store, created = fresh_genesis(tmp_path)
    account_id = created["id"]
    if changed in {"state", "head", "identity"}:
        altered = dict(created)
        altered.pop("desired")
        if changed == "state":
            altered["state"] = {"cash": 999}
        elif changed == "head":
            altered["head_sha256"] = "0" * 64
        else:
            altered["options"] = {**created["options"], "max_decision_calls_per_day": 200}
        write_checkpoint(store.directory(account_id) / "account.json", altered)
    elif changed == "desired":
        store.set_desired(account_id, "running")
    elif changed == "receipt":
        write_checkpoint(store.directory(account_id) / "receipts/00000001.json", {"orphan": True})
    elif changed == "pin":
        write_checkpoint(store.directory(account_id) / "days/2026-10-16/execution-epoch.json", {"pin": True})
    else:
        owner = store.claim(account_id)
        owner.commit({"current_date": date(2026, 10, 16), "completed_date": date(2026, 10, 16)},
            operation={"type": "settlement"}, events=[])
        owner.release()
    with pytest.raises(ValueError, match="genesis|newly created"):
        epochs.initialize_genesis(created)
    assert not (epochs.root / "genesis.json").exists()


def test_explicit_genesis_activates_only_the_actual_first_session_and_resumes_its_exact_policy(tmp_path, monkeypatch):
    from types import SimpleNamespace

    import traderharness.core.paper_execution_epoch as epoch_module
    from traderharness.core.paper_account import PaperAccountDay
    from traderharness.core.paper_runner import PaperRunConfig, PaperTradingRunner

    epochs, store, created = fresh_genesis(tmp_path)
    before = (store.directory(created["id"]) / "account.json").read_bytes()
    genesis = epochs.initialize_genesis(created)
    assert genesis["epoch"]["policies"] == POLICIES
    assert (store.directory(created["id"]) / "account.json").read_bytes() == before
    with pytest.raises(ValueError, match="actual current"):
        epochs.bind_session("2026-10-19")
    epochs.now = lambda: datetime.fromisoformat("2026-10-16T09:00:00+08:00")
    monkeypatch.setattr(epoch_module, "PaperExecutionEpochStore", lambda *args: epochs)
    owner = store.claim(created["id"])
    config = PaperRunConfig(session_id="genesis", agents=[{"id": "strategy"}], session_date=date(2026, 10, 16))
    runner = PaperTradingRunner(config, account_day=PaperAccountDay(owner), client_factory=lambda _: SimpleNamespace())
    bus = SimpleNamespace(restore_state=lambda _: None)
    try:
        agent = runner._build_agents()[0]
        runner._account_for_engine().attach(agent, bus)
        assert agent.phase_input_policy == POLICIES["phase_input_policy"]
        owner.commit({"current_date": config.session_date, "agent": agent.export_state(), "bus": {}},
            operation={"type": "day_started"}, events=[])
        resumed = PaperTradingRunner(
            config, account_day=PaperAccountDay(owner), client_factory=lambda _: SimpleNamespace())
        same_agent = resumed._build_agents()[0]
        resumed._account_for_engine().attach(same_agent, bus)
        assert same_agent.checkpoint_identity() == agent.checkpoint_identity()
        assert epochs.describe()["genesis"] == genesis and epochs.describe()["epochs"] == []
        assert store.read(created["id"])["revision"] == 1
    finally:
        owner.release()


def test_genesis_chain_can_stage_only_after_settlement_with_the_actual_frozen_definition(tmp_path):
    epochs, store, created = fresh_genesis(tmp_path)
    genesis = epochs.initialize_genesis(created)
    epochs.bind_session("2026-10-16")
    owner = store.claim(created["id"])
    owner.commit({"current_date": date(2026, 10, 16), "completed_date": date(2026, 10, 16)},
        operation={"type": "settlement"}, events=[])
    owner.release()
    epochs.now = lambda: datetime.fromisoformat("2026-10-16T15:10:00+08:00")
    with pytest.raises(ValueError, match="existing paper executor definition"):
        stage(epochs, store, created["id"])
    epochs.definition_path = tmp_path / "definition.json"
    epochs.definition_path.write_text(json.dumps({"kind": "paper", "target_id": created["id"],
        "package_version": "1.2.0rc18", "tool_contract": "v13",
        "config": {"models": {"strategy": {"model": "gpt-6-astra", "reasoning_effort": "high"}},
                   "max_calls": 150}}), "utf-8")
    result = stage(epochs, store, created["id"])
    assert result["epoch"]["previous_epoch_sha256"] == genesis["epoch_sha256"]
    assert result["epoch"]["settled_predecessor"]["definition_sha256"] == sha256(
        epochs.definition_path.read_bytes()).hexdigest()
    assert epochs.describe()["genesis"] == genesis


@pytest.mark.parametrize("field", ["card", "options", "initial_cash"])
def test_future_epoch_rejects_changed_frozen_account_configuration(tmp_path, field):
    from traderharness.core.checkpoint import read_checkpoint, write_checkpoint

    epochs, store, account_id, _ = epoch_store(tmp_path)
    stage(epochs, store, account_id)
    path = store.directory(account_id) / "account.json"
    document = read_checkpoint(path)
    if field == "card":
        document["card"]["name"] = "Changed strategy"
        document["card_sha256"] = state_digest(document["card"])
    elif field == "options":
        document["options"]["poll_seconds"] = 90
    else:
        document["initial_cash"] += 1
    write_checkpoint(path, document)
    epochs.now = lambda: datetime.fromisoformat("2026-10-19T09:00:00+08:00")
    with pytest.raises(ValueError, match="Frozen execution"):
        epochs.bind_session("2026-10-19")
