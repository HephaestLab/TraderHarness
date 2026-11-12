---
seo_title: Backtest Trading Strategies with Codex | TraderHarness Skill
description: Turn a trading idea into a frozen strategy, run masked A-share backtests, review every trade, test improvements on held-out data, and connect a continuous paper account.
lang: en
schema_type: TechArticle
---

# Give Codex a trading idea—and inspect what it actually did

TraderHarness connects strategy design, controlled historical execution, evidence review, and improvement experiments. Codex makes research and trading decisions. The environment owns market time, simulated funds, matching, and the audit trail. Use your existing Codex account without configuring a separate model API key.

**The new workflow is currently available from this source workspace and local acceptance bundles.** Use a matching source checkout or the runtime wheel supplied with the Skill; do not assume a public package contains unpublished changes. Initial data preparation takes time; the [recorded demonstration](masking-ab-showcase.md) needs no data download or new model decisions.

## Install one Skill folder

Open this repository in Codex. Its `.agents/skills/traderharness` folder is the entry point. Send:

```text
Use $traderharness to check setup and data coverage. Backtest trend-breakout
on 2022-03-14 with date and entity masking, inheriting my Codex model,
with at most 150 decision calls. Verify replay, review each trade,
and open the result page.
```

For a standalone bundle, place its `traderharness` folder inside your project's `.agents/skills/`, then reopen the project conversation. The bundled helper installs its matching wheel in a dedicated Python environment and works from other directories. Python 3.10–3.12 is required. Runtime installation, market data, and Codex usage are separate resources.

For diagnostics, use the absolute installed Skill path in place of `SKILL`:

```text
python SKILL/scripts/runtime.py doctor
python SKILL/scripts/runtime.py setup
python SKILL/scripts/runtime.py start
python SKILL/scripts/runtime.py data doctor --start 2022-03-14 --end 2022-03-14
```

The Skill does not require a plugin or MCP configuration. Existing plugin users can keep the [optional tool integration](codex-plugin.md).

## Complete the research loop

1. Describe a falsifiable rule, including entry evidence, sizing, invalidation, and when to remain in cash. Distinguish an entry-time cap from a continuously enforced cap, and strict breaks from inclusive triggers.
2. Freeze a version. New versions retain their parent, hypothesis, and diff; editing later does not rewrite an experiment.
3. Run through pre-market and four progressively revealed trading windows. Use bounded calls, visible state, and explicit pause/recovery behavior.
4. Review every trade against the frozen rule and the text actually delivered to Codex. Separate missing evidence from a losing but compliant decision.
5. [Test an improvement](strategy-optimization.md) against the baseline, freeze a candidate, and evaluate it on a held-out interval. Insufficient evidence blocks adoption.

## Continue with simulated funds

Ask Codex to create a continuous paper account for the frozen strategy, specify starting cash and a daily decision-call budget, and connect to execute it. Cash, holdings, T+1 constraints, memory, and protective orders persist across days. See [continuous paper accounts](continuous-paper.md) for scheduling and recovery limits.

Choose [background execution](background-execution.md) to run through an independent worker after the desktop conversation closes. The machine must remain awake and connected. Manual conversation mode still needs its execution session. Real-time paper accounts use current unmasked identities and dates, with simulated funds; missed live trades are never backfilled.

## Share an inspectable result

The result page exports an offline HTML page, Markdown summary, source hashes, and ZIP. Provider keys, local dataset paths, and full private strategy text are excluded. Open it in a browser before publishing it yourself. A static entity scan, replay verification, and semantic strategy compliance are separate checks; none guarantees future performance.

Masking also has limits. The current contract converts explicit dates and fiscal years to relative offsets and hides month-only prose whose year is unknown, while preserving quantities and strategy horizons. News semantics can still reveal recognizable context. A clean machine audit does not establish complete anonymity or the absence of model memory effects.
