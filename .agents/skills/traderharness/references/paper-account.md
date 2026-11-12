# Continuous simulated accounts

For a question about one day's decisions or execution model, start with that
day's accepted native request/input/output/receipt and final summary. Read the
corresponding phase context before expanding into a complete history review.
The full pagination procedure below applies when a complete review is needed.

For a retrospective account review use `get_paper_review(account_id, section, offset, limit, revision)`. Sections are `trades`, `orders` (conditional-order events), `decisions` (full recorded steps), `memory`, and `coverage`. Read every page through `next_offset=null`; keep the first returned revision for subsequent pages. If the account changes, reload rather than combining different revisions. Pause only if the user requested it or authorized the review's interruption. Reference each returned stable `id`. Inspect the frozen card via `get_paper_account`; summary charts and recent trades do not establish full coverage. This review surface is for the coordinator/reviewer, not a shortcut around the execution worker's visible turn.

Use `scripts/runtime.py` by its absolute installed path. For read-only review,
use an already running service or retained native artifacts. Do not start an
offline service merely to review an account: startup can restore its saved
running intent. For requested execution, run `start` and `operations`; all
operations below accept a UTF-8 JSON `--input-file`. No model API key is needed
for Codex execution. Real-time paper accounts deliberately use current,
unmasked data; historical masking instructions do not apply here. Funds remain
simulated.

1. Use `list_paper_accounts`, then `get_paper_account` for an existing account. Read its **frozen_strategy**, acknowledged balances, revision, last settlement, and coverage. Do not substitute a newer mutable strategy.
2. If asked to create one, use `create_paper_account` with `agent_id`, `name`, `initial_cash`, and `max_decision_calls_per_day` (default 150). For continuous unattended use, follow [background-execution.md](background-execution.md) to select a real model and set `execution_mode="background"`. Creation is paused. Start/resume only within the user's requested execution scope using `resume_paper_account`. Open `/paper/accounts?account=ID` in the local workbench to show it.
3. For manual conversation execution only, the dedicated worker reads this reference and the frozen strategy, and calls `get_paper_phase(account_id, after_revision, wait_seconds)` with waits at most 30 seconds. Background mode already owns this loop: inspect its status instead of submitting competing actions. Reset `after_revision` to zero when `execution_id` changes. If `phase_ready=false`, inspect account status; this may mean overnight, paused, a missing connection, or failure. Do not invent a phase or generate repeated market requests while waiting overnight.
4. Make each decision from the returned messages and `available_tools`. Use `call_paper_tool` with `account_id`, `execution_id`, `phase_token`, a stable unique `request_id`, `tool_name`, native `arguments`, and a concise `decision_summary`. Submit `complete_phase` when exposed, or `finish_day` in the final close window, following the actual returned schema. Calls and wall-clock trading windows are bounded.
5. A response with `accepted=true, pending=true` is not a fill. Retry the **identical** request to retrieve the account receipt. Only a successful `tool_result` can establish execution. Preserve the returned `account_revision` and `tool_call_id` in your report. On `paper_execution_replaced`, inspect the account and new phase before making a fresh decision; never translate an old order into a new request blindly. The environment will not backfill missed real-time trades.
6. `pause_paper_account` preserves holdings, cash, strategy memory, and protective orders but stops their execution. Service restart restores persisted running intent; a paused account stays paused. Manual conversation mode requires its Codex execution session to remain active. Managed background mode can continue after the desktop window closes, with a working local login and an awake, connected machine. Do not equate either mode with a computer that can trade while powered off.

Report missing/expired windows and missing strategy summaries separately from returns. The environment may settle without a Codex summary and labels that fact. A clean offline protocol test does not prove an actual open-market or cross-day run. Never fabricate market acceptance from a weekend account creation.

For a stalled account, inspect both the account and its executor job. A `blocked` executor can have automatically paused an otherwise readable account; `desired=paused` alone does not explain why it stopped. Compare the job error/time, current daemon heartbeat, and research-data dates. Before each new paper day the runner checks and fills daily/benchmark data through the previous exchange session; `data_preparation` / `clock.state=preparing_data` links its data job. Failure stops decisions. Initial installation and other research archives still use [data-management.md](data-management.md); live quotes are not a historical backfill. After fixing a failure, preserve the existing account and resume only within the user's requested execution scope; never backfill missed trading windows.

