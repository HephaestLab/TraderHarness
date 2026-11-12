---
seo_title: Test Trading Strategies with Codex — Backtest, Review and Iterate | TraderHarness
description: Turn a natural-language strategy into a frozen version with Codex. Backtest China A-share history, review trade evidence, compare revisions and validate on a held-out period using an independent Skill.
lang: en
---

# Give Codex a trading idea. Check what it actually does.

Describe entry, exit and sizing rules in plain language. Codex creates a strategy version, executes it against real China A-share history, and reviews each trade, return and drawdown. To test an improvement, keep the baseline and evaluate the revision on a period reserved in advance.

**TraderHarness is an open-source local research environment.** Codex makes decisions; TraderHarness controls the clock, visible data, simulated accounts and matching, and records replayable evidence. The independent Skill uses your Codex account without a separate model-provider API key. The new workflow is currently available from source and local acceptance bundles, not the public PyPI 1.1.0 release.

[Start with the Codex Skill](codex-skill.md){ .md-button .md-button--primary }
[See the masked experiment](masking-ab-showcase.md){ .md-button }
[Read the evaluation guide](guides/agent-stock-backtesting.md){ .md-button }

![TraderHarness local research console](https://hephaestlab.github.io/TraderHarness/assets/traderharness-demo.gif)

## Why another backtesting environment?

A prompt that says “do not use future information” is not an enforcement boundary. A credible evaluation must control what every tool returns, which prices may fill an order, who owns portfolio state, and whether the complete model/tool sequence can be replayed.

TraderHarness makes those requirements environment invariants:

- daily, intraday, announcement, news, and fundamental data are filtered by the simulated clock;
- dates become relative offsets such as `D+0`, while companies receive deterministic pseudonyms;
- 5-minute bars are revealed progressively before each decision and fill;
- every order goes through `TradingBus.place_order()`;
- agents receive read-only portfolio views;
- recorded model exchanges are matched by canonical request fingerprints and fail closed;
- serialized results, replay cassettes, and trajectory exports can be scanned with `traderharness audit`.

## Start in three commands

```bash
pip install "traderharness[llm,data,ui]"
traderharness data download --full
traderharness demo
```

The demo replays a recorded masked LLM trajectory without an API key, while the local engine re-executes matching, accounting, and metrics against canonical market data.

## What is included?

- Five years of full-market China A-share daily and 5-minute data.
- Announcements, policy news, fundamentals, valuation, dividends, and a CSI 300 benchmark.
- Single-agent runs, isolated multi-agent comparisons, and read-only-advisor committees with one executor.
- A local FastAPI/React research console for live progress, trade review, and cross-run comparison.
- Auditable trajectories that preserve full messages, tool schemas, tool calls, tool results, and phase metadata.

## Research boundary

TraderHarness is historical research infrastructure. It does not connect to a broker, provide copy trading, promise returns, or turn a backtest into investment advice. Historical results remain sensitive to costs, market impact, sampling, model drift, and data quality.

[GitHub repository](https://github.com/HephaestLab/TraderHarness) · [A-share dataset](https://huggingface.co/datasets/ANTICH/traderharness-ashare-5y) · [PyPI](https://pypi.org/project/traderharness/)
