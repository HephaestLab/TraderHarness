from __future__ import annotations

import asyncio
import json
import threading
from datetime import date
from types import SimpleNamespace

import pytest

from traderharness.codex.client import ExternalDecisionClient
from traderharness.codex.gateway import DecisionGateway, ExternalProtocolError


def test_gateway_restart_preserves_log_sequence_and_rejects_old_executor(tmp_path):
    gateway = DecisionGateway(run_id="run-test", artifact_dir=tmp_path)
    messages = [{"role": "system", "content": "frozen"}]
    phase = {"date": "2024-03-04", "phase": "pre_market"}
    worker = threading.Thread(target=lambda: gateway.exchange(agent_id="a", messages=messages, tools=[], phase=phase))
    worker.start()
    turn = gateway.wait_for_turn("a", timeout=1)
    response = {"role": "assistant", "content": "recorded decision"}
    accepted = gateway.submit_response(
        agent_id="a", phase_token=turn["phase_token"], request_id="one", response=response
    )
    worker.join(1)
    gateway.record_sanitized_exchange(agent_id="a", messages=messages, tools=[], output=response)
    previous = gateway.actions_path.read_bytes()
    restored = DecisionGateway(run_id="run-test", artifact_dir=tmp_path, recover=True)
    assert restored.actions_path.read_bytes() == previous
    assert restored.snapshot()["status"] == "interrupted"
    duplicate = restored.submit_response(
        agent_id="a", phase_token=turn["phase_token"], request_id="one", response=response
    )
    assert duplicate == {**accepted, "deduplicated": True}
    with pytest.raises(ExternalProtocolError, match="stale"):
        restored.submit_response(agent_id="a", phase_token=turn["phase_token"], request_id="two", response=response)
    assert restored.recovery_decisions()[0]["output"] == response
    restored.begin_recovery()
    next_worker = threading.Thread(
        target=lambda: restored.exchange(agent_id="a", messages=messages, tools=[], phase=phase)
    )
    next_worker.start()
    next_turn = restored.wait_for_turn("a", timeout=1)
    assert next_turn["revision"] > turn["revision"]
    assert next_turn["phase_token"] != turn["phase_token"]
    restored.cancel("test cleanup")
    next_worker.join(1)
    records = [json.loads(line) for line in restored.actions_path.read_text(encoding="utf-8").splitlines()]
    assert [item["sequence"] for item in records] == list(range(1, len(records) + 1))


def test_response_write_failure_never_delivers_an_order(tmp_path, monkeypatch):
    gateway = DecisionGateway(run_id="run-test", artifact_dir=tmp_path)
    delivered = []
    worker = threading.Thread(
        target=lambda: delivered.append(
            gateway.exchange(agent_id="a", messages=[], tools=[], phase={"phase": "pre_market"})
        )
    )
    worker.start()
    turn = gateway.wait_for_turn("a", timeout=1)

    def fail_write(*args):
        raise OSError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(gateway, "_append_action", fail_write)
        with pytest.raises(OSError, match="disk full"):
            gateway.submit_response(
                agent_id="a",
                phase_token=turn["phase_token"],
                request_id="one",
                response={"role": "assistant", "content": "must not execute"},
            )
        assert gateway._turns["a"].response is None
    gateway.cancel("cleanup")
    worker.join(1)
    assert delivered == [{"role": "assistant", "content": "Run cancelled by the user."}]


@pytest.mark.asyncio
async def test_recovery_client_replays_only_matching_committed_prefix(tmp_path):
    from traderharness.trajectory.replay import request_fingerprint

    gateway = DecisionGateway(run_id="run-test", artifact_dir=tmp_path)
    messages = [{"role": "system", "content": "masked historical view"}]
    output = {"role": "assistant", "content": "sanitized decision"}
    entry = {
        "date": "2024-03-04",
        "phase": "pre_market",
        "sub_window": None,
        "observation_digest": "sha256:" + request_fingerprint(messages, []),
        "output": output,
    }
    client = ExternalDecisionClient(agent_id="a", gateway=gateway, recovery_decisions=[entry])
    client.prepare_turn(_phase_ctx())
    with pytest.raises(ExternalProtocolError, match="match"):
        await client.chat([{"role": "system", "content": "changed"}], tools=[])
    assert await client.chat(messages, tools=[]) == output
    assert client._response_is_sanitized
    client.record_replay_call(messages=messages, tools=[], output=output)
    assert gateway.snapshot()["action_count"] == 0
    assert client.recovery_remaining == 0


def _phase_ctx(*, phase: str = "pre_market", sub_window: str | None = None):
    return SimpleNamespace(
        current_date=date(2024, 3, 4),
        current_phase=phase,
        _current_sub_window=sub_window,
    )


