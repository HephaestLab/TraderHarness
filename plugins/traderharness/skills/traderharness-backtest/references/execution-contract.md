# Execution contract

## State machine

TraderHarness advances through `pre_market`, `open_1`, `open_2`, `close_1`, and `close_2`. The exact tool list returned by `get_current_phase` is authoritative for that revision. The engine remains paused until Codex submits an assistant turn through one of those tools.

The `phase_token` is a single-use lease bound to the run, Agent, frozen observation, and revision. Every accepted response consumes it. The next tool result returns a new phase token. A stale token is never repaired by guessing; re-read the phase.

## Tool arguments

Each named Agent tool accepts protocol fields plus an `arguments` object. Put only the native v5 fields inside `arguments`. The authoritative schema and copyable example are present in `get_current_phase.tool_contracts` and repeated in the MCP tool description.

Example shape:

```json
{
  "run_id": "run_...",
  "agent_id": "behavioral-cycle",
  "phase_token": "opaque-token",
  "request_id": "portfolio-D0-pre-1",
  "arguments": {},
  "decision_summary": "读取组合，核对现金、持仓和风险预算。"
}
```

Use a meaningful unique `request_id` for `place_order`, `manage_conditional_order`, `remember`, `complete_phase`, and `finish_day`. Identical retries are deduplicated; the same id with different content is an `idempotency_conflict`.

## Evidence and decisions

Use only masked codes and dates copied from current tool results. Keep summaries concise and auditable: state the observation, evidence id, market/sector thesis, counter-evidence, invalidation, size basis, and exit plan. Do not write hidden chain-of-thought.

Tool failures are data. When `retryable=true`, follow `correction`, use any required evidence tool, and retry in the current phase. When `retryable=false`, do not repeat the same action.

## Phase completion

Calling a read or trading tool does not end the phase. Use `complete_phase` when exposed. In the final close window, use `finish_day`. If a required correction is pending, resolve or explicitly abandon it through the completion contract before advancing.
