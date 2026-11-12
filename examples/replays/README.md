# Replay provenance

The bundled no-key Web UI demo uses `traderharness/demo/fixed_rule_pit_v1.jsonl`
and its adjacent frozen configuration. It is a newly recorded **offline fixed
rule**, not regenerated LLM decisions or a performance claim:

- Real full-universe historical data, 2022-03-14 through 2022-03-15.
- Date/entity masks enabled, opaque entities, seed 42, tool contract v13.
- Uses only normal visible tool output: screen 5–20 CNY stocks with at least
  50 million shares of prior-session volume, rank by volume, buy one lot of
  the first candidate, then exit on the next trading session.
- Announcement queries demonstrate point-in-time access, not an investment
  signal. Matching, T+1, commissions and stamp duty run through the normal engine.
- 20 strictly fingerprinted requests; the independent second replay matched
  all 46 trajectory steps and the resulting trades and accounting.
- New announcement policy: date-only releases become available conservatively
  at the following calendar day's midnight.

`momentum_dragon_2024-03-14.jsonl` is preserved as its original historical
recording. It predates the conservative date-only announcement policy and
currently fails strict replay at call 3 because the announcement lookup window
changes. It has not been re-fingerprinted or rewritten to conceal that change.

The current demo's result provenance identifies `offline_fixed_rule`, zero
model calls, and `announcement_available_at_v1`. Both examples require the real
local dataset; they do not synthesize replacement prices.
