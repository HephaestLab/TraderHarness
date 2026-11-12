---
name: traderharness
description: Use TraderHarness from Codex to manage local market data and fill coverage gaps, turn a trading thesis into a validated Agent Card, run a masked historical backtest, operate a continuous simulated account, or review strategy compliance and optimization experiments. Do not use for live brokerage execution or personalized investment advice.
---

# TraderHarness

Use TraderHarness as the authority for market time, visible data, portfolio state, matching, and artifacts. Codex supplies research and decisions through the current phase contract; it must never invent a price, fill, position, phase token, or successful order.

Choose the smallest mode that completes the request:

- For installation, data readiness, or opening the local workbench, read [references/local-setup.md](references/local-setup.md).
- For inventorying data, checking missing dates or securities, or selectively pulling and repairing datasets, read [references/data-management.md](references/data-management.md). The workbench and Skill share the same durable data jobs.
- For discussing a strategy or creating/refining an Agent Card, read [references/agent-design.md](references/agent-design.md).
- For starting, continuing, comparing, or auditing a Codex-driven backtest, read [references/codex-run.md](references/codex-run.md). Before the first market action, the execution worker must also read the [execution contract](references/execution-contract.md).
- For selecting execution models, running after the desktop conversation closes, or inspecting background jobs and notifications, read [references/background-execution.md](references/background-execution.md). A managed background job supplies its own isolated decision worker; do not simultaneously submit market actions from this conversation.
- For explaining an existing result, checking whether orders followed the Agent Card, or proposing improvements, read [references/result-review.md](references/result-review.md).
- For creating, connecting, pausing, or resuming a continuous simulated account, read [references/paper-account.md](references/paper-account.md).
- For automatically improving a strategy with controlled comparisons and held-out validation, read [references/optimization.md](references/optimization.md), then complete the bounded workflow rather than stopping at a proposal.

When a request spans modes, use this order: setup, Agent design, run, review. Do not force the user through already-satisfied stages.

The self-contained entry point is [scripts/runtime.py](scripts/runtime.py). Invoke it by its absolute installed path with Python; it works outside a source checkout. Use `doctor`, then `setup` only for missing dependencies, and `start` to reuse the local service. For an operation, write a UTF-8 JSON argument file and run `runtime.py call OPERATION --input-file FILE`. Read `runtime.py operations` for authoritative parameter names. Native MCP tools remain an optional equivalent when already connected.

Prefer `mask_dates=true` and `mask_entities=true`. Treat an unmasked run as a named research control, not the default. Keep the WebUI on localhost.

For a Codex-hosted run, do not request a separate model-provider API key. Preserve an explicitly requested Codex model and reasoning effort. For conversation execution, inherit the current task settings. For managed background execution, query the local model catalog and save an available model and effort with the job; see the background reference. Declared metadata alone does not prove which model was invoked.

Distinguish a recorded preview, a deterministic replay, and a newly decided
Codex run in user-facing results. Only the last consumes Codex decision usage.
For first-time users, prioritize a single completed experiment with a visible
result over introducing every available mode.

This workflow uses historical simulation or paper funds. It does not authorize real brokerage orders.
