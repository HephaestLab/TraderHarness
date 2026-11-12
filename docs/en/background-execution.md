---
seo_title: Codex Background Backtests | Models, Paper Accounts and Recovery
description: Choose an available Codex model for each trading strategy, run backtests and continuous simulated accounts in an independent process, and inspect budgets, recovery and notifications.
lang: en
schema_type: TechArticle
---

# Choose a model and keep the task running

The workbench can start an independent background executor. Select the model and reasoning effort for each strategy; the choices are saved with the run. Available models come from the locally signed-in Codex account. An unavailable choice produces an error instead of silently falling back to another model.

Changing a strategy preserves that row's model and reasoning effort. Changing a model preserves a supported effort, or requires a new choice when unsupported. The form shows the final selection before launch; the run page shows the host-confirmed effort separately. Older records without that receipt remain unconfirmed. Response speed or length does not prove an effort level. Use a new run for different settings instead of rewriting a started run.

For continuous paper accounts, choose background Codex, set the daily call budget, create the account, then start it. Creation remains paused. Cash, holdings, protective orders and strategy memory remain attached to the same account. Existing manual conversation accounts keep their original mode.

## What keeps running

- Closing Codex or the browser leaves the independent background process running, while the computer stays awake, connected and signed in.
- Pausing prevents later action submissions and preserves acknowledged state. It does not undo completed fills.
- If the local engine exits, the supervisor restarts it and restores committed records. It reuses the workbench address when the port is available.
- Sleep, shutdown or a lost connection stops local processing. Expired paper instructions are never resubmitted at a new price.
- Optional Windows login startup begins after the current user signs in. It is not a system service that runs before login.

Docker is optional. A separately hosted executor still needs Codex, valid authentication, market data and persistent state. The ordinary WebUI container alone does not configure a Codex decision worker. Keep the research UI on localhost.

## Budgets and notices

Failed model attempts count toward the budget. Backtests have a total run budget; paper accounts have a daily budget. Transient connection errors receive bounded retries. Exhausted budgets, unavailable models and failed audits pause execution with a durable notice. Resume does not silently increase a budget or change the selected model.

Settings provides process controls, login startup and desktop-notification preferences. The notification center retains records even when operating-system settings suppress a popup. Model provenance records the requested model and the configuration returned by Codex app-server; this is not independent provider attestation. Completed backtests also receive a replay audit, which does not establish strategy efficacy.

To use the Skill, ask Codex to run a frozen strategy with a specified model, effort, date range and call budget in the background. The installed Skill's `references/background-execution.md` describes the real operation names.
