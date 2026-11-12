---
title: TraderHarness Codex Plugin Development Design
description: Design for using Codex as a TraderHarness decision agent through a Skill, a local MCP server, phase leases, checkpoints, and deterministic action replay.
lang: en
---

# TraderHarness Codex Plugin Development Design

!!! success "Implementation status (2026-09-04)"
    The repository now ships a source-first `$traderharness` Skill and `.codex/config.toml`, so local users do not need to install a plugin first; the plugin remains the cross-repository distribution package. The external-decision bridge, phase leases, idempotent writes, all 30 v5 tools, model-selectable subagents, Agent Card creation, result evidence packs, action logs, checkpoints, Replay Bundles, audit, hybrid workbench, and WebMCP page context are implemented. Environment recovery after an MCP process crash, Codex-driven paper trading, and a native permanent sidebar shell remain later extensions.

> Status: Implemented MVP  
> Baseline: TraderHarness 1.1.0  
> OpenAI platform capabilities verified: 2026-08-26

## Executive decision

TraderHarness ships with a **repository-level Skill as the default entry point and a bundled local MCP server as the execution boundary**. The plugin is an optional distribution package for other repositories. A Skill-only wrapper or shell-driven shortcut would not preserve the framework's tool schemas, masking, phase permissions, matching path, or audit trail.

The control flow is inverted:

```text
Current:      TraderHarness -> model API -> tool calls -> TradingBus
Codex mode:   Codex execution subagent -> MCP tools -> TraderHarness -> TradingBus
```

TraderHarness therefore needs no separate model API key in Codex mode. The reasoning still consumes the user's Codex entitlement, quota, or billing, and subagent workflows generally use more tokens than a comparable single-agent run.

The first release is local-only and historical-backtest-only, fully functional without custom UI, and compatible with the existing CLI, provider-backed agents, replay artifacts, and WebUI. The full Web workbench supports single- and multi-Agent result comparison, while the conversation UI stays intentionally compact. Codex-driven paper trading remains a later extension. Live brokerage execution is explicitly out of scope.

## Verified platform constraints

