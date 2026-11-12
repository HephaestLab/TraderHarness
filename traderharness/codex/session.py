"""Lifecycle manager for Codex-hosted TraderHarness backtests."""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import math
import re
import threading
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

from traderharness import __version__
from traderharness.agents.agent_card import list_cards, load_card
from traderharness.codex.data_bridge import DataOperations
from traderharness.codex.experiment_bridge import ExperimentOperations
from traderharness.codex.gateway import DecisionGateway, ExternalProtocolError
from traderharness.codex.paper_bridge import PaperOperations
from traderharness.codex.runner import CodexBacktestRunner
from traderharness.core.runner import RunConfig
from traderharness.paths import codex_dir, dataset_dir, results_dir
from traderharness.result_analysis import build_result_analysis
from traderharness.results import ensure_result_summary, read_result_analysis_summary


@dataclass
class _ManagedCodexRun:
    id: str
    runner: Any
    gateway: DecisionGateway
    artifact_dir: Path
    agents: list[str]
    created_at: str


RunnerFactory = Callable[[RunConfig, str, DecisionGateway, Path], Any]


class CodexSessionManager(PaperOperations, ExperimentOperations, DataOperations):
    """Own active external-decision runs for one bundled MCP process."""

    def __init__(self, runner_factory: RunnerFactory | None = None) -> None:
        self._runner_factory = runner_factory or self._build_runner
        self._runs: dict[str, _ManagedCodexRun] = {}
        self._lock = threading.RLock()
        self._web_workbench: Any | None = None
        self._shutting_down = False

    @property
    def executor(self):
        from traderharness.codex.executor_service import ExecutorService
        with self._lock:
            if getattr(self, "_executor", None) is None:
                self._executor = ExecutorService(self)
            return self._executor

    def get_execution_models(self, *, refresh: bool = False) -> dict:
        return {"success": True, **self.executor.models(refresh=refresh)}

    def check_backtest_data(self, *, agent_ids: list[str], start_date: str, end_date: str) -> dict:
        from traderharness.data.preflight import inspect_backtest_data

        cards = []
        for agent_id in agent_ids:
            card = load_card(agent_id)
            if card is None:
                raise ExternalProtocolError('agent_not_found', f'找不到策略：{agent_id}')
            cards.append(card.to_dict())
        if not cards:
            raise ExternalProtocolError('invalid_agents', '请先选择策略')
        return inspect_backtest_data(dataset_dir(), date.fromisoformat(start_date), date.fromisoformat(end_date), cards)

    def get_executor_state(self) -> dict:
        return {"success": True, **self.executor.status()}

    def start_background_backtest(self, **arguments) -> dict:
        return self.executor.start_backtest(**arguments)

    def control_executor_job(self, *, job_id: str, action: str) -> dict:
        return {"success": True, "job": self.executor.control(job_id, action)}

    def _record_executor_intent(self, run_id, desired):
        from traderharness.codex.executor_store import ExecutorStore
        store = ExecutorStore()
        try:
            store.control(store.job_id("backtest", run_id), desired)
        except FileNotFoundError:
            pass

    def _require_active_runtime(self) -> None:
        if self._shutting_down:
            raise ExternalProtocolError(
                "runtime_stopping", "Local runtime is stopping; reconnect after it restarts", retryable=True,
            )

    def inspect_runtime(self) -> dict[str, Any]:
        from traderharness.data.catalog import inventory

        root = dataset_dir()
        metadata: dict[str, Any] = {}
        metadata_path = root / "metadata.json"
        if metadata_path.is_file():
            try:
                metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                metadata = {"warning": "metadata.json could not be parsed"}
        cards = list_cards()
        return self._json_safe_value(
            {
                "success": True,
                "traderharness_version": __version__,
                "decision_provider": "codex_host",
                "llm_api_key_required": False,
                "transport": "stdio",
                "local_only": True,
                "dataset": {
                    "root": str(root),
                    "daily_ready": (root / "daily.parquet").is_file(),
                    "intraday_ready": (root / "5min_clean").is_dir(),
                    "metadata": metadata,
                    "metadata_scope": "retained_source_metadata_not_current_inventory",
                    "current_inventory": inventory(root),
                },
                "agents": [{"id": card.id, "name": card.name, "description": card.description} for card in cards],
                "capabilities": {
                    "masked_backtest": True,
                    "multi_agent_sequential": True,
                    "checkpoint_handoff": True,
                    "deterministic_replay_bundle": True,
                    "mcp_ui": True,
                    "mcp_ui_presentations": ["inline", "fullscreen", "picture_in_picture"],
                    "full_web_workbench": True,
                    "webmcp_page_context": True,
                    "paper_trading": True,
                },
            }
        )

    def create_agent_version(self, *, card_data: dict, parent_id: str = "", hypothesis: str = "") -> dict:
        from traderharness.codex.strategies import StrategyStore

        return StrategyStore().create(card_data, parent_id=parent_id, hypothesis=hypothesis)

    def get_agent_card(self, *, agent_id: str) -> dict:
        from traderharness.codex.strategies import StrategyStore

        return StrategyStore().get(agent_id)

    def compare_agent_versions(self, *, left_id: str, right_id: str) -> dict:
        from traderharness.codex.strategies import StrategyStore

        return StrategyStore().compare(left_id, right_id)

    def list_agent_versions(self, *, family: str) -> dict:
        from traderharness.codex.strategies import StrategyStore

        return {"success": True, "versions": StrategyStore().versions(family)}

    def get_workspace_state(
        self,
        *,
        run_id: str = "",
        result_file: str = "",
        result_detail: str = "summary",
    ) -> dict[str, Any]:
        """Build a bounded, authoritative snapshot for the MCP Apps workbench."""
        if result_detail not in {"summary", "trajectory"}:
            raise ExternalProtocolError(
                "invalid_result_detail",
                "result_detail must be 'summary' or 'trajectory'",
                retryable=False,
            )

        with self._lock:
            known_runs = list(self._runs.values())
        runs = [self.get_run_state(managed.id) for managed in reversed(known_runs[-12:])]
        selected_run: dict[str, Any] | None = None
        if run_id:
            selected_run = self.get_run_state(run_id)
        elif runs:
            selected_run = runs[0]

        selected_file = result_file
        if not selected_file and selected_run and selected_run.get("result_file"):
            selected_file = str(selected_run["result_file"])

        catalog = self._result_catalog()
        if not selected_file:
            selected_file = next(
                (str(item["file"]) for item in catalog if item.get("status") == "done"),
                "",
            )
        selected_result = self._result_snapshot(selected_file, detail=result_detail) if selected_file else None

        audit: dict[str, Any] | None = None
        if selected_run and selected_run.get("status") in {"complete", "cancelled", "failed"}:
            audit = self.audit_run(run_id=str(selected_run["run_id"]), verify_replay=False)

        workspace = self.describe_full_workbench(
            run_id=str(selected_run.get("run_id") or "") if selected_run else "",
            result_file=selected_file,
        )
        return self._json_safe_value(
            {
                "success": True,
                "schema_version": 1,
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "runtime": self.inspect_runtime(),
                "runs": runs,
                "selected_run": selected_run,
                "results": catalog,
                "selected_result": selected_result,
                "audit": audit,
                "workspace": workspace,
                "refresh_after_ms": 2_000
                if selected_run and selected_run.get("status") not in {"complete", "cancelled", "failed"}
                else 15_000,
            }
        )

    def describe_full_workbench(self, *, run_id: str = "", result_file: str = "") -> dict[str, Any]:
        if self._web_workbench is None:
            from traderharness.codex.web_app import CodexWebWorkbenchServer

            self._web_workbench = CodexWebWorkbenchServer(self)
        return self._web_workbench.describe(run_id=run_id, result_file=result_file)

    def launch_full_workbench(self, *, run_id: str = "", result_file: str = "") -> dict[str, Any]:
        if run_id:
            state = self.get_run_state(run_id)
            if not result_file and state.get("result_file"):
                result_file = str(state["result_file"])
        if result_file:
            self._result_snapshot(result_file, detail="summary")
        if self._web_workbench is None:
            from traderharness.codex.web_app import CodexWebWorkbenchServer

            self._web_workbench = CodexWebWorkbenchServer(self)
        return self._web_workbench.ensure_started(run_id=run_id, result_file=result_file)

    def create_backtest(
        self,
        *,
        agent_ids: list[str],
        start_date: str,
        end_date: str,
        initial_cash: int = 1_000_000,
        mask_dates: bool = True,
        mask_entities: bool = True,
        entity_mask_seed: int = 0,
        codex_model: str = "",
        codex_reasoning_effort: str = "",
        codex_models: dict[str, dict[str, str]] | None = None,
        max_trading_days: int = 20,
        max_decision_calls: int = 1000,
        request_id: str = "",
    ) -> dict[str, Any]:
        self._require_active_runtime()
        if not agent_ids or len(agent_ids) > 8 or len(set(agent_ids)) != len(agent_ids):
            raise ExternalProtocolError(
                "invalid_agents",
                "agent_ids must contain 1-8 unique Agent Card ids",
                retryable=False,
            )
        try:
            start = date.fromisoformat(start_date)
            end = date.fromisoformat(end_date)
        except ValueError as exc:
            raise ExternalProtocolError(
                "invalid_date",
                "start_date and end_date must use YYYY-MM-DD",
                retryable=False,
            ) from exc
        if start > end:
            raise ExternalProtocolError(
                "invalid_date_range",
                "start_date cannot be after end_date",
                retryable=False,
            )
        if not math.isfinite(initial_cash) or initial_cash <= 0:
            raise ExternalProtocolError("invalid_initial_cash", "initial_cash must be positive")
        from traderharness.core.calendar import TradingCalendar

        if not 1 <= max_trading_days <= 2520 or not 1 <= max_decision_calls <= 100_000:
            raise ExternalProtocolError("invalid_budget", "Choose 1–2520 trading days and 1–100000 decision calls")
        if len(TradingCalendar().get_trading_days(start, end)) > max_trading_days:
            raise ExternalProtocolError(
                "day_budget_exceeded",
                "Date range exceeds max_trading_days; shorten it or set an explicit larger budget",
            )
        cards = []
        for agent_id in agent_ids:
            card = load_card(agent_id)
            if card is None:
                raise ExternalProtocolError(
                    "agent_not_found",
                    f"Agent Card '{agent_id}' was not found",
                    details={"recovery": "Call inspect_runtime and choose an id from agents."},
                )
            frozen = self.get_agent_card(agent_id=agent_id)["card"] if card.version_metadata else card.to_dict()
            cards.append({**frozen, "persistent_memory": True})

        if request_id and (not isinstance(request_id, str) or len(request_id) > 200):
            raise ValueError("request_id must contain at most 200 characters")
        run_id = "run_" + (hashlib.sha256(request_id.encode()).hexdigest()[:32] if request_id else uuid.uuid4().hex)
        artifact_dir = codex_dir() / "runs" / run_id
        config = RunConfig(
            start_date=start,
            end_date=end,
            initial_cash=initial_cash,
            agents=cards,
            mask_dates=mask_dates,
            mask_entities=mask_entities,
            entity_mask_seed=entity_mask_seed,
            entity_mask_style="opaque",
            codex_model=codex_model.strip() or None,
            codex_reasoning_effort=codex_reasoning_effort.strip() or None,
            codex_models=codex_models or None,
            max_decision_calls=max_decision_calls,
        )
        from traderharness.core.lease import FileLease

        lease = FileLease(artifact_dir / "create.lock")
        lease.acquire()
        try:
            return self._start_configured_run(config, run_id, artifact_dir, agent_ids)
        finally:
            lease.release()

    def _start_configured_run(self, config, run_id, artifact_dir, agent_ids):
        from traderharness.agents.execution_policy import comparable_policy_config, resolve_recording_policies
        from traderharness.core.checkpoint import read_checkpoint, write_checkpoint

        saved = artifact_dir / "run-config.json"
        if saved.exists():
            previous = read_checkpoint(saved)
            if comparable_policy_config(previous["config"]) != comparable_policy_config(
                asdict(config), defaults=previous["config"],
            ):
                raise ExternalProtocolError("idempotency_conflict", "Request already used for a different run")
            return self.get_run_state(run_id)
        for key, value in resolve_recording_policies(saved_config=asdict(config), creating_new=True).items():
            setattr(config, key, value)
        from traderharness.data.coverage import DataCoverageError
        from traderharness.data.preflight import require_backtest_data

        try:
            data_check = require_backtest_data(dataset_dir(), config.start_date, config.end_date, config.agents)
        except DataCoverageError as exc:
            raise ExternalProtocolError('data_not_ready', str(exc), retryable=False) from exc
        write_checkpoint(artifact_dir / 'data-preflight.json', data_check)
        gateway = DecisionGateway(run_id=run_id, artifact_dir=artifact_dir, max_calls=config.max_decision_calls)
        runner = self._runner_factory(config, run_id, gateway, artifact_dir)
        managed = _ManagedCodexRun(
            id=run_id,
            runner=runner,
            gateway=gateway,
            artifact_dir=artifact_dir,
            agents=list(agent_ids),
            created_at=datetime.now(timezone.utc).isoformat(),
        )
        with self._lock:
            self._runs[run_id] = managed

        write_checkpoint(
            artifact_dir / "run-config.json",
            {
                "run_id": run_id,
                "config": asdict(config),
                "created_at": managed.created_at,
                "result_filename": getattr(runner, "_result_filename", None),
            },
        )
        with self._lock:
            self._require_active_runtime()
            runner.start()
        return self.get_run_state(run_id)

    def get_run_state(self, run_id: str) -> dict[str, Any]:
        managed = self._require_run(run_id)
        snapshot = managed.gateway.snapshot(include_context=False)
        runner = managed.runner
        config = getattr(runner, "config", None) or getattr(runner, "_config", None)
        status = snapshot["status"]
        if getattr(runner, "error", None) is not None:
            status = "failed"
        return {
            "success": True,
            "run_id": run_id,
            "status": status,
            "created_at": managed.created_at,
            "decision_provider": "codex_host",
            "codex_model": getattr(config, "codex_model", None),
            "codex_reasoning_effort": getattr(config, "codex_reasoning_effort", None),
            "codex_models": getattr(config, "codex_models", None),
            "agents": managed.agents,
            "current_turns": snapshot["agents"],
            "action_count": snapshot["action_count"],
            "budget": snapshot["budget"],
            "recovery": {
                "completed_day_available": (managed.artifact_dir / "engine-checkpoint.json").is_file(),
                "method": "restore completed day; replay committed decisions in unfinished day",
            },
            "error": snapshot.get("error")
            or (str(runner.error) if getattr(runner, "error", None) is not None else None),
            "result_file": snapshot.get("result_file")
            or (Path(runner.result_path).name if getattr(runner, "result_path", None) else None),
            "artifact_dir": str(managed.artifact_dir),
            "waiting_reason": (
                "Codex must read get_current_phase and call an available Agent tool."
                if status == "waiting_agent"
                else None
            ),
        }

    def list_web_runs(self) -> list[dict[str, Any]]:
        """Project Codex-owned runs into the normal WebUI run catalog."""
        with self._lock:
            ids = set(self._runs)
        ids.update(path.parent.name for path in (codex_dir() / "runs").glob("run_*/run-config.json"))
        rows = []
        for run_id in ids:
            try:
                row = self.get_web_run(run_id)
                if row:
                    rows.append(row)
            except (OSError, RuntimeError, ValueError, KeyError) as exc:
                rows.append({"id": run_id, "status": "failed", "error": f"运行记录无法恢复：{exc}",
                             "decision_provider": "codex_host", "agents": []})
        return sorted(rows, key=lambda item: str(item.get("created_at", "")), reverse=True)

    def get_web_run(self, run_id: str) -> dict[str, Any] | None:
        """Return the standard WebUI run shape without transferring ownership."""
        if not re.fullmatch(r"run_[a-f0-9]{32}", run_id):
            return None
        try:
            self._require_run(run_id)
        except ExternalProtocolError as exc:
            if exc.code == "run_not_found":
                return None
            raise
        state = self.get_run_state(run_id)
        from traderharness.codex.web_progress import read_web_progress

        managed = self._require_run(run_id)
        config = getattr(managed.runner, "config", None) or getattr(managed.runner, "_config", None)
        raw_status = str(state.get("status") or "running")
        status = {
            "complete": "done",
            "cancelled": "cancelled",
            "failed": "failed",
            "cancelling": "cancelling",
            "paused": "paused",
            "pausing": "pausing",
            "interrupted": "interrupted",
        }.get(raw_status, "running")
        return {
            "id": run_id,
            "status": status,
            "created_at": state["created_at"],
            "error": state.get("error"),
            "result_file": state.get("result_file"),
            "event_count": state.get("action_count", 0),
            "agents": state.get("agents") or [],
            "decision_provider": "codex_host",
            "phase_state": raw_status,
            "codex_models": state.get("codex_models"),
            "waiting_reason": state.get("waiting_reason"),
            "budget": state.get("budget"),
            "current_phases": {
                agent_id: {key: turn.get(key) for key in ("date", "phase", "sub_window")}
                for agent_id, turn in (state.get("current_turns") or {}).items()
            },
            "initial_cash": float(getattr(config, "initial_cash", 0)),
            "live_accounts": {
                agent_id: copy.deepcopy(client.web_snapshot)
                for agent_id, client in getattr(managed.runner, 'web_clients', {}).items()
                if client.web_snapshot is not None
            },
            "progress": read_web_progress(
                managed.artifact_dir / "engine-checkpoint.json", float(getattr(config, "initial_cash", 0))
            ),
        }

    def cancel_web_run(self, run_id: str) -> bool:
        with self._lock:
            if run_id not in self._runs:
                return False
        state = self.get_run_state(run_id)
        if state.get("status") in {"complete", "cancelled", "failed"}:
            return False
        self.cancel_run(run_id=run_id, reason="cancelled from full WebUI")
        return True

    def web_activity(self, run_id: str, *, before=None, agent_id=None, limit=40) -> dict:
        from traderharness.codex.web_progress import read_activity
        managed = self._require_run(run_id)
        if agent_id is not None:
            self._require_agent(managed, agent_id)
        return read_activity(managed.gateway.actions_path, before=before, agent_id=agent_id, limit=limit)

    async def web_events(self, run_id: str):
        """Stream the append-only Codex action log through the normal WebUI socket."""
        managed = self._require_run(run_id)
        cursor = 0
        while True:
            if self._shutting_down:
                return
            actions: list[dict[str, Any]] = []
            if managed.gateway.actions_path.is_file():
                try:
                    for line in managed.gateway.actions_path.read_text(encoding="utf-8").splitlines():
                        if not line.strip():
                            continue
                        item = json.loads(line)
                        if int(item.get("sequence") or 0) > cursor:
                            actions.append(item)
                except (OSError, json.JSONDecodeError, TypeError, ValueError):
                    actions = []
            for action in actions:
                cursor = max(cursor, int(action.get("sequence") or 0))
                yield self._action_to_web_event(action)
            state = self.get_run_state(run_id)
            if state.get("status") in {"complete", "cancelled", "failed"} and not actions:
                return
            await asyncio.sleep(0.4)

    @staticmethod
    def _action_to_web_event(action: dict[str, Any]) -> dict[str, Any]:
        action_type = str(action.get("type") or "event")
        event_type = {
            "observation": "phase_change",
            "response_accepted": "llm_response",
            "sanitized_decision": "llm_response",
            "tool_result": "tool_call",
            "run_terminal": "run_error" if action.get("status") == "failed" else "run_end",
            "run_finalizing": "phase_change",
            "cancel_requested": "phase_change",
            "checkpoint": "phase_change",
            "checkpoint_resumed": "phase_change",
        }.get(action_type, action_type)
        recorded_at = str(action.get("recorded_at") or "")
        try:
            timestamp = datetime.fromisoformat(recorded_at.replace("Z", "+00:00")).timestamp()
        except ValueError:
            timestamp = 0.0
        data = {
            key: CodexSessionManager._bounded_value(value)
            for key, value in action.items()
            if key not in {"sequence", "recorded_at", "run_id", "type"}
        }
        data["codex_action_type"] = action_type
        data["decision_provider"] = "codex_host"
        return {
            "sequence": int(action.get("sequence") or 0),
            "type": event_type,
            "ts": timestamp,
            "data": data,
        }

    def get_current_phase(
        self,
        *,
        run_id: str,
        agent_id: str,
        after_revision: int = 0,
        wait_seconds: float = 0.0,
    ) -> dict[str, Any]:
        managed = self._require_run(run_id)
        self._require_agent(managed, agent_id)
        return {
            "success": True,
            **managed.gateway.wait_for_turn(
                agent_id,
                after_revision,
                max(0.0, min(float(wait_seconds), 30.0)),
            ),
            "instruction": (
                "Use only a tool listed in available_tools. Submit through call_agent_tool with tool_name, "
                "native arguments, run_id, agent_id, phase_token and a stable unique request_id. "
                "Agent tool names are not standalone runtime operations."
            ),
        }

    def call_agent_tool(
        self,
        *,
        run_id: str,
        agent_id: str,
        phase_token: str,
        tool_name: str,
        arguments: dict[str, Any],
        request_id: str | None = None,
        decision_summary: str | None = None,
        wait_seconds: float = 30.0,
    ) -> dict[str, Any]:
        managed = self._require_run(run_id)
        self._require_agent(managed, agent_id)
        accepted = managed.gateway.submit_tool(
            agent_id=agent_id,
            phase_token=phase_token,
            request_id=request_id or f"read_{uuid.uuid4().hex}",
            tool_name=tool_name,
            arguments=arguments,
            decision_summary=decision_summary,
        )
        call_id = accepted["tool_call_id"]
        try:
            next_phase = managed.gateway.wait_for_turn(
                agent_id,
                int(accepted["revision"]),
                max(0.0, min(float(wait_seconds), 120.0)),
            )
        except ExternalProtocolError as exc:
            if exc.code not in {"run_terminal", "turn_not_ready", "turn_wait_timeout"}:
                raise
            return {
                **accepted,
                "tool_result": None,
                "tool_result_status": "not_returned_at_terminal" if exc.code == "run_terminal" else "pending",
                "next_phase": None,
                "pending": exc.code != "run_terminal",
                "run_state": self.get_run_state(run_id),
            }
        tool_result = self._find_tool_result(next_phase["messages"], call_id)
        return {
            **accepted,
            "tool_result": tool_result,
            "next_phase": {
                key: next_phase[key]
                for key in (
                    "date",
                    "phase",
                    "sub_window",
                    "stage",
                    "revision",
                    "phase_token",
                    "observation_digest",
                    "available_tools",
                )
            },
        }

    def submit_decision_summary(
        self,
        *,
        run_id: str,
        agent_id: str,
        phase_token: str,
        request_id: str,
        summary: str,
    ) -> dict[str, Any]:
        managed = self._require_run(run_id)
        self._require_agent(managed, agent_id)
        return managed.gateway.submit_response(
            agent_id=agent_id,
            phase_token=phase_token,
            request_id=request_id,
            response={"role": "assistant", "content": summary},
        )

    def checkpoint_run(self, *, run_id: str, agent_id: str) -> dict[str, Any]:
        managed = self._require_run(run_id)
        self._require_agent(managed, agent_id)
        return {"success": True, **managed.gateway.checkpoint(agent_id=agent_id)}

    def resume_from_checkpoint(
        self,
        *,
        run_id: str,
        checkpoint_id: str,
        sha256: str,
    ) -> dict[str, Any]:
        managed = self._require_run(run_id)
        return {"success": True, **managed.gateway.resume(checkpoint_id=checkpoint_id, sha256=sha256)}

    def cancel_run(self, *, run_id: str, reason: str = "cancelled by user") -> dict[str, Any]:
        managed = self._require_run(run_id)
        self._record_executor_intent(run_id, "cancelled")
        managed.gateway.cancel(reason)
        managed.runner.stop()
        return {"success": True, "run_id": run_id, "status": "cancelling"}

    def pause_run(self, *, run_id: str) -> dict[str, Any]:
        managed = self._require_run(run_id)
        self._record_executor_intent(run_id, "paused")
        managed.gateway.pause()
        return self.get_run_state(run_id)

    def resume_run(self, *, run_id: str) -> dict[str, Any]:
        with self._lock:
            self._require_active_runtime()
            managed = self._require_run(run_id)
            if getattr(managed.runner, "running", False):
                if managed.gateway.snapshot()["status"] in {"paused", "pausing"}:
                    managed.gateway.continue_run()
                return self.get_run_state(run_id)
            if managed.gateway.snapshot()["status"] == "complete":
                raise ExternalProtocolError("run_terminal", "A completed run cannot be resumed", retryable=False)
            # Reconstruct from committed files, clearing cancelled thread state and
            # refreshing the journal before the runner acquires exclusive ownership.
            self._runs.pop(run_id)
            managed = self._require_run(run_id)
            managed.runner.start()
            return self.get_run_state(run_id)

    def audit_run(self, *, run_id: str, verify_replay: bool = False) -> dict[str, Any]:
        managed = self._require_run(run_id)
        findings: list[dict[str, Any]] = []
        replay_verification: dict[str, Any] | None = None
        if verify_replay:
            try:
                replay_verification = self._verify_replay(managed)
            except Exception as exc:
                findings.append({"code": "replay_verification_failed", "message": str(exc)})
        entries: list[dict[str, Any]] = []
        if managed.gateway.actions_path.is_file():
            try:
                entries = [
                    json.loads(line)
                    for line in managed.gateway.actions_path.read_text(encoding="utf-8").splitlines()
                    if line.strip()
                ]
            except json.JSONDecodeError as exc:
                findings.append({"code": "invalid_action_jsonl", "message": str(exc)})
        else:
            findings.append({"code": "missing_action_log", "message": "actions.jsonl is missing"})
        sequences = [entry.get("sequence") for entry in entries]
        if sequences != list(range(1, len(entries) + 1)):
            findings.append({"code": "non_monotonic_action_sequence", "message": str(sequences[:20])})
        revisions: dict[str, int] = {}
        observations: set[tuple[str, int]] = set()
        for entry in entries:
            agent_id = str(entry.get("agent_id") or "")
            revision = entry.get("revision")
            if entry.get("type") == "observation" and agent_id and isinstance(revision, int):
                if revision <= revisions.get(agent_id, 0):
                    findings.append({"code": "non_monotonic_revision", "agent_id": agent_id, "revision": revision})
                revisions[agent_id] = revision
                observations.add((agent_id, revision))
            if entry.get("type") in {"response_accepted", "sanitized_decision"}:
                if (agent_id, revision) not in observations:
                    findings.append({"code": "orphan_decision", "agent_id": agent_id, "revision": revision})

        manifest_path = managed.artifact_dir / "replay" / "manifest.json"
        replay_hash = None
        if manifest_path.is_file():
            replay_hash = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            for item in manifest.get("agents") or []:
                cassette = managed.artifact_dir / "replay" / str(item.get("cassette") or "")
                if not cassette.is_file():
                    findings.append({"code": "missing_replay_cassette", "agent_id": item.get("id")})
        elif self.get_run_state(run_id)["status"] in {"complete", "cancelled"}:
            findings.append({"code": "missing_replay_manifest", "message": str(manifest_path)})

        result_path = getattr(managed.runner, "result_path", None)
        if result_path:
            document = json.loads(Path(result_path).read_text(encoding="utf-8"))
            config = document.get("config") or {}
            provenance = config.get("provenance") or {}
            if config.get("decision_provider") != "codex_host":
                findings.append({"code": "missing_codex_provenance"})
            cursor = provenance.get("actions_prefix_cursor")
            if isinstance(cursor, int) and managed.gateway.actions_path.is_file():
                action_lines = managed.gateway.actions_path.read_bytes().splitlines(keepends=True)
                prefix_hash = hashlib.sha256(b"".join(action_lines[:cursor])).hexdigest()
                if provenance.get("actions_prefix_sha256") != prefix_hash:
                    findings.append({"code": "action_log_prefix_hash_mismatch"})
            else:
                findings.append({"code": "missing_action_log_prefix_provenance"})
            if manifest_path.is_file() and provenance.get("replay_manifest_sha256") != replay_hash:
                findings.append({"code": "replay_manifest_hash_mismatch"})
        return {
            "success": True,
            "run_id": run_id,
            "passed": not findings,
            "finding_count": len(findings),
            "findings": findings,
            "replay_verification": replay_verification,
            "artifacts": {
                "action_log": str(managed.gateway.actions_path),
                "action_log_sha256": (
                    hashlib.sha256(managed.gateway.actions_path.read_bytes()).hexdigest()
                    if managed.gateway.actions_path.is_file()
                    else None
                ),
                "replay_manifest": str(manifest_path) if manifest_path.is_file() else None,
                "replay_manifest_sha256": replay_hash,
                "result": str(result_path) if result_path else None,
            },
        }

    def _verify_replay(self, managed: _ManagedCodexRun) -> dict[str, Any]:
        """Run the generated bundle without a model and compare environment outcomes."""
        from traderharness.core.runner import BacktestRunner
        from traderharness.results import save_complete

        source_path = getattr(managed.runner, "result_path", None)
        if source_path is None or not Path(source_path).is_file():
            raise ExternalProtocolError("result_not_ready", "Cannot verify replay before result persistence")
        source_path = Path(source_path)
        replay_dir = managed.artifact_dir / "replay"
        if not (replay_dir / "manifest.json").is_file():
            raise ExternalProtocolError("missing_replay_manifest", "Replay bundle is missing")
        original_config = managed.runner._config
        replay_runner = BacktestRunner(
            RunConfig(
                start_date=original_config.start_date,
                end_date=original_config.end_date,
                initial_cash=original_config.initial_cash,
                agents=original_config.agents,
                mask_dates=original_config.mask_dates,
                mask_entities=original_config.mask_entities,
                entity_mask_seed=original_config.entity_mask_seed,
                entity_mask_style=original_config.entity_mask_style,
                replay_path=replay_dir,
            )
        )
        asyncio.run(replay_runner._async_run())
        replay_path = Path(replay_runner.result_path)
        source = json.loads(source_path.read_text(encoding="utf-8"))
        replayed = json.loads(replay_path.read_text(encoding="utf-8"))
        checks: dict[str, bool] = {
            "trading_days": source.get("trading_days") == replayed.get("trading_days"),
            "agent_ids": set(source.get("agent_data") or {}) == set(replayed.get("agent_data") or {}),
        }
        for agent_id, original in (source.get("agent_data") or {}).items():
            candidate = (replayed.get("agent_data") or {}).get(agent_id) or {}
            for field in (
                "equity_curve",
                "trades",
                "conditional_orders",
                "conditional_order_events",
                "metrics",
                "behavior",
            ):
                checks[f"{agent_id}.{field}"] = original.get(field) == candidate.get(field)
        passed = all(checks.values())
        verification = {
            "passed": passed,
            "verified_at": datetime.now(timezone.utc).isoformat(),
            "method": "no_model_replay_bundle",
            "checks": checks,
            "replay_result": str(replay_path),
            "replay_result_sha256": hashlib.sha256(replay_path.read_bytes()).hexdigest(),
        }
        source.setdefault("codex", {})["replay_verified"] = passed
        source["codex"]["replay_verification"] = verification
        save_complete(source_path.name, source, status=str(source.get("status") or "done"))
        if not passed:
            raise ExternalProtocolError(
                "replay_outcome_mismatch",
                "No-model replay completed but environment outcomes diverged",
                retryable=False,
                details={"checks": checks},
            )
        return verification

    def open_result(self, *, run_id: str, web_base_url: str = "") -> dict[str, Any]:
        managed = self._require_run(run_id)
        result_path = getattr(managed.runner, "result_path", None)
        if result_path is None:
            raise ExternalProtocolError(
                "result_not_ready",
                "The result has not been persisted yet",
                details={"recovery": "Call get_run_state until status is complete or cancelled."},
            )
        name = Path(result_path).name
        if not web_base_url:
            workspace = self.launch_full_workbench(run_id=run_id, result_file=name)
            web_base_url = str(workspace["base_url"])
        return {
            "success": True,
            "run_id": run_id,
            "result_file": name,
            "result_path": str(result_path),
            "url": f"{web_base_url.rstrip('/')}/results?file={quote(name)}",
        }

    def _require_run(self, run_id: str) -> _ManagedCodexRun:
        with self._lock:
            managed = self._runs.get(run_id)
            if managed is None and re.fullmatch(r"run_[a-f0-9]{32}", run_id):
                from traderharness.core.checkpoint import read_checkpoint

                artifact_dir = codex_dir() / "runs" / run_id
                path = artifact_dir / "run-config.json"
                if path.is_file():
                    saved = read_checkpoint(path)
                    if saved["run_id"] != run_id:
                        raise ExternalProtocolError(
                            "recovery_identity_mismatch", "Stored run identity is inconsistent", retryable=False
                        )
                    from traderharness.agents.execution_policy import comparable_policy_config

                    config = RunConfig(**comparable_policy_config(saved["config"]))
                    gateway = DecisionGateway(
                        run_id=run_id, artifact_dir=artifact_dir, recover=True, max_calls=config.max_decision_calls
                    )
                    runner = self._runner_factory(config, run_id, gateway, artifact_dir)
                    if saved.get("result_filename"):
                        runner._result_filename = saved["result_filename"]
                    result_file = gateway.snapshot().get("result_file")
                    if (
                        result_file
                        and Path(result_file).name == result_file
                        and (results_dir() / result_file).is_file()
                    ):
                        runner._result_path = results_dir() / result_file
                    managed = _ManagedCodexRun(
                        run_id,
                        runner,
                        gateway,
                        artifact_dir,
                        [card["id"] for card in config.agents],
                        saved["created_at"],
                    )
                    self._runs[run_id] = managed
        if managed is None:
            raise ExternalProtocolError(
                "run_not_found",
                f"Codex-hosted run '{run_id}' was not found in this MCP process",
                retryable=False,
            )
        return managed

    @staticmethod
    def _result_catalog() -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for path in sorted(results_dir().glob("*_result.json"), reverse=True)[:20]:
            try:
                summary = ensure_result_summary(path)
            except (OSError, json.JSONDecodeError, TypeError, ValueError):
                continue
            rows.append(
                {
                    "file": path.name,
                    "status": summary.get("status", "done"),
                    "start_date": summary.get("start_date"),
                    "end_date": summary.get("end_date"),
                    "trading_days": summary.get("trading_days", 0),
                    "agent_count": summary.get("agent_count", 0),
                    "metrics": summary.get("metrics") or {},
                    "agents": summary.get("agents") or [],
                    "best_agent_id": summary.get("best_agent_id"),
                    "best_return": summary.get("best_return"),
                    "error": summary.get("error"),
                }
            )
        return rows

    @staticmethod
    def _result_snapshot(filename: str, *, detail: str) -> dict[str, Any]:
        root = results_dir().resolve()
        if Path(filename).name != filename or not filename.endswith("_result.json"):
            raise ExternalProtocolError(
                "invalid_result_file",
                "result_file must be a result filename from the TraderHarness result catalog",
                retryable=False,
            )
        path = (root / filename).resolve()
        if path.parent != root:
            raise ExternalProtocolError(
                "invalid_result_file",
                "result_file must stay inside the TraderHarness results directory",
                retryable=False,
            )
        if not path.is_file():
            raise ExternalProtocolError(
                "result_not_found",
                f"result_file '{filename}' was not found",
                retryable=False,
            )

        analysis: dict[str, Any] | None = None
        if detail == "summary":
            cached = read_result_analysis_summary(path)
            if cached is not None:
                analysis = cached.get("analysis")
        if analysis is None:
            document = json.loads(path.read_text(encoding="utf-8"))
            analysis = build_result_analysis(document)

        codex = analysis.get("codex") if isinstance(analysis.get("codex"), dict) else None
        agents: dict[str, Any] = {}
        for agent_id, agent in (analysis.get("agents") or {}).items():
            if not isinstance(agent, dict):
                continue
            row: dict[str, Any] = {
                "metrics": agent.get("metrics") or {},
                "behavior": CodexSessionManager._bounded_value(agent.get("behavior") or {}),
                "vs_benchmark": agent.get("vs_benchmark") or {},
                "daily": (agent.get("daily") or [])[-500:],
                "trades": [CodexSessionManager._bounded_value(item) for item in (agent.get("trades") or [])[-100:]],
                "conditional_orders": [
                    CodexSessionManager._bounded_value(item) for item in (agent.get("conditional_orders") or [])[-60:]
                ],
                "reasoning_coverage": agent.get("reasoning_coverage") or {},
                "tool_usage": (agent.get("tool_usage") or [])[:30],
                "security_performance": (agent.get("security_performance") or [])[:80],
            }
            if detail == "trajectory":
                row["days"] = (agent.get("days") or [])[-60:]
                row["decisions"] = [
                    CodexSessionManager._decision_for_ui(item, codex_run=codex is not None)
                    for item in (agent.get("decisions") or [])[-80:]
                ]
                row["tools"] = [CodexSessionManager._bounded_value(item) for item in (agent.get("tools") or [])[-120:]]
            agents[str(agent_id)] = row

        return {
            "file": filename,
            "detail": detail,
            "status": analysis.get("status", "done"),
            "start_date": analysis.get("start_date"),
            "end_date": analysis.get("end_date"),
            "trading_days": analysis.get("trading_days", 0),
            "config": {
                key: (analysis.get("config") or {}).get(key)
                for key in (
                    "decision_provider",
                    "mask_dates",
                    "mask_entities",
                    "entity_mask_seed",
                    "initial_cash",
                )
            },
            "codex": codex,
            "benchmark": analysis.get("benchmark") or {},
            "agents": agents,
            "comparison": analysis.get("comparison"),
        }

    @staticmethod
    def _decision_for_ui(value: Any, *, codex_run: bool) -> Any:
        if not isinstance(value, dict):
            return CodexSessionManager._bounded_value(value)
        decision = dict(value)
        if codex_run:
            decision.pop("reasoning", None)
        return CodexSessionManager._bounded_value(decision)

    @staticmethod
    def _bounded_value(value: Any, *, depth: int = 0) -> Any:
        """Bound UI payload size without converting structured tool data into opaque strings."""
        if depth >= 5:
            return "…"
        if isinstance(value, str):
            return value if len(value) <= 5_000 else value[:4_999] + "…"
        if isinstance(value, list):
            items = value[-50:]
            return [CodexSessionManager._bounded_value(item, depth=depth + 1) for item in items]
        if isinstance(value, dict):
            return {
                str(key): CodexSessionManager._bounded_value(item, depth=depth + 1)
                for key, item in list(value.items())[:60]
            }
        if isinstance(value, float) and not math.isfinite(value):
            return None
        if value is None or isinstance(value, bool | int | float):
            return value
        return str(value)

    @staticmethod
    def _json_safe_value(value: Any) -> Any:
        """Normalize non-finite legacy metrics before crossing JSON-RPC/UI boundaries."""
        if isinstance(value, float) and not math.isfinite(value):
            return None
        if isinstance(value, dict):
            return {str(key): CodexSessionManager._json_safe_value(item) for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            return [CodexSessionManager._json_safe_value(item) for item in value]
        return value

    @staticmethod
    def _require_agent(managed: _ManagedCodexRun, agent_id: str) -> None:
        if agent_id not in managed.agents:
            raise ExternalProtocolError(
                "agent_not_in_run",
                f"Agent '{agent_id}' does not belong to run '{managed.id}'",
                retryable=False,
                details={"agents": managed.agents},
            )

    @staticmethod
    def _find_tool_result(messages: list[dict[str, Any]], tool_call_id: str) -> Any:
        for message in reversed(messages):
            if message.get("role") != "tool" or message.get("tool_call_id") != tool_call_id:
                continue
            content = message.get("content")
            if isinstance(content, str):
                try:
                    return json.loads(content)
                except json.JSONDecodeError:
                    return content
            return content
        return None

    @staticmethod
    def _build_runner(
        config: RunConfig,
        run_id: str,
        gateway: DecisionGateway,
        artifact_dir: Path,
    ) -> CodexBacktestRunner:
        return CodexBacktestRunner(
            config,
            run_id=run_id,
            gateway=gateway,
            artifact_dir=artifact_dir,
        )
