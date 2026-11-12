import pytest

from traderharness.codex.app_server import CodexExecutionError
from traderharness.codex.executor import ExecutorWorker
from traderharness.codex.executor_store import ExecutorStore


def job_store(tmp_path, *, maximum=3):
    store = ExecutorStore(tmp_path)
    job = store.create(
        "paper",
        "a" * 32,
        {"models": {"agent": {"model": "gpt-6-astra", "reasoning_effort": "high"}}, "max_calls": maximum},
    )
    return store, job


def test_restart_resubmits_identical_receipt_without_calling_model(tmp_path):
    store, job = job_store(tmp_path)
    arguments = {
        "account_id": "a" * 32,
        "execution_id": "old-execution",
        "phase_token": "original",
        "request_id": "same-request",
        "tool_name": "place_order",
        "arguments": {"quantity": 100},
    }
    store.update(job["id"], pending={"operation": "call_paper_tool", "arguments": arguments, "attempt": "one"})
    calls = []
    worker = ExecutorWorker(
        store,
        job["id"],
        rpc=lambda operation, arguments: (
            calls.append((operation, arguments))
            or {"success": True, "accepted": True, "pending": False, "deduplicated": True}
        ),
    )
    worker.submit_pending()
    assert calls == [("call_paper_tool", arguments)]
    assert store.get(job["id"])["pending"] is None


def test_old_live_window_is_discarded_without_translating_order_to_new_price(tmp_path):
    store, job = job_store(tmp_path)
    store.update(
        job["id"], pending={"operation": "call_paper_tool", "arguments": {"request_id": "old"}, "attempt": "one"}
    )
    calls = []

    def expired(operation, arguments):
        calls.append(arguments)
        raise CodexExecutionError("paper_execution_replaced", "Old context")

    worker = ExecutorWorker(store, job["id"], rpc=expired)
    worker.submit_pending()
    assert calls == [{"request_id": "old"}]
    assert store.get(job["id"])["pending"] is None
    assert store.get(job["id"])["last_discard_reason"] == "paper_execution_replaced"


def test_pausing_during_model_call_does_not_submit_action(tmp_path):
    store, job = job_store(tmp_path)

    class Model:
        def decide(self, visible, **kwargs):
            store.control(job["id"], "paused")
            return {
                "tool_name": "place_order",
                "arguments": {"quantity": 100},
                "decision_summary": "buy",
                "provenance": {},
                "usage": None,
                "raw_answer": "{}",
            }

    calls = []
    worker = ExecutorWorker(store, job["id"], rpc=lambda *args: calls.append(args))
    worker.client = Model()
    worker.decide(
        {
            "agent_id": "agent",
            "date": "2026-09-07",
            "execution_id": "execution",
            "phase_token": "p",
            "revision": 1,
            "messages": [],
            "tool_contracts": [],
        }
    )
    assert calls == []
    assert not store.get(job["id"]).get("pending")


def test_failed_model_attempts_also_count_against_budget_after_restart(tmp_path):
    store, job = job_store(tmp_path, maximum=1)
    store.update(job["id"], attempts={"2026-09-07": 1})
    worker = ExecutorWorker(ExecutorStore(tmp_path), job["id"])
    with pytest.raises(CodexExecutionError, match="call_budget_exhausted"):
        worker.decide({"agent_id": "agent", "date": "2026-09-07", "phase_token": "p"})