| Official capability | Design consequence |
|---|---|
| A plugin may contain Skills, an MCP server, or both, with optional UI. [Plugin architecture](https://developers.openai.com/plugins/concepts/plugins) | TraderHarness needs both workflow guidance and controlled stateful actions, so use Skill + MCP. |
| Skills define workflow, ordering, recovery, and expected output; MCP provides data, authorization, and actions. [Skills](https://developers.openai.com/plugins/concepts/skills) | Put orchestration in the Skill and enforce market/tool contracts in MCP. |
| MCP tools have names, descriptions, input schemas, and optional output schemas; results must remain useful without UI. [MCP server](https://developers.openai.com/plugins/concepts/mcp-server) | Generate MCP contracts from the existing v5 ToolRegistry and keep a headless path complete. |
| Plugins require `.codex-plugin/plugin.json`; bundled MCP and repo marketplaces are supported. [Package your plugin](https://developers.openai.com/plugins/build/plugins) | Use the plugin for cross-repository distribution; source users get the discoverable `.agents/skills/` workflow and project MCP configuration directly. |
| MCP Apps UI is optional and host capability-dependent; WebMCP lets a page register tools against its live page session; Codex Browser native Annotation can target an element or dragged area and save a comment. [Add UI to your MCP server](https://developers.openai.com/plugins/build/chatgpt-ui), [WebMCP](https://learn.chatgpt.com/docs/webmcp), [Browser](https://learn.chatgpt.com/docs/browser) | Keep the complete text path, use MCP Apps for a compact control card, make native Annotation the only visible selection/comment UI, and let the full WebUI provide only an invisible bounded semantic layer. |
| Codex can spawn subagents after a direct request or applicable Skill/project instruction, while the host owns orchestration and permissions. [Subagents](https://learn.chatgpt.com/docs/agent-configuration/subagents) | The Skill may request a dedicated execution subagent; the MCP server cannot spawn Codex as a normal Python API. |

Important boundaries:

- A plugin is not a model runtime. Codex owns model selection, context, thread creation, and usage accounting.
- “Clean context” means a separate execution thread with a minimal handoff. The plugin cannot prove zero hidden-context inheritance across every Codex surface.
- Audit covers observations, visible summaries, tool calls/results, sandbox code, orders, memory, checkpoints, and environment state—not hidden chain-of-thought.
- Custom UI must never be required for completion.

## Current architecture and the missing seam

TraderHarness already has most of the required contracts:

- `BacktestEngine` preloads data and executes independent agents sequentially within each trading day.
- `TradingBus` provides point-in-time views and is the only matching/order path.
- `ToolAgent` builds ToolContext, permissions, masking, memory, and trajectory state.
- `AgentLoop` owns pre-market, `open_1`, `open_2`, `close_1`, and `close_2`, including correction and explicit completion.
- `ToolRegistry` publishes 30 v5 tools with strict schemas, examples, output contracts, masking, and actionable errors.
- `DailyMemory`, JSONL trajectories, replay bundles, background run management, WebSockets, result sidecars, Results, Live, and Paper views already exist.

The blocking seam is `AgentProtocol.on_day(bus, date)`: `ToolAgent.on_day()` constructs the context and `AgentLoop` directly calls `LLMClient.chat()`. Codex is not an OpenAI-compatible endpoint that can simply replace `LLMClient`.

The required addition is an **external decision session**. The engine publishes a frozen phase observation and waits. Codex uses MCP tools within that phase and explicitly completes it before the market clock advances.

Do not:

- let Codex read parquet files or mutate portfolio files directly;
- drive trades through shell output or a second CLI protocol;
- duplicate the 30 tool schemas in MCP;
- create a fresh subagent every day;
- run an unbounded multi-month episode in one ever-growing Codex thread.

## Target architecture

```mermaid
flowchart LR
    U[User] --> P[Codex parent task / Skill]
    P -->|minimal run handoff| S[Codex execution subagent]
    S <-->|MCP tools| M[Local TraderHarness MCP server]
    M --> SM[CodexSessionManager]
    SM --> EA[ExternalToolAgent]
    EA --> PR[MarketPhaseRuntime]
    PR --> R[ToolRegistry v5]
    R --> B[TradingBus]
    B --> E[BacktestEngine / Portfolio / in-memory data]
    SM --> A[(Checkpoints / action log / result)]
    A --> W[In-process full WebUI / Results]
    M -.UI resource + bounded state.-> C[Compact MCP Apps control card]
    W <-->|WebMCP visible semantic context| P
```

### Component responsibilities

**Skill**

- Interpret backtest, resume, audit, and result-analysis goals.
- Preflight versions and dataset coverage.
- Freeze the requested Agent Card and run configuration.
- Ask Codex to create a dedicated execution subagent with a minimal handoff.
- Coordinate bounded thread rollover, final audit, and result delivery.
- Never hold portfolio state or trade for the executor.

**Local MCP server**

- Default to a bundled stdio server for the local MVP.
- Expose session controls and v5-generated agent tools.
- Validate run, agent, phase lease, schema, permission, and idempotency.
- Return structured data, concise model-readable text, and optional UI resources.
- Never access Codex login credentials or invoke a model.

**CodexSessionManager**

- Own active engine tasks, per-agent queues, phase leases, idempotency records, checkpoints, and terminal state.
- Permit only one active writer lease per agent.
- Persist timeout, cancellation, and crash outcomes in auditable form.

**ExternalToolAgent**

- Implement `AgentProtocol` without an `LLMClient`.
- Reuse the same context, allowlist, masking, memory, trajectory, and TradingBus path as ToolAgent.
- Publish each phase through `MarketPhaseRuntime` and wait for explicit MCP completion.

**MarketPhaseRuntime**

- Extract the environment-owned parts of AgentLoop: observations, progressive minute windows, conditional orders, phase tool availability, pending corrections, completion validation, and clock progression.
- Keep AgentLoop as the provider-backed consumer so old behavior and replay fingerprints remain supported.

## Package layout

```text
plugins/traderharness/
├── .codex-plugin/plugin.json
├── .mcp.json
├── skills/traderharness-backtest/
│   ├── SKILL.md
│   └── references/
│       ├── execution-contract.md
│       ├── recovery.md
│       └── result-handoff.md
└── assets/

.agents/plugins/marketplace.json
```

Start with one focused backtest Skill. Add separate paper or audit Skills only after real activation data shows a need. `.mcp.json` should run `python -m traderharness.codex.mcp_server`; MCP/UI dependencies belong in a new optional `traderharness[codex]` extra.

## External decision protocol

### Session state machine

```text
CREATED -> LOADING_DATA -> WAITING_AGENT
  -> PRE_MARKET -> OPEN_1 -> OPEN_2 -> CLOSE_1 -> CLOSE_2
  -> DAY_CHECKPOINT
       -> PRE_MARKET
       -> HANDOFF_REQUIRED
  -> FINALIZING -> COMPLETE

any non-terminal -> CANCELLING -> CANCELLED
unrecoverable error -> FAILED
```

Each phase has `OBSERVABLE -> ACTIVE -> CORRECTION_PENDING -> COMPLETED`. A retryable tool error blocks completion until it succeeds or its `error_code` is explicitly abandoned through the completion tool.

### Phase leases

`get_current_phase` returns an opaque `phase_token`, monotonic `revision`, observation digest, and allowed tools. Every agent tool includes `run_id`, `agent_id`, and `phase_token`. The server rejects stale, forged, cross-agent, phase-ineligible, or observation-obsolete writes with a stable recovery payload.

### Idempotent writes

`place_order`, conditional-order mutation, memory writes, and phase/day completion require `request_id`. The bridge records `(run_id, agent_id, phase_token, request_id)`:

- exact retries return the first result with `deduplicated=true`;
- the same ID with different arguments returns non-retryable `idempotency_conflict`;
- this protects transport retries without changing market rules.

### Control tools

- `inspect_runtime`
- `create_backtest`
- `get_run_state`
- `get_current_phase`
- `checkpoint_run`
- `resume_from_checkpoint`
- `cancel_run`
- `audit_run`
- `open_result`

The 30 market, research, portfolio, execution, memory, sandbox, and completion tools are generated from `ToolRegistry.get_contract_catalog(ctx=...)`, with session fields wrapped around the existing native arguments.

`get_current_phase` returns only the information needed now: masked observation, portfolio summary, compact memory, available tools and examples, pending corrections, remaining normal/correction turns, and the observation digest. Large market sets remain on-demand tool queries.

## Subagent, context, and checkpoint policy

The parent task coordinates but never trades. One execution subagent controls one TraderHarness Agent Card for a bounded sequence of days. The environment remains the only source of truth.

Default rollover is five trading days, or earlier when the host reports context pressure. This is an engineering default, not a trading rule. On rollover:

1. Finish the trading day.
2. Create a checkpoint.
3. Spawn a new execution thread with only the run contract, run/agent IDs, checkpoint ID/hash, and unresolved work.
4. Resume from the checkpoint and re-read authoritative state from MCP.

A checkpoint contains environment state, append-only memory, bounded recent decisions, pending corrections, and the action cursor. Normal handoff occurs only at `DAY_CHECKPOINT`. Mid-phase crash recovery reopens the same phase and relies on phase digests plus idempotent writes.

Portfolio, orders, clock, and fills never depend on model summaries. `DailyMemory` remains the deterministic cross-thread memory layer; MVP does not add remote embeddings.

## Replay and audit

Existing replay fingerprints provider-level LLM requests. Codex owns its prompts and model calls, so that fingerprint cannot be reproduced reliably. Add **External Action Replay v3** beside existing cassettes.

Each action record includes sequence, run/agent, phase, observation digest, tool, native arguments, result, request ID, visible decision summary, and `provider=codex_host`. Replay starts no model: it applies the same action sequence to the frozen environment and checks every observation digest, result, fill, and metric.

This proves “same visible state + same actions = same environment result”; it does not claim Codex will generate the same actions again.

Audit extensions must verify:

- monotonic phase/revision order;
- valid leases and idempotency for every write;
- all orders passed through TradingBus;
- no entity/date leakage in text, structured data, code, UI props, or logs;
- retryable errors did not silently cross a phase boundary;
- checkpoint hashes and action cursors are continuous;
- action log, replay manifest, and result artifact cross-reference hashes;
- no keys, login state, or unnecessary raw prompts were persisted.

## UI strategy

`render_traderharness_workspace` binds the `workbench-v2` MCP Apps resource to a bounded snapshot containing readiness, current run/phase, key metrics, and the primary full-workbench link. The conversation component receives no keys, full-market dumps, or unbounded trajectories and cannot bypass Codex to create an executor-less run.

`launch_full_workbench` starts the localhost FastAPI/React application inside the MCP process and injects the same `CodexSessionManager` as its run authority. Dashboard, Agents, Live, Results, Compare, Paper, and Settings therefore remain one complete application rather than a reduced UI copy.

The page registers four WebMCP tools for current context, currently visible structured objects, navigation, and auditable-item focus. Results identifies trades, securities, decisions, tool calls, and other evidence with bounded `data-codex-*` metadata. `list_traderharness_visible_context` returns stable identifiers, bounded evidence, visible text, and viewport rectangles. Users target any element or drag any area through Codex Browser's native Annotation mode and ask from its native floating comment composer; TraderHarness renders no selection dock and does not capture chart dragging.

The current public page API does not expose native Annotation events or coordinates directly to site JavaScript, so Codex correlates the annotated region with visible-object rectangles, labels, text, and identifiers. Full trajectories remain lazy API data. Without WebMCP, the fallback is native Annotation plus browser page inspection—not a second custom composer—and every workflow remains complete.

## Multi-agent and paper extension

For comparison runs, each Agent keeps an independent portfolio, context, memory, lease, and action log. Agents remain sequential within each trading day to preserve the existing determinism invariant:

```text
day D: agent A phases -> agent B phases -> agent C phases -> day-end valuation
```

Additional Codex threads may wait in `WAITING_TURN`; only the leased agent can act. True parallelism requires fully isolated engine sessions followed by comparison.

Paper trading later reuses the same external protocol with PaperTradingRunner's live/accelerated clock. New minute data increments revision; disconnects do not stop ingestion; missed windows cannot be backfilled after future data becomes visible.

## Security and privacy

Official guidance calls for least privilege, server-side validation, explicit handling of write actions, and audit logs. [Security & Privacy](https://developers.openai.com/plugins/guides/security-privacy)

- Local MCP defaults to stdio; WebUI remains localhost-only.
- Trading decisions are recognized only from MCP action logs, even if the subagent inherited shell/file permissions.
- The server validates schema, phase, masking, and risk; prompts are never the security boundary.
- Sandbox remains limited to masked in-memory data and cannot read the canonical dataset or start nested backtests.
- Simulated orders need no per-trade human confirmation; real brokerage integration is excluded.
- Never log Codex tokens, API keys, or login state; redact provider errors.
- A future hosted MCP requires a separate design for auth, licensing, retention/deletion, quotas, tenant isolation, and stable HTTPS streamable HTTP.

## Code change map

Add:

```text
traderharness/codex/
├── mcp_server.py
├── session_manager.py
├── external_agent.py
├── phase_runtime.py
├── tool_bridge.py
├── contracts.py
├── action_replay.py
└── ui/
```

Refactor, do not duplicate:

- `agents/tool_agent.py`: extract `ToolSessionFactory`.
- `agents/loop.py`: extract environment-owned `MarketPhaseRuntime` while preserving old replay serialization.
- `core/engine.py`: add cancellable external waits without changing preloading, ordering, or matching.
- `core/runner.py`: add `decision_backend`; Codex mode must not resolve LLM credentials.
- `trajectory/*` and `audit.py`: add action log, digests, action replay, and checkpoint checks.
- `server/app.py` and `webui/*`: add provenance, checkpoint, and replay views without creating a second session authority.
- `pyproject.toml`: add a `codex` optional dependency and server entry point.

`provider_api` remains the default. Existing cards, CLI commands, result documents, and v1-v5 replay artifacts remain readable and executable.

## Test and acceptance plan

Unit tests cover schema parity for all 30 tools, invalid/stale/cross-agent leases, write idempotency, correction blocking, masking in every egress, checkpoint hashes, state transitions, and absence of LLM-key resolution in Codex mode.

Integration tests use a scripted external controller for one-day, ten-day, rollover, interruption/recovery, two-agent sequential execution, market-rule enforcement, action replay, and tamper-detecting audit.

Plugin E2E must:

1. Install from the repo marketplace.
2. Trigger from a fresh Codex task using natural language.
3. Run a ten-day masked backtest without a TraderHarness model API key.
4. Show subagent activity, phases, corrections, and a result link.
5. Repeat through the headless/text path.
6. Open Results in a browser and verify equity, fills, code, trajectory, and checkpoints.
7. Confirm plugin removal does not affect the existing CLI/WebUI.

Live Codex E2E is a non-deterministic smoke/eval; deterministic protocol, engine, and replay tests remain the CI gate.

Zero-tolerance acceptance criteria are: no invariant violation, no order outside TradingBus, no phase or masking leak, no duplicate write, no replay result difference, no lost completed artifact, and a stable actionable error contract for every failure.

## Delivery phases

**P0 — protocol prototype:** freeze schemas, drive one masked day with a fake external controller, generate MCP tools from v5, and prove action replay.

**P1 — external session kernel:** extract shared context/phase runtime; implement ExternalToolAgent, leases, idempotency, checkpoints, and recovery; keep all legacy tests and replay fingerprints passing.

**P2 — Codex plugin MVP:** package one Skill and bundled MCP server, add the repo marketplace, run text-only Codex E2E, and show Codex provenance in Results.

**P3 — experience and paper:** the compact MCP Apps control card, in-process full WebUI, WebMCP context, host round-trip tests, browser E2E, and historical multi-Agent comparison are complete; PaperTradingRunner integration, paper waiting queues, and disconnect policy remain.

**P4 — optional public distribution:** gather activation/error data, complete public metadata and policies, and consider hosted MCP only after auth, licensing, and tenant isolation are solved.

## MVP definition of done

- Installable from the TraderHarness repo marketplace.
- One natural-language request starts a dedicated Codex execution subagent.
- No TraderHarness model API key is required.
- The behavioral-cycle Agent completes at least ten masked trading days.
- All five phases, allowlists, correction blocking, and explicit completion apply.
- A successor thread resumes correctly from a checkpoint.
- Results persist automatically and open directly in WebUI.
- Model-free action replay reproduces the result and `traderharness audit` passes.
- Existing CLI/API agents, replay, and WebUI have no regressions.

The governing decision is: **first turn TraderHarness into a pausable external-agent environment, then package the Codex plugin. The plugin must never become a second Harness.**
