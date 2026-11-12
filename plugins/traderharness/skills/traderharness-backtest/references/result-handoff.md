# Result handoff checklist

Before delivery, verify:

1. `get_run_state.status` is `complete` or intentionally `cancelled`.
2. `audit_run.passed` is true, or every finding is reported without qualification.
3. The action log and replay manifest paths exist and have SHA-256 values.
4. `open_result` returns a result file and localhost Results URL.
5. The result configuration says `decision_provider=codex_host` and contains no model provider API key.
6. Report masking mode, date range, initial cash, Agent Card ids, trading days, fills, return, drawdown, and other metrics relevant to the user's question.
7. Call generated cassettes “replay artifacts.” Only call replay “verified” after a no-model replay run has reproduced the result.

Do not present simulated performance as expected future performance or personalized investment advice.
