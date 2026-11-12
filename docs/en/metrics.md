---
seo_title: Reading Backtest Results — Returns, Drawdown, Fees and Evidence
description: Understand TraderHarness initial-capital baselines, daily drawdown, CSI 300 comparisons, historical fees, sampled concentration and short-sample limits before interpreting a Codex strategy run.
lang: en
schema_type: TechArticle
---

# Reconcile the account before interpreting performance

Every return should reconcile to cash, positions, fills and fees. New runs record `metrics_contract_version: 2`. Historical recordings retain their original contract; an upgrade does not silently rewrite old results. Check the metrics, tool and fee contracts before comparing strategies.

## Equity and risk

| Measure | Current definition | Interpretation |
|---|---|---|
| Total return | Final equity / initial capital − 1 | Equity is cash plus marked positions, after fees charged to the account |
| Daily return | Daily closing equity / preceding equity point − 1 | The first point is initial capital, so the first session is included |
| Maximum drawdown | Largest peak-to-trough decline along initial capital and daily closing equity | Daily sampling does not measure the worst intraday drawdown |
| Consecutive loss days | Longest sequence of strictly negative daily returns | Includes the first session; a zero return breaks the sequence |
| Annual return | (Final equity / initial capital) raised to 252 / sessions − 1 | 252 is an assumption; extrapolating short samples is unreliable |
| Sharpe | Mean daily excess return / sample standard deviation × √252 | Uses a fixed 2.5% annual risk-free assumption converted to daily compound return |
| Sortino | Mean daily excess return / downside deviation × √252 | Downside deviation is the square root of mean squared negative excess returns across all sessions |
| Calmar | Annual return / maximum drawdown | A zero drawdown produces a software value of 0, not evidence of safety |

Some underlying ratios return 0 when their sample or denominator is absent. No realized losses, no realized P&L or no variation requires an explicit “cannot infer” interpretation. The UI labels annual return and Sharpe as a short sample below 20 sessions. Twenty sessions is a display threshold, not statistical sufficiency.

## Benchmark, concentration and trading

The CSI 300 curve starts from the last available close before the run interval, including the first session's move on the same basis as strategy equity. If that base is absent, the benchmark is omitted. Relative performance is the difference between cumulative returns in percentage points. This price-index benchmark does not simulate strategy trading fees.

Observed maximum single-position weight is the largest position market value / total equity in complete, reconcilable portfolio snapshots. The UI reports the number of snapshots. This does not capture every instant or establish a breach of an entry-sizing rule. Missing snapshots display as unrecorded. The legacy entry-size approximation is not actual portfolio concentration.

Annualized two-sided turnover = total buy and sell notional / initial capital / sessions × 252, expressed as a multiple, not a percentage. Win rate counts sell records with realized P&L; partial exits can count separately. The optimization gate for complete exits is assessed separately and cannot be replaced with a fill count.

A sell fill's `pnl` deducts its exit fees but does not allocate entry commission. The per-security realized P&L additionally deducts proportional entry commission, so these values can differ. Account equity already includes all fees actually paid. Reconcile complete cash flows before combining realized P&L, open positions and fees to avoid double deductions. Fill-based win rate is not a round-trip win rate net of both entry and exit costs.

## Fees and protective exits

Tool contract v8 applies dated sell-side stamp tax to the supported modern historical dataset: 0.1% before 2023-08-28 and 0.05% from that date. The effective date follows the [Ministry of Finance and State Taxation Administration announcement](https://www.mof.gov.cn/jrttts/202308/t20230828_3904235.htm). The commission assumption is 0.025% on each side with a CNY 5 minimum per fill, rounded to cents. It is a simulation assumption, not a broker quote. The model does not fully represent transfer fees, market impact or queue costs.

Older tool contracts retain their fixed tax rate for replay compatibility. Inspect `fee_model` in the result. Do not attribute a difference between fee contracts to a strategy change.

Protective conditions are frozen at entry. A strict threshold below 7.74 does not trigger at equality, and T+1 or unavailable execution can delay an exit. The review presents the original registration, actual trigger events and fill separately, without attaching an automated exit to a later unrelated model reply.

## Ask Codex to review the evidence

> Reconcile daily cash plus every held position. Check the latest visible quotes, fees, initial-capital drawdown and benchmark base. Review each fill against its rules, counter-evidence, original protection and actual trigger. Distinguish full records from content actually shown to the agent. Audit and replay before interpreting the optimization result.

Audit checks recorded boundaries; replay checks consistency of recorded actions. Neither replaces strategy review or establishes future returns. Preserve held-out intervals and complete-exit gates in a [strategy optimization experiment](strategy-optimization.md). A two-day workflow demonstration can properly end with insufficient evidence.
