"""Backtest runner — launches backtest in a background thread with live event feed.

Usage from Streamlit:
    from traderharness.core.runner import BacktestRunner

    runner = BacktestRunner(config)
    runner.start()

    # In render loop:
    for event in runner.feed:
        st.write(event)
"""

from __future__ import annotations

import asyncio
import hashlib
import threading
from dataclasses import asdict, dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from traderharness.core.engine import BacktestEngine, EngineConfig, EngineResult
from traderharness.core.live_feed import LiveFeed


@dataclass
class RunConfig:
    start_date: date
    end_date: date
    initial_cash: float = 1_000_000
    agents: list[dict[str, Any]] | None = None
    mask_dates: bool = True
    mask_entities: bool = True
    entity_mask_seed: int = 0
    entity_mask_style: str = "opaque"
    replay_path: Path | None = None
    codex_model: str | None = None
    codex_reasoning_effort: str | None = None
    codex_models: dict[str, dict[str, str]] | None = None
    max_decision_calls: int = 1000
    security_resolution_policy: str | None = None
    phase_input_policy: str | None = None


class BacktestRunner:
    """Wraps BacktestEngine in a background thread with LiveFeed for UI consumption."""

    def __init__(self, config: RunConfig) -> None:
        self._config = config
        self._feed = LiveFeed()
        self._thread: threading.Thread | None = None
        self._result: EngineResult | None = None
        self._error: Exception | None = None
        self._cancel_event = threading.Event()
        self._result_path = None
        self._replay_player = None
        self._replay_bundle_player = None
        self._execution_policy_cache = None
        from traderharness.results import generate_result_filename

        self._result_filename = generate_result_filename()

    @property
    def feed(self) -> LiveFeed:
        return self._feed

    @property
    def result(self) -> EngineResult | None:
        return self._result

    @property
    def error(self) -> Exception | None:
        return self._error

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    @property
    def result_path(self):
        return self._result_path

    def start(self) -> None:
        if self.running:
            return
        from traderharness.results import save_pending

        save_pending(self._result_filename, self._persisted_config())
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Request cooperative cancellation after the current trading day."""
        self._cancel_event.set()

    def _run(self) -> None:
        try:
            self._result = asyncio.run(self._async_run())
        except Exception as e:
            self._error = e
            from traderharness.results import save_failed

            self._result_path = save_failed(
                self._result_filename,
                str(e),
                self._persisted_config(),
            )
            self._feed.push("error", message=str(e))
        finally:
            if not self._feed.done:
                self._feed.push("run_end", trading_days=0)

    async def _async_run(self) -> EngineResult:
        entity_mask_style = self._resolved_entity_mask_style()
        engine_config = EngineConfig(
            initial_cash=Decimal(str(self._config.initial_cash)),
            mask_entities=self._config.mask_entities,
            entity_mask_seed=self._config.entity_mask_seed,
            entity_mask_style=entity_mask_style,
            cancel_check=self._cancel_event.is_set,
        )
        engine = BacktestEngine(config=engine_config, event_bus=self._feed.event_bus)

        agents = self._build_agents()
        self._feed.push("loading_data", message="Loading market data...")

        result = await engine.run(
            agents=agents,
            start_date=self._config.start_date,
            end_date=self._config.end_date,
        )
        if self._replay_player is not None:
            self._replay_player.assert_consumed()
        if self._replay_bundle_player is not None:
            self._replay_bundle_player.assert_all_consumed()
        from traderharness.metrics.benchmark import load_csi300_curve
        from traderharness.results import save_complete
        from traderharness.run_results import build_result_document

        initial_cash = Decimal(str(self._config.initial_cash))
        persisted_config = self._persisted_config()
        benchmark = load_csi300_curve(
            self._config.start_date,
            self._config.end_date,
            initial_cash,
            contract_version=persisted_config["metrics_contract_version"],
        )
        document = build_result_document(
            result,
            initial_cash=initial_cash,
            config=persisted_config,
            benchmark_curve=benchmark,
            entity_masker=engine._entity_masker,
        )
        status = "cancelled" if self._cancel_event.is_set() else "done"
        self._result_path = save_complete(
            self._result_filename,
            document,
            status=status,
        )
        return result

    def _build_agents(self) -> list:
        from traderharness.agents.llm_client import LLMClient
        from traderharness.agents.tool_agent import ToolAgent
        from traderharness.config.llm_settings import resolve_llm_credentials
        from traderharness.trajectory.bundle import ScopedReplayPlayer, is_bundle_path
        from traderharness.trajectory.replay import ReplayPlayer

        agent_configs = self._config.agents or [{"id": "default", "name": "Default Agent"}]
        replay_path = self._config.replay_path
        policies = self._execution_policies()

        replay_player: ReplayPlayer | None = None
        bundle_player: ScopedReplayPlayer | None = None
        prompt_contract_version: str | None = None
        if replay_path is not None:
            if is_bundle_path(replay_path):
                # A Replay Bundle scopes one cassette per agent id, so any
                # number of agents may be replayed concurrently.
                bundle_player = ScopedReplayPlayer(replay_path)
                prompt_contract_version = bundle_player.manifest.prompt_contract_version
            else:
                # A v1 single-file cassette has no scoping, so it can only
                # stand in for exactly one executor agent's call sequence.
                if len(agent_configs) != 1:
                    raise ValueError("Replay mode supports exactly one executor agent")
                replay_player = ReplayPlayer(replay_path)
                # Replay must rebuild the exact system prompt that was
                # recorded, so the cassette's contract version wins over the
                # legacy player-presence heuristic (see resolve_decision_contract).
                prompt_contract_version = replay_player.prompt_contract_version
        self._replay_player = replay_player
        self._replay_bundle_player = bundle_player
        agents = []

        for cfg in agent_configs:
            agent_id = cfg.get("id", "agent_0")
            player = bundle_player.scope(agent_id) if bundle_player is not None else replay_player
            if player is not None:
                llm_client = LLMClient(
                    model=cfg.get("model") or "deepseek-chat",
                    api_key="replay",
                    cache_enabled=False,
                    replay_player=player,
                )
            else:
                # Live runs resolve credentials through llm_settings
                # (env > Web console settings.json > built-in default) so a
                # key saved from the UI works without exporting env vars.
                model = cfg.get("model") or "deepseek-chat"
                api_key, base_url = resolve_llm_credentials(model)
                llm_client = LLMClient(
                    model=model,
                    api_key=api_key,
                    base_url=base_url,
                    cache_enabled=False,
                )
            agent = ToolAgent(
                agent_id=agent_id,
                name=cfg.get("name", "Agent"),
                llm_client=llm_client,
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
                prompt_contract_version=prompt_contract_version,
                persistent_memory=cfg.get("persistent_memory", False),
                strategy_spec=cfg.get("strategy_spec"),
                **policies,
            )
            agents.append(agent)

        return agents

    def _persisted_config(self) -> dict[str, Any]:
        from traderharness.tools.contracts import CURRENT_TOOL_CONTRACT_VERSION

        agent_configs = self._config.agents or []
        metrics_contract = 2
        prompt_contract = CURRENT_TOOL_CONTRACT_VERSION
        if self._config.replay_path is not None:
            path = self._config.replay_path
            if path.is_dir():
                from traderharness.trajectory.bundle import ReplayBundleManifest

                manifest = ReplayBundleManifest.load(path / "manifest.json")
                metrics_contract = manifest.metrics_contract_version
                prompt_contract = manifest.prompt_contract_version
            else:
                from traderharness.trajectory.replay import ReplayPlayer

                player = ReplayPlayer(path)
                metrics_contract = player.metrics_contract_version
                prompt_contract = player.prompt_contract_version
        config = {
            "metrics_contract_version": metrics_contract,
            "prompt_contract_version": prompt_contract,
            "fee_model": "legacy_fixed_stamp_0.001"
            if prompt_contract in {"v1", "v2", "v3", "v4", "v5", "v6", "v7"}
            else "a_share_stamp_schedule_2023",
            "benchmark_basis": "pre_period_close" if metrics_contract == 2 else "first_period_close",
            "start_date": str(self._config.start_date),
            "end_date": str(self._config.end_date),
            "initial_cash": self._config.initial_cash,
            "agents": [config.get("id") for config in agent_configs],
            "agent_cards": {str(agent.get("id")): dict(agent) for agent in agent_configs if agent.get("id")},
            "mask_dates": self._config.mask_dates,
            "mask_entities": self._config.mask_entities,
            "entity_mask_seed": self._config.entity_mask_seed,
            "entity_mask_style": self._resolved_entity_mask_style(),
            "replay": self._config.replay_path is not None,
        }
        path = self._config.replay_path
        if path is not None:
            artifact = path / "manifest.json" if path.is_dir() else path
            artifact_name = artifact.name
            if self._config.mask_dates:
                from traderharness.core.masking import DateMasker

                artifact_name = DateMasker(anchor=self._config.start_date).mask_text(artifact_name)
            config["provenance"] = {
                "mode": "replay",
                "artifact": artifact_name,
                "sha256": hashlib.sha256(artifact.read_bytes()).hexdigest(),
            }
        else:
            config["provenance"] = {"mode": "live"}
        from traderharness.agents.execution_policy import LEGACY_POLICIES

        policies = self._execution_policies()
        if policies != LEGACY_POLICIES:
            config.update(policies)
        return config

    def _execution_policies(self) -> dict[str, str]:
        """Select once from persisted recording declarations before any request."""
        from traderharness.agents.execution_policy import resolve_recording_policies

        if self._execution_policy_cache is None:
            kwargs: dict[str, Any] = {"saved_config": asdict(self._config)}
            path = self._config.replay_path
            if path is None:
                kwargs["creating_new"] = True
            elif path.is_dir():
                from traderharness.trajectory.bundle import ScopedReplayPlayer

                player = ScopedReplayPlayer(path)
                kwargs["manifest"] = player.manifest.to_dict()
            else:
                from traderharness.trajectory.replay import ReplayPlayer

                kwargs["cassette_meta"] = ReplayPlayer(path).execution_policy_declarations
            self._execution_policy_cache = resolve_recording_policies(**kwargs)
        return dict(self._execution_policy_cache)

    def _resolved_entity_mask_style(self) -> str:
        path = self._config.replay_path
        if path is None:
            return self._config.entity_mask_style
        if path.is_dir():
            from traderharness.trajectory.bundle import ReplayBundleManifest

            return ReplayBundleManifest.load(path / "manifest.json").entity_mask_style
        from traderharness.trajectory.replay import ReplayPlayer

        return ReplayPlayer(path).entity_mask_style
