"""Build bounded, evidence-linked review packs for Codex result analysis."""

from __future__ import annotations

import copy
import json
from typing import Any

from traderharness.core.checkpoint import state_digest
from traderharness.result_analysis import build_result_analysis

REVIEW_SCHEMA_VERSION = 1


def _number(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _card_snapshot(document: dict[str, Any], agent_id: str) -> tuple[dict[str, Any] | None, str]:
    snapshots = (document.get("config") or {}).get("agent_cards") or {}
    if isinstance(snapshots, dict) and isinstance(snapshots.get(agent_id), dict):
        return copy.deepcopy(snapshots[agent_id]), "result.config.agent_cards"
    return None, "missing"


def _equity_attribution(
    daily: list[dict[str, Any]],
    *,
    initial_cash: float,
    limit: int = 5,
) -> dict[str, Any]:
    if not daily:
        return {"max_drawdown": None, "best_days": [], "worst_days": []}

    moves: list[dict[str, Any]] = []
    previous = initial_cash or _number(daily[0].get("equity"))
    for row in daily:
        equity = _number(row.get("equity"))
        pnl = equity - previous
        return_pct = pnl / previous * 100 if previous else 0.0
        moves.append(
            {
                "date": str(row.get("date") or ""),
                "equity": round(equity, 2),
                "pnl": round(pnl, 2),
                "return_pct": round(return_pct, 2),
            }
        )
        previous = equity

    peak_equity = initial_cash or _number(daily[0].get("equity"))
    peak_index = -1 if initial_cash else 0
    worst_drawdown = 0.0
    worst_peak_index = peak_index
    worst_peak_equity = peak_equity
    trough_index = 0
    for index, row in enumerate(daily):
        equity = _number(row.get("equity"))
        if equity > peak_equity:
            peak_equity = equity
            peak_index = index
        drawdown = (equity / peak_equity - 1) * 100 if peak_equity else 0.0
        if drawdown < worst_drawdown:
            worst_drawdown = drawdown
            worst_peak_index = peak_index
            worst_peak_equity = peak_equity
            trough_index = index

    if worst_drawdown == 0:
        return {
            "max_drawdown": None,
            "best_days": sorted(moves, key=lambda row: (-row["pnl"], row["date"]))[:limit],
            "worst_days": sorted(moves, key=lambda row: (row["pnl"], row["date"]))[:limit],
        }

    recovery_index = next(
        (
            index
            for index in range(trough_index + 1, len(daily))
            if _number(daily[index].get("equity")) >= worst_peak_equity
        ),
        None,
    )
    peak_date = "initial"
    peak_value = initial_cash
    if worst_peak_index >= 0:
        peak_date = str(daily[worst_peak_index].get("date") or "")
        peak_value = _number(daily[worst_peak_index].get("equity"))
    trough = daily[trough_index]
    max_drawdown = {
        "peak_date": peak_date,
        "trough_date": str(trough.get("date") or ""),
        "recovery_date": (str(daily[recovery_index].get("date") or "") if recovery_index is not None else None),
        "peak_equity": round(peak_value, 2),
        "trough_equity": round(_number(trough.get("equity")), 2),
        "drawdown_pct": round(worst_drawdown, 2),
    }
    return {
        "max_drawdown": max_drawdown,
        "best_days": sorted(moves, key=lambda row: (-row["pnl"], row["date"]))[:limit],
        "worst_days": sorted(moves, key=lambda row: (row["pnl"], row["date"]))[:limit],
    }


def _hydrate_trade_reviews(agent: dict[str, Any]) -> list[dict[str, Any]]:
    decisions = agent.get("decisions") or []
    tools = agent.get("tools") or []
    hydrated = []
    for value in agent.get("trade_reviews") or []:
        review = copy.deepcopy(value)
        review["decisions"] = [
            copy.deepcopy(decisions[index])
            for index in review.get("decision_indices") or []
            if isinstance(index, int) and 0 <= index < len(decisions)
        ]
        order_index = review.get("order_tool_index")
        review["order_tool"] = (
            copy.deepcopy(tools[order_index])
            if isinstance(order_index, int) and 0 <= order_index < len(tools)
            else None
        )
        origin_index = review.get("origin_tool_index")
        review["origin_tool"] = (
            copy.deepcopy(tools[origin_index])
            if isinstance(origin_index, int) and 0 <= origin_index < len(tools)
            else None
        )
        hydrated.append(review)
    return hydrated


def build_review_pack(
    document: dict[str, Any],
    *,
    source_file: str = "",
    agent_id: str | None = None,
) -> dict[str, Any]:
    """Return a bounded pack for strategy compliance and performance attribution."""
    analysis = build_result_analysis(document)
    selected = analysis.get("agents") or {}
    if agent_id is not None:
        if agent_id not in selected:
            raise ValueError(f"Agent '{agent_id}' is not present in the result")
        selected = {agent_id: selected[agent_id]}
    initial_cash = _number((document.get("config") or {}).get("initial_cash"))

    agents: dict[str, Any] = {}
    namespace = (document.get("codex") or {}).get("run_id") or state_digest(document.get("config") or {})[:16]
    for current_id, agent in selected.items():
        card, card_source = _card_snapshot(document, current_id)
        trades = _hydrate_trade_reviews(agent)
        evidence = {}
        observation_messages = {}
        observations = []
        missing_message_exchanges = 0
        raw_agent = (document.get("agent_data") or {}).get(current_id) or {}
        raw_call_ids = {}
        for step in (raw_agent.get("trajectory") or {}).get("steps") or []:
            if step.get("type") == "tool_call":
                payload = step.get("data") or {}
                raw_call_ids[(step.get("date"), step.get("step"), payload.get("name"))] = payload.get("id")
            if step.get("type") != "llm_exchange":
                continue
            payload = step.get("data") or {}
            messages = payload.get("messages")
            if not isinstance(messages, list) or not messages:
                missing_message_exchanges += 1
                continue
            message_ids = []
            for message in messages:
                identifier = "message-" + state_digest([namespace, current_id, message])[:24]
                observation_messages.setdefault(identifier, copy.deepcopy(message))
                evidence.setdefault(identifier, {
                    "kind": "observed_message", "message_id": identifier,
                    "visibility": "recorded_result_request_message",
                })
                message_ids.append(identifier)
            observations.append({
                "date": step.get("date"), "step": step.get("step"),
                "phase": payload.get("phase"), "sub_window": payload.get("sub_window"),
                "message_ids": message_ids,
            })
        delivered_tool_text = {}
        for key, message in observation_messages.items():
            if (isinstance(message, dict) and message.get("role") == "tool"
                    and isinstance(message.get("tool_call_id"), str) and isinstance(message.get("content"), str)):
                delivered_tool_text.setdefault((message["tool_call_id"], message["content"]), []).append(key)
        for kind, items in (("tool", agent.get("tools") or []), ("decision", agent.get("decisions") or [])):
            for index, item in enumerate(items):
                identifier = f"{kind}-" + state_digest([namespace, current_id, index, item])[:24]
                visible = copy.deepcopy(item)
                if kind == "tool" and "displayed_content" in item:
                    visible["result"] = json.loads(item["displayed_content"])
                    call_id = raw_call_ids.get((item.get("date"), item.get("step"), item.get("name")))
                    observed = delivered_tool_text.get((call_id, item["displayed_content"]), [])
                    visible["observed_message_ids"] = observed
                    visible["visibility"] = (
                        "exact_displayed_content" if observed else "prepared_content_delivery_not_evidenced"
                    )
                elif kind == "tool":
                    visible["visibility"] = "legacy_full_payload_may_exceed_displayed_text"
                evidence[identifier] = {"kind": kind, "index": index, "data": visible}
                observed_id = (
                    (item.get("result") or {}).get("evidence_id") if isinstance(item.get("result"), dict) else None
                )
                if observed_id:
                    evidence[observed_id] = {"kind": "observed_tool", "index": index, "data": copy.deepcopy(visible)}
        for index, trade in enumerate(trades):
            trade["audit_id"] = "trade-" + state_digest([namespace, current_id, index, trade["trade"]])[:24]
            trade["linked_evidence_ids"] = [
                key
                for key, item in evidence.items()
                if (
                    item["kind"] in {"tool", "observed_tool"}
                    and item["index"] in {trade.get("order_tool_index"), trade.get("origin_tool_index")}
                )
                or (item["kind"] == "decision" and item["index"] in trade.get("decision_indices", []))
            ]
        agents[current_id] = {
            "agent_card": card,
            "agent_card_source": card_source,
            "metrics": copy.deepcopy(agent.get("metrics") or {}),
            "behavior": copy.deepcopy(agent.get("behavior") or {}),
            "vs_benchmark": copy.deepcopy(agent.get("vs_benchmark")),
            "reasoning_coverage": copy.deepcopy(agent.get("reasoning_coverage") or {}),
            "tool_usage": copy.deepcopy(agent.get("tool_usage") or []),
            "equity_attribution": _equity_attribution(
                agent.get("daily") or [],
                initial_cash=initial_cash,
            ),
            "security_attribution": copy.deepcopy(agent.get("security_performance") or []),
            "trade_reviews": trades,
            "evidence_index": evidence,
            "observations": observations,
            "observation_messages": observation_messages,
            "observation_coverage": {
                "recorded_exchanges": len(observations),
                "unique_messages": len(observation_messages),
                "missing_message_exchanges": missing_message_exchanges,
            },
            "review_coverage": {
                "total_trades": len(trades),
                "included_trades": len(trades),
                "omitted_trades": 0,
                "classification": "awaiting_review",
            },
            "conditional_orders": copy.deepcopy(agent.get("conditional_orders") or []),
            "conditional_order_events": copy.deepcopy(agent.get("conditional_order_events") or []),
        }

    return {
        "schema_version": REVIEW_SCHEMA_VERSION,
        "source": {"result_file": source_file},
        "run": {
            "status": analysis.get("status"),
            "start_date": analysis.get("start_date"),
            "end_date": analysis.get("end_date"),
            "trading_days": analysis.get("trading_days"),
            "config": copy.deepcopy(analysis.get("config") or {}),
            "codex": copy.deepcopy(analysis.get("codex")),
            "benchmark": copy.deepcopy(analysis.get("benchmark") or {}),
            "comparison": copy.deepcopy(analysis.get("comparison")),
        },
        "evidence_boundaries": {
            "strategy_compliance": "recorded_messages_decisions_and_tool_calls_only",
            "phase_observations": "result_recorded_request_messages_only_no_reconstructed_missing_context",
            "hidden_reasoning": "not_available",
            "codex_execution_config": "declared_by_orchestrator_not_independently_attested",
            "security_pnl": "realized_only",
            "open_positions": "reported_without_invented_terminal_prices",
            "market_bars": "agent_visible_trajectory_bars_only",
        },
        "agents": agents,
    }
