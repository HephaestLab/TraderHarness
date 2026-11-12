"""Codex decisions for a persistent real-time paper account, through its environment."""

from __future__ import annotations

import hashlib
import threading
import time

from traderharness.codex.gateway import ExternalProtocolError
from traderharness.core.checkpoint import state_digest


class PaperOperations:
    @property
    def paper_accounts(self):
        with self._lock:
            if getattr(self, "_paper_accounts", None) is None:
                from traderharness.paths import agents_dir, dataset_dir, paper_dir
                from traderharness.server.paper_accounts import PaperAccountManager

                self._paper_accounts = PaperAccountManager(
                    storage_root=paper_dir() / "accounts", dataset_root=dataset_dir(), agent_root=agents_dir()
                )
            return self._paper_accounts

    def create_paper_account(
        self, *, agent_id: str, name: str, initial_cash: float = 1_000_000, max_decision_calls_per_day: int = 150,
        execution_mode: str = "manual", codex_model: str = "", codex_reasoning_effort: str = "",
    ) -> dict:
        return {
            "success": True,
            "account": self.paper_accounts.create(
                agent_id=agent_id,
                name=name,
                initial_cash=initial_cash,
                decision_provider="codex",
                max_attention_codes=20,
                max_decision_calls_per_day=max_decision_calls_per_day,
                execution_mode=execution_mode, codex_model=codex_model, codex_reasoning_effort=codex_reasoning_effort,
            ),
        }

    def list_paper_accounts(self) -> dict:
        return {"success": True, "accounts": self.paper_accounts.list()}

    def get_paper_account(self, *, account_id: str) -> dict:
        return {
            "success": True,
            "account": self.paper_accounts.get(account_id),
            "frozen_strategy": self.paper_accounts.store.read(account_id)["card"],
        }

    def _paper_execution_epochs(self, account_id):
        from traderharness.core.paper_execution_epoch import PaperExecutionEpochStore

        return PaperExecutionEpochStore(self.paper_accounts.store, account_id)

    def get_paper_execution_epochs(self, *, account_id: str) -> dict:
        """Inspect policies and the current immutable predecessor, without activation."""
        from traderharness.core.checkpoint import state_digest

        document = self.paper_accounts.store.read(account_id)
        return {
            "success": True,
            **self._paper_execution_epochs(account_id).describe(),
            "account_revision": document["revision"],
            "current_session": str((document.get("state") or {}).get("current_date") or ""),
            "completed_session": str((document.get("state") or {}).get("completed_date") or ""),
            "expected_predecessor_head_sha256": document["head_sha256"],
            "expected_predecessor_state_sha256": state_digest(document["state"]),
        }

    def stage_paper_execution_epoch(
        self, *, account_id: str, effective_session: str,
        expected_predecessor_head_sha256: str, expected_predecessor_state_sha256: str,
        security_resolution_policy: str, phase_input_policy: str,
    ) -> dict:
        """Append a future execution sidecar; never rewrite a strategy or start a day."""
        result = self._paper_execution_epochs(account_id).stage(
            policies={"security_resolution_policy": security_resolution_policy,
                      "phase_input_policy": phase_input_policy},
            effective_session=effective_session,
            expected_predecessor_head_sha256=expected_predecessor_head_sha256,
            expected_predecessor_state_sha256=expected_predecessor_state_sha256,
        )
        return {"success": True, "account_id": account_id, "staged": True, "activated": False, **result}

    def get_paper_interruption_preview(self, *, account_id: str) -> dict:
        """Read exact missed sessions and evidence; never acknowledge or resume."""
        from traderharness.core.paper_interruption import PaperInterruptionStore

        return {"success": True, "preview": PaperInterruptionStore(
            self._paper_execution_epochs(account_id)).preview()}

    def acknowledge_paper_interruption(self, *, account_id: str, expected_preview_sha256: str) -> dict:
        """Seal an explicitly reviewed empty interruption without changing intent."""
        from traderharness.core.paper_interruption import PaperInterruptionStore

        result = PaperInterruptionStore(self._paper_execution_epochs(account_id)).acknowledge(
            expected_preview_sha256=expected_preview_sha256)
        return {"success": True, "account_id": account_id, "resumed": False, "settled": False, **result}

    def resume_paper_account(self, *, account_id: str) -> dict:
        return {"success": True, "account": self.executor.start_paper(account_id)}

    def recover_paper_account(self, *, account_id: str) -> dict:
        return {"success": True, "account": self.paper_accounts.resume(account_id, require_running=True)}

    def get_paper_review(
        self, *, account_id: str, section: str = "trades", offset: int = 0, limit: int = 20, revision: int | None = None
    ) -> dict:
        return {
            "success": True,
            **self.paper_accounts.review(account_id, section=section, offset=offset, limit=limit, revision=revision),
        }

    def pause_paper_account(self, *, account_id: str) -> dict:
        return {"success": True, "account": self.executor.pause_paper(account_id)}

    def _paper_gateway(self, account_id):
        runner = self.paper_accounts._runners.get(account_id)
        return getattr(runner, "gateway", None) if runner and runner.running else None

    def get_paper_phase(self, *, account_id: str, after_revision: int = 0, wait_seconds: float = 0) -> dict:
        document = self.paper_accounts.store.read(account_id)
        gateway = self._paper_gateway(account_id)
        waiting = {"success": True, "phase_ready": False, "account": self.paper_accounts.get(account_id)}
        if gateway is None:
            return waiting
        try:
            turn = gateway.wait_for_turn(document["card"]["id"], after_revision, max(0, min(float(wait_seconds), 30)))
        except ExternalProtocolError as exc:
            if exc.code not in {"run_terminal", "turn_not_ready", "turn_wait_timeout"}:
                raise
            return {**waiting, "execution_id": gateway.run_id}
        return {
            "success": True,
            "phase_ready": True,
            "account_id": account_id,
            "execution_id": gateway.run_id,
            **turn,
            "instruction": "Use only this turn's visible data and available_tools. Submit one tool through "
            "call_paper_tool with execution_id, phase_token and a stable request_id. "
            "A request receipt is not a fill; inspect tool_result. Late instructions are rejected.",
        }

    def call_paper_tool(
        self,
        *,
        account_id: str,
        execution_id: str,
        phase_token: str,
        request_id: str,
        tool_name: str,
        arguments: dict,
        decision_summary: str = "",
        wait_seconds: float = 30,
    ) -> dict:
        if not request_id or len(request_id) > 200 or not isinstance(arguments, dict):
            raise ValueError("A stable request_id and tool argument object are required")
        accounts = self.paper_accounts
        document = accounts.store.read(account_id)
        agent_id = document["card"]["id"]
        call_id = (
            "codex_" + hashlib.sha256(f"{execution_id}:{agent_id}:{phase_token}:{request_id}".encode()).hexdigest()[:24]
        )

        def acknowledged(deduplicated):
            receipt = accounts.store.tool_receipt(account_id, call_id)
            if receipt is None:
                return None
            operation = receipt["operation"]
            if operation["tool"] != tool_name or state_digest(operation["arguments"]) != state_digest(arguments):
                raise ExternalProtocolError(
                    "idempotency_conflict", "This request already committed different arguments", retryable=False
                )
            return {
                "success": True,
                "accepted": True,
                "pending": False,
                "deduplicated": deduplicated,
                "account_id": account_id,
                "execution_id": execution_id,
                "tool_call_id": call_id,
                "account_revision": receipt["revision"],
                "tool_result": operation["result"],
            }

        prior = acknowledged(True)
        if prior is not None:
            return prior
        gateway = self._paper_gateway(account_id)
        if gateway is None or gateway.run_id != execution_id:
            raise ExternalProtocolError(
                "paper_execution_replaced",
                "This execution is no longer active and no committed receipt was found. Read the account and new "
                "phase before deciding again; old live instructions are never replayed at a new market price.",
                retryable=False,
            )
        accepted = gateway.submit_tool(
            agent_id=agent_id,
            phase_token=phase_token,
            request_id=request_id,
            tool_name=tool_name,
            arguments=arguments,
            decision_summary=decision_summary,
        )
        deadline = time.monotonic() + max(0, min(float(wait_seconds), 30))
        while True:
            result = acknowledged(accepted["deduplicated"])
            if result is not None:
                return result
            if time.monotonic() >= deadline or gateway.snapshot(include_context=False)["status"] in gateway.TERMINAL:
                return {
                    **accepted,
                    "pending": True,
                    "tool_result": None,
                    "account_id": account_id,
                    "execution_id": execution_id,
                    "instruction": "No account receipt yet. Retry the same request "
                    "to retrieve its result; accepted does not mean filled.",
                }
            threading.Event().wait(0.05)
