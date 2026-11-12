"""Future paper execution policies, separate from frozen strategy/account history.

An epoch is an append-only sidecar anchored to an acknowledged settlement.
The account store remains the sole owner of financial state. This module never
edits its card, options, receipts, executor definition, cash or daily budget.
"""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import date, datetime
from pathlib import Path

from traderharness.core.calendar import TradingCalendar
from traderharness.core.checkpoint import read_checkpoint, read_state_text, state_digest, write_checkpoint
from traderharness.core.lease import FileLease
from traderharness.core.paper_execution import MARKET_TIMEZONE

DEFAULT_POLICIES = {
    "security_resolution_policy": "exact_v1",
    "phase_input_policy": "recorded_messages_v1",
}
CURRENT_POLICIES = {
    "security_resolution_policy": "unmasked_exchange_suffix_v2",
    "phase_input_policy": "phase_visible_context_v2",
}
POLICY_VALUES = {
    "security_resolution_policy": frozenset({"exact_v1", "unmasked_exchange_suffix_v2"}),
    "phase_input_policy": frozenset({"recorded_messages_v1", "phase_visible_context_v2"}),
}


def executor_definition_path(account_id: str) -> Path:
    """Locate the existing job definition without creating or changing a job."""
    from traderharness.codex.executor_store import ExecutorStore
    from traderharness.paths import codex_dir

    return codex_dir() / "executor/jobs" / ExecutorStore.job_id("paper", account_id) / "definition.json"


def _policies(value):
    if not isinstance(value, dict) or set(value) != set(DEFAULT_POLICIES):
        raise ValueError("Execution epoch requires exactly the two supported policy selectors")
    if any(not isinstance(value[key], str) or value[key] not in POLICY_VALUES[key] for key in DEFAULT_POLICIES):
        raise ValueError("Unknown execution policy selector")
    return dict(value)


def _day(value):
    if isinstance(value, datetime):
        raise ValueError("A session must be an exchange date, not a timestamp")
    return value if isinstance(value, date) else date.fromisoformat(value)


