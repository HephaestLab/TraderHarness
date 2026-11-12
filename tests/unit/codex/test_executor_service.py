from types import SimpleNamespace

import pytest

from traderharness.codex.executor_service import ExecutorService
from traderharness.codex.executor_store import ExecutorStore


def service(tmp_path):
    calls = []
    manager = SimpleNamespace(create_backtest=lambda **kwargs: calls.append(kwargs) or {"run_id": "run_123"})
    instance = ExecutorService(
        manager, store=ExecutorStore(tmp_path), launcher=lambda: {"running": True, "detached": True}
    )
    instance.models = lambda **kwargs: {
        "available": True,
        "models": [
            {"id": "gpt-5.6-sol", "efforts": ["low", "high"], "default_effort": "low"},
            {"id": "gpt-6-astra", "efforts": ["high"], "default_effort": "high"},
        ],
    }
    return instance, calls


def test_background_launch_validates_model_before_starting_environment(tmp_path):
    instance, calls = service(tmp_path)
    with pytest.raises(ValueError, match="model_unavailable"):
        instance.start_backtest(
            agent_ids=["agent"],
            start_date="2024-03-14",
            end_date="2024-03-14",
            models={"agent": {"model": "not-available", "reasoning_effort": "high"}},
        )
    assert calls == []
    assert instance.store.list() == []


def test_each_agent_gets_its_frozen_model_and_job_survives_service_recreation(tmp_path):
    instance, calls = service(tmp_path)
    choices = {
        "a": {"model": "gpt-5.6-sol", "reasoning_effort": "low"},
        "b": {"model": "gpt-6-astra", "reasoning_effort": "high"},
    }
    result = instance.start_backtest(
        agent_ids=["a", "b"],
        start_date="2024-03-14",
        end_date="2024-03-14",
        models=choices,
        max_decision_calls=12,
        request_id="one-click",
    )
    assert calls[0]["codex_models"] == choices
    assert calls[0]["request_id"] == "one-click"
    stored = ExecutorStore(tmp_path).get(result["executor"]["id"])
    assert stored["config"]["models"] == choices
    assert stored["config"]["max_calls"] == 12
    assert stored["desired"] == "running"


def test_missing_agent_configuration_does_not_inherit_another_agents_model(tmp_path):
    instance, calls = service(tmp_path)
    with pytest.raises(ValueError, match="每个策略"):
        instance.start_backtest(
            agent_ids=["a", "b"], start_date="2024-03-14", end_date="2024-03-14", models={"a": {"model": "gpt-5.6-sol"}}
        )
    assert calls == []


def test_pause_records_intent_before_environment_control(tmp_path):
    instance, _ = service(tmp_path)
    job = instance.store.create("backtest", "run_1", {"models": {}, "max_calls": 3})
    observed = []
    instance.manager.pause_run = lambda **kwargs: observed.append(instance.store.get(job["id"])["desired"])
    instance.control(job["id"], "pause")
    assert observed == ["paused"]


def test_resume_prepares_environment_before_publishing_running_intent(tmp_path):
    instance, _ = service(tmp_path)
    job = instance.store.create("backtest", "run_1", {"models": {}, "max_calls": 3})
    instance.store.control(job["id"], "paused")
    observed = []
    instance.manager.resume_run = lambda **kwargs: observed.append(instance.store.get(job["id"])["desired"])
    instance.control(job["id"], "resume")
    assert observed == ["paused"]
    assert instance.store.get(job["id"])["desired"] == "running"
