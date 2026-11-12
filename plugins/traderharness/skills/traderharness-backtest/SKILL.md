---
name: traderharness-backtest
description: Run, continue, audit, or inspect a TraderHarness A-share backtest with Codex itself as the decision Agent, without requiring a separate LLM API key. Use when the user asks Codex to trade inside TraderHarness, evaluate an Agent Card, compare Agent Cards, resume a checkpoint, or open an auditable backtest result. Do not use for real-money brokerage execution or investment advice.
---

# TraderHarness Backtest

Keep TraderHarness—not the conversation—as the authority for market time, portfolio state, eligible tools, fills, and results. Never infer a price, position, tool result, phase token, or successful order from prose.

## Start safely

1. Call `inspect_runtime`. Stop and report the exact missing prerequisite if daily/intraday data or the requested Agent Card is unavailable.
2. Call `render_traderharness_workspace` to show the compact control card and start the full localhost WebUI in Codex Browser. The card is status/launch UI, not a second reduced implementation of TraderHarness.
3. Confirm that the request is a simulated historical backtest. Refuse to route real-money orders through this plugin.
4. Prefer `mask_dates=true` and `mask_entities=true` unless the user explicitly requests an unmasked research run.
5. Call `create_backtest` once. Pass `codex_model` and `codex_reasoning_effort` when the user selected them so the result records the execution configuration. Preserve the returned `run_id` and Agent ids, then render the control card again with that `run_id`. Use `launch_full_workbench` when the user asks for the complete Web App directly.

No model provider credential is needed. Do not ask for an LLM API key and do not read TraderHarness dataset files with shell or filesystem tools.

## Execute the environment

For each active Agent, repeat this loop until its run is terminal:

1. Call `get_current_phase` with the latest completed revision in `after_revision`.
2. Read the returned messages and `available_tools`. The final system message is the current phase contract.
3. Choose one useful next action. Call the MCP tool with the same name, passing:
   - the current `run_id`, `agent_id`, and `phase_token`;
   - only that tool's native fields inside `arguments`;
   - a fresh stable `request_id` for a write or phase-ending action;
   - a short `decision_summary` containing visible evidence, risk, invalidation, sizing basis, and exit plan when trading.
4. Treat `tool_result` as authoritative. Use the returned `next_phase.phase_token` on the next call.
5. If `retryable=true`, follow `correction` in the same phase. Do not complete the phase while a retryable correction remains unresolved.
6. End `pre_market`, `open_1`, `open_2`, and `close_1` with `complete_phase` when it is available. End `close_2` with `finish_day`.

Never call a tool absent from `available_tools`. Never reuse an old `phase_token`. Do not silently change the semantic thesis during a schema-only correction.

Read [references/execution-contract.md](references/execution-contract.md) before executing the first market phase. Read [references/recovery.md](references/recovery.md) only when a protocol error, interruption, or context handoff occurs.

## Use clean execution context

When the host supports sub-Agents, keep the main task as coordinator and delegate trading execution to a clean sub-Agent. Use the exact model and reasoning effort requested by the user; otherwise let the worker inherit the parent task's settings. Give it only the Agent Card identity, `run_id`, current checkpoint identity/hash, and this execution contract. Let one execution sub-Agent handle at most five trading days before a checkpoint handoff. Multiple TraderHarness Agents may be prepared concurrently, but obey the environment's sequential same-day lease; only the Agent with a current phase may act.

If the host rejects the requested model or reasoning effort, report the constraint instead of silently substituting. Persisted Codex model fields are orchestration-declared provenance, not an independent host attestation.

If sub-Agents are unavailable, follow the same five-day checkpoint boundary in the current task and rely on `get_current_phase` to reconstruct authoritative state.

## Checkpoint and recover

Checkpoint only after `finish_day` unless recovering from an interruption. Call `checkpoint_run`, preserve its id and SHA-256, and make a successor call `resume_from_checkpoint`. After resume, discard every cached token and call `get_current_phase` again.

## Deliver an audited result

At terminal status:

1. Call `audit_run` with `verify_replay=true`. Do not describe the run as audited or replay-verified if `passed=false`.
2. Call `render_traderharness_workspace` with the completed `result_file`. The conversation UI remains a compact control card and its primary action opens the complete Results experience in Codex Browser.
3. Call `open_result` and give the user its Results link. In the full WebUI, tell the user to use Codex Browser's native Annotation mode to click any element or drag over any area and write the question in Codex's native floating comment composer. Call `lookup_traderharness_context`, then `list_traderharness_visible_context` to correlate the annotation with exact visible trades, securities, decisions, tool calls, events, or results by label, identifiers, evidence, and viewport rectangle. Never ask the user to use a TraderHarness-owned selection dock.
4. Report the Agent Card(s), date range, masking mode, status, trades, major metrics, action-log hash, replay-manifest hash, and every audit finding.
5. Distinguish visible decision summaries from hidden model reasoning. Never claim that hidden chain-of-thought was captured.

Use [references/result-handoff.md](references/result-handoff.md) for the final checklist.

## Boundaries

- All market research and trading decisions must pass through plugin tools; do not inspect canonical data with shell, Python files, or ad-hoc HTTP calls.
- `execute_code` is a TraderHarness sandbox tool, not permission to read the host filesystem or start nested backtests.
- This plugin is for research simulation, not personalized investment advice or real brokerage execution.
- A generated replay bundle proves that identical visible requests and accepted actions can be replayed by TraderHarness; it does not prove Codex will generate the same decision again.
