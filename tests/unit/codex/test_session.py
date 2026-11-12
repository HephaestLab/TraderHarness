from __future__ import annotations

import json
import threading
from types import SimpleNamespace

import pytest

from traderharness.agents.agent_card import AgentCard
from traderharness.agents.tool_agent import TOOL_DEFINITIONS
from traderharness.codex.gateway import DecisionGateway
from traderharness.codex.mcp_server import CONTROL_TOOL_NAMES, build_server
from traderharness.codex.session import CodexSessionManager
from traderharness.tools.catalog import ALL_TOOL_NAMES
from traderharness.tools.contracts import CURRENT_TOOL_CONTRACT_VERSION
from traderharness.tools.registry import ToolRegistry


class _FakeRunner:
    def __init__(self, config, run_id, gateway, artifact_dir):
        self.config = config
        self.run_id = run_id
        self.gateway = gateway
        self.artifact_dir = artifact_dir
        self.result_path = None
        self.error = None
        self.running = False
        self.started = False

    def start(self):
        self.started = True

    def stop(self):
        self.gateway.cancel("fake runner stopped")


@pytest.fixture(autouse=True)
def checked_dataset_for_protocol_fixtures(monkeypatch):
    # These tests exercise the gateway with an injected runner and no market files.
    # Real-data refusal is covered independently in test_data_preflight_gate.py.
    monkeypatch.setattr('traderharness.data.preflight.require_backtest_data', lambda *args: {'ready': True})


def test_create_backtest_loads_agent_card_without_llm_credentials(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path))
    monkeypatch.setattr(
        "traderharness.codex.session.load_card",
        lambda agent_id: AgentCard(id=agent_id, name="Agent", model="ignored-provider-model"),
    )
    manager = CodexSessionManager(runner_factory=_FakeRunner)

    state = manager.create_backtest(
        agent_ids=["agent-a"],
        start_date="2024-03-04",
        end_date="2024-03-04",
        initial_cash=1_000_000,
        mask_dates=True,
        mask_entities=True,
        codex_model="gpt-5.6",
        codex_reasoning_effort="high",
    )

    assert state["status"] == "created"
    assert state["agents"] == ["agent-a"]
    assert state["decision_provider"] == "codex_host"
    assert state["codex_model"] == "gpt-5.6"
    assert state["codex_reasoning_effort"] == "high"
    assert manager._runs[state["run_id"]].runner.config.codex_model == "gpt-5.6"
    assert "api_key" not in json.dumps(state).lower()


def test_new_manager_can_inspect_and_resume_frozen_run(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path))
    monkeypatch.setattr(
        "traderharness.codex.session.load_card", lambda id: AgentCard(id=id, name="Original", persona="frozen strategy")
    )
    first = CodexSessionManager(runner_factory=_FakeRunner)
    state = first.create_backtest(agent_ids=["a"], start_date="2024-03-04", end_date="2024-03-05")
    monkeypatch.setattr(
        "traderharness.codex.session.load_card", lambda id: AgentCard(id=id, name="Changed", persona="new strategy")
    )
    second = CodexSessionManager(runner_factory=_FakeRunner)
    restored = second.get_run_state(state["run_id"])
    assert restored["status"] == "interrupted"
    assert not second._runs[state["run_id"]].runner.started
    second.resume_run(run_id=state["run_id"])
    runner = second._runs[state["run_id"]].runner
    assert runner.started
    assert runner.config.agents[0]["persona"] == "frozen strategy"


def test_web_run_remains_discoverable_after_service_restart(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path))
    monkeypatch.setattr("traderharness.codex.session.load_card", lambda id: AgentCard(id=id, name="Original"))
    first = CodexSessionManager(runner_factory=_FakeRunner)
    run = first.create_backtest(agent_ids=["aa"], start_date="2024-03-04", end_date="2024-03-04",
        codex_models={"aa": {"model": "gpt-6-astra", "reasoning_effort": "high"}})
    second = CodexSessionManager(runner_factory=_FakeRunner)
    state = second.get_web_run(run["run_id"])
    assert state is not None
    assert state["codex_models"]["aa"]["model"] == "gpt-6-astra"
    assert second.list_web_runs()[0]["id"] == run["run_id"]
    assert not second._runs[run["run_id"]].runner.started


def test_tool_receipt_is_returned_even_if_next_turn_is_not_ready_after_restart(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path))
    monkeypatch.setattr("traderharness.codex.session.load_card", lambda id: AgentCard(id=id, name="Test"))
    first = CodexSessionManager(runner_factory=_FakeRunner)
    state = first.create_backtest(agent_ids=["aa"], start_date="2024-03-04", end_date="2024-03-04")
    gateway = first._runs[state["run_id"]].gateway
    worker = threading.Thread(
        target=lambda: gateway.exchange(
            agent_id="aa",
            messages=[],
            tools=[{"type": "function", "function": {"name": "get_portfolio"}}],
            phase={"phase": "pre_market"},
        )
    )
    worker.start()
    turn = gateway.wait_for_turn("aa", timeout=1)
    args = {
        "run_id": state["run_id"],
        "agent_id": "aa",
        "phase_token": turn["phase_token"],
        "request_id": "read-once",
        "tool_name": "get_portfolio",
        "arguments": {},
        "wait_seconds": 0,
    }
    receipt = first.call_agent_tool(**args)
    worker.join(1)
    assert receipt["accepted"] and receipt["pending"]
    second = CodexSessionManager(runner_factory=_FakeRunner)
    duplicate = second.call_agent_tool(**args)
    assert duplicate["accepted"] and duplicate["deduplicated"]


