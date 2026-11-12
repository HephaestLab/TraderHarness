---
title: TraderHarness Codex Skill — design, backtest, and improve trading Agents
description: Use the repository Skill to create trading Agents, run model-selectable auditable backtests, and analyze strategy compliance, return, drawdown, and optimization space.
lang: en
---

# TraderHarness Codex Skill

Start by [viewing a recorded result](masking-ab-showcase.md) if you only want to explore. It needs no installation or dataset. Designing an Agent Card also does not require market data.

The Codex workflow currently requires a source checkout; public PyPI 1.1.0 does not include it. Create a Python 3.10–3.12 virtual environment in the repository, install `.[codex,data,ui]` with that environment's Python, then run `python scripts/codex_doctor.py` (or add `--json`). On Windows use `.venv\Scripts\python.exe`; on macOS/Linux use `.venv/bin/python`.

The diagnostic checks local dependencies and Skill links, not the Codex connection or historical coverage. Open and trust the repository in Codex, start a new task, and verify `inspect_runtime` is callable. See the [official configuration guide](https://learn.chatgpt.com/docs/config-file/config-basic).

Before a backtest, download the full dataset if missing and run `traderharness data doctor --start 2022-03-14 --end 2022-03-14`. The first download takes time. Codex decisions use your account allowance even though no separate model-provider API key is required.

For your first run, ask Codex to use `$traderharness` with `trend-breakout` for 2022-03-14, both masks enabled, and the current model. Ask it to verify replay, open the result, and explain each trade. Extend the interval after completing this first experiment.

The repository-level `$traderharness` Skill uses the active Codex session as the trading Agent's decision backend, so users do not need a separate model API key. It can turn a strategy discussion into a validated Agent Card, delegate the main backtest loop to a Codex subagent running the selected model, and then analyze strategy compliance, return, drawdown, and optimization space from traceable evidence. Codex performs research and chooses the next action; TraderHarness remains authoritative for historical time, point-in-time observations, tool permissions, portfolios, matching, masking, and artifacts.

## Install

From the TraderHarness repository root:

```bash
python -m pip install -e ".[codex,data,ui]"
traderharness data download --full
```

Open the repository in Codex and start a new task. Codex discovers `.agents/skills/traderharness/`, while `.codex/config.toml` starts the local TraderHarness tools automatically; no plugin installation is required. The launcher prefers the repository `.venv` and otherwise uses the active Python environment. Start a new task after changing dependencies or the Codex project configuration.

The package in `plugins/traderharness/` remains available for cross-repository distribution. It uses the same backend and execution contract rather than maintaining a second implementation.

## Use

Ask Codex, for example:

> Use `$traderharness` to turn my volume-breakout idea with a structural stop into a testable trading Agent and install its Agent Card.

> Use `$traderharness` to run the Agent from 2024-03-04 through 2024-03-08 with date and entity masking. Give the execution subagent model `gpt-5.6-terra` with `high` reasoning, use no external model API, and verify the no-model replay.

> Use `$traderharness` to review this result deeply: verify every order against the Agent Card, explain return and maximum-drawdown drivers, then propose prioritized out-of-sample optimization experiments.

The Skill performs only the stages needed: runtime checks, strategy formalization, Agent Card creation, workbench startup, session creation, subagent execution, checkpoints, audit, and result delivery. For long ranges, it hands execution to a clean context every five trading days while TraderHarness retains authoritative state. If no model is selected, the execution subagent inherits the current Codex task's model and reasoning effort.

Codex can stage a new card in `.codex-work/agent-cards/` and then validate and install it:

```bash
traderharness agent create .codex-work/agent-cards/my-agent.json
```

A saved result can be converted into a bounded evidence pack for independent strategy-compliance and performance-attribution reviewers:

```bash
traderharness review result.json --output .codex-work/reviews/result.review.json
```

New result artifacts snapshot the exact Agent Card and the orchestrator-declared Codex model/reasoning settings. Those model fields support experiment tracking; TraderHarness does not independently attest them from the Codex host. Reviews cite visible decision summaries, tool calls, fills, and equity paths; they do not claim access to hidden chain-of-thought or use post-decision bars as evidence available at the time.

## Guarantees

- Every frozen decision turn has a single-use `phase_token`; stale observations cannot submit actions.
- All 30 Agent tools inherit their native v5 input schema, documentation, example, and repair contract.
- Write actions are idempotent through `request_id`.
- Native `AgentLoop` and `ToolRegistry` execute every action, and orders still enter only through `TradingBus.place_order()`.
- `actions.jsonl` captures the external action chain; a Replay Bundle captures masked request/response fingerprints.
- `audit_run(verify_replay=true)` performs a no-Codex, no-model-network replay and compares fills, equity, metrics, and behavior.

## Codex workbench

The current release uses a compact conversation control card plus the complete Web App:

- `ui://traderharness/workbench-v2.html` shows readiness, current run/phase, key metrics, and the primary link into the full workbench.
- `render_traderharness_workspace` starts a localhost WebUI inside the MCP process on demand, so Codex runs, live progress, and Results share the same session authority.
- Dashboard, Agents, Live, Results, Compare, Paper, and Settings reuse the existing React application instead of a reduced embedded copy.
- The page registers four WebMCP tools: `lookup_traderharness_context`, `list_traderharness_visible_context`, `navigate_traderharness`, and `focus_traderharness_item`. Codex can inspect the active route/result/Agent/tab plus bounded evidence, stable identifiers, and viewport rectangles for visible trades, securities, decisions, tool calls, and other auditable objects.
- The control card can still use fullscreen or picture-in-picture where supported; the complete research experience opens in Codex's built-in browser.

On Results, use Codex Browser's native Annotation mode for every visual question: click any element or drag over any page area, then ask from Codex's native floating comment composer. TraderHarness no longer renders its own selection dock or captures chart dragging. It supplies only a bounded, invisible semantic layer and never injects an unbounded trajectory or canonical data.

Native Annotation is the authoritative visual selection. The current public page API does not expose native annotation events or coordinates directly to site JavaScript, so `list_traderharness_visible_context` returns the visible structured objects and their rectangles for Codex to correlate by annotation area, label, text, and identifiers. WebMCP injection remains host-, model-, and version-dependent; without it, native Annotation and browser page inspection still work, Results remains complete, and no second page-owned composer appears.

The full workflow remains usable through text tools on hosts without MCP Apps UI or WebMCP, and `open_result` retains the localhost deep link. The current release supports local stdio, the control card, full built-in-browser workbench, WebMCP page context, historical backtests, sequential single/multi-Agent runs, checkpoints within one MCP process, and deterministic replay. It does not connect to a broker, place real orders, or provide investment advice. Codex-driven paper trading and environment recovery after an MCP process crash remain later extensions. Codex does not currently expose a public plugin API for a permanent native sidebar; a sidebar shell can be added later without changing the backtest protocol.

See the [development design](design/traderharness-codex-plugin.md) for architecture and trade-offs.
