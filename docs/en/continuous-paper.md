---
seo_title: Continuous Paper Accounts for Codex | Persistence and Recovery
description: Keep simulated cash, positions, T+1 constraints, strategy memory, and protective orders across trading days with durable receipts and bounded Codex decisions.
lang: en
schema_type: TechArticle
---

# Keep the strategy in the same simulated account

A continuous paper account retains cash, holdings, T+1 constraints, strategy memory, frozen exit plans, and conditional orders across days. Restarting does not grant fresh starting cash. It does not connect to a real broker.

Create an account in the local workbench with a frozen strategy, cash, and decision source. Background Codex lets you choose an available model and reasoning effort without another API key. Manual conversation mode requires an active [Skill](codex-skill.md) execution session. New accounts start paused.

| Situation | Behavior |
|---|---|
| Market closed | Wait for the next exchange day while keeping state |
| User pause | Preserve acknowledged state; stop trading and conditional execution |
| Service restart | Retain running intent; paused accounts remain paused |
| Lost instruction response | Retrieve the committed receipt without another fill |
| Replaced execution context | Read the account and current phase before deciding again |
| Incomplete or stale quote | Reject it for execution; held-position quote failures surface recovery needs |
| Missed Codex window | Record a coverage gap; reject late instructions |
| Missing agent summary | Label an environment settlement record explicitly |

Background execution continues after the Codex window closes, while the computer remains awake and connected. Manual mode needs its execution conversation. Neither mode backfills missed live trades. Daily decision budgets survive restarts. See [background execution](background-execution.md) for startup, process controls and notifications.

Protective prices and quantities follow recorded corporate-action adjustments, with before/after history. Pending entries after an ex-date require renewed confirmation. Visible complete quotes and trading windows govern simulated fills; real queues, broker latency, and market impact are not certified by paper execution.

**Acceptance status:** Browser creation/wait/pause/restart checks and persistence, T+1, order, timeout, and failed-write tests are complete. Actual open-market and cross-trading-day acceptance remains in progress. Weekend setup and offline tests do not substitute for those checks.

Legacy single-day comparisons remain separate from persistent account funds and memory.
