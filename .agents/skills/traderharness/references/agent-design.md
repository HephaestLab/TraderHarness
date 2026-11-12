# Agent design

Turn the user's idea into a falsifiable execution policy, not a personality-only prompt.

## Clarify the strategy

Infer reasonable defaults and draft first. Ask only when a missing choice would materially change the strategy. Cover:

1. Source of edge and eligible universe.
2. Evidence required before entry and evidence that merely supports the thesis.
3. Entry setup, timing window, and conditions that require staying in cash.
4. Position sizing, concentration, correlated-theme exposure, and liquidity constraints.
5. Structural invalidation, protective exit, profit management, and maximum holding logic.
6. Research cadence, memory use, and which tools are genuinely needed.
7. What outcome would prove the thesis wrong in a backtest.

Distinguish an entry-time position cap from a cap maintained throughout the holding period. State whether passive price appreciation requires rebalancing. Distinguish strict breaks from inclusive triggers: in the current phase schema, `protective_comparator="price_lt"` implements strict price-below exits; `price_lte` includes equality. Do not silently translate one into the other.

Do not add an all-market ranking requirement just to fill an unspecified tie-break. It can materially strengthen an ordinary entry rule and make a budgeted run impossible. If ordering is needed, declare whether it ranks the complete eligible universe or only a disclosed candidate set, and keep that interpretation identical across workers. Before freezing the card, check that the permitted tools can establish its required lookback and coverage within budget. A bounded screening result does not prove a global top-N ranking. For full-universe numerical rules, permit visible-data sandbox analysis and prefer vectorized calculations; a per-security Python loop can exceed the fixed execution deadline.

Choose `allowed_tools` from the runtime's tool catalog or a returned phase contract. Core portfolio, order, and day-completion tools are restored by validation; do not add unrelated tools by default.

Sandbox research also obeys those permissions: `execute_code` alone does not authorize every data API. If the policy needs `market.get_kline()` or `market.get_kline_5min()`, include `get_kline` before freezing the card. Check the relevant sandbox API dependencies when designing the policy; a denied method during execution is a configuration limitation, not permission to bypass the allowlist or edit a frozen card.

## Write the card

Write a UTF-8 JSON argument file in the current workspace. Use a lowercase hyphenated family id. The `persona` must state observable rules for research, entry, sizing, invalidation, exit, abstention, and end-of-day reporting. Include a `strategy_spec` object with readable `universe`, `entry`, `exit`, `sizing`, `abstention`, `invalidation`, and `assumptions` fields. Distinguish environment-enforced constraints from model judgments.

For new cards intended for Codex evaluation, normally enable:

```json
{
  "require_structured_plan": true,
  "require_decision_card": true,
  "decision_card_profile": "general",
  "require_phase_completion": true
}
```

These fields make later strategy-compliance review substantially stronger. Set iteration, sandbox, watchlist, and memory limits from the strategy's actual needs.

Use the `general` decision-card profile for ordinary user strategies, including price/volume, momentum, mean reversion, and fundamental theses. It requires references to the actual tool evidence and `strategy_spec` rule paths for every manual buy, addition, and sell. It does not impose a theme, leadership rank, or textual news requirement. Keep `narrative` only for an explicitly narrative/leader strategy that needs that specialized contract. Do not disable decision evidence merely to get a pure price strategy accepted. In general mode `confirmation_level` records an entry reference; the agent evaluates the actual frozen trigger, while the environment enforces risk limits and the protective stop. Never claim that references alone establish semantic compliance.

The card's `model` field is the fallback provider model for ordinary `traderharness run`. A Codex-hosted run chooses its Codex model separately when the execution subagent is created; do not overwrite the card merely to change the Codex model for one experiment.

## Validate and install

Call `create_agent_version` with `card_data` containing the card. The runtime assigns an immutable id such as `volume-breakout-v001`. To improve it, pass `parent_id`, the changed fields in `card_data`, and an explicit `hypothesis`. Keep the old version. Use `compare_agent_versions` with `left_id` and `right_id` to inspect changes, then use the returned version id in experiments.

Use `get_agent_card` and `list_agent_versions` to retrieve prior versions. Report the assigned id and summarize entry, risk, exit and abstention. Do not overwrite an earlier version or edit a built-in card in place.
