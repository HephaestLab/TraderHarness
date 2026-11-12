# Codex-hosted backtest

For explicit model selection or execution that survives the desktop conversation, use [background-execution.md](background-execution.md). The steps below describe manual conversation execution; `codex_model` metadata does not itself launch or switch the decision model.

## Create the experiment

1. Call `inspect_runtime`, then `check_backtest_data` with `agent_ids`, `start_date`, and `end_date`. This checks the entire interval, preloaded daily history, benchmark, daily-to-minute coverage, and enabled research sources. Require `ready=true`; file presence flags alone are insufficient. The creation endpoint rechecks and refuses missing sources before any model call. Show failed checks to the user and prepare verified historical data before retrying. Never override a failure, change the selected strategy to hide it, or backdate a current snapshot. Individual unpublished fields remain explicitly unknown; passing this check does not guarantee every company has every disclosure.
2. Call `create_backtest` once with the Agent Card ids, date range, cash, masks, and seed. Pass `codex_model` and `codex_reasoning_effort` when the user selected them so the artifact records the execution configuration.
3. Preserve `run_id` and the Agent ids. A run is a historical simulation.

If TraderHarness tools are unavailable, follow `local-setup.md`. Do not replace the controlled tool protocol with shell access to parquet files or direct portfolio mutation.

For the standalone Skill, each operation is `runtime.py call OPERATION --input-file arguments.json`. Agent tools use `call_agent_tool` with an outer `tool_name` plus the native `arguments`. Write JSON files instead of embedding complex JSON in shell quoting. A pending receipt means the action was accepted; poll `get_current_phase` or retry the identical request id, never generate a new id merely because the next turn timed out.

For a first-use demonstration with no requested interval, start with the
documented single-day example (2022-03-14, `trend-breakout`) after checking
coverage. Preserve an explicitly requested interval. Explain that a newly
decided Codex run can differ from a recorded replay; neither is a promise of
profit. Do not expand a demonstration into a long model comparison unprompted.

## Delegate execution

Keep the main task as coordinator. Spawn a dedicated execution subagent for the active TraderHarness Agent. Use the exact model and reasoning effort requested by the user; otherwise let the worker inherit the parent. Give the worker only:

- Agent Card id;
- `run_id`;
- the canonical execution-contract path;
- any user-imposed research objective;
- a checkpoint id and SHA-256 when resuming.

Tell the worker to read the contract before acting, fetch all authoritative context with `get_current_phase`, execute no more than five completed trading days in one thread, checkpoint after `finish_day`, and return run status plus checkpoint identity. Do not paste market observations into the handoff.

If the host rejects the requested model or reasoning effort, report that constraint and ask the user to choose an available setting; never substitute silently. The `codex_model` fields in TraderHarness artifacts are orchestration-declared provenance, not an independent attestation from the Codex host.

For a multi-Agent run, keep one execution context per Agent Card and obey TraderHarness's current same-day lease. Only the Agent with a published current phase may act; workers must not race shared market frames. Run workers in waves when host concurrency is smaller than the Agent count.

If subagents are unavailable, use the same bounded execution contract in the current task and checkpoint at the same boundary.

## Supervise and finish

Use `get_run_state` to detect the active Agent, terminal state, or recoverable interruption. For a handoff, call `resume_from_checkpoint`, discard cached phase tokens, and fetch the phase again.

After a process restart, call `resume_run` using the persisted run id. Completed days restore from a checksummed state; committed decisions from the unfinished day replay against their original input fingerprints. A data/configuration mismatch is a recovery failure, not permission to silently start a replacement experiment.

Use `pause_run` to wait at a decision boundary and `resume_run` to continue. `cancel_run` ends the active execution. Pass explicit `max_trading_days` and `max_decision_calls` within the user's budget; defaults are 20 days and 1,000 accepted responses. Record the actual host model when known; unavailable host token usage and cost remain unknown.

At completion:

1. Call `audit_run` with `verify_replay=true`.
2. Call `open_result` and verify its localhost page. The optional plugin also supports `render_traderharness_workspace`.
3. Report Agent Card ids, date range, masks, Codex model/effort when recorded, trades, headline metrics, action hash, replay hash, and every audit finding.

Never call a run replay-verified when the audit says otherwise. A replay proves the visible action sequence is reproducible; it does not prove the model will generate the same decisions again.

## Recorded input policies

New runs save `security_resolution_policy=unmasked_exchange_suffix_v2` and
`phase_input_policy=phase_visible_context_v2` in the configuration and recording.
Replay and interrupted-run recovery use the saved declarations. An older
recording with absent fields uses the original exact lookup and recorded
messages; upgrading the application does not reinterpret its decisions.
Conflicting or unknown declarations are errors, not permission to patch an old
cassette or silently restart the experiment.

Each new-policy request includes a `PHASE_MARKET_CONTEXT` snapshot after
conversation compaction. Check its session, phase, visible cutoff, selected
scope, raw OHLCVA, missing/stale-bar reasons and digest. A nonempty snapshot
does not establish complete data. A suffixed identifier such as `600000.SH`
resolves only when entities are explicitly unmasked, the exchange agrees and
the six-digit security is already loaded. Masked runs still require the exact
visible identifier supplied by the environment.
