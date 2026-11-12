# Local setup

For a first look or a request to see what the project does, offer the recorded
[masking experiment](https://hephaestlab.github.io/TraderHarness/zh/masking-ab-showcase/).
It requires no installation, credentials, or dataset. Label it as a recorded
example; it is not a new Codex backtest. Strategy design also does not require
downloading market data.

## Inspect first

Resolve this installed Skill's `scripts/runtime.py` to an absolute path; invoke it with Python 3.10–3.12. A source checkout or plugin connection is not required.

1. Run `python SKILL/scripts/runtime.py doctor`. It locates a registered runtime, a nearby checkout virtual environment, the managed runtime, or the current interpreter.
2. If `runtime_ready=false`, run `python SKILL/scripts/runtime.py setup`. It installs a matching bundled wheel, checkout, or repository source in a managed virtual environment. For an unpublished build, use `--source CHECKOUT_OR_WHEEL`; do not claim an older PyPI release contains these changes.
3. Run `python SKILL/scripts/runtime.py start` and keep its localhost URL. A second call reuses the service.
4. Use `runtime.py call inspect_runtime` for data and Agent availability. Use `runtime.py operations` for operation parameters. Codex decisions require neither a separate provider key nor an MCP connection.

Fix the concrete dependency or interpreter issue reported by the helper; avoid reinstalling a working runtime. Setup downloads dependencies, and market data requires additional time and space. Strategy creation, version comparison and saved-result review do not require the full dataset.

A bundled Skill checks the exact included runtime version, even when two releases use the same tool contract. If an older service is still running, preserve its active runs first. Finish or explicitly checkpoint/pause them before stopping that service and starting the upgrade; use a separate state directory when the old run must continue uninterrupted. Do not silently stop it during setup.

When updating from a specific checkout or wheel, pass `setup --source CHECKOUT_OR_WHEEL`. This replaces the package code even if its version is unchanged; dependencies are resolved normally. Without an explicit source, a healthy matching runtime is reused.

## Data readiness

For selective inventory, coverage inspection and background repair, use
[data management](data-management.md). It shares the `/data` workbench's jobs,
including progress, failures, cancellation and retry.

Use the normal commands to inspect or prepare data:

```text
runtime.py data status
runtime.py data doctor --start YYYY-MM-DD --end YYYY-MM-DD
runtime.py data download --full
```

Downloading is needed only when coverage is missing. Never substitute synthetic data or a smaller universe for a requested real-data run.

Run the date-bounded data doctor before starting an experiment. The runtime's
file/directory presence flags alone do not establish coverage. State that the
first full dataset download can take time; never promise a seconds-long fresh
installation. A Codex-hosted decision uses the user's Codex allowance even
though it does not require a separate provider API key.

## Workbench

`start` returns the shared workbench URL; `call launch_full_workbench` can open a specific run or result. Display that URL through the host browser and verify the page. The optional plugin supports `render_traderharness_workspace` too. Keep the service on localhost. The environment waits when Codex leaves; a Skill alone is not a continuously running trading worker.