## Execution policy updates

Use `get_paper_execution_epochs(account_id)` to inspect the account's immutable
execution policy sidecars and current predecessor hashes. New accounts record
their initial policy at creation; an existing account without a declaration
keeps its legacy policy. Do not infer a policy from the account's age or change
its frozen strategy, model, cash, holdings, budget or old decisions to upgrade
the runtime.

First check `operations` includes both `get_paper_execution_epochs` and
`stage_paper_execution_epoch`. A matching version string alone does not prove
that these capabilities were installed. If absent, complete the authorized
matching-wheel installation and graceful service upgrade at an idle boundary,
preserving and restoring the existing jobs. For an explicit same-version wheel
upgrade, use `setup --source PATH_TO_MATCHING_WHEEL`; verify the installed
bytes and capabilities before staging.

For an authorized runtime repair to an existing settled account, call
`stage_paper_execution_epoch` with the account id, the next future exchange
session, the exact returned predecessor head/state hashes, and the supported
`security_resolution_policy` / `phase_input_policy` pair. The operation stages
a checksummed sidecar; it neither starts a session nor submits a decision. A
stale predecessor must be inspected again. The runner pins the selected epoch
at the start of that real session and cannot switch it during the day.

The exact argument keys are `account_id`, `effective_session` (ISO exchange
date), `expected_predecessor_head_sha256`, `expected_predecessor_state_sha256`,
`security_resolution_policy` and `phase_input_policy`. The current repair pair
is `unmasked_exchange_suffix_v2` / `phase_visible_context_v2`. Take both hashes
from the fresh inspection response and let the runtime validate the next
exchange session; do not copy hashes or a date from another account or report.

Interpret each day using its pinned policy. Under `phase_visible_context_v2`,
inspect the actual accepted request's `PHASE_MARKET_CONTEXT`, including its
scope reason, arrival cutoff, per-security missing bars and provenance. Earlier
tool results or another request's quotes cannot establish what this decision
received. If there is no trade, report the accepted decision and evidence.
For legacy inputs, report what their retained messages actually show; absence
of the new snapshot is an input limitation, not proof the dataset lacked those
securities. A failed suffixed-code query alone cannot establish canonical data
absence.
Deploying a repair or replaying a recording cannot turn a failed past session
into a successful real-market acceptance; verify the subsequent real session.

## Continuing after an interrupted empty session

An unsettled day cannot use the normal settled-predecessor policy upgrade.
For an authorized recovery, first inspect `get_paper_interruption_preview`
with `account_id`. This read-only operation checks the complete acknowledged
history, failed native attempts, terminal gateway logs and unchanged financial
state. The narrow recovery applies only to an already pinned policy, unchanged
initial cash, empty positions/orders/trades, and zero accepted decisions or
unresolved actions. Accounts outside that contract remain blocked for review.

Read the preview's exact `closed_gap_sessions`, `resume_session`, `ready` and
`block_reason`. An open market day is proposed only; it cannot be sealed as a
missed full session before its real 15:02 close. If `ready=true`, review the
current evidence and call `acknowledge_paper_interruption` with `account_id`
and that preview's `expected_preview_sha256`. A stale preview is rejected.
The operation writes an append-only interruption proof. It does not settle
the old day, create a strategy summary, reset budgets, start a model, change
the strategy or resume the account.

After sealing, use the separately authorized `resume_paper_account` operation
to restore normal background scheduling. The first continuation is pinned
only during its actual 09:00–09:25 pre-market window; a missed window requires
a fresh reviewed gap range. The new daily pin explicitly identifies its
interrupted predecessor and proof. Original failed decisions and all earlier
receipts stay unchanged. Do not run old `finish_day`, replay an uncertain
accepted order or manufacture a settlement to unlock the next day.

Check that both interruption operations exist in `operations` before use;
the version number alone cannot prove the recovery implementation is present.
Private tests, a sealed proof and a successful service restart do not establish
a complete real paper day. Verify that subsequent day's actual accepted
requests, decisions, evidence, orders, summary and next-day plan.
