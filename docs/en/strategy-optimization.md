---
seo_title: Automated Strategy Improvement with Codex and Held-out Backtests
description: Freeze a baseline, register a bounded experiment, compare one strategy change, and evaluate a frozen candidate on held-out history with complete trade review.
lang: en
schema_type: TechArticle
---

# Define improvement before seeing the outcome

A higher backtest return does not establish a better rule. TraderHarness records the periods, controls, budgets, and acceptance gates before an optimization experiment runs.

Ask the [Codex Skill](codex-skill.md) to complete a baseline, review every trade, propose one evidence-backed change, compare a new immutable version under equal controls, and evaluate the frozen candidate on a held-out interval. Specify the budget; incomplete evidence must remain an explicit outcome.

| Stage | Question | Saved evidence |
|---|---|---|
| Baseline | What did the original strategy actually do? | Frozen card, complete run, trade review |
| Hypothesis | Which mechanism should change? | Parent version, rule diff, rationale |
| Discovery comparison | Did behavior change as intended? | Equal cash, data, masks, seed, declared model |
| Held-out validation | Does the change survive another interval? | Frozen candidate, fresh decision contexts, paired run |
| Conclusion | Continue observation or reject? | Registered gates, deltas, coverage, limitations |

Calls are reserved before execution. Retrying a launch finds the same run instead of consuming another slot. Opening validation freezes candidates and further discovery in that experiment. Previously used validation periods are marked exposed within the local workspace; this cannot attest to model knowledge outside that workspace.

Conclusions are **do not adopt**, **insufficient evidence**, or **continue into paper validation**. Default gates require at least 20 validation trading days, five complete exits for each strategy, verified replay, and full compliant trade review. These are conservative research constraints, not statistical significance. A two-day workflow demonstration should retain an insufficient-evidence conclusion.

The local `/experiments` page shows the registered plan, budgets, hypotheses, evidence, and conclusion. Codex supplies the research judgment; the environment supplies the recorded facts and enforces the workflow boundaries.
