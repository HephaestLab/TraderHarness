"""LLMClient-compatible adapter that delegates decisions to the Codex host."""

from __future__ import annotations

import asyncio
from copy import deepcopy
from typing import Any

from traderharness.codex.gateway import DecisionGateway, ExternalProtocolError
from traderharness.trajectory.replay import request_fingerprint


class ExternalDecisionClient:
    """Publish AgentLoop requests and wait for externally supplied responses."""

    model = "codex-host"
    _api_key = None
    _base_url = None
    _player = None

    def __init__(
        self,
        *,
        agent_id: str,
        gateway: DecisionGateway,
        replay_recorder: Any | None = None,
        recovery_decisions: list[dict[str, Any]] | None = None,
    ) -> None:
        self.agent_id = agent_id
        self.gateway = gateway
        self._recorder = replay_recorder
        self._phase: dict[str, Any] = {"date": "", "phase": "unknown", "sub_window": None}
        self._total_tokens = 0
        self._recovery = deepcopy(recovery_decisions or [])
        self._recovery_index = 0
        self._response_is_sanitized = False
        self._response_discarded = False
        self._deadline_at = None
        self.web_snapshot: dict[str, Any] | None = None
        self._web_context = None

    def mark_response_discarded(self) -> None:
        self._response_discarded = True

    @property
    def recovery_remaining(self) -> int:
        return len(self._recovery) - self._recovery_index

    @property
    def total_tokens_used(self) -> int:
        return self._total_tokens

    def prepare_turn(self, ctx: Any) -> None:
        """Capture phase metadata immediately before AgentLoop asks for a decision."""
        self._response_discarded = False
        self._web_context = ctx
        self._phase = {
            "date": (
                ctx.date_masker.mask_date(ctx.current_date)
                if getattr(ctx, "tool_contract_version", None) in {"v6", "v7", "v8", "v9", "v10", "v11", "v12", "v13"}
                and getattr(ctx, "date_masker", None)
                else str(ctx.current_date)
            ),
            "phase": str(ctx.current_phase),
            "sub_window": getattr(ctx, "_current_sub_window", None),
        }
        deadline = getattr(ctx, "decision_deadline", None)
        self._deadline_at = deadline() if deadline is not None else None

    async def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> dict[str, Any]:
        del temperature, max_tokens
        self._response_is_sanitized = False
        ctx = self._web_context
        if ctx is not None and getattr(ctx, 'portfolio', None) is not None:
            # An observer of the same in-memory, phase-safe account view. It
            # never submits an action, consumes a decision, or changes messages.
            from traderharness.core.live_feed import LiveFeed
            from traderharness.tools.portfolio import handle_get_portfolio
            try:
                account = await handle_get_portfolio({}, ctx)
                bus = getattr(ctx, '_bus', None)
                trades = getattr(bus, 'trade_history', [])
                account.update(source='visible_window', date=self._phase['date'],
                               phase=self._phase['phase'], sub_window=self._phase['sub_window'],
                               trades=trades[-200:], trade_count=len(trades),
                               orders=list(getattr(bus, '_conditional_orders', {}).values())[-64:])
                account = LiveFeed._json_value(account)
                if getattr(ctx, 'entity_masker', None) is not None:
                    account = ctx.entity_masker.mask_obj(account)
                    account = ctx.entity_masker.sanitize_agent_obj(account)
                if getattr(ctx, 'date_masker', None) is not None:
                    account = ctx.date_masker.mask_obj(account)
                self.web_snapshot = account
            except (ValueError, TypeError, KeyError, AttributeError, ArithmeticError):
                self.web_snapshot = {'error': '当前账户视图暂不可用，已结算记录仍可查看。'}
        if self.recovery_remaining:
            entry = self._recovery[self._recovery_index]
            if entry["observation_digest"] != "sha256:" + request_fingerprint(messages, tools) or any(
                entry.get(key) != self._phase.get(key) for key in ("date", "phase", "sub_window")
            ):
                raise ExternalProtocolError(
                    "recovery_mismatch", "Recovered decision does not match the current visible state", retryable=False
                )
            self._recovery_index += 1
            self._response_is_sanitized = True
            return deepcopy(entry["output"])
        return await asyncio.to_thread(
            self.gateway.exchange,
            agent_id=self.agent_id,
            messages=messages,
            tools=tools,
            phase=self._phase,
            **({"deadline_at": self._deadline_at} if self._deadline_at is not None else {}),
        )

    def record_replay_call(
        self,
        *,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        output: dict[str, Any],
    ) -> None:
        """Record the post-mask response in both v2 replay and v3 action audit."""
        if self._recorder is not None and not self._response_discarded:
            self._recorder.record_llm_call(messages=messages, tools=tools, output=output)
        if self._response_is_sanitized:
            return
        self.gateway.record_sanitized_exchange(
            agent_id=self.agent_id,
            messages=messages,
            tools=tools,
            output=output,
            discarded=self._response_discarded,
        )

    async def aclose(self) -> None:
        return None
