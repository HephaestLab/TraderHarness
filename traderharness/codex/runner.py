"""Backtest runner whose decision backend is an authenticated Codex host."""

from __future__ import annotations

import hashlib
from dataclasses import asdict
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from traderharness import __version__
from traderharness.agents.tool_agent import CONTRACT_VERSION
from traderharness.codex.client import ExternalDecisionClient
from traderharness.codex.gateway import DecisionGateway, ProcessInterrupted
from traderharness.core.engine import BacktestEngine, EngineConfig, EngineResult
from traderharness.core.runner import BacktestRunner, RunConfig
from traderharness.trajectory.bundle import (
    AgentManifestEntry,
    ReplayBundleManifest,
    ScopedReplayRecorder,
)


class CodexBacktestRunner(BacktestRunner):
    """Run the normal engine/AgentLoop while Codex supplies each assistant turn."""

    def __init__(
        self,
        config: RunConfig,
        *,
        run_id: str,
        gateway: DecisionGateway,
        artifact_dir: str | Path,
    ) -> None:
        super().__init__(config)
        self.run_id = run_id
        self.gateway = gateway
        self.artifact_dir = Path(artifact_dir)
        self.replay_dir = self.artifact_dir / "replay"
        from traderharness.agents.execution_policy import LEGACY_POLICIES, resolve_recording_policies
        from traderharness.core.checkpoint import read_checkpoint

        saved_config = self.artifact_dir / "run-config.json"
        if saved_config.is_file():
            self._execution_policy_cache = resolve_recording_policies(
                saved_config=asdict(config), manifest=read_checkpoint(saved_config)["config"],
            )
        policies = self._execution_policies()
        declarations = policies if policies != LEGACY_POLICIES else {}
        self._recorder = ScopedReplayRecorder(
            **declarations, **({"prompt_contract_version": CONTRACT_VERSION} if declarations else {}),
        )
        self._resume_engine_state = None
        self._data_fingerprint = None
        self._recovery_decisions: list[dict[str, Any]] = []
        self.web_clients: dict[str, ExternalDecisionClient] = {}
        self._web_entity_masker = None
        self._process_interrupted = False
        from traderharness.core.lease import FileLease

        self._lease = FileLease(self.artifact_dir / "owner.lock")

    def start(self) -> None:
        if self.running:
            return
        self._lease.acquire()
        try:
            self._prepare_recovery()
            if self.gateway.snapshot()["status"] != "created":
                self.gateway.begin_recovery()
            super().start()
        except BaseException:
            self._lease.release()
            raise

    def _prepare_recovery(self) -> None:
        from traderharness.core.checkpoint import read_checkpoint

        path = self.artifact_dir / "engine-checkpoint.json"
        cursor = 0
        if path.is_file():
            saved = read_checkpoint(path)
            cursor = saved["action_cursor"]
            lines = self.gateway.actions_path.read_bytes().splitlines(keepends=True)
            if (
                len(lines) < cursor
                or hashlib.sha256(b"".join(lines[:cursor])).hexdigest() != saved["action_prefix_sha256"]
            ):
                raise ValueError("checkpoint action log does not match the committed prefix")
            self._resume_engine_state = saved["engine"]
            self._data_fingerprint = saved["engine"].get("data_fingerprint")
            for agent_id, entries in saved["replay_entries"].items():
                self._recorder.recorder_for(agent_id).restore_entries(entries)
        self._recovery_decisions = self.gateway.recovery_decisions(after_sequence=cursor)

    def _save_completed_day(self, engine_state: dict) -> None:
        from traderharness.codex.web_progress import settled_accounts
        from traderharness.core.checkpoint import write_checkpoint

        cursor = self.gateway.snapshot()["action_count"]
        lines = (
            self.gateway.actions_path.read_bytes().splitlines(keepends=True)
            if self.gateway.actions_path.exists()
            else []
        )
        write_checkpoint(
            self.artifact_dir / "engine-checkpoint.json",
            {
                "engine": engine_state,
                "web_accounts": settled_accounts(engine_state, self._web_entity_masker),
                "action_cursor": cursor,
                "action_prefix_sha256": hashlib.sha256(b"".join(lines[:cursor])).hexdigest(),
                "replay_entries": {
                    agent_id: self._recorder.recorder_for(agent_id).entries for agent_id in self._recorder.scope_ids
                },
            },
        )
        self._data_fingerprint = engine_state.get("data_fingerprint")

    def stop(self) -> None:
        self.gateway.cancel("cancelled by user")
        super().stop()

    def interrupt(self) -> None:
        """Stop this process's engine while keeping its durable run resumable."""
        if self._process_interrupted:
            return
        self._process_interrupted = True
        try:
            if not self.gateway.interrupt(cancel_event=self._cancel_event):
                self._process_interrupted = False
                return
        finally:
            if self._process_interrupted:
                super().stop()

    def _run(self) -> None:
        try:
            self._run_owned()
        finally:
            self._lease.release()

    def _run_owned(self) -> None:
        try:
            super()._run()
        except ProcessInterrupted:
            # The accepted action prefix is the recovery source. A process exit
            # must not turn a partial day into a failed/cancelled result.
            self._process_interrupted = True
        finally:
            if self._process_interrupted:
                pass
            elif self.error is not None:
                self.gateway.mark_terminal(
                    "failed",
                    error=str(self.error),
                    result_file=Path(self.result_path).name if self.result_path else None,
                )
            elif self._cancel_event.is_set():
                self.gateway.mark_terminal(
                    "cancelled",
                    result_file=Path(self.result_path).name if self.result_path else None,
                )
            else:
                self.gateway.mark_terminal(
                    "complete",
                    result_file=Path(self.result_path).name if self.result_path else None,
                )

    async def _async_run(self) -> EngineResult:
        if self._process_interrupted:
            raise ProcessInterrupted("Local runtime is restarting")
        entity_mask_style = self._resolved_entity_mask_style()
        engine_config = EngineConfig(
            initial_cash=Decimal(str(self._config.initial_cash)),
            mask_entities=self._config.mask_entities,
            entity_mask_seed=self._config.entity_mask_seed,
            entity_mask_style=entity_mask_style,
            cancel_check=self._cancel_event.is_set,
            resume_state=self._resume_engine_state,
            checkpoint_callback=self._save_completed_day,
            checkpoint_context={
                "codex_model": self._config.codex_model,
                "reasoning_effort": self._config.codex_reasoning_effort,
                "max_decision_calls": self._config.max_decision_calls,
                **({"codex_models": self._config.codex_models} if self._config.codex_models else {}),
            },
        )
        engine = BacktestEngine(config=engine_config, event_bus=self._feed.event_bus)
        agents = self._build_agents()
        self._feed.push("loading_data", message="Loading market data for Codex-hosted run...")
        result = await engine.run(
            agents=agents,
            start_date=self._config.start_date,
            end_date=self._config.end_date,
        )
        if self._process_interrupted:
            raise ProcessInterrupted("Local runtime is restarting")
        if any(agent.llm_client.recovery_remaining for agent in agents):
            raise ValueError("Recovery ended before all committed decisions were replayed")
        self._save_replay_bundle()

        self.gateway.mark_finalizing(result_file=self._result_filename)

        from traderharness.metrics.benchmark import load_csi300_curve
        from traderharness.results import save_complete
        from traderharness.run_results import build_result_document

        initial_cash = Decimal(str(self._config.initial_cash))
        benchmark = load_csi300_curve(
            self._config.start_date,
            self._config.end_date,
            initial_cash,
        )
        document = build_result_document(
            result,
            initial_cash=initial_cash,
            config=self._persisted_config(),
            benchmark_curve=benchmark,
            entity_masker=engine._entity_masker,
        )
        final_snapshot = self.gateway.snapshot(include_context=False)
        document["codex"] = {
            "run_id": self.run_id,
            "decision_provider": "codex_host",
            "action_count": final_snapshot["action_count"],
            "budget": final_snapshot["budget"],
            "action_log": str(self.gateway.actions_path),
            "replay_bundle": str(self.replay_dir),
            "replay_verified": False,
            "model": self._config.codex_model,
            "reasoning_effort": self._config.codex_reasoning_effort,
            "models": self._config.codex_models,
        }
        status = "cancelled" if self._cancel_event.is_set() else "done"
        self._result_path = save_complete(self._result_filename, document, status=status)
        self.gateway.mark_terminal(
            "cancelled" if self._cancel_event.is_set() else "complete",
            result_file=self._result_filename,
        )
        return result

    def _build_agents(self) -> list[Any]:
        from traderharness.agents.tool_agent import ToolAgent

        agent_configs = self._config.agents or [{"id": "default", "name": "Default Agent"}]
        agents = []
        for cfg in agent_configs:
            agent_id = str(cfg.get("id", "agent_0"))
            client = ExternalDecisionClient(
                agent_id=agent_id,
                gateway=self.gateway,
                replay_recorder=self._recorder.scope(agent_id),
                recovery_decisions=[entry for entry in self._recovery_decisions if entry["agent_id"] == agent_id],
            )
            self.web_clients[agent_id] = client
            agent = ToolAgent(
                agent_id=agent_id,
                name=cfg.get("name", "Agent"),
                llm_client=client,
                persona=cfg.get("persona", "你是一位经验丰富的主观交易员。"),
                initial_cash=Decimal(str(self._config.initial_cash)),
                max_positions=cfg.get("max_positions", 4),
                max_position_pct=cfg.get("max_position_pct", 25.0),
                max_pre_iterations=cfg.get("max_pre_iterations", 10),
                max_window_iterations=cfg.get("max_window_iterations", 3),
                require_structured_plan=cfg.get("require_structured_plan", False),
                require_decision_card=cfg.get("require_decision_card", False),
                decision_card_profile=cfg.get("decision_card_profile", "narrative"),
                require_phase_completion=cfg.get("require_phase_completion", False),
                minimum_holding_days=cfg.get("minimum_holding_days", 0),
                research_interval_days=cfg.get("research_interval_days", 0),
                sandbox_pre_market_only=cfg.get("sandbox_pre_market_only", False),
                sandbox_max_calls_per_day=cfg.get("sandbox_max_calls_per_day", 0),
                watchlist_ttl_days=cfg.get("watchlist_ttl_days", 0),
                max_active_memories=cfg.get("max_active_memories", 0),
                max_daily_memories=cfg.get("max_daily_memories", 0),
                allowed_tools=cfg.get("allowed_tools"),
                event_bus=self._feed.event_bus,
                mask_dates=self._config.mask_dates,
                prompt_contract_version=CONTRACT_VERSION,
                persistent_memory=cfg.get("persistent_memory", False),
                strategy_spec=cfg.get("strategy_spec"),
                **self._execution_policies(),
            )
            agent._loop.cancel_check = self._cancel_event.is_set
            def capture_masker(ctx):
                self._web_entity_masker = ctx.entity_masker
            agent.context_ready = capture_masker
            agents.append(agent)
        return agents

    def _save_replay_bundle(self) -> Path:
        from traderharness.agents.execution_policy import LEGACY_POLICIES

        policies = self._execution_policies()
        declarations = policies if policies != LEGACY_POLICIES else {}
        agent_configs = self._config.agents or [{"id": "default", "name": "Default Agent"}]
        manifest = ReplayBundleManifest(
            start_date=self._config.start_date,
            end_date=self._config.end_date,
            initial_cash=float(self._config.initial_cash),
            mask_dates=self._config.mask_dates,
            mask_entities=self._config.mask_entities,
            entity_mask_seed=self._config.entity_mask_seed,
            entity_mask_style=self._resolved_entity_mask_style(),
            agents=[
                AgentManifestEntry(
                    id=str(cfg.get("id", "agent_0")),
                    name=str(cfg.get("name", "Agent")),
                    model=(self._config.codex_models or {}).get(str(cfg.get("id", "agent_0")), {}).get("model")
                    or self._config.codex_model or "codex-host",
                    card_snapshot=dict(cfg),
                    cassette=f"agents/{cfg.get('id', 'agent_0')}.jsonl",
                )
                for cfg in agent_configs
            ],
            prompt_contract_version=CONTRACT_VERSION,
            thinking={
                "enabled": bool(self._config.codex_reasoning_effort),
                "effort": self._config.codex_reasoning_effort,
            },
            created_at=datetime.now(timezone.utc).isoformat(),
            traderharness_version=__version__,
            **declarations,
        )
        return self._recorder.save_bundle(self.replay_dir, manifest)

    def _persisted_config(self) -> dict[str, Any]:
        config = super()._persisted_config()
        config["decision_provider"] = "codex_host"
        config["codex_model"] = self._config.codex_model
        config["codex_reasoning_effort"] = self._config.codex_reasoning_effort
        if self._config.codex_models:
            config["codex_models"] = self._config.codex_models
            from traderharness.codex.executor_store import ExecutorStore
            store = ExecutorStore()
            try:
                job = store.get(store.job_id("backtest", self.run_id))
                config["execution_mode"] = "background"
                config["model_provenance"] = job.get("model_provenance", {})
            except FileNotFoundError:
                pass
        provenance: dict[str, Any] = {
            "mode": "codex_host",
            "run_id": self.run_id,
            "prompt_contract_version": CONTRACT_VERSION,
            "traderharness_version": __version__,
            "data_fingerprint": self._data_fingerprint,
        }
        from traderharness.agents.execution_policy import LEGACY_POLICIES

        policies = self._execution_policies()
        if policies != LEGACY_POLICIES:
            provenance.update(policies)
        if self.gateway.actions_path.is_file():
            action_cursor = int(self.gateway.snapshot()["action_count"])
            action_lines = self.gateway.actions_path.read_bytes().splitlines(keepends=True)
            provenance["actions_prefix_cursor"] = action_cursor
            provenance["actions_prefix_sha256"] = hashlib.sha256(b"".join(action_lines[:action_cursor])).hexdigest()
        manifest_path = self.replay_dir / "manifest.json"
        if manifest_path.is_file():
            provenance["replay_manifest_sha256"] = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
        config["provenance"] = provenance
        return config
