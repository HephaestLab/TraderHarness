"""Strategy-neutral, point-in-time references to data actually shown to an agent."""

from __future__ import annotations

import copy
import hashlib
import json
import math
from decimal import Decimal
from typing import Any

GENERAL_DECISION_PROMPT = """
## General strategy decision evidence
Use the frozen strategy_spec, without inventing theme, leadership, or fundamental requirements.
Every manual buy, addition, and sell requires a decision_card with decision="trade", rule_ids,
evidence_ids, thesis, why_now, sizing_rationale, invalidation, counter_evidence, and abstention_case.
rule_ids must be paths from strategy_spec (for example entry or exit.stop). Copy evidence_id
from successful research/portfolio tool results in the current day; never invent references.
Evidence references prove that data was available, not that your interpretation is correct.
An abstain verdict cannot place an order. Explain missing evidence and remain in cash when needed.
For a new position, keep structured holding-plan fields at the order's top level. In general
mode confirmation_level is a recorded entry reference, not a universal breakout trigger:
evaluate the strategy's actual entry rule yourself. The protective stop and risk limits remain enforced.
"""

_TEXT_FIELDS = (
    "thesis",
    "why_now",
    "sizing_rationale",
    "invalidation",
    "counter_evidence",
    "abstention_case",
)


def general_decision_schema() -> dict:
    properties = {
        "decision": {"type": "string", "enum": ["trade", "abstain"]},
        **{name: {"type": "string", "minLength": 1, "maxLength": 1500} for name in _TEXT_FIELDS},
        **{
            name: {
                "type": "array",
                "minItems": 1,
                "maxItems": 12,
                "items": {"type": "string", "minLength": 1, "maxLength": 200},
            }
            for name in ("rule_ids", "evidence_ids")
        },
    }
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
        "description": "Cite frozen strategy rule paths and observed tool evidence IDs; no theme requirement.",
    }


def strategy_rule_ids(spec: dict) -> frozenset[str]:
    paths: set[str] = set()

    def visit(value, prefix=""):
        items = value.items() if isinstance(value, dict) else enumerate(value) if isinstance(value, list) else ()
        for key, child in items:
            path = f"{prefix}.{key}" if prefix else str(key)
            paths.add(path)
            visit(child, path)

    visit(spec)
    return frozenset(paths)


def attach_evidence(name: str, arguments: dict, result: dict, ctx: Any) -> dict:
    """Only opt-in general cards change their tool surface; legacy replay stays exact."""
    if (
        getattr(ctx, "decision_card_profile", "narrative") != "general"
        or not getattr(ctx, "require_decision_card", False)
        or result.get("error")
        or result.get("success") is False
    ):
        return result
    # Explicit read-only catalog membership prevents a future mutation tool from
    # accidentally becoming research evidence. Sandbox outputs have already been masked.
    from traderharness.tools.catalog import TOOL_CATALOG

    research = {
        item["name"]
        for item in TOOL_CATALOG
        if item["category"] in {"market", "fundamental", "information", "portfolio", "quant"}
    }
    research.update({"execute_code", "get_watchlist", "list_conditional_orders"})
    if name not in research:
        return result
    if getattr(ctx, "tool_contract_version", None) in {"v8", "v9", "v10", "v11", "v12", "v13"}:
        normalized = False

        def finite(value):
            nonlocal normalized
            if hasattr(value, "item") and not isinstance(value, (bytes, str, memoryview)):
                try:
                    value = value.item()
                except (TypeError, ValueError):
                    pass
            if (isinstance(value, float) and not math.isfinite(value)) or (
                isinstance(value, Decimal) and not value.is_finite()
            ):
                normalized = True
                return None
            if isinstance(value, dict):
                return {key: finite(item) for key, item in value.items()}
            if isinstance(value, (list, tuple)):
                return [finite(item) for item in value]
            return value

        result = finite(result)
        if normalized:
            result["non_finite_values_as_null"] = True
    output = json.dumps(result, ensure_ascii=False, sort_keys=True, default=str, allow_nan=False)
    visible_args = json.dumps(arguments, ensure_ascii=False, sort_keys=True, default=str, allow_nan=False)
    observed = {
        "day_index": ctx.day_index,
        "phase": ctx.current_phase,
        "sub_window": getattr(ctx, "_current_sub_window", None),
        "tool": name,
        "arguments": visible_args,
        "output_sha256": hashlib.sha256(output.encode()).hexdigest(),
    }
    digest = hashlib.sha256(json.dumps(observed, sort_keys=True).encode()).hexdigest()
    # Letter-only identifiers cannot be mistaken for six-digit stock codes by masks.
    evidence_id = "ev-" + digest[:32].translate(str.maketrans("0123456789", "ghijklmnop"))
    observed.update(
        {
            "evidence_id": evidence_id,
            "arguments": visible_args[:1000],
            "preview": output[:2000],
            "preview_truncated": len(output) > 2000,
            "arguments_truncated": len(visible_args) > 1000,
        }
    )
    ctx.tool_call_cache.setdefault("_decision_evidence", {})[evidence_id] = observed
    return {"evidence_id": evidence_id, **result}


def validate_general_decision(value: Any, ctx: Any) -> tuple[dict | None, list[dict]]:
    from traderharness.tools.contracts import validate_instance

    def error(message, code, **details):
        return {
            "success": False,
            "error": message,
            "error_code": code,
            "retryable": True,
            "correction": {
                "instruction": (
                    "Use only observed evidence and frozen strategy rules; do not alter the verdict to obtain a fill."
                ),
                **details,
            },
        }, []

    issues = validate_instance(value, general_decision_schema())
    if issues:
        return error("General decision card is incomplete or invalid", "decision_card_invalid", issues=issues)
    if value["decision"] != "trade":
        return {
            "success": False,
            "error": "An abstain decision cannot place an order",
            "error_code": "decision_card_semantic_rejection",
            "retryable": False,
        }, []
    available = ctx.tool_call_cache.get("_decision_evidence", {})
    unknown = sorted(set(value["evidence_ids"]) - set(available))
    if unknown:
        return error(
            "Decision cites evidence not returned by tools in this day",
            "decision_card_unseen_evidence",
            invalid_evidence_ids=unknown,
            available_evidence_ids=list(available)[-60:],
        )
    rules = getattr(ctx, "strategy_rule_ids", frozenset())
    unknown_rules = sorted(set(value["rule_ids"]) - rules)
    if unknown_rules:
        return error(
            "Decision cites rules absent from the frozen strategy",
            "decision_card_unknown_rule",
            invalid_rule_ids=unknown_rules,
            available_rule_ids=sorted(rules),
        )
    return None, [copy.deepcopy(available[key]) for key in dict.fromkeys(value["evidence_ids"])]