def test_call_agent_tool_returns_native_tool_result_and_next_phase(tmp_path):
    manager = CodexSessionManager(runner_factory=_FakeRunner)
    gateway = DecisionGateway(run_id="run-test", artifact_dir=tmp_path)
    manager._runs["run-test"] = SimpleNamespace(
        id="run-test",
        runner=_FakeRunner(None, "run-test", gateway, tmp_path),
        gateway=gateway,
        artifact_dir=tmp_path,
        agents=["agent-a"],
        created_at="now",
    )

    def environment() -> None:
        first = gateway.exchange(
            agent_id="agent-a",
            messages=[{"role": "system", "content": "first"}],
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
        )
        call_id = first["tool_calls"][0]["id"]
        gateway.exchange(
            agent_id="agent-a",
            messages=[
                {"role": "assistant", "content": "", "tool_calls": first["tool_calls"]},
                {
                    "role": "tool",
                    "tool_call_id": call_id,
                    "content": json.dumps({"success": True, "cash": 1_000_000}),
                },
            ],
            tools=[],
            phase={"date": "2024-03-04", "phase": "pre_market", "sub_window": None},
        )

    worker = threading.Thread(target=environment, daemon=True)
    worker.start()
    phase = gateway.wait_for_turn("agent-a", 0, 1.0)

    result = manager.call_agent_tool(
        run_id="run-test",
        agent_id="agent-a",
        phase_token=phase["phase_token"],
        tool_name="get_portfolio",
        arguments={},
        request_id="portfolio-1",
        wait_seconds=1.0,
    )

    assert result["success"] is True
    assert result["tool_result"] == {"success": True, "cash": 1_000_000}
    assert result["next_phase"]["revision"] == 2
    gateway.cancel("cleanup")
    worker.join(timeout=1)


def test_mcp_server_registers_control_plane_and_all_native_v5_tool_names(tmp_path):
    server = build_server(CodexSessionManager(runner_factory=_FakeRunner))

    names = {tool.name for tool in server._tool_manager.list_tools()}

    assert CONTROL_TOOL_NAMES <= names
    assert ALL_TOOL_NAMES <= names
    assert len(ALL_TOOL_NAMES) == 30
    assert {"get_workspace_state", "render_traderharness_workspace"} <= names

    registry = ToolRegistry(contract_version=CURRENT_TOOL_CONTRACT_VERSION)
    for definition in TOOL_DEFINITIONS:
        registry.register(definition)
    native = {item["name"]: item["input"] for item in registry.get_contract_catalog()}
    published = {tool.name: tool for tool in server._tool_manager.list_tools()}
    for name in ALL_TOOL_NAMES:
        assert published[name].parameters["properties"]["arguments"] == native[name]


def test_workspace_state_exposes_lightweight_result_and_rejects_path_escape(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path))
    result_root = tmp_path / "results"
    result_root.mkdir(parents=True)
    result_path = result_root / "20240801_120000_result.json"
    result_path.write_text(
        json.dumps(
            {
                "status": "done",
                "start_date": "2024-03-01",
                "end_date": "2024-03-08",
                "trading_days": 6,
                "config": {
                    "decision_provider": "codex_host",
                    "mask_dates": True,
                    "mask_entities": True,
                },
                "codex": {
                    "run_id": "run-finished",
                    "decision_provider": "codex_host",
                    "action_count": 17,
                    "replay_verified": True,
                },
                "agent_data": {
                    "agent-a": {
                        "metrics": {
                            "total_return_pct": 3.2,
                            "max_drawdown_pct": -1.1,
                            "sharpe_ratio": float("nan"),
                            "final_value": 1_032_000,
                        },
                        "equity_curve": [
                            ["2024-03-01", 1_000_000],
                            ["2024-03-08", 1_032_000],
                        ],
                        "trades": [
                            {
                                "trade_date": "2024-03-05",
                                "stock_code": "公司-001",
                                "side": "buy",
                                "quantity": 1000,
                                "price": 10.5,
                            }
                        ],
                        "trajectory": {"steps": []},
                    }
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    manager = CodexSessionManager(runner_factory=_FakeRunner)

    state = manager.get_workspace_state(result_file=result_path.name)

    assert state["success"] is True
    assert state["schema_version"] == 1
    assert state["runtime"]["capabilities"]["mcp_ui"] is True
    assert state["selected_result"]["file"] == result_path.name
    assert state["selected_result"]["agents"]["agent-a"]["metrics"]["total_return_pct"] == 3.2
    assert state["selected_result"]["agents"]["agent-a"]["metrics"]["sharpe_ratio"] is None
    assert len(state["selected_result"]["agents"]["agent-a"]["daily"]) == 2
    json.dumps(state, allow_nan=False)

    with pytest.raises(Exception, match="result_file"):
        manager.get_workspace_state(result_file="../outside.json")
