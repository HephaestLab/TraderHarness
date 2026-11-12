# Deep result review

## Build the evidence pack

For an active Codex-hosted run, finish and audit it first. For a saved artifact, create a bounded pack:

```text
traderharness review <result.json> --output .codex-work/reviews/<name>.review.json
```

The pack contains the exact Agent Card snapshot for new runs, linked visible decisions and order calls, per-security realized P&L, the maximum drawdown interval, and best/worst equity days. Do not read the canonical dataset directly. Bars labeled as evaluation-only were never visible to the Agent; do not cite them as decision evidence.

Read `observations` and resolve each ordered `message_ids` list through `observation_messages` for the result's recorded phase prompts, morning brief, and conversation context. Repeated messages are stored once; their stable IDs also appear in `evidence_index` for review citations. Check `observation_coverage`; missing exchanges remain missing. A result's recorded request is distinct from separately retained raw gateway receipts, and neither authorizes reconstructing absent market bars. Older packs may omit these fields entirely.

Tool text is `exact_displayed_content` only when a matching call ID and content appear in a recorded request message. `prepared_content_delivery_not_evidenced` means the environment prepared the text but the pack cannot prove it was delivered; inspect `observed_message_ids`. In particular, a terminal `finish_day` may return `tool_result=null` with `not_returned_at_terminal`. Use terminal state and the result to verify settlement, without claiming the executor saw that tool text. Older packs may incorrectly label prepared terminal content as displayed; compare raw receipts when available.

If `agent_card_source` is `missing`, report that strategy-compliance confidence is limited. Do not silently judge an old run against a mutable current card.

## Use independent reviewers

When the host supports subagents, explicitly spawn two read-only reviewers in parallel and wait for both:

1. **Strategy compliance reviewer:** inspect every linked order and classify it as `complies`, `partial`, `violates`, or `insufficient evidence`. Cite the exact card rule, visible decision, tool evidence, risk/exit plan, and outcome. Never infer hidden reasoning.
2. **Performance attribution reviewer:** explain return and drawdown from the equity path, worst/best days, realized security contribution, timing, concentration, turnover, fees, and benchmark comparison. Separate measured facts from plausible inferences.

Give each reviewer only the review-pack path and the question. The main task synthesizes their outputs; reviewers do not edit Agent Cards or start new backtests.

## Deliver an optimization memo

Return:

1. Headline conclusion and confidence limits.
2. Per-order strategy adherence matrix.
3. Main return drivers and main drawdown drivers, with evidence.
4. Prioritized changes grouped into strategy logic, risk/sizing, tool/research budget, and Codex model/effort.
5. An experiment queue where each run changes one causal dimension, states a success metric, and uses repeated masked runs plus an out-of-sample period before promotion.

Express optimization space conservatively. Observed avoidable losses can form an upper bound for a proposed rule on this sample, but perfect avoidance is not an expected gain. Do not recommend a rule solely because it fits one realized path. Distinguish missing evidence, execution mistakes, and a valid strategy that encountered adverse outcomes.

Check `run.config.metrics_contract_version`. Version 2 includes initial capital before the first settlement, uses 252 sessions per year, and normalizes the benchmark from its pre-period close. Version 1 or an absent version retains legacy statistics: do not silently recalculate and relabel the recorded result. `max_observed_position_pct` is the peak among complete recorded portfolio snapshots, with `portfolio_snapshot_count`; it is not a continuous intraday maximum. `turnover_rate` is annualized two-sided traded notional divided by initial capital, expressed as a multiple, not a percentage. New v8 fills use the historical A-share sell-side stamp-tax schedule (0.1% before 2023-08-28, 0.05% thereafter); old replay retains its original fees. Broker commission remains the stated simulation assumption, with no claim of complete tick-level market frictions.

For an automatic exit, use `conditional_order`, `conditional_events`, and `origin_tool` plus its linked decision to reconstruct the frozen trigger. A later unrelated assistant message is not the exit decision. Missing origin evidence remains a gap even when the fill was economically plausible.

## Prepare a shareable result

For a Codex run, use `build_run_review` to create a full pack with stable per-trade `audit_id` and an evidence index. The index distinguishes exact displayed text from older full tool payloads that may have exceeded the Agent's display limit. Do not silently classify unreviewed trades as compliant.

After review, `export_run_share(run_id, output_directory)` creates an offline HTML page, Markdown summary, allowlisted JSON, file hashes, and ZIP. For any saved result, `traderharness share RESULT --output NEW_DIRECTORY` is equivalent. The Results page also offers **导出分享页**. Open the HTML in a browser and inspect it before handing it over. The package omits provider credentials, local dataset paths, raw strategy text, and full decision histories; check any remaining user-authored identifiers before the user publishes it. Its static entity audit is distinct from replay verification and semantic strategy compliance. Do not publish the package on the user's behalf without explicit authorization.