class PaperExecutionEpochStore:
    def __init__(self, account_store, account_id, *, definition_path=None, now=None):
        self.accounts = account_store
        self.account_id = account_id
        self.directory = account_store.directory(account_id)
        self.root = self.directory / "execution_epochs"
        self.definition_path = (Path(definition_path) if definition_path is not None
                                else executor_definition_path(account_id))
        self.now = now or (lambda: datetime.now(MARKET_TIMEZONE))

    def _now(self):
        value = self.now()
        if value.utcoffset() is None:
            raise ValueError("Execution epoch clock must include a timezone")
        return value.astimezone(MARKET_TIMEZONE)

    def _definition(self, document):
        try:
            raw = read_state_text(self.definition_path).encode("utf-8")
            definition = json.loads(raw)
        except (OSError, ValueError) as exc:
            raise ValueError("A verified existing paper executor definition is required") from exc
        if definition.get("kind") != "paper" or definition.get("target_id") != self.account_id:
            raise ValueError("Executor definition belongs to a different account")
        options = document["options"]
        selection = (definition.get("config", {}).get("models") or {}).get(document["card"]["id"], {})
        actual_model = (selection.get("model"), selection.get("reasoning_effort"),
                        definition.get("config", {}).get("max_calls"))
        if actual_model != (
            options.get("codex_model"), options.get("codex_reasoning_effort"), options.get("max_decision_calls_per_day")
        ):
            raise ValueError("Frozen model, reasoning effort or budget does not match the account")
        if options.get("decision_provider") != "codex" or options.get("execution_mode") != "background":
            raise ValueError("Execution epochs require an existing Codex background paper account")
        if not definition.get("package_version") or not definition.get("tool_contract"):
            raise ValueError("Executor version and tool contract must remain explicit")
        return {
            "definition_sha256": hashlib.sha256(raw).hexdigest(),
            "definition_payload_sha256": state_digest(definition),
            "source_package_version": definition["package_version"],
            "tool_contract": definition["tool_contract"],
            "model_configuration_sha256": state_digest(definition["config"]),
        }

    def _binding(self, document, manifest, prefix_revision=None, *, definition_required=True):
        revision = document["revision"]
        prefix_revision = min(152, revision) if prefix_revision is None else prefix_revision
        minimum_prefix = 1 if definition_required else 0
        if type(prefix_revision) is not int or not minimum_prefix <= prefix_revision <= revision:
            raise ValueError("Protected original receipt prefix is invalid")
        prefix = {
            f"{index:08d}": hashlib.sha256((self.directory / "receipts" / f"{index:08d}.json").read_bytes()).hexdigest()
            for index in range(1, prefix_revision + 1)
        }
        return {
            "account_id": self.account_id,
            "account_created_at": document["created_at"],
            "revision": revision,
            "head_sha256": document["head_sha256"],
            "state_sha256": manifest["state_sha256"],
            "card_sha256": manifest["card_sha256"],
            "options_sha256": manifest["options_sha256"],
            "initial_cash_sha256": manifest["initial_cash_sha256"],
            "settled_session": str((document.get("state") or {}).get("completed_date") or ""),
            "protected_prefix_revision": prefix_revision,
            "protected_receipt_prefix_sha256": state_digest(prefix),
            "protected_receipt_prefix": prefix,
            **(self._definition(document) if definition_required else {"origin_kind": "genesis"}),
        }

    def _account_manifest(self):
        document = self.accounts.read(self.account_id)
        if document["revision"] != 0:
            return self.accounts.recovery_manifest(self.account_id)
        if (document["head_sha256"] is not None or document["state"] is not None
                or any((self.directory / "receipts").glob("*.json"))):
            raise ValueError("Execution genesis requires an empty acknowledged origin without prepared receipts")
        return document, {
            "state_sha256": state_digest(document["state"]), "card_sha256": document["card_sha256"],
            "options_sha256": state_digest(document["options"]),
            "initial_cash_sha256": state_digest(document["initial_cash"]),
        }

    def _genesis(self):
        path = self.root / "genesis.json"
        if not path.is_file():
            return None
        value = read_checkpoint(path)
        initial = value.get("initial_account") or {}
        if (value.get("schema") != "paper-execution-genesis-v1" or value.get("account_id") != self.account_id
                or value.get("sequence") != 0 or value.get("previous_epoch_sha256") is not None
                or value.get("effective_session") is not None or value.get("policies") != CURRENT_POLICIES
                or value.get("policy_sha256") != state_digest(CURRENT_POLICIES)
                or not re.fullmatch(r"epoch_[0-9a-f]{32}", str(value.get("id", "")))
                or initial.get("id") != self.account_id or initial.get("revision") != 0
                or initial.get("head_sha256") is not None or initial.get("state") is not None
                or initial.get("status") != "paused" or initial.get("desired") != "paused"
                or initial.get("card_sha256") != state_digest(initial.get("card"))
                or value.get("initial_account_sha256") != state_digest(initial)
                or not re.fullmatch(r"[0-9a-f]{64}", str(value.get("initial_account_file_sha256", "")))):
            raise ValueError("Execution genesis is not an explicit unchanged revision-zero origin")
        when = datetime.fromisoformat(value["created_at"])
        if when.utcoffset() is None:
            raise ValueError("Execution genesis observation must include a timezone")
        origin_manifest = {"state_sha256": state_digest(None), "card_sha256": initial["card_sha256"],
                           "options_sha256": state_digest(initial["options"]),
                           "initial_cash_sha256": state_digest(initial["initial_cash"])}
        if value.get("account_origin") != self._binding(initial, origin_manifest, 0, definition_required=False):
            raise ValueError("Execution genesis frozen account origin changed")
        return {"epoch": value, "epoch_sha256": state_digest(value)}

    def initialize_genesis(self, created_account):
        """Called only within normal create, before the new account is returned.

        This is deliberately absent from the public operation/RPC surface. An
        existing unmarked account is never inferred to use current policies.
        """
        runner_lease = FileLease(self.directory / "runner.lock")
        runner_lease.acquire()
        try:
            document, manifest = self._account_manifest()
            receipts = self.directory / "receipts"
            if (document != created_account or document["revision"] != 0 or document["head_sha256"] is not None
                    or document["state"] is not None or document["desired"] != "paused"
                    or document["status"] != "paused" or any(receipts.glob("*.json"))
                    or self.root.exists() or (self.directory / "days").exists()):
                raise ValueError("Execution genesis requires the exact newly created untouched account")
            value = {
                "schema": "paper-execution-genesis-v1", "sequence": 0,
                "id": "epoch_" + uuid.uuid4().hex, "account_id": self.account_id,
                "created_at": self._now().isoformat(), "effective_session": None,
                "initial_account": document, "initial_account_sha256": state_digest(document),
                "initial_account_file_sha256": hashlib.sha256(
                    (self.directory / "account.json").read_bytes()).hexdigest(),
                "account_origin": self._binding(document, manifest, 0, definition_required=False),
                "previous_epoch_sha256": None, "policies": dict(CURRENT_POLICIES),
                "policy_sha256": state_digest(CURRENT_POLICIES),
            }
            write_checkpoint(self.root / "genesis.json", value)
            return {"epoch": value, "epoch_sha256": state_digest(value)}
        finally:
            runner_lease.release()

    def _settled(self, document):
        state = document.get("state") or {}
        completed = state.get("completed_date")
        current = state.get("current_date")
        if not completed or not current or _day(completed) != _day(current):
            raise ValueError("A fully settled predecessor is required before staging an execution epoch")
        receipt = read_checkpoint(self.directory / "receipts" / f"{document['revision']:08d}.json")
        if (receipt.get("operation") or {}).get("type") != "settlement":
            raise ValueError("The acknowledged predecessor head must be the actual settlement receipt")
        if _day(completed) > self._now().date():
            raise ValueError("A future settlement cannot activate an execution epoch")
        return _day(completed)

    def _chain(self):
        result = []
        genesis = self._genesis()
        previous = genesis["epoch_sha256"] if genesis else None
        previous_session = None
        for index, path in enumerate(sorted(self.root.glob("[0-9]" * 8 + ".json")), 1):
            if path.name != f"{index:08d}.json":
                raise ValueError("Execution epoch chain sequence is damaged")
            value = read_checkpoint(path)
            if value.get("schema") != "paper-execution-epoch-v1" or value.get("sequence") != index:
                raise ValueError("Execution epoch schema or sequence is invalid")
            if value.get("account_id") != self.account_id or value.get("previous_epoch_sha256") != previous:
                raise ValueError("Execution epoch account or predecessor chain changed")
            _policies(value.get("policies"))
            if value.get("policy_sha256") != state_digest(value["policies"]):
                raise ValueError("Execution policy digest changed")
            if not re.fullmatch(r"epoch_[0-9a-f]{32}", str(value.get("id", ""))):
                raise ValueError("Execution epoch identity is invalid")
            when = datetime.fromisoformat(value["created_at"])
            if when.utcoffset() is None or _day(value["effective_session"]) <= when.astimezone(MARKET_TIMEZONE).date():
                raise ValueError("Execution epoch was not staged before its future session")
            target = _day(value["effective_session"])
            binding = value["settled_predecessor"]
            settled = _day(binding["settled_session"])
            if (target != TradingCalendar(strict=True).next_trading_day(settled)
                    or previous_session is not None and target <= previous_session
                    or type(binding["revision"]) is not int or binding["revision"] < 1
                    or binding["protected_prefix_revision"] != min(152, binding["revision"])):
                raise ValueError("Execution epoch session sequence or settled predecessor changed")
            previous_session = target
            previous = state_digest(value)
            result.append({"epoch": value, "epoch_sha256": previous})
        return result

    def _verify_predecessor(self, binding, document, manifest):
        if binding.get("account_id") != self.account_id or document["revision"] < binding["revision"]:
            raise ValueError("Execution epoch predecessor is not an acknowledged ancestor")
        genesis_binding = binding.get("origin_kind") == "genesis"
        actual = self._binding(document, manifest, binding["protected_prefix_revision"],
                               definition_required=not genesis_binding)
        fixed = (
            "account_id", "account_created_at", "card_sha256", "options_sha256", "initial_cash_sha256",
            "protected_prefix_revision", "protected_receipt_prefix_sha256",
            "protected_receipt_prefix",
        )
        if not genesis_binding:
            fixed += ("definition_sha256", "definition_payload_sha256", "source_package_version", "tool_contract",
                      "model_configuration_sha256")
        if any(actual[key] != binding[key] for key in fixed):
            raise ValueError("Frozen execution definition or original receipt prefix changed")
        if genesis_binding and binding["revision"] == 0:
            if (binding["head_sha256"] is not None or binding["state_sha256"] != state_digest(None)
                    or binding["settled_session"] or binding["protected_prefix_revision"] != 0):
                raise ValueError("Execution genesis predecessor is not the empty account origin")
            return
        receipt = read_checkpoint(self.directory / "receipts" / f"{binding['revision']:08d}.json")
        if state_digest(receipt) != binding["head_sha256"] or receipt["state_sha256"] != binding["state_sha256"]:
            raise ValueError("Execution epoch predecessor head or state changed")
        if (receipt.get("operation") or {}).get("type") != "settlement":
            raise ValueError("Execution epoch predecessor is not a settlement")

    def stage(self, *, policies, effective_session, expected_predecessor_head_sha256,
              expected_predecessor_state_sha256):
        policies = _policies(policies)
        target = _day(effective_session)
        now = self._now()
        document, manifest = self.accounts.recovery_manifest(self.account_id)
        settled = self._settled(document)
        if target <= now.date() or target != TradingCalendar(strict=True).next_trading_day(settled):
            raise ValueError("Policy changes apply only to the next future exchange session after settlement")
        if (expected_predecessor_head_sha256, expected_predecessor_state_sha256) != (
            document["head_sha256"], manifest["state_sha256"]
        ):
            raise ValueError("Settled predecessor head or state changed; refresh before staging")
        binding = self._binding(document, manifest)
        self.root.mkdir(parents=True, exist_ok=True)
        lease = FileLease(self.root / ".epoch.lock")
        lease.acquire()
        try:
            chain = self._chain()
            for existing in chain:
                epoch = existing["epoch"]
                if epoch["effective_session"] == target.isoformat():
                    if epoch["policies"] == policies and epoch["settled_predecessor"] == binding:
                        return existing
                    raise ValueError("A different epoch is already frozen for this session")
            if chain and target <= _day(chain[-1]["epoch"]["effective_session"]):
                raise ValueError("New execution epochs must follow the existing policy chain")
            again, current = self.accounts.recovery_manifest(self.account_id)
            if self._binding(again, current, binding["protected_prefix_revision"]) != binding:
                raise ValueError("The settled predecessor changed while staging; no epoch written")
            created_at = self._now()
            if target <= created_at.date():
                raise ValueError("The next session is no longer in the future; no epoch written")
            value = {
                "schema": "paper-execution-epoch-v1", "sequence": len(chain) + 1,
                "id": "epoch_" + uuid.uuid4().hex, "account_id": self.account_id,
                "created_at": created_at.isoformat(), "effective_session": target.isoformat(),
                "settled_predecessor": binding,
                "previous_epoch_sha256": (chain[-1]["epoch_sha256"] if chain
                                           else (self._genesis() or {}).get("epoch_sha256")),
                "policies": policies, "policy_sha256": state_digest(policies),
            }
            path = self.root / f"{value['sequence']:08d}.json"
            if path.exists():
                raise ValueError("Execution epoch append target already exists")
            write_checkpoint(path, value)
            return {"epoch": value, "epoch_sha256": state_digest(value)}
        finally:
            lease.release()

    def describe(self):
        """Read sidecars only; inspection never stages or activates a policy."""
        chain = self._chain()
        return {"account_id": self.account_id, "defaults": dict(DEFAULT_POLICIES),
                "genesis": self._genesis(), "epochs": chain}

    def restore_session_pin(self):
        """Return the acknowledged Agent's old policy, without changing identity.

        The frozen account's attach method still validates the complete Agent
        identity. A future epoch is applied only after that strict restore.
        """
        document, manifest = self._account_manifest()
        current = (document.get("state") or {}).get("current_date")
        if not current:
            return None
        current = _day(current)
        path = self.directory / "days" / current.isoformat() / "execution-epoch.json"
        chain = self._chain()
        if not path.is_file():
            if self._genesis() or any(_day(item["epoch"]["effective_session"]) <= current for item in chain):
                raise ValueError("The acknowledged session is missing its execution epoch pin")
            return None
        pinned = read_checkpoint(path)
        genesis = self._genesis()
        entries = ([genesis] if genesis else []) + chain
        entry = next((item for item in entries if item["epoch"]["id"] == pinned.get("epoch_id")), None)
        if pinned.get("schema") == "paper-session-execution-epoch-v2":
            if entry is None:
                raise ValueError("Interrupted daily pin has an unknown epoch")
            self._verify_predecessor(entry["epoch"].get("settled_predecessor"), document, manifest)
            from traderharness.core.paper_interruption import PaperInterruptionStore
            return PaperInterruptionStore(self).validate_pin(pinned, document, manifest, current, entry)
        if (pinned.get("schema") != "paper-session-execution-epoch-v1"
                or pinned.get("account_id") != self.account_id or pinned.get("session_date") != current.isoformat()
                or entry is None or pinned.get("epoch_sha256") != entry["epoch_sha256"]
                or pinned.get("policies") != entry["epoch"]["policies"]
                or pinned.get("policy_sha256") != entry["epoch"]["policy_sha256"]):
            raise ValueError("The acknowledged session execution epoch pin changed")
        self._verify_predecessor(entry["epoch"].get("settled_predecessor", entry["epoch"].get("account_origin")),
                                 document, manifest)
        self._verify_predecessor(pinned["session_predecessor"], document, manifest)
        return pinned

    def bind_session(self, session_date):
        """Freeze one daily selection before its first turn, or read its prior pin."""
        target = _day(session_date)
        path = self.directory / "days" / target.isoformat() / "execution-epoch.json"
        genesis = self._genesis()
        chain = self._chain()
        if not chain and not genesis and not path.is_file():
            return None  # Exact legacy path: no new sidecar, prompt or account write.
        document, manifest = self._account_manifest()
        by_id = {item["epoch"]["id"]: item for item in ([genesis] if genesis else []) + chain}
        if path.is_file():
            if target != self._now().date():
                raise ValueError("A pinned epoch may be resumed only for the actual current session")
            pinned = read_checkpoint(path)
            entry = by_id.get(pinned.get("epoch_id"))
            if pinned.get("schema") == "paper-session-execution-epoch-v2":
                if entry is None:
                    raise ValueError("Interrupted daily pin has an unknown epoch")
                self._verify_predecessor(entry["epoch"].get("settled_predecessor"), document, manifest)
                from traderharness.core.paper_interruption import PaperInterruptionStore
                return PaperInterruptionStore(self).validate_pin(pinned, document, manifest, target, entry)
            if (pinned.get("schema") != "paper-session-execution-epoch-v1"
                    or pinned.get("account_id") != self.account_id
                    or pinned.get("session_date") != target.isoformat() or entry is None
                    or pinned.get("epoch_sha256") != entry["epoch_sha256"]
                    or pinned.get("policies") != entry["epoch"]["policies"]
                    or pinned.get("policy_sha256") != entry["epoch"]["policy_sha256"]):
                raise ValueError("Pinned daily execution epoch changed")
            self._verify_predecessor(entry["epoch"].get("settled_predecessor", entry["epoch"].get("account_origin")),
                                     document, manifest)
            self._verify_predecessor(pinned["session_predecessor"], document, manifest)
            return pinned
        candidates = [item for item in chain if _day(item["epoch"]["effective_session"]) <= target]
        if not candidates and genesis is None:
            return None
        selected = candidates[-1] if candidates else genesis
        epoch = selected["epoch"]
        is_genesis = epoch.get("schema") == "paper-execution-genesis-v1"
        self._verify_predecessor(epoch.get("settled_predecessor", epoch.get("account_origin")), document, manifest)
        if is_genesis and document["revision"] == 0:
            if document["state"] is not None or document["head_sha256"] is not None:
                raise ValueError("The initial execution session requires the untouched account origin")
        else:
            state = document.get("state") or {}
            if state.get("current_date") and state.get("current_date") != state.get("completed_date"):
                from traderharness.core.paper_interruption import PaperInterruptionStore
                return PaperInterruptionStore(self).bind_session(target, selected)
            settled = self._settled(document)
            if target != TradingCalendar(strict=True).next_trading_day(settled):
                raise ValueError("An execution epoch cannot be activated inside an already started session")
        if target != self._now().date():
            raise ValueError("A daily epoch may be bound only for the actual current exchange session")
        if not TradingCalendar(strict=True).get_trading_days(target, target):
            raise ValueError("An execution epoch requires a real exchange session")
        if is_genesis and document["revision"] > 0:
            old_date = _day(document["state"]["current_date"])
            old_pin = self.directory / "days" / old_date.isoformat() / "execution-epoch.json"
            if not old_pin.is_file():
                raise ValueError("An acknowledged genesis session is missing its initial execution pin")
        if not is_genesis and target > _day(epoch["effective_session"]):
            first_path = self.directory / "days" / epoch["effective_session"] / "execution-epoch.json"
            if not first_path.is_file() or read_checkpoint(first_path).get("epoch_sha256") != selected["epoch_sha256"]:
                raise ValueError("A missed initial epoch session cannot silently activate later")
        predecessor = self._binding(document, manifest,
            0 if is_genesis else epoch["settled_predecessor"]["protected_prefix_revision"],
            definition_required=not is_genesis)
        if (not is_genesis and target == _day(epoch["effective_session"])
                and predecessor != epoch["settled_predecessor"]):
            raise ValueError("The activation session no longer follows its exact settled predecessor")
        value = {
            "schema": "paper-session-execution-epoch-v1", "account_id": self.account_id,
            "session_date": target.isoformat(), "epoch_id": epoch["id"], "epoch_sha256": selected["epoch_sha256"],
            "policies": dict(epoch["policies"]), "policy_sha256": epoch["policy_sha256"],
            "session_predecessor": predecessor, "bound_at": self._now().isoformat(),
        }
        path.parent.mkdir(parents=True, exist_ok=True)
        lease = FileLease(self.root / ".epoch.lock")
        lease.acquire()
        try:
            if path.exists():
                raise ValueError("A competing runner already froze the daily execution epoch")
            current, current_manifest = self._account_manifest()
            if self._binding(current, current_manifest, predecessor["protected_prefix_revision"],
                             definition_required=not is_genesis) != predecessor:
                raise ValueError("The predecessor changed before daily epoch activation")
            if target != self._now().date():
                raise ValueError("The actual session changed before daily epoch activation")
            write_checkpoint(path, value)
        finally:
            lease.release()
        return value
