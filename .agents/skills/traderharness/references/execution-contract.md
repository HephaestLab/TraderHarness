# Execution contract

## State machine

TraderHarness advances through `pre_market`, `open_1`, `open_2`, `close_1`, and `close_2`. The exact tool list returned by `get_current_phase` is authoritative for that revision. The engine remains paused until Codex submits an assistant turn through one of those tools.

The `phase_token` is a single-use lease bound to the run, Agent, frozen observation, and revision. Every accepted response consumes it. The next tool result returns a new phase token. A stale token is never repaired by guessing; re-read the phase.

## Tool arguments

For the standalone Skill, invoke **`runtime.py call call_agent_tool --input-file FILE`**. `get_portfolio`, `place_order`, and other Agent tool names are values of `tool_name` inside this operation; they are not top-level runtime operations. Put only the native fields from the current phase schema inside `arguments`. `get_current_phase.tool_contracts` is authoritative; current runs use v13 while older replay contracts retain their original schema. If the optional MCP plugin is already connected, its named wrappers provide an equivalent transport.

v13 separates query success from usable evidence. Inspect `get_business_segments.data_quality`: a named segment with an unknown ratio can support a qualitative claim, but empty names cannot establish direct business exposure. New unversioned web snapshots are available from the day after collection, not a guessed historical report deadline. In the local workbench, check business coverage for the selected start date before running a business-dependent strategy.

For data maintenance outside a running backtest, `python -m traderharness.data.business_collector --workers 2` collects validated snapshots and retains raw source records. It writes a separate versioned dataset and preserves old replay data. A partial collection retains previously collected securities. A collection with missing securities exits unsuccessfully and records the individual errors; it must not be presented as complete historical coverage.

Use `research_gaps` on phase/day completion to distinguish `waiting_market` from `data_unavailable`. A `needs_query` gap must be checked with the named available tool before advancing; actual unavailable results may be reused without repeated calls. Resolve requirements from the frozen strategy, not from a universal demand for quantified profit exposure. When the transport accepts one tool at a time, execute the independent research calls sequentially before completing the phase. Zero orders alone is not an error or proof of no opportunities; inspect the recorded requests, missing evidence, and rejection receipts.

Read every `list_conditional_orders` page using `next_offset` until it is null. v9 returns at most five orders per page and accepts an exact `order_id`; use `status=all` to find a triggered or cancelled order. The displayed current-state rows remain complete even if long rationale or history is compacted; full history belongs in retrospective review. A strict `price_lt` protective stop may equal the entry price, since equality does not trigger it; it may not exceed the entry price. Never move the frozen stop merely to get an order accepted.

With date masking enabled, v10 also replaces explicit fiscal years with year offsets (`Y-1年度`) and month-only prose with `[月份]` when its year is unknown. Relative dates remain calendar-day offsets; durations such as a 20-day average are preserved. Masking reduces identifiable clues but cannot guarantee that semantic news context is unrecognizable. Do not infer or look up hidden dates/entities from that context.

v11 additionally removes explicit day numbers before time-of-day prose and separates Chinese clock times from relative-day offsets (`D-1 23:13`, not an ambiguous concatenation). Old recordings retain their original date-text behavior; do not repair their displayed text after the fact and claim it was what the executor saw.

v12 discloses the day's commission and sell-side stamp-tax rates in the morning brief, using the engine's historical fee schedule without exposing the calendar date. Use that disclosure for estimates and the actual fill receipt for reconciliation. Earlier prompts may state a legacy fixed tax rate even when their recorded fills used the historical schedule; preserve and report that discrepancy when reviewing old runs.

Example shape:

```json
{
  "run_id": "run_...",
  "agent_id": "behavioral-cycle",
  "phase_token": "opaque-token",
  "request_id": "portfolio-D0-pre-1",
  "tool_name": "get_portfolio",
  "arguments": {},
  "decision_summary": "读取组合，核对现金、持仓和风险预算。"
}
```

Use a meaningful unique `request_id` for `place_order`, `manage_conditional_order`, `remember`, `complete_phase`, and `finish_day`. Identical retries are deduplicated; the same id with different content is an `idempotency_conflict`.

## Evidence and decisions

Use only masked codes and dates copied from current tool results. Keep summaries concise and auditable: state the observation, evidence id, frozen strategy rule, counter-evidence, invalidation, size basis, and exit plan. General strategy cards do not require a narrative/sector thesis. Do not write hidden chain-of-thought. Respect strict versus inclusive exits using the available protective comparator field; do not silently change the frozen rule.

Tool failures are data. When `retryable=true`, follow `correction`, use any required evidence tool, and retry in the current phase. When `retryable=false`, do not repeat the same action.

For current intraday quotes use the native `get_stock_price` tool. The sandbox method with the same name returns the previous completed daily bar; it is not the current price. `market.get_kline_5min(code)` contains only elapsed bars, with the newest visible bar last. Its masked datetime uses a neutral calendar for `.dt` calculations and is rendered as `D+0` at output. Daily `date` values are integer offsets relative to the current day. Missing/non-finite research values become `null`; do not treat them as zero or invent evidence. Do not add unrequested ranking or selection constraints to the frozen strategy.

## Phase completion

For full-market research, prefer vectorized pandas grouping/rolling calculations over thousands of per-stock Python/DataFrame loops. Every sandbox call has a 60-second ceiling. Keep missing-data checks and the frozen signal definition; do not reduce the universe silently to make a slow calculation finish.

Calling a read or trading tool does not end the phase. Use `complete_phase` when exposed. In the final close window, use `finish_day`. If a required correction is pending, resolve or explicitly abandon it through the completion contract before advancing.
