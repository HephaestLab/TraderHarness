"""Thread-safe external decision gateway used by the bundled Codex MCP server."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import secrets
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from traderharness.trajectory.replay import request_fingerprint


class ExternalProtocolError(RuntimeError):
    """A machine-repairable external decision protocol failure."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        retryable: bool = True,
        details: dict[str, Any] | None = None,
    ) -> None:
        self.code = code
        self.retryable = retryable
        self.details = details or {}
        super().__init__(message)

    def to_dict(self) -> dict[str, Any]:
        return {
            "success": False,
            "error": str(self),
            "error_code": self.code,
            "retryable": self.retryable,
            "correction": self.details,
        }


class ProcessInterrupted(asyncio.CancelledError):
    """Stop an in-memory engine without cancelling its durable run."""


@dataclass
class _Turn:
    agent_id: str
    revision: int
    phase_token: str
    turn_token: str
    observation_digest: str
    phase: dict[str, Any]
    messages: list[dict[str, Any]]
    tools: list[dict[str, Any]]
    created_at: str
    response: dict[str, Any] | None = None
    accepted_request_id: str | None = None
    deadline_at: float | None = None
    expired: bool = False

    @property
    def available_tools(self) -> list[str]:
        return [
            str(item.get("function", {}).get("name")) for item in self.tools if item.get("function", {}).get("name")
        ]

    def public(self, *, include_context: bool = True) -> dict[str, Any]:
        payload = {
            "run_id": self.phase["run_id"],
            "agent_id": self.agent_id,
            "date": self.phase.get("date"),
            "phase": self.phase.get("phase"),
            "sub_window": self.phase.get("sub_window"),
            "stage": self.phase.get("sub_window") or self.phase.get("phase"),
            "revision": self.revision,
            "phase_token": self.phase_token,
            "turn_token": self.turn_token,
            "observation_digest": self.observation_digest,
            "available_tools": self.available_tools,
            "tool_contracts": self.tools,
            "created_at": self.created_at,
            **({"deadline_at": self.deadline_at, "expired": self.expired} if self.deadline_at is not None else {}),
        }
        if include_context:
            payload["messages"] = self.messages
        return payload


