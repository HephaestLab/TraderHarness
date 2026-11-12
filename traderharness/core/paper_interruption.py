"""Explicit, empty-account interruption continuation with immutable evidence.

No financial settlement, strategy change, inference or implicit
acknowledgement is performed. Generic accounts with holdings are unsupported.
"""
from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

from traderharness.core.calendar import TradingCalendar
from traderharness.core.checkpoint import read_checkpoint, state_digest, write_checkpoint
from traderharness.core.lease import FileLease
from traderharness.core.paper_execution import MARKET_TIMEZONE


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _date(value):
    if isinstance(value, datetime):
        raise ValueError("An exchange date is required")
    return value if isinstance(value, date) else date.fromisoformat(value)


def _account_identity(document):
    # These four fields belong to normal runner/control status. Every other
    # field, including unknown future fields, stays bound before activation.
    transient = {"status", "error", "data_preparation", "desired"}
    return {key: value for key, value in document.items() if key not in transient}


class PaperInterruptionStore:
    """Append-only opt-in for an already active policy after zero accepted actions."""

    def __init__(self, epochs):
        self.epochs = epochs
        self.accounts = epochs.accounts
        self.account_id = epochs.account_id
        self.directory = epochs.directory
        self.job = epochs.definition_path.parent

    def _window(self):
        now = self.epochs._now()
        calendar = TradingCalendar(strict=True)
        today = now.date()
        trading = bool(calendar.get_trading_days(today, today))
        if trading and now.time() < time(9, 25):
            target = today
        else:
            target = calendar.next_trading_day(today)
        previous = target - timedelta(days=1)
        while not calendar.get_trading_days(previous, previous):
            previous -= timedelta(days=1)
        ready = previous < today or previous == today and now.time() >= time(15, 2)
        return now, target, previous, ready

    def _attempts(self, failed_session):
        state = json.loads((self.job / "state.json").read_text("utf-8"))
        control = json.loads((self.job / "control.json").read_text("utf-8"))
        selected = {}
        accepted = []
        for directory in sorted((self.job / "attempts").glob("*")):
            request_path = directory / "request.json"
            if not request_path.is_file():
                raise ValueError("An attempt without a request cannot be classified")
            request = json.loads(request_path.read_text("utf-8"))
            if (request.get("phase") or {}).get("date") != failed_session:
                continue
            if not (directory / "codex-input.json").is_file():
                raise ValueError("Every failed attempt requires its saved native input")
            for filename in ("codex-output.json", "receipt.json", "output.json"):
                if (directory / filename).exists():
                    accepted.append(str(directory / filename))
            selected[directory.name] = {
                file.name: _sha(file) for file in directory.iterdir() if file.is_file()
            }
        if accepted:
            raise ValueError("An accepted or unresolved attempt output needs a separate recovery contract")
        if len(selected) != state.get("attempts", {}).get(failed_session) or not selected:
            raise ValueError("Every allocated failed-session attempt must have its exact request evidence")
        return state, control, selected

    def _gateway_evidence(self, failed_session):
        try:
            return self._read_gateway_evidence(failed_session)
        except (OSError, UnicodeDecodeError) as exc:
            raise ValueError("Gateway evidence is missing or unreadable; recovery review is required") from exc

    def _read_gateway_evidence(self, failed_session):
        root = self.directory / "executors" / failed_session
        if not root.is_dir() or not any(root.iterdir()):
            raise ValueError("Saved terminal gateway evidence is required for every interrupted session")
        allowed = {"observation", "paper_window_expired", "cancel_requested", "run_terminal"}
        files = {}
        for directory in sorted(root.iterdir()):
            if not directory.is_dir() or directory.is_symlink():
                raise ValueError("Unclassified gateway artifact needs a separate recovery review")
            state = json.loads((directory / "state.json").read_text("utf-8"))
            run_id = f"{self.account_id}-{directory.name}"
            if (state.get("run_id") != run_id or state.get("status") not in {"failed", "cancelled"}
                    or (state.get("budget") or {}).get("accepted_calls") != 0
                    or state.get("result_file") is not None):
                raise ValueError("An accepted, active or unresolved gateway cannot be sealed as zero accepted")
            actions = directory / "actions.jsonl"
            lines = actions.read_bytes().splitlines() if actions.is_file() else []
            terminal = False
            for number, line in enumerate(lines, 1):
                try:
                    entry = json.loads(line)
                    if entry.get("sequence") != number or entry.get("run_id") != run_id or terminal:
                        raise ValueError("Gateway sequence, run identity or terminal boundary changed")
                    kind = entry.get("type")
                    if kind == "sanitized_decision":
                        if entry.get("discarded") is not True:
                            raise ValueError("An accepted or unresolved sanitized decision needs recovery review")
                    elif kind not in allowed:
                        raise ValueError("An accepted or unclassified gateway action needs recovery review")
                    if kind == "run_terminal":
                        terminal = entry.get("status") == state["status"]
                        if not terminal:
                            raise ValueError("Gateway terminal action differs from saved state")
                except (ValueError, TypeError, AttributeError) as exc:
                    raise ValueError("Gateway action evidence is malformed, accepted or unresolved") from exc
            if not terminal or state.get("action_count") != len(lines):
                raise ValueError("Gateway terminal evidence is incomplete or pending")
            for file in directory.rglob("*"):
                if file.is_symlink() or file.is_dir():
                    raise ValueError("Nested or linked gateway artifacts require recovery review")
                if file.name not in {"actions.jsonl", "state.json"}:
                    raise ValueError("Unclassified gateway artifact needs a separate recovery review")
                files[file.relative_to(root).as_posix()] = _sha(file)
        return files

    def _binding(self):
        document, manifest = self.epochs._account_manifest()
        state = document.get("state") or {}
        failed = _date(state.get("current_date"))
        completed = _date(state.get("completed_date"))
        if failed <= completed:
            raise ValueError("Only an acknowledged, unsettled interruption is eligible")
        if document.get("desired") != "paused":
            raise ValueError("Account must remain explicitly paused while acknowledging an interruption")
        bus = state.get("bus") or {}
        portfolio = bus.get("portfolio") or {}
        if (portfolio.get("positions") != {} or portfolio.get("cash") != document["initial_cash"]
                or not isinstance(portfolio.get("cash"), Decimal)
                or bus.get("conditional_orders") != {} or bus.get("trade_history") != []
                or state.get("day_trades") != []):
            raise ValueError("This narrow contract requires unchanged initial cash, no positions, orders or trades")
        job_state, control, attempts = self._attempts(failed.isoformat())
        gateways = self._gateway_evidence(failed.isoformat())
        if (job_state.get("status") != "blocked" or job_state.get("error_code") != "codex_timeout"
                or job_state.get("pending") is not None or control.get("desired") != "paused"):
            raise ValueError("Executor must be paused, timeout-blocked, pending-free and inactive")
        pin = self.epochs.restore_session_pin()
        if pin is None or pin.get("schema") != "paper-session-execution-epoch-v1":
            raise ValueError("The interrupted session needs its existing verified v1 policy pin")
        pin_path = self.directory / "days" / failed.isoformat() / "execution-epoch.json"
        chain = self.epochs._chain()
        active = next((entry for entry in chain if entry["epoch"]["id"] == pin["epoch_id"]), None)
        if active is None or chain[-1] != active:
            raise ValueError("A pending or different epoch cannot use interruption continuation")
        receipts = {
            f"{number:08d}": _sha(self.directory / "receipts" / f"{number:08d}.json")
            for number in range(1, document["revision"] + 1)
        }
        markers = []
        for number in range(active["epoch"]["settled_predecessor"]["revision"] + 1, document["revision"] + 1):
            receipt = read_checkpoint(self.directory / "receipts" / f"{number:08d}.json")
            operation = receipt.get("operation") or {}
            if receipt.get("events") or operation.get("tool_call_id"):
                raise ValueError("An acknowledged environment event or tool action needs a broader recovery contract")
            if operation.get("type") == "phase_completed":
                if operation.get("phase") not in {"pre_market", "open_1", "open_2", "close_1", "close_2"}:
                    raise ValueError("An unknown environment phase cannot be classified as an empty marker")
                markers.append({"revision": number, "phase": operation["phase"]})
            elif operation.get("type") not in {"day_started", "phase_ready"}:
                raise ValueError("An acknowledged environment action needs a broader recovery contract")
        now, target, through, ready = self._window()
        if target <= failed:
            raise ValueError("An interruption can continue only to a later exchange session")
        calendar = TradingCalendar(strict=True)
        actual_through = through
        if not ready:
            actual_through = now.date() - timedelta(days=1)
            while not calendar.get_trading_days(actual_through, actual_through):
                actual_through -= timedelta(days=1)
        gaps = [day.isoformat() for day in calendar.get_trading_days(failed, actual_through)]
        proposed = [day.isoformat() for day in calendar.get_trading_days(failed, through)]
        if any(job_state["attempts"].get(day, 0) != 0 for day in proposed if day != failed.isoformat()):
            raise ValueError("A skipped session with allocated attempts needs a separately reviewed interruption")
        binding = {
            "account_id": self.account_id, "failed_session": failed.isoformat(),
            "last_completed_session": completed.isoformat(), "resume_session": target.isoformat(),
            "closed_gap_sessions": gaps, "closed_through": actual_through.isoformat(),
            "proposed_gap_sessions": proposed, "required_closed_through": through.isoformat(),
            "reason": "codex_timeout_zero_accepted_empty_account", "ready": ready,
            "predecessor": self.epochs._binding(document, manifest),
            "receipt_chain_sha256": manifest["receipt_chain_sha256"], "receipt_file_hashes": receipts,
            "account_file_sha256": _sha(self.directory / "account.json"),
            "account_identity_sha256": state_digest(_account_identity(document)),
            "source_budget_attempts": job_state["attempts"], "source_tokens": job_state.get("tokens"),
            "source_failure_state_sha256": _sha(self.job / "state.json"),
            "failed_attempt_files": attempts, "accepted_returns": 0, "accepted_agent_actions": 0,
            "failed_gateway_files": gateways,
            "environment_phase_markers": markers,
            "epoch_sha256": active["epoch_sha256"], "epoch_id": pin["epoch_id"],
            "policies": pin["policies"], "policy_sha256": pin["policy_sha256"],
            "failed_session_pin_sha256": _sha(pin_path),
        }
        return binding, now

    def preview(self):
        binding, now = self._binding()
        return {"schema": "paper-interruption-preview-v1", "observed_at": now.isoformat(),
                "binding": binding, "expected_preview_sha256": state_digest(binding),
                "write_performed": False, "activated": False,
                "block_reason": None if binding["ready"] else
                "Wait for today's real 15:02 close; do not label it a missed full day early"}

    def acknowledge(self, *, expected_preview_sha256):
        preview = self.preview()
        if not preview["binding"]["ready"]:
            raise ValueError("The complete skipped-session range has not actually closed")
        if preview["expected_preview_sha256"] != expected_preview_sha256:
            raise ValueError("Interruption preview changed; review the fresh exact range")
        leases = [FileLease(self.directory / "runner.lock"), FileLease(self.job / "worker.lock"),
                  FileLease(self.directory / "interruption.lock")]
        acquired = []
        try:
            for lease in leases:
                lease.acquire()
                acquired.append(lease)
            again = self.preview()
            if again["expected_preview_sha256"] != expected_preview_sha256 or not again["binding"]["ready"]:
                raise ValueError("Source account, budget, policy or real clock changed before acknowledgment")
            binding = again["binding"]
            path = self._proof_path(binding["failed_session"], binding["resume_session"])
            if path.exists():
                old = read_checkpoint(path)
                if old.get("binding") != binding:
                    raise ValueError("A different interruption proof is already frozen")
                return {"proof": old, "proof_sha256": state_digest(old), "activated": False}
            value = {"schema": "paper-interrupted-empty-session-v1", "created_at": again["observed_at"],
                     "binding": binding, "binding_sha256": expected_preview_sha256,
                     "settlement_performed": False, "summary_created": False}
            write_checkpoint(path, value)
            return {"proof": value, "proof_sha256": state_digest(value), "activated": False}
        finally:
            for lease in reversed(acquired):
                lease.release()

    def _proof_path(self, failed, target):
        return self.directory / "interruptions" / f"{_date(failed).isoformat()}-to-{_date(target).isoformat()}.json"

    def _load(self, failed, target):
        path = self._proof_path(failed, target)
        if not path.is_file():
            raise ValueError("No explicit reviewed interruption proof exists for this actual session")
        value = read_checkpoint(path)
        binding = value.get("binding") or {}
        if (value.get("schema") != "paper-interrupted-empty-session-v1"
                or value.get("binding_sha256") != state_digest(binding)
                or value.get("settlement_performed") is not False or value.get("summary_created") is not False
                or binding.get("account_id") != self.account_id or binding.get("failed_session") != str(failed)
                or binding.get("resume_session") != str(target) or binding.get("ready") is not True):
            raise ValueError("Interruption proof schema, target, status or digest changed")
        created = datetime.fromisoformat(value["created_at"])
        now = self.epochs._now()
        if created.utcoffset() is None or created > now:
            raise ValueError("Interruption acknowledgment time must be aware and not future")
        created = created.astimezone(MARKET_TIMEZONE)
        calendar = TradingCalendar(strict=True)
        through = _date(binding["closed_through"])
        if (_date(target) != calendar.next_trading_day(through)
                or [day.isoformat() for day in calendar.get_trading_days(_date(failed), through)]
                != binding["closed_gap_sessions"]
                or binding.get("proposed_gap_sessions") != binding["closed_gap_sessions"]
                or binding.get("required_closed_through") != binding["closed_through"]
                or through > created.date() or through == created.date() and created.time() < time(15, 2)):
            raise ValueError("Interruption proof claims an unclosed or incorrect missed-session range")
        return value, path

    def _verify(self, proof, document, manifest, selected, *, initial):
        binding = proof["binding"]
        expected = binding["predecessor"]
        actual = self.epochs._binding(document, manifest, expected["protected_prefix_revision"])
        variable = {"revision", "head_sha256", "state_sha256", "settled_session"}
        if any(actual[key] != expected[key] for key in expected if key not in variable):
            raise ValueError("Frozen account/strategy/model/budget definition or original prefix changed")
        if (document["revision"] < expected["revision"] or selected["epoch_sha256"] != binding["epoch_sha256"]
                or selected["epoch"]["policies"] != binding["policies"]
                or selected["epoch"]["policy_sha256"] != binding["policy_sha256"]):
            raise ValueError("Interruption ancestor or already-active policy changed")
        if initial and self.epochs._chain()[-1]["epoch_sha256"] != binding["epoch_sha256"]:
            raise ValueError("A new or pending epoch cannot use an old interruption proof")
        for number, digest in binding["receipt_file_hashes"].items():
            if _sha(self.directory / "receipts" / f"{number}.json") != digest:
                raise ValueError("Original full receipt history changed")
        ancestor = read_checkpoint(self.directory / "receipts" / f"{expected['revision']:08d}.json")
        if state_digest(ancestor) != expected["head_sha256"] or ancestor["state_sha256"] != expected["state_sha256"]:
            raise ValueError("Interrupted predecessor head or state changed")
        old_pin = self.directory / "days" / binding["failed_session"] / "execution-epoch.json"
        if _sha(old_pin) != binding["failed_session_pin_sha256"]:
            raise ValueError("Original failed-session pin changed")
        job_state, _, attempts = self._attempts(binding["failed_session"])
        if attempts != binding["failed_attempt_files"]:
            raise ValueError("Original failed attempt artifacts changed")
        if self._gateway_evidence(binding["failed_session"]) != binding["failed_gateway_files"]:
            raise ValueError("Original failed gateway artifacts changed")
        if any(job_state.get("attempts", {}).get(day) != count
               for day, count in binding["source_budget_attempts"].items()):
            raise ValueError("Original daily allocated budgets changed")
        if initial and (actual != expected
                        or state_digest(_account_identity(document)) != binding["account_identity_sha256"]
                        or job_state.get("attempts") != binding["source_budget_attempts"]
                        or job_state.get("tokens") != binding["source_tokens"] or job_state.get("pending") is not None):
            raise ValueError("The source head, state, budget or pending action changed before forward activation")
        if not initial:
            target = _date(binding["resume_session"])
            first = read_checkpoint(self.directory / "receipts" / f"{expected['revision'] + 1:08d}.json")
            operation = first.get("operation") or {}
            if (operation.get("type") != "day_started" or _date(operation.get("date")) != target
                    or _date(document["state"]["current_date"]) != target):
                raise ValueError("Only the acknowledged target day's normal successor may restore this pin")

    def bind_session(self, target, selected):
        target = _date(target)
        now = self.epochs._now()
        if target != now.date() or not time(9) <= now.time() < time(9, 25):
            raise ValueError("An already started session cannot bind: interrupted continuation requires "
                             "the actual09:00—09:25 pre-market window")
        document, manifest = self.epochs._account_manifest()
        failed = _date(document["state"]["current_date"])
        proof, proof_path = self._load(failed, target)
        self._verify(proof, document, manifest, selected, initial=True)
        path = self.directory / "days" / target.isoformat() / "execution-epoch.json"
        lease = FileLease(self.epochs.root / ".epoch.lock")
        lease.acquire()
        try:
            if path.exists():
                raise ValueError("A competing runner already bound this session")
            again, again_manifest = self.epochs._account_manifest()
            self._verify(proof, again, again_manifest, selected, initial=True)
            if self.epochs._now().date() != target or not time(9) <= self.epochs._now().time() < time(9, 25):
                raise ValueError("The actual pre-market activation window expired")
            binding = proof["binding"]
            value = {"schema": "paper-session-execution-epoch-v2", "account_id": self.account_id,
                     "session_date": target.isoformat(), "epoch_id": selected["epoch"]["id"],
                     "epoch_sha256": selected["epoch_sha256"], "policies": dict(binding["policies"]),
                     "policy_sha256": binding["policy_sha256"], "bound_at": self.epochs._now().isoformat(),
                     "session_predecessor_kind": "interrupted_empty_session_v1",
                     "interruption_proof": proof_path.relative_to(self.directory).as_posix(),
                     "interruption_proof_sha256": state_digest(proof),
                     "session_predecessor": binding["predecessor"],
                     "missed_sessions": list(binding["closed_gap_sessions"])}
            write_checkpoint(path, value)
            return value
        finally:
            lease.release()

    def validate_pin(self, pinned, document, manifest, target, selected):
        target = _date(target)
        expected = pinned.get("session_predecessor") or {}
        # The explicit relative proof name is bound separately; never accept an arbitrary path.
        relative = pinned.get("interruption_proof", "")
        filename = Path(relative).name
        if relative != "interruptions/" + filename or not filename.endswith("-to-" + target.isoformat() + ".json"):
            raise ValueError("Unsafe interruption proof reference")
        failed = _date(filename[:10])
        proof, proof_path = self._load(failed, target)
        if relative != proof_path.relative_to(self.directory).as_posix():
            raise ValueError("Interruption proof reference is not the exact canonical sidecar")
        binding = proof["binding"]
        if (pinned.get("schema") != "paper-session-execution-epoch-v2"
                or pinned.get("account_id") != self.account_id or pinned.get("session_date") != target.isoformat()
                or pinned.get("session_predecessor_kind") != "interrupted_empty_session_v1"
                or pinned.get("interruption_proof_sha256") != state_digest(proof)
                or pinned.get("session_predecessor") != binding["predecessor"]
                or pinned.get("epoch_id") != selected["epoch"]["id"]
                or pinned.get("epoch_sha256") != selected["epoch_sha256"]
                or pinned.get("policies") != binding["policies"]
                or pinned.get("policy_sha256") != binding["policy_sha256"]
                or pinned.get("missed_sessions") != binding["closed_gap_sessions"]):
            raise ValueError("Pinned interruption policy or predecessor changed")
        bound = datetime.fromisoformat(pinned["bound_at"])
        if bound.utcoffset() is not None:
            bound = bound.astimezone(MARKET_TIMEZONE)
        if (bound.utcoffset() is None or bound.date() != target or not time(9) <= bound.time() < time(9, 25)
                or bound > self.epochs._now() or bound < datetime.fromisoformat(proof["created_at"])):
            raise ValueError("Pinned interruption activation time is invalid")
        self._verify(proof, document, manifest, selected, initial=document["revision"] == expected["revision"])
        return pinned
