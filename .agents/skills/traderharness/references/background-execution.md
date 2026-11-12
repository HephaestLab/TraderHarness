# Managed background execution

Use this mode when the user wants to choose a Codex model in the application, or wants a backtest/paper account to keep running after the desktop window or conversation closes. It uses the local logged-in Codex app-server, an independent supervisor, and fresh isolated model contexts. It does not require the plugin, a separate provider API key, or Codex app automations. The machine must remain awake and connected.

Use the installed `scripts/runtime.py` entry point. For requested execution,
start the runtime, then inspect `operations`. A status-only review uses the
already online service or retained artifacts; do not start an offline service
just to inspect it, because startup can restore saved execution intent. Write
operation arguments to a UTF-8 JSON file and invoke
`runtime.py call OPERATION --input-file FILE`.

Executable discovery preserves an explicit `TRADERHARNESS_CODEX_EXECUTABLE`
override first, then the executable found on `PATH`. On Windows without either,
check `%LOCALAPPDATA%/Programs/Codex/resources/codex.exe` before the older
`%LOCALAPPDATA%/OpenAI/Codex/bin/*/codex.exe` cache. A login-started background
process may have a different `PATH` from the desktop. Inspect the actual child
executable and its version when diagnosing a connection failure; an installed
desktop update alone does not prove that the background worker uses it. Preserve
the override and never change the selected model or account to hide a failure.

1. Call `get_execution_models(refresh=true)`. Preserve the user's requested model and effort exactly, and check both against the returned catalog. If unspecified, use the current task's settings when known and supported, otherwise the catalog's default; state the chosen settings. If the model or login is unavailable, explain the returned error rather than silently switching models or asking for an API key.
2. Freeze the strategy version first. Call `start_background_backtest` with `agent_ids`, a `models` mapping keyed by every agent ID, `start_date`, `end_date`, an explicit `max_decision_calls`, `max_trading_days`, and a stable `request_id`. Model values contain `model` and `reasoning_effort`. Set masking on by default. Reuse the same request ID after an uncertain connection outcome; do not create a duplicate run.
3. For a new continuous account, use `create_paper_account` with `execution_mode="background"`, `codex_model`, `codex_reasoning_effort`, and `max_decision_calls_per_day`. Creation remains paused. Within the user's requested scope, call `resume_paper_account` to start the background worker. Existing manual accounts retain their mode; do not report them as unattended.
4. Read `get_executor_state` and `get_run_state`/`get_paper_account`. Open the returned local workbench at `/live?run=ID` or `/paper/accounts?account=ID`. Check `last_provenance.resolved_model` and `resolved_reasoning_effort` against the request; older records may lack effort confirmation, which must remain unknown. New execution refuses an unconfirmed or mismatched effort. These fields are app-server provenance, not independent provider attestation. Do not infer reasoning effort from response speed, answer length, or token count. `thinking` means an actual model request is in progress; waiting may mean market data preparation or a future paper window.
5. Use `control_executor_job(job_id, action="pause"|"resume"|"cancel")` for backtest execution, and `pause_paper_account`/`resume_paper_account` for accounts. Pausing stops later submissions and preserves durable state. Do not submit `call_agent_tool` or `call_paper_tool` concurrently with a running managed job.
6. Failed model attempts count toward the saved budget. Do not increase budgets, retry indefinitely, alter job JSON, or change a frozen model to bypass a blocked task. Backtest completion includes a no-model replay audit. Inspect the saved audit and result before reporting success. Paper recovery uses current live context and never converts an expired order into a new-price fill.

For the reviewed rc18/v13-to-rc28 paper upgrade, the normal resume operation validates the original frozen strategy, model/effort, daily budget and every historical receipt, probes atomic account/control saves, and records a separate acceptance bound to the current implementation. It preserves the old job definition and original account identity. The local `/api/executor/paper/ID/recovery` GET previews this check; POST accepts only that fresh `preview_digest`, without starting the account. Unknown versions, changed history or failed writes remain blocked. Do not edit version fields or create a replacement account to bypass recovery.

For a per-phase model or data-delivery audit, inspect that accepted attempt's
native request, input, output and receipt. Match requested/resolved model and
requested/resolved effort on both input and output, plus thread id and returned
turn id. A single `last_provenance` entry or the Agent Card's provider-model
field cannot establish every background invocation. Inspect the actual visible
messages to establish what that decision received; quote-health telemetry from
another request does not establish delivery to the model.

A saved input can precede `turn/start` acknowledgement. Thread configuration and
an allocated attempt are not evidence of a completed model response or of billed
tokens. Preserve failed attempts in the budget. A decision deadline alone does
not identify slow reasoning: native WebSocket retries or HTTP send errors can
consume that deadline. If failure diagnostics are absent, retain that uncertainty
and inspect existing native logs before a new request. Do not replay an ambiguous
turn, extend its expired market window, or label a retry notification as a terminal
model failure. Correcting an executable/version mismatch still needs independent
transport verification; it does not make an earlier failed day pass.

If a saved run used a different effort than the user intended, preserve its actual settings and evidence. A new run is needed for the corrected effort; never relabel an existing low-effort run as high or combine the two histories. Keep any corrected run within an explicit user-approved budget.

The Settings page controls the background process, optional Windows login startup, and desktop notifications. Windows login startup begins after signing in; it is not a service that runs before login. Product jobs survive the chat ending and local engine recovery, but computer shutdown/sleep suspends all local processing. Desktop notification visibility depends on OS settings; the in-app notification record is authoritative. Report real open-market and cross-day acceptance only if actually observed.

`codex_routing_unavailable` identifies a host workspace-discovery timeout before inference, separately from a rejected model or effort. Metadata reads have one bounded retry; decision requests are not silently replayed after an uncertain outcome. Inspect the saved error and actual attempt counters before resuming the same job. Never relabel a host outage as successful model execution.

Application shutdown interrupts local waiting threads and idle event streams before stopping the server. It preserves execution intent, accepted decisions, receipts and budgets; it is distinct from the user's explicit cancel action. Restart the same runtime and resume the same job under its saved configuration. Never mark a partial trading day as completed or create a cancelled result merely because the process stopped. Verify real shutdown and recovery, including preserved record prefixes, before describing a deployment as uninterrupted recovery.