class DecisionGateway:
    """Publish frozen AgentLoop turns and accept exactly-once Codex responses."""

    TERMINAL = frozenset({"complete", "failed", "cancelled"})

    def __init__(self, *, run_id: str, artifact_dir: str | Path, recover: bool = False, max_calls: int = 1000) -> None:
        self.run_id = run_id
        self.artifact_dir = Path(artifact_dir)
        self.artifact_dir.mkdir(parents=True, exist_ok=True)
        self.actions_path = self.artifact_dir / "actions.jsonl"
        self.state_path = self.artifact_dir / "state.json"
        self.checkpoints_dir = self.artifact_dir / "checkpoints"
        self._condition = threading.Condition(threading.RLock())
        self._turns: dict[str, _Turn] = {}
        self._revisions: dict[str, int] = {}
        self._idempotency: dict[tuple[str, str, str], tuple[str, dict[str, Any]]] = {}
        self._sequence = 0
        self._status = "created"
        self._error: str | None = None
        self._result_file: str | None = None
        self._cancel_reason: str | None = None
        self._paused = False
        self._interrupted = False
        self._max_calls = max_calls
        self._accepted_calls = 0
        self._recovered_actions: list[dict[str, Any]] = []
        if recover:
            self._load_existing()
        elif self.state_path.exists() or self.actions_path.exists():
            raise ValueError("run already exists; use explicit recovery")
        else:
            self._write_state()

    def _load_existing(self) -> None:
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        if state.get("run_id") != self.run_id:
            raise ValueError("run identity mismatch")
        records = []
        if self.actions_path.is_file():
            for index, line in enumerate(self.actions_path.read_bytes().splitlines(), start=1):
                try:
                    entry = json.loads(line)
                    if entry["sequence"] != index or entry["run_id"] != self.run_id:
                        raise ValueError("sequence mismatch")
                except (ValueError, KeyError, TypeError, UnicodeDecodeError) as exc:
                    raise ExternalProtocolError(
                        "corrupt_action_log", f"Invalid action log at record {index}; recovery stopped", retryable=False
                    ) from exc
                records.append(entry)
                agent_id = entry.get("agent_id")
                revision = entry.get("revision")
                if agent_id and isinstance(revision, int):
                    self._revisions[agent_id] = max(revision, self._revisions.get(agent_id, 0))
                if entry.get("type") == "response_accepted":
                    self._accepted_calls += 1
                    if entry.get("phase_token_hash") and entry.get("receipt"):
                        key = (agent_id, entry["phase_token_hash"], entry["request_id"])
                        self._idempotency[key] = (entry["response_sha256"], entry["receipt"])
        self._sequence = len(records)
        self._recovered_actions = records
        self._status = state["status"] if state["status"] in self.TERMINAL else "interrupted"
        self._error = state.get("error")
        self._result_file = state.get("result_file")

    def recovery_decisions(self, *, after_sequence: int = 0) -> list[dict[str, Any]]:
        return json.loads(
            json.dumps(
                [
                    entry
                    for entry in self._recovered_actions
                    if entry.get("type") == "sanitized_decision"
                    and not entry.get("discarded")
                    and entry["sequence"] > after_sequence
                ]
            )
        )

    def begin_recovery(self) -> None:
        with self._condition:
            if self._status == "complete":
                raise ExternalProtocolError("run_terminal", "A completed run cannot be resumed", retryable=False)
            self._status = "recovering"
            self._error = None
            self._cancel_reason = None
            self._append_action({"type": "process_recovery", "prior_action_count": self._sequence})
            self._write_state()

    def pause(self) -> dict[str, Any]:
        with self._condition:
            if self._status in self.TERMINAL:
                raise ExternalProtocolError("run_terminal", "Run has already ended", retryable=False)
            self._paused = True
            self._status = "paused" if any(turn.response is None for turn in self._turns.values()) else "pausing"
            self._append_action({"type": "pause_requested", "status": self._status})
            self._write_state()
            return self.snapshot()

    def continue_run(self) -> dict[str, Any]:
        with self._condition:
            self._require_active_process()
            self._paused = False
            for turn in self._turns.values():
                if turn.response is None:
                    turn.phase_token = secrets.token_urlsafe(24)
            self._status = "waiting_agent" if any(turn.response is None for turn in self._turns.values()) else "running"
            self._append_action({"type": "pause_resumed"})
            self._write_state()
            self._condition.notify_all()
            return self.snapshot()

    @property
    def cancelled(self) -> bool:
        with self._condition:
            return self._status in {"cancelling", "cancelled"}

    def exchange(
        self,
        *,
        agent_id: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        phase: dict[str, Any],
        deadline_at: float | None = None,
    ) -> dict[str, Any]:
        """Publish one immutable turn and block until the host accepts it."""
        with self._condition:
            if self._interrupted:
                raise ProcessInterrupted("Local runtime is restarting")
            if self.cancelled:
                return {"role": "assistant", "content": "Run cancelled by the user."}
            if self._accepted_calls >= self._max_calls:
                raise ExternalProtocolError(
                    "call_budget_exhausted", "Decision call budget is exhausted", retryable=False
                )
            previous = self._turns.get(agent_id)
            if previous is not None and previous.response is None and not previous.expired:
                raise ExternalProtocolError(
                    "turn_already_pending",
                    f"Agent {agent_id} already has an unanswered turn",
                    retryable=False,
                )
            if previous is not None:
                self._record_completed_tool_results(previous, messages)
            revision = self._revisions.get(agent_id, 0) + 1
            self._revisions[agent_id] = revision
            normalized_phase = {
                "run_id": self.run_id,
                "date": str(phase.get("date") or ""),
                "phase": str(phase.get("phase") or ""),
                "sub_window": phase.get("sub_window"),
            }
            digest = "sha256:" + request_fingerprint(messages, tools)
            turn = _Turn(
                agent_id=agent_id,
                revision=revision,
                phase_token=secrets.token_urlsafe(24),
                turn_token=f"turn_{uuid.uuid4().hex}",
                observation_digest=digest,
                phase=normalized_phase,
                messages=json.loads(json.dumps(messages, ensure_ascii=False, default=str)),
                tools=json.loads(json.dumps(tools or [], ensure_ascii=False, default=str)),
                created_at=datetime.now(timezone.utc).isoformat(),
                deadline_at=deadline_at,
            )
            self._turns[agent_id] = turn
            self._status = "paused" if self._paused else "waiting_agent"
            self._append_action(
                {
                    "type": "observation",
                    "agent_id": agent_id,
                    "revision": revision,
                    "date": normalized_phase["date"],
                    "phase": normalized_phase["phase"],
                    "sub_window": normalized_phase["sub_window"],
                    "observation_digest": digest,
                    "available_tools": turn.available_tools,
                }
            )
            self._write_state()
            self._condition.notify_all()
            while (
                turn.response is None and not self._interrupted
                and not self.cancelled and self._status not in self.TERMINAL
            ):
                if self._expire_turn(turn):
                    from traderharness.core.paper_execution import PaperDecisionDeadlineError

                    raise PaperDecisionDeadlineError("Live decision window expired without a Codex response")
                remaining = 1.0 if deadline_at is None else max(0.01, min(1.0, deadline_at - time.time()))
                self._condition.wait(timeout=remaining)
            if self._status == "failed":
                raise ExternalProtocolError("run_failed", self._error or "Run failed", retryable=False)
            if turn.response is not None:
                # A durable accepted response still reaches AgentLoop's audit
                # sanitizer; its cancellation guard prevents tool execution.
                return json.loads(json.dumps(turn.response, ensure_ascii=False))
            if self._interrupted:
                raise ProcessInterrupted("Local runtime is restarting")
            return {"role": "assistant", "content": "Run cancelled by the user."}

    def wait_for_turn(
        self,
        agent_id: str,
        after_revision: int = 0,
        timeout: float = 0.0,
        *,
        include_context: bool = True,
    ) -> dict[str, Any]:
        """Return the next unanswered turn, optionally waiting for it."""
        deadline = time.monotonic() + timeout if timeout > 0 else None
        with self._condition:
            while True:
                self._require_active_process()
                turn = self._turns.get(agent_id)
                if (
                    turn is not None
                    and turn.revision > after_revision
                    and turn.response is None
                    and not self._expire_turn(turn)
                ):
                    return turn.public(include_context=include_context)
                if self._status in self.TERMINAL:
                    raise ExternalProtocolError(
                        "run_terminal",
                        f"Run is already {self._status}",
                        retryable=False,
                        details=self.snapshot(include_context=False),
                    )
                if deadline is None:
                    raise ExternalProtocolError(
                        "turn_not_ready",
                        "No unanswered turn is currently available",
                        details={"status": self._status, "after_revision": after_revision},
                    )
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ExternalProtocolError(
                        "turn_wait_timeout",
                        "Timed out waiting for TraderHarness to publish the next turn",
                        details={"status": self._status, "after_revision": after_revision},
                    )
                self._condition.wait(timeout=min(remaining, 1.0))

    def submit_response(
        self,
        *,
        agent_id: str,
        phase_token: str,
        request_id: str,
        response: dict[str, Any],
    ) -> dict[str, Any]:
        """Accept one assistant response under the current lease."""
        if not request_id or len(request_id) > 128:
            raise ExternalProtocolError(
                "invalid_request_id",
                "request_id must be a non-empty string of at most 128 characters",
            )
        canonical_response = self._validate_response(response)
        digest = hashlib.sha256(
            json.dumps(canonical_response, sort_keys=True, ensure_ascii=False).encode("utf-8")
        ).hexdigest()
        token_hash = hashlib.sha256(phase_token.encode()).hexdigest()
        key = (agent_id, token_hash, request_id)
        with self._condition:
            prior = self._idempotency.get(key)
            if prior is not None:
                prior_digest, prior_result = prior
                if prior_digest != digest:
                    raise ExternalProtocolError(
                        "idempotency_conflict",
                        "The same request_id was reused with a different response",
                        retryable=False,
                    )
                return {**prior_result, "deduplicated": True}
            self._require_active_process()
            turn = self._require_current_turn(agent_id, phase_token)
            if self._paused:
                raise ExternalProtocolError("run_paused", "Run is paused; resume before submitting another decision")
            if self._accepted_calls >= self._max_calls:
                raise ExternalProtocolError(
                    "call_budget_exhausted", "Decision call budget is exhausted", retryable=False
                )
            self._validate_tools(turn, canonical_response)
            result = {
                "success": True,
                "accepted": True,
                "deduplicated": False,
                "run_id": self.run_id,
                "agent_id": agent_id,
                "revision": turn.revision,
                "turn_token": turn.turn_token,
                "response_sha256": digest,
            }
            self._append_action(
                {
                    "type": "response_accepted",
                    "agent_id": agent_id,
                    "revision": turn.revision,
                    "observation_digest": turn.observation_digest,
                    "request_id": request_id,
                    "response_sha256": digest,
                    "phase_token_hash": token_hash,
                    "receipt": result,
                    "tools": [call["function"]["name"] for call in canonical_response.get("tool_calls") or []],
                }
            )
            # The receipt is durable before the worker can receive executable output.
            self._idempotency[key] = (digest, result)
            self._accepted_calls += 1
            self._status = "running"
            try:
                self._write_state()
            except OSError as exc:
                self._status, self._error = "failed", str(exc)
                self._condition.notify_all()
                raise
            turn.response = canonical_response
            turn.accepted_request_id = request_id
            self._condition.notify_all()
            return result

    def submit_tool(
        self,
        *,
        agent_id: str,
        phase_token: str,
        request_id: str,
        tool_name: str,
        arguments: dict[str, Any],
        decision_summary: str | None = None,
    ) -> dict[str, Any]:
        """Submit exactly one native TraderHarness tool call."""
        call_id = (
            "codex_" + hashlib.sha256(f"{self.run_id}:{agent_id}:{phase_token}:{request_id}".encode()).hexdigest()[:24]
        )
        response: dict[str, Any] = {
            "role": "assistant",
            "content": decision_summary or "",
            "tool_calls": [
                {
                    "id": call_id,
                    "type": "function",
                    "function": {
                        "name": tool_name,
                        "arguments": json.dumps(arguments, ensure_ascii=False),
                    },
                }
            ],
        }
        accepted = self.submit_response(
            agent_id=agent_id,
            phase_token=phase_token,
            request_id=request_id,
            response=response,
        )
        return {**accepted, "tool_call_id": call_id}

    def record_sanitized_exchange(
        self,
        *,
        agent_id: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        output: dict[str, Any],
        discarded: bool = False,
    ) -> None:
        """Persist only the Agent-sanitized replay payload, never hidden reasoning."""
        with self._condition:
            turn = self._turns.get(agent_id)
            phase = turn.phase if turn is not None else {}
            visible_output = {key: value for key, value in output.items() if key != "reasoning_content"}
            self._append_action(
                {
                    "type": "sanitized_decision",
                    "agent_id": agent_id,
                    "revision": turn.revision if turn is not None else None,
                    "date": phase.get("date"),
                    "phase": phase.get("phase"),
                    "sub_window": phase.get("sub_window"),
                    "observation_digest": "sha256:" + request_fingerprint(messages, tools),
                    "output": visible_output,
                    "provider": "codex_host",
                    "discarded": discarded,
                }
            )

    def checkpoint(self, *, agent_id: str) -> dict[str, Any]:
        """Write a durable handoff checkpoint without advancing market time."""
        with self._condition:
            turn = self._turns.get(agent_id)
            checkpoint_id = f"checkpoint_{uuid.uuid4().hex}"
            payload = {
                "schema_version": 1,
                "checkpoint_id": checkpoint_id,
                "run_id": self.run_id,
                "agent_id": agent_id,
                "created_at": datetime.now(timezone.utc).isoformat(),
                "status": self._status,
                "action_cursor": self._sequence,
                "turn": turn.public(include_context=False) if turn is not None else None,
                "result_file": self._result_file,
            }
            canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            digest = "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()
            payload["sha256"] = digest
            self.checkpoints_dir.mkdir(parents=True, exist_ok=True)
            path = self.checkpoints_dir / f"{checkpoint_id}.json"
            self._atomic_json(path, payload)
            self._append_action(
                {
                    "type": "checkpoint",
                    "agent_id": agent_id,
                    "checkpoint_id": checkpoint_id,
                    "sha256": digest,
                    "action_cursor": self._sequence,
                }
            )
            return {**payload, "path": str(path)}

    def resume(self, *, checkpoint_id: str, sha256: str) -> dict[str, Any]:
        """Validate a handoff checkpoint and rotate the active lease token."""
        path = self.checkpoints_dir / f"{checkpoint_id}.json"
        if not path.is_file():
            raise ExternalProtocolError("checkpoint_not_found", "Checkpoint does not exist")
        payload = json.loads(path.read_text(encoding="utf-8"))
        actual_hash = payload.pop("sha256", None)
        canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        computed = "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        if actual_hash != sha256 or computed != sha256:
            raise ExternalProtocolError(
                "checkpoint_hash_mismatch",
                "Checkpoint hash does not match the durable handoff artifact",
                retryable=False,
            )
        if payload.get("run_id") != self.run_id:
            raise ExternalProtocolError("checkpoint_run_mismatch", "Checkpoint belongs to another run")
        agent_id = str(payload["agent_id"])
        with self._condition:
            turn = self._turns.get(agent_id)
            if turn is not None and turn.response is None:
                turn.phase_token = secrets.token_urlsafe(24)
                turn.revision = self._revisions.get(agent_id, turn.revision) + 1
                self._revisions[agent_id] = turn.revision
                self._append_action(
                    {
                        "type": "observation",
                        "agent_id": agent_id,
                        "revision": turn.revision,
                        "date": turn.phase.get("date"),
                        "phase": turn.phase.get("phase"),
                        "sub_window": turn.phase.get("sub_window"),
                        "observation_digest": turn.observation_digest,
                        "available_tools": turn.available_tools,
                        "resumed_from": checkpoint_id,
                    }
                )
                self._condition.notify_all()
            self._append_action(
                {
                    "type": "checkpoint_resumed",
                    "agent_id": agent_id,
                    "checkpoint_id": checkpoint_id,
                    "sha256": sha256,
                    "revision": turn.revision if turn is not None else None,
                }
            )
            return self.snapshot(agent_id=agent_id)

    def interrupt(self, *, cancel_event: threading.Event | None = None) -> bool:
        """Wake engine waits for process shutdown; leave journal and user intent resumable."""
        with self._condition:
            if self._interrupted or self._status in self.TERMINAL or self._status in {"finalizing", "cancelling"}:
                return False
            if cancel_event is not None:
                # Publish the engine's no-tools-after-stop guard before waking
                # an exchange whose response was already durably accepted.
                cancel_event.set()
            self._interrupted = True
            prior_status = self._status
            self._status = "paused" if self._paused else "interrupted"
            try:
                self._append_action(
                    {"type": "process_interrupted", "prior_status": prior_status, "status": self._status}
                )
                self._write_state()
            finally:
                self._condition.notify_all()
            return True

    def _require_active_process(self) -> None:
        if self._interrupted:
            raise ExternalProtocolError(
                "process_interrupted", "Local runtime is stopping; reconnect after it restarts", retryable=True,
            )

    def cancel(self, reason: str = "cancelled by user") -> None:
        with self._condition:
            self._require_active_process()
            if self._status in self.TERMINAL:
                return
            self._status = "cancelling"
            self._cancel_reason = reason
            self._append_action({"type": "cancel_requested", "reason": reason})
            self._write_state()
            self._condition.notify_all()

    def mark_finalizing(self, *, result_file: str) -> None:
        """Seal decision actions before result serialization starts."""
        with self._condition:
            if self._interrupted:
                raise ProcessInterrupted("Local runtime is restarting")
            if self._status in self.TERMINAL:
                return
            self._status = "finalizing"
            self._result_file = result_file
            self._append_action({"type": "run_finalizing", "status": "finalizing", "result_file": result_file})
            self._write_state()
            self._condition.notify_all()

    def mark_terminal(
        self,
        status: str,
        *,
        error: str | None = None,
        result_file: str | None = None,
    ) -> None:
        if status not in self.TERMINAL:
            raise ValueError(f"Invalid terminal status: {status}")
        with self._condition:
            if self._status == status and self._error == error and self._result_file == result_file:
                return
            self._status = status
            self._error = error
            self._result_file = result_file
            self._append_action({"type": "run_terminal", "status": status, "error": error, "result_file": result_file})
            self._write_state()
            self._condition.notify_all()

    def snapshot(
        self,
        *,
        agent_id: str | None = None,
        include_context: bool = False,
    ) -> dict[str, Any]:
        with self._condition:
            selected = {agent_id: self._turns.get(agent_id)} if agent_id else dict(self._turns)
            turns = {
                key: value.public(include_context=include_context)
                for key, value in selected.items()
                if value is not None
            }
            return {
                "run_id": self.run_id,
                "status": self._status,
                "error": self._error,
                "cancel_reason": self._cancel_reason,
                "result_file": self._result_file,
                "action_count": self._sequence,
                "budget": {
                    "max_calls": self._max_calls,
                    "accepted_calls": self._accepted_calls,
                    "remaining_calls": max(0, self._max_calls - self._accepted_calls),
                    "host_tokens": None,
                    "host_cost": None,
                },
                "agents": turns,
            }

    def _require_current_turn(self, agent_id: str, phase_token: str) -> _Turn:
        turn = self._turns.get(agent_id)
        if turn is not None and turn.phase_token == phase_token and self._expire_turn(turn):
            raise ExternalProtocolError("paper_window_expired", "Live decision window expired", retryable=False)
        if turn is None or turn.response is not None or turn.phase_token != phase_token:
            details: dict[str, Any] = {"agent_id": agent_id}
            if turn is not None:
                details.update(
                    {
                        "current_revision": turn.revision,
                        "current_phase": turn.phase.get("phase"),
                        "current_sub_window": turn.phase.get("sub_window"),
                        "recovery": "Call get_current_phase and use its latest phase_token.",
                    }
                )
            raise ExternalProtocolError(
                "stale_phase_token",
                "phase_token is stale, already consumed, or belongs to another Agent",
                details=details,
            )
        return turn

    def _expire_turn(self, turn: _Turn) -> bool:
        if turn.expired:
            return True
        if turn.response is None and turn.deadline_at is not None and time.time() >= turn.deadline_at:
            turn.expired = True
            self._status = "running"
            self._append_action(
                {
                    "type": "paper_window_expired",
                    "agent_id": turn.agent_id,
                    "revision": turn.revision,
                    "deadline_at": turn.deadline_at,
                }
            )
            self._write_state()
            self._condition.notify_all()
            return True
        return False

    @staticmethod
    def _validate_response(response: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(response, dict) or response.get("role", "assistant") != "assistant":
            raise ExternalProtocolError(
                "invalid_assistant_response",
                "response must be an object with role='assistant'",
            )
        normalized: dict[str, Any] = {"role": "assistant", "content": response.get("content") or ""}
        if not isinstance(normalized["content"], str):
            raise ExternalProtocolError("invalid_assistant_response", "content must be a string or null")
        tool_calls = response.get("tool_calls") or []
        if not isinstance(tool_calls, list):
            raise ExternalProtocolError("invalid_assistant_response", "tool_calls must be an array")
        normalized_calls = []
        for call in tool_calls:
            function = call.get("function") if isinstance(call, dict) else None
            if not isinstance(function, dict) or not isinstance(function.get("name"), str):
                raise ExternalProtocolError("invalid_tool_call", "Each tool call needs function.name")
            arguments = function.get("arguments", "{}")
            if isinstance(arguments, dict):
                arguments = json.dumps(arguments, ensure_ascii=False)
            try:
                parsed = json.loads(arguments)
            except (TypeError, json.JSONDecodeError) as exc:
                raise ExternalProtocolError(
                    "invalid_tool_arguments_json",
                    f"Tool arguments must be a JSON object: {exc}",
                ) from exc
            if not isinstance(parsed, dict):
                raise ExternalProtocolError("invalid_tool_arguments_json", "Tool arguments must be a JSON object")
            normalized_calls.append(
                {
                    "id": str(call.get("id") or f"codex_{uuid.uuid4().hex}"),
                    "type": "function",
                    "function": {
                        "name": function["name"],
                        "arguments": json.dumps(parsed, ensure_ascii=False),
                    },
                }
            )
        if normalized_calls:
            normalized["tool_calls"] = normalized_calls
        return normalized

    @staticmethod
    def _validate_tools(turn: _Turn, response: dict[str, Any]) -> None:
        available = set(turn.available_tools)
        for call in response.get("tool_calls") or []:
            name = call["function"]["name"]
            if name not in available:
                raise ExternalProtocolError(
                    "tool_unavailable_in_phase",
                    f"Tool '{name}' is not available in the current TraderHarness turn",
                    details={
                        "available_tools": sorted(available),
                        "phase": turn.phase.get("phase"),
                        "sub_window": turn.phase.get("sub_window"),
                        "recovery": "Choose a tool from available_tools without advancing the phase.",
                    },
                )

    def _append_action(self, payload: dict[str, Any]) -> None:
        entry = {
            "sequence": self._sequence + 1,
            "run_id": self.run_id,
            "recorded_at": datetime.now(timezone.utc).isoformat(),
            **payload,
        }
        self.actions_path.parent.mkdir(parents=True, exist_ok=True)
        with self.actions_path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        self._sequence += 1

    def _record_completed_tool_results(
        self,
        previous: _Turn,
        messages: list[dict[str, Any]],
    ) -> None:
        call_names = {
            call["id"]: call["function"]["name"] for call in (previous.response or {}).get("tool_calls") or []
        }
        if not call_names:
            return
        for message in messages:
            call_id = message.get("tool_call_id")
            if message.get("role") != "tool" or call_id not in call_names:
                continue
            content = message.get("content")
            try:
                result = json.loads(content) if isinstance(content, str) else content
            except json.JSONDecodeError:
                result = content
            self._append_action(
                {
                    "type": "tool_result",
                    "agent_id": previous.agent_id,
                    "revision": previous.revision,
                    "date": previous.phase.get("date"),
                    "phase": previous.phase.get("phase"),
                    "sub_window": previous.phase.get("sub_window"),
                    "observation_digest": previous.observation_digest,
                    "tool_call_id": call_id,
                    "tool": call_names[call_id],
                    "result": result,
                }
            )

    def _write_state(self) -> None:
        self._atomic_json(self.state_path, self.snapshot(include_context=False))

    @staticmethod
    def _atomic_json(path: Path, payload: dict[str, Any]) -> None:
        from traderharness.core.checkpoint import atomic_write

        atomic_write(path, json.dumps(payload, ensure_ascii=False, indent=2, default=str).encode("utf-8"))
