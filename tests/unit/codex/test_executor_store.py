import pytest

from traderharness.codex.executor_store import ExecutorStore


def test_job_definition_is_idempotent_and_model_cannot_drift(tmp_path):
    store = ExecutorStore(tmp_path)
    config = {"models": {"agent": {"model": "gpt-5.6-sol", "reasoning_effort": "low"}}, "max_calls": 10}
    job = store.create("backtest", "run_abc", config)
    assert store.create("backtest", "run_abc", config)["id"] == job["id"]
    assert job["desired"] == "running"
    with pytest.raises(ValueError, match="configuration"):
        store.create("backtest", "run_abc", {**config, "max_calls": 20})
    store.control(job["id"], "paused")
    recovered = ExecutorStore(tmp_path).get(job["id"])
    assert recovered["desired"] == "paused"
    assert recovered["config"] == config


def test_committed_native_answer_survives_restart_before_submit(tmp_path):
    store = ExecutorStore(tmp_path)
    job = store.create("paper", "a" * 32, {"models": {}, "max_calls": 3})
    pending = {"request_id": "stable-123", "phase_token": "opaque", "arguments": {"quantity": 100}}
    store.update(job["id"], status="submitting", pending=pending, attempts={"2026-09-07": 1})
    recovered = ExecutorStore(tmp_path).get(job["id"])
    assert recovered["pending"] == pending
    assert recovered["attempts"] == {"2026-09-07": 1}
    assert "phase_token" not in str(store.public(recovered))
    assert "pending" not in store.public(recovered)


def test_notifications_are_deduplicated_and_acknowledged(tmp_path):
    store = ExecutorStore(tmp_path)
    first = store.notify("job-1:login", title="需要登录", message="请重新登录 Codex", target="/settings")
    second = store.notify("job-1:login", title="需要登录", message="请重新登录 Codex", target="/settings")
    assert first["id"] == second["id"]
    assert len(store.notifications()) == 1
    store.acknowledge(first["id"])
    assert store.notifications()[0]["read"] is True
    with pytest.raises(ValueError):
        store.acknowledge("../../outside")


def test_job_ids_cannot_escape_storage_and_corruption_is_not_autorun(tmp_path):
    store = ExecutorStore(tmp_path)
    with pytest.raises(ValueError):
        store.get("../outside")
    job = store.create("paper", "a" * 32, {"models": {}, "max_calls": 3})
    (store.directory(job["id"]) / "definition.json").write_text("bad json", encoding="utf-8")
    listed = store.list()
    assert listed[0]["status"] == "corrupt"
    assert listed[0]["desired"] == "paused"
