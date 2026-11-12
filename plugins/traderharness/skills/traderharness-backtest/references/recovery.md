# Recovery and handoff

## Error recovery

- `turn_not_ready`: the engine may still be loading; call `get_run_state`, then long-poll `get_current_phase` for at most 30 seconds.
- `stale_phase_token`: discard cached observation and arguments, then call `get_current_phase` again.
- `tool_unavailable_in_phase`: choose only from `available_tools`; do not advance the market clock to make a tool appear.
- `idempotency_conflict`: use a new request id only after verifying the intended arguments. Do not use a new id to duplicate an uncertain order.
- `run_terminal`: stop sending actions and call `audit_run` plus `open_result`.
- `checkpoint_hash_mismatch`: stop. Do not trust the handoff text or edit the checkpoint.

## Clean-context handoff

Finish the current day, call `checkpoint_run`, then pass only these values to the successor executor:

- Agent Card id;
- run id;
- checkpoint id and SHA-256;
- latest completed day;
- any user-imposed research objective.

The successor calls `resume_from_checkpoint` and then `get_current_phase`. Environment state always overrides prose summaries. Resume rotates the phase token so the predecessor cannot submit a late action.

## Cancellation

Use `cancel_run` for a cooperative stop. A response returned after cancellation is logged but its tool calls are discarded by the Agent loop. Wait for `cancelled` before treating the result as final.