@pytest.mark.asyncio
async def test_external_client_publishes_frozen_turn_and_accepts_response(tmp_path):
    gateway = DecisionGateway(run_id="run-test", artifact_dir=tmp_path)
    client = ExternalDecisionClient(agent_id="agent-a", gateway=gateway)
    client.prepare_turn(_phase_ctx())

    task = asyncio.create_task(
        client.chat(
            messages=[{"role": "system", "content": "masked observation"}],
            tools=[
                {
                    "type": "function",
                    "function": {
                        "name": "get_portfolio",
                        "description": "Read the portfolio.",
                        "parameters": {
                            "type": "object",
                            "properties": {},
                            "additionalProperties": False,
                        },
                    },
                }
            ],
        )
    )
    turn = await asyncio.to_thread(gateway.wait_for_turn, "agent-a", 0, 1.0)

    assert turn["phase"] == "pre_market"
    assert turn["messages"][-1]["content"] == "masked observation"
    assert turn["available_tools"] == ["get_portfolio"]
    assert turn["observation_digest"].startswith("sha256:")

    accepted = gateway.submit_response(
        agent_id="agent-a",
        phase_token=turn["phase_token"],
        request_id="request-1",
        response={"role": "assistant", "content": "观察完成"},
    )
    response = await asyncio.wait_for(task, 1.0)

    assert accepted["accepted"] is True
    assert response == {"role": "assistant", "content": "观察完成"}
    assert (tmp_path / "actions.jsonl").is_file()


def test_stale_tokens_and_idempotency_are_enforced(tmp_path):
    gateway = DecisionGateway(run_id="run-test", artifact_dir=tmp_path)
    result: dict = {}

    def exchange() -> None:
        result["response"] = gateway.exchange(
            agent_id="agent-a",
            messages=[{"role": "system", "content": "observation"}],
            tools=[],
            phase={"date": "2024-03-04", "phase": "pre_market", "sub_window": None},
        )

    worker = threading.Thread(target=exchange, daemon=True)
    worker.start()
    turn = gateway.wait_for_turn("agent-a", 0, 1.0)

    with pytest.raises(ExternalProtocolError) as stale:
        gateway.submit_response(
            agent_id="agent-a",
            phase_token="wrong-token",
            request_id="request-1",
            response={"role": "assistant", "content": "x"},
        )
    assert stale.value.code == "stale_phase_token"

    first = gateway.submit_response(
        agent_id="agent-a",
        phase_token=turn["phase_token"],
        request_id="request-1",
        response={"role": "assistant", "content": "same"},
    )
    duplicate = gateway.submit_response(
        agent_id="agent-a",
        phase_token=turn["phase_token"],
        request_id="request-1",
        response={"role": "assistant", "content": "same"},
    )

    assert duplicate == {**first, "deduplicated": True}
    with pytest.raises(ExternalProtocolError) as conflict:
        gateway.submit_response(
            agent_id="agent-a",
            phase_token=turn["phase_token"],
            request_id="request-1",
            response={"role": "assistant", "content": "different"},
        )
    assert conflict.value.code == "idempotency_conflict"
    worker.join(timeout=1)
    assert result["response"]["content"] == "same"


def test_only_tools_exposed_by_current_turn_can_be_submitted(tmp_path):
    gateway = DecisionGateway(run_id="run-test", artifact_dir=tmp_path)
    worker = threading.Thread(
        target=lambda: gateway.exchange(
            agent_id="agent-a",
            messages=[],
            tools=[
                {
                    "type": "function",
                    "function": {
                        "name": "get_portfolio",
                        "description": "Read portfolio",
                        "parameters": {"type": "object", "properties": {}},
                    },
                }
            ],
            phase={"date": "2024-03-04", "phase": "open_window", "sub_window": "open_1"},
        ),
        daemon=True,
    )
    worker.start()
    turn = gateway.wait_for_turn("agent-a", 0, 1.0)

    with pytest.raises(ExternalProtocolError) as unavailable:
        gateway.submit_tool(
            agent_id="agent-a",
            phase_token=turn["phase_token"],
            request_id="request-1",
            tool_name="place_order",
            arguments={},
        )

    assert unavailable.value.code == "tool_unavailable_in_phase"
    gateway.cancel("test cleanup")
    worker.join(timeout=1)


def test_tool_submission_is_idempotent_even_after_the_phase_token_is_consumed(tmp_path):
    gateway = DecisionGateway(run_id="run-test", artifact_dir=tmp_path)
    worker = threading.Thread(
        target=lambda: gateway.exchange(
            agent_id="agent-a",
            messages=[],
            tools=[
                {
                    "type": "function",
                    "function": {
                        "name": "get_portfolio",
                        "description": "Read portfolio",
                        "parameters": {"type": "object", "properties": {}},
                    },
                }
            ],
            phase={"date": "2024-03-04", "phase": "pre_market", "sub_window": None},
        ),
        daemon=True,
    )
    worker.start()
    turn = gateway.wait_for_turn("agent-a", 0, 1.0)
    kwargs = {
        "agent_id": "agent-a",
        "phase_token": turn["phase_token"],
        "request_id": "portfolio-1",
        "tool_name": "get_portfolio",
        "arguments": {},
    }

    first = gateway.submit_tool(**kwargs)
    duplicate = gateway.submit_tool(**kwargs)

    assert duplicate["deduplicated"] is True
    assert duplicate["tool_call_id"] == first["tool_call_id"]
    gateway.cancel("cleanup")
    worker.join(timeout=1)
