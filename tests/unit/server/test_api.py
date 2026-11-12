import json
from collections.abc import AsyncIterator
from pathlib import Path

from fastapi.testclient import TestClient

from traderharness.server.app import create_app


class FakeRunManager:
    def __init__(self):
        self.started = []
        self.cancelled = []

    def start(self, request):
        self.started.append(request)
        return {
            "id": "run-1",
            "status": "running",
            "created_at": "2026-07-17T00:00:00Z",
        }

    def get(self, run_id):
        if run_id != "run-1":
            return None
        return {
            "id": run_id,
            "status": "running",
            "created_at": "2026-07-17T00:00:00Z",
        }

    def list(self):
        return [self.get("run-1")]

    def cancel(self, run_id):
        if run_id != "run-1":
            return False
        self.cancelled.append(run_id)
        return True

    async def events(self, run_id) -> AsyncIterator[dict]:
        if run_id != "run-1":
            return
        yield {"sequence": 1, "type": "phase_change", "data": {"phase": "pre_market"}}
        yield {"sequence": 2, "type": "run_end", "data": {"trading_days": 1}}


class FakePaperManager:
    def __init__(self):
        self.started = []
        self.cancelled = []
        self.artifacts = {}

    def start(self, request):
        self.started.append(request)
        return {
            "id": "paper-1",
            "status": "running",
            "agent_id": request.agent_ids[0],
            "agent_ids": request.agent_ids,
            "session_date": request.session_date,
        }

    def get(self, session_id):
        if session_id != "paper-1":
            return None
        return {
            "id": "paper-1",
            "status": "running",
            "agent_id": "momentum-dragon",
            "session_date": "2026-08-21",
        }

    def list(self):
        return [self.get("paper-1")]

    def cancel(self, session_id):
        if session_id != "paper-1":
            return False
        self.cancelled.append(session_id)
        return True

    async def events(self, session_id):
        if session_id != "paper-1":
            return
        yield {"sequence": 1, "type": "paper_clock", "data": {"phase": "open_1"}}
        yield {"sequence": 2, "type": "run_end", "data": {"trading_days": 1}}

    def artifact_path(self, session_id, name):
        return self.artifacts.get((session_id, name))


class FakeCodexWebManager:
    def __init__(self):
        self.cancelled = []

    def list_web_runs(self):
        return [self.get_web_run("run_codex")]

    def get_web_run(self, run_id):
        if run_id != "run_codex":
            return None
        return {
            "id": run_id,
            "status": "running",
            "created_at": "2026-08-26T00:00:00Z",
            "agents": ["dragon"],
            "event_count": 2,
            "decision_provider": "codex_host",
        }

    def cancel_web_run(self, run_id):
        if run_id != "run_codex":
            return False
        self.cancelled.append(run_id)
        return True

    async def web_events(self, run_id):
        if run_id != "run_codex":
            return
        yield {
            "sequence": 1,
            "type": "phase_change",
            "ts": 1,
            "data": {"agent_id": "dragon", "phase": "open_1"},
        }
        yield {
            "sequence": 2,
            "type": "tool_call",
            "ts": 2,
            "data": {"agent_id": "dragon", "tool": "get_kline"},
        }


def _client(tmp_path: Path) -> TestClient:
    dataset = tmp_path / "dataset"
    dataset.mkdir()
    (dataset / "daily.parquet").write_bytes(b"present")
    results = tmp_path / "results"
    results.mkdir()
    agents = tmp_path / "agents"
    return TestClient(
        create_app(
            run_manager=FakeRunManager(),
            dataset_path=dataset,
            results_path=results,
            agents_path=agents,
        )
    )


def test_health_and_runtime_status_do_not_expose_secrets(tmp_path, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "secret-value")
    with _client(tmp_path) as client:
        assert client.get("/api/health").json() == {
            "status": "ok",
            "service": "traderharness",
        }
        status = client.get("/api/status").json()

    assert status["dataset"]["daily"] is True
    assert status["providers"]["deepseek_configured"] is True
    assert status["providers"]["codex_host_available"] is False
    assert "secret-value" not in json.dumps(status)


def test_codex_workbench_advertises_host_without_a_provider_key(tmp_path, monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    with TestClient(
        create_app(
            run_manager=FakeRunManager(),
            codex_manager=FakeCodexWebManager(),
            dataset_path=tmp_path / "dataset",
            results_path=tmp_path / "results",
            agents_path=tmp_path / "agents",
        )
    ) as client:
        status = client.get("/api/status").json()
    assert status["providers"]["codex_host_available"] is True
    assert status["providers"]["deepseek_configured"] is False


def test_compiled_react_app_and_spa_routes_are_served(tmp_path):
    with _client(tmp_path) as client:
        root = client.get("/")
        nested = client.get("/results")
        missing_api = client.get("/api/not-a-route")

    assert root.status_code == 200
    assert nested.status_code == 200
    assert "<title>TraderHarness 交易智能体研究台</title>" in root.text
    assert missing_api.status_code == 404


def test_agent_card_crud(tmp_path):
    with _client(tmp_path) as client:
        created = client.post(
            "/api/agents",
            json={
                "id": "trend-agent",
                "name": "Trend Agent",
                "persona": "只做确认趋势",
                "model": "deepseek-chat",
                "initial_cash": 1000000,
                "max_positions": 4,
                "max_position_pct": 25,
            },
        )
        assert created.status_code == 201
        assert client.get("/api/agents").json()[0]["id"] == "trend-agent"

        updated = client.put(
            "/api/agents/trend-agent",
            json={
                "id": "trend-agent",
                "name": "Trend Agent v2",
                "persona": "等待量价确认",
                "model": "deepseek-chat",
                "initial_cash": 1000000,
                "max_positions": 3,
                "max_position_pct": 20,
            },
        )
        assert updated.status_code == 200
        assert updated.json()["name"] == "Trend Agent v2"
        assert client.delete("/api/agents/trend-agent").status_code == 204
        assert client.get("/api/agents").json() == []


def test_strategy_versions_api_preserves_parent_and_compares_changes(tmp_path):
    with _client(tmp_path) as client:
        first = client.post(
            "/api/strategies/versions",
            json={
                "card_data": {"id": "breakout", "name": "Breakout", "persona": "Buy breakouts"},
                "hypothesis": "initial hypothesis",
            },
        )
        assert first.status_code == 201
        parent = first.json()["card"]
        second = client.post(
            "/api/strategies/versions",
            json={
                "parent_id": parent["id"],
                "card_data": {"max_position_pct": 20},
                "hypothesis": "reduce concentration",
            },
        )
        assert second.status_code == 201
        child = second.json()["card"]
        comparison = client.get("/api/strategies/compare", params={"left_id": parent["id"], "right_id": child["id"]})
        assert comparison.json()["changes"] == [{"field": "max_position_pct", "before": 25.0, "after": 20.0}]
        assert client.get("/api/strategies/" + parent["id"]).json()["card"] == parent
        assert client.delete("/api/agents/" + parent["id"]).status_code == 409


def test_agent_tool_catalog_and_protected_allowlist(tmp_path):
    with _client(tmp_path) as client:
        catalog = client.get("/api/tools")
        created = client.post(
            "/api/agents",
            json={
                "id": "focused-agent",
                "name": "Focused Agent",
                "description": "只使用必要的价格研究工具。",
                "persona": "只在价格结构明确时交易。",
                "strategy_tags": ["focused", "price-action"],
                "risk_profile": "balanced",
                "holding_period": "3-10 trading days",
                "model": "deepseek-chat",
                "initial_cash": 1000000,
                "max_positions": 3,
                "max_position_pct": 25,
                "allowed_tools": ["get_kline"],
            },
        )

    assert catalog.status_code == 200
    tool_map = {item["name"]: item for item in catalog.json()}
    assert tool_map["place_order"]["required"] is True
    assert tool_map["execute_code"]["category"] == "quant"
    assert created.status_code == 201
    allowed = set(created.json()["allowed_tools"])
    assert {"get_kline", "get_portfolio", "get_position", "place_order", "finish_day"} <= allowed
    assert "execute_code" not in allowed


def test_results_list_and_detail_reject_path_traversal(tmp_path):
    client = _client(tmp_path)
    results = tmp_path / "results"
    (results / "20260717_result.json").write_text(
        json.dumps({"status": "done", "agent_data": {}}),
        encoding="utf-8",
    )
    with client:
        listed = client.get("/api/results")
        assert listed.status_code == 200
        assert listed.json()[0]["file"] == "20260717_result.json"
        assert client.get("/api/results/20260717_result.json").status_code == 200
        assert client.get("/api/results/..%2Fsecret.json").status_code == 400


def test_delete_result_removes_artifact_and_clears_caches(tmp_path):
    client = _client(tmp_path)
    results = tmp_path / "results"
    path = results / "20260720_result.json"
    path.write_text(
        json.dumps({"status": "done", "agent_data": {}}),
        encoding="utf-8",
    )

    with client:
        # Populate both caches before deletion.
        assert client.get("/api/results").json()[0]["file"] == "20260720_result.json"
        assert client.get("/api/results/20260720_result.json").status_code == 200

        deleted = client.delete("/api/results/20260720_result.json")
        assert deleted.status_code == 204
        assert not path.exists()
        assert client.get("/api/results/20260720_result.json").status_code == 404
        assert client.get("/api/results/20260720_result.json/analysis").status_code == 404
        assert client.get("/api/results").json() == []


def test_delete_result_rejects_invalid_filenames(tmp_path):
    client = _client(tmp_path)
    results = tmp_path / "results"
    (results / "20260720_result.json").write_text(
        json.dumps({"status": "done", "agent_data": {}}),
        encoding="utf-8",
    )

    with client:
        assert client.delete("/api/results/..%2Fsecret_result.json").status_code == 400
        assert client.delete("/api/results/foo.txt").status_code == 400

    # Nothing was deleted by the rejected requests.
    assert (results / "20260720_result.json").is_file()


def test_delete_result_returns_404_for_missing_file(tmp_path):
    with _client(tmp_path) as client:
        assert client.delete("/api/results/20990101_result.json").status_code == 404


def test_results_list_summarizes_multi_agent_runs_without_only_showing_the_first(tmp_path):
    client = _client(tmp_path)
    results = tmp_path / "results"
    (results / "20260718_result.json").write_text(
        json.dumps(
            {
                "status": "done",
                "start_date": "2024-03-14",
                "end_date": "2024-03-15",
                "trading_days": 2,
                "agent_data": {
                    "momentum": {
                        "equity_curve": [["2024-03-14", 990_000]],
                        "metrics": {"total_return_pct": -1.0, "sharpe_ratio": -0.4},
                        "trades": [],
                    },
                    "contrarian": {
                        "equity_curve": [["2024-03-14", 1_040_000]],
                        "metrics": {"total_return_pct": 4.0, "sharpe_ratio": 1.8},
                        "trades": [],
                    },
                },
            }
        ),
        encoding="utf-8",
    )

    with client:
        listed = client.get("/api/results").json()

    summary = next(item for item in listed if item["file"] == "20260718_result.json")
    assert summary["agent_count"] == 2
    assert "metrics" not in summary  # would misleadingly imply a single agent
    assert summary["best_return"] == 4.0
    assert summary["best_agent_id"] == "contrarian"
    agent_ids = {agent["agent_id"] for agent in summary["agents"]}
    assert agent_ids == {"momentum", "contrarian"}


def test_results_summary_cache_serves_hits_and_invalidates_on_mtime_change(tmp_path):
    """Listing results must not re-parse unchanged (potentially huge) artifacts
    on every request, but must pick up rewritten files immediately."""
    import os

    client = _client(tmp_path)
    results = tmp_path / "results"
    path = results / "20260718_result.json"

    def write(return_pct: float, mtime: float) -> None:
        path.write_text(
            json.dumps(
                {
                    "status": "done",
                    "trading_days": 1,
                    "agent_data": {
                        "agent": {
                            "equity_curve": [["2024-03-14", 1_000_000]],
                            "metrics": {"total_return_pct": return_pct},
                            "trades": [],
                        }
                    },
                }
            ),
            encoding="utf-8",
        )
        os.utime(path, (mtime, mtime))

    with client:
        write(1.5, 1_000_000_000)
        first = client.get("/api/results").json()

        # Same mtime -> summary must come from cache, not a fresh parse.
        import traderharness.server.app as server_app

        original_summary = server_app._result_summary

        def fail_if_called(path):
            raise AssertionError("cache miss: _result_summary re-ran for unchanged file")

        server_app._result_summary = fail_if_called
        try:
            cached = client.get("/api/results").json()
        finally:
            server_app._result_summary = original_summary

        write(9.9, 2_000_000_000)
        refreshed = client.get("/api/results").json()

    assert first[0]["metrics"]["total_return_pct"] == 1.5
    assert cached == first
    assert refreshed[0]["metrics"]["total_return_pct"] == 9.9


def test_result_analysis_is_cached_until_the_artifact_changes(tmp_path):
    import os

    client = _client(tmp_path)
    results = tmp_path / "results"
    path = results / "20260718_result.json"

    def write(equity: float, mtime: float) -> None:
        path.write_text(
            json.dumps(
                {
                    "status": "done",
                    "agent_data": {
                        "agent": {
                            "equity_curve": [["2024-03-14", equity]],
                            "trades": [],
                            "trajectory": {"steps": []},
                        }
                    },
                }
            ),
            encoding="utf-8",
        )
        os.utime(path, (mtime, mtime))

    import traderharness.server.app as server_app

    with client:
        write(101.0, 1_000_000_000)
        first = client.get("/api/results/20260718_result.json/analysis").json()

        original_build = server_app.build_result_analysis

        def fail_if_called(*args, **kwargs):
            raise AssertionError("cache miss: analysis re-ran for unchanged file")

        server_app.build_result_analysis = fail_if_called
        try:
            again = client.get("/api/results/20260718_result.json/analysis").json()
        finally:
            server_app.build_result_analysis = original_build

        write(202.0, 2_000_000_000)
        refreshed = client.get("/api/results/20260718_result.json/analysis").json()

    assert first["agents"]["agent"]["daily"][0]["equity"] == 101.0
    assert again == first
    assert refreshed["agents"]["agent"]["daily"][0]["equity"] == 202.0


def test_result_analysis_endpoint_returns_normalized_dossier(tmp_path):
    client = _client(tmp_path)
    results = tmp_path / "results"
    (results / "20260717_result.json").write_text(
        json.dumps(
            {
                "status": "done",
                "agent_data": {
                    "agent": {
                        "equity_curve": [["2024-03-14", 101]],
                        "trades": [],
                        "trajectory": {"steps": []},
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    with client:
        response = client.get("/api/results/20260717_result.json/analysis")
        invalid = client.get("/api/results/..%2Fsecret.json/analysis")

    assert response.status_code == 200
    assert response.json()["agents"]["agent"]["daily"][0]["equity"] == 101
    assert invalid.status_code == 400


def test_result_analysis_summary_defers_bulk_evidence_but_keeps_trade_review(tmp_path):
    client = _client(tmp_path)
    results = tmp_path / "results"
    document = {
        "status": "done",
        "agent_data": {
            "agent": {
                "equity_curve": [["2024-03-14", 101]],
                "trades": [
                    {
                        "trade_date": "2024-03-14",
                        "stock_code": "000777",
                        "action": "buy",
                        "price": 10.5,
                        "quantity": 100,
                    }
                ],
                "trajectory": {
                    "steps": [
                        {
                            "date": "2024-03-14",
                            "step": 1,
                            "type": "assistant",
                            "data": {
                                "phase": "open_window",
                                "content": "建立仓位",
                                "reasoning_content": "量价确认",
                            },
                        },
                        {
                            "date": "2024-03-14",
                            "step": 2,
                            "type": "tool_call",
                            "data": {
                                "name": "place_order",
                                "args": {"stock_code": "000777", "action": "buy"},
                                "result": {"success": True},
                            },
                        },
                    ]
                },
            }
        },
    }
    (results / "20260717_result.json").write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")

    with client:
        summary = client.get("/api/results/20260717_result.json/analysis?detail=summary").json()
        full = client.get("/api/results/20260717_result.json/analysis?detail=full").json()

    compact_agent = summary["agents"]["agent"]
    assert summary["detail"] == "summary"
    assert compact_agent["days"] == []
    assert compact_agent["decisions"] == []
    assert compact_agent["tools"] == []
    assert compact_agent["securities"] == {}
    review = compact_agent["trade_reviews"][0]
    assert review["decisions"][0]["reasoning"] == "量价确认"
    assert review["order_tool"]["name"] == "place_order"

    assert full["detail"] == "full"
    assert full["agents"]["agent"]["decisions"][0]["content"] == "建立仓位"
    assert full["agents"]["agent"]["tools"][0]["name"] == "place_order"


def test_masked_summary_sidecar_skips_expensive_entity_reconstruction(tmp_path, monkeypatch):
    import traderharness.server.app as server_app
    from traderharness.results import write_result_analysis_summary

    client = _client(tmp_path)
    path = tmp_path / "results" / "20260717_result.json"
    document = {
        "status": "done",
        "start_date": "2024-03-14",
        "end_date": "2024-03-15",
        "trading_days": 2,
        "config": {
            "start_date": "2024-03-14",
            "end_date": "2024-03-15",
            "mask_entities": True,
        },
        "agent_data": {
            "agent": {
                "equity_curve": [["2024-03-14", 101]],
                "trades": [],
                "trajectory": {"steps": []},
            }
        },
    }
    path.write_text(json.dumps(document), encoding="utf-8")
    write_result_analysis_summary(path, document)

    def fail_if_called(*args, **kwargs):
        raise AssertionError("masked summary should not load the canonical dataset")

    monkeypatch.setattr(server_app, "_build_result_entity_revealer", fail_if_called)

    with client:
        response = client.get("/api/results/20260717_result.json/analysis?detail=summary")

    assert response.status_code == 200
    assert response.json()["detail"] == "summary"


def test_result_analysis_can_reveal_entities_without_mutating_artifact(tmp_path):
    import pandas as pd

    from traderharness.core.entity_masking import EntityMasker

    dataset = tmp_path / "dataset"
    dataset.mkdir()
    codes = ["600519", "601318"]
    pd.DataFrame(
        {
            "stock_code": codes,
            "date": pd.to_datetime(["2024-03-13", "2024-03-13"]),
            "open": [10.0, 20.0],
            "high": [10.5, 20.5],
            "low": [9.5, 19.5],
            "close": [10.2, 20.2],
            "volume": [1000, 2000],
        }
    ).to_parquet(dataset / "daily.parquet", index=False)
    results = tmp_path / "results"
    results.mkdir()
    agents = tmp_path / "agents"
    masker = EntityMasker(
        codes,
        names={"600519": "贵州茅台", "601318": "中国平安"},
        seed=42,
    )
    pseudo = masker.mask_code("600519")
    document = {
        "status": "done",
        "start_date": "2024-03-14",
        "end_date": "2024-03-15",
        "trading_days": 2,
        "config": {
            "start_date": "2024-03-14",
            "end_date": "2024-03-15",
            "mask_entities": True,
            "entity_mask_seed": 42,
        },
        "agent_data": {
            "agent": {
                "equity_curve": [["2024-03-14", 1_000_000]],
                "metrics": {"total_return_pct": 0},
                "behavior": {},
                "trades": [
                    {
                        "trade_date": "2024-03-14",
                        "stock_code": pseudo,
                        "stock_name": f"公司-{pseudo}",
                        "action": "buy",
                        "price": 10.2,
                        "quantity": 100,
                        "signal_reasoning": f"观察公司-{pseudo}（{pseudo}）",
                    }
                ],
                "trajectory": {"steps": []},
            }
        },
        "benchmark": {"name": "CSI 300", "equity_curve": []},
    }
    path = results / "20260717_result.json"
    path.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")
    client = TestClient(
        create_app(
            run_manager=FakeRunManager(),
            dataset_path=dataset,
            results_path=results,
            agents_path=agents,
        )
    )

    with client:
        masked = client.get("/api/results/20260717_result.json/analysis")
        revealed = client.get("/api/results/20260717_result.json/analysis?reveal_entities=true")
        raw = client.get("/api/results/20260717_result.json")

    assert masked.status_code == 200
    assert masked.json()["agents"]["agent"]["trades"][0]["stock_code"] == pseudo
    assert masked.json()["entity_view"] == {"available": True, "mode": "masked"}
    masked_review = masked.json()["agents"]["agent"]["trade_reviews"][0]
    assert masked_review["bars_source"] == "evaluation"
    assert masked_review["bars"][0]["close"] == 10.2
    assert revealed.status_code == 200
    revealed_trade = revealed.json()["agents"]["agent"]["trades"][0]
    assert revealed_trade["stock_code"] == "600519"
    assert revealed_trade["stock_name"] == "贵州茅台"
    assert revealed_trade["signal_reasoning"] == "观察贵州茅台（600519）"
    assert revealed.json()["entity_view"] == {"available": True, "mode": "original"}
    assert raw.json()["agent_data"]["agent"]["trades"][0]["stock_code"] == pseudo


def test_result_analysis_endpoint_backfills_evaluation_bars_for_untracked_trades(tmp_path):
    import pandas as pd

    dataset = tmp_path / "dataset"
    dataset.mkdir()
    daily = pd.DataFrame(
        {
            "stock_code": ["600001"] * 9,
            "date": pd.date_range("2024-03-08", periods=9, freq="D"),
            "open": [10.0 + i * 0.1 for i in range(9)],
            "high": [10.2 + i * 0.1 for i in range(9)],
            "low": [9.9 + i * 0.1 for i in range(9)],
            "close": [10.1 + i * 0.1 for i in range(9)],
            "volume": [1000 + i * 10 for i in range(9)],
        }
    )
    daily.to_parquet(dataset / "daily.parquet", index=False)
    results = tmp_path / "results"
    results.mkdir()
    client = TestClient(
        create_app(
            run_manager=FakeRunManager(),
            dataset_path=dataset,
            results_path=results,
            agents_path=tmp_path / "agents",
        )
    )
    (results / "20260719_result.json").write_text(
        json.dumps(
            {
                "status": "done",
                "agent_data": {
                    "agent": {
                        "equity_curve": [["2024-03-14", 1_000_000]],
                        "trades": [
                            {
                                "trade_date": "2024-03-14",
                                "stock_code": "600001",
                                "action": "buy",
                                "price": 10.4,
                                "quantity": 100,
                            }
                        ],
                        "trajectory": {"steps": []},
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    with client:
        response = client.get("/api/results/20260719_result.json/analysis")

    review = response.json()["agents"]["agent"]["trade_reviews"][0]
    # The trajectory never called get_kline for 600001, so the only way the
    # reviewer sees market context is the evaluation-only backfill — and it
    # must be labeled as such, never mistaken for agent-visible evidence.
    assert review["bars_source"] == "evaluation"
    assert review["bars"]
    assert all(bar["source"] == "evaluation" for bar in review["bars"])


def test_start_cancel_and_websocket_event_stream(tmp_path):
    with _client(tmp_path) as client:
        started = client.post(
            "/api/runs",
            json={
                "agents": ["momentum-dragon"],
                "start_date": "2024-03-14",
                "end_date": "2024-03-14",
                "initial_cash": 1000000,
                "mask_entities": True,
                "entity_mask_seed": 42,
            },
        )
        assert started.status_code == 202
        assert started.json()["id"] == "run-1"
        assert client.get("/api/runs/run-1").json()["status"] == "running"
        assert client.get("/api/runs").json()[0]["id"] == "run-1"

        with client.websocket_connect("/api/runs/run-1/events") as websocket:
            assert websocket.receive_json()["type"] == "phase_change"
            assert websocket.receive_json()["type"] == "run_end"

        assert client.delete("/api/runs/run-1").status_code == 202
        assert client.get("/api/runs/missing").status_code == 404


def test_codex_runs_share_the_full_web_workbench_and_event_stream(tmp_path):
    codex = FakeCodexWebManager()
    app = create_app(
        run_manager=FakeRunManager(),
        codex_manager=codex,
        dataset_path=tmp_path / "dataset",
        results_path=tmp_path / "results",
        agents_path=tmp_path / "agents",
    )
    with TestClient(app) as client:
        runs = client.get("/api/runs").json()
        assert {item["id"] for item in runs} == {"run-1", "run_codex"}
        assert client.get("/api/runs/run_codex").json()["decision_provider"] == "codex_host"
        with client.websocket_connect("/api/runs/run_codex/events") as websocket:
            assert websocket.receive_json()["type"] == "phase_change"
            assert websocket.receive_json()["type"] == "tool_call"
        assert client.delete("/api/runs/run_codex").status_code == 202

    assert codex.cancelled == ["run_codex"]


def test_paper_session_crud_validation_and_event_stream(tmp_path):
    paper = FakePaperManager()
    audit = tmp_path / "events.jsonl"
    audit.write_text('{"sequence":1}\n', encoding="utf-8")
    paper.artifacts[("paper-1", "events.jsonl")] = audit
    app = create_app(
        run_manager=FakeRunManager(),
        paper_manager=paper,
        dataset_path=tmp_path / "dataset",
        results_path=tmp_path / "results",
        agents_path=tmp_path / "agents",
    )
    with TestClient(app) as client:
        started = client.post(
            "/api/paper/sessions",
            json={
                "agent_ids": ["momentum-dragon", "value-sage"],
                "session_date": "2026-08-21",
                "initial_cash": 1000000,
                "mode": "accelerated",
            },
        )
        invalid_day = client.post(
            "/api/paper/sessions",
            json={
                "agent_id": "momentum-dragon",
                "session_date": "2026-08-22",
                "mode": "accelerated",
            },
        )
        historical_live = client.post(
            "/api/paper/sessions",
            json={
                "agent_id": "momentum-dragon",
                "session_date": "2026-08-21",
                "mode": "live",
            },
        )

        assert started.status_code == 202
        assert started.json()["agent_ids"] == ["momentum-dragon", "value-sage"]
        assert client.get("/api/paper/sessions").json()[0]["id"] == "paper-1"
        assert client.get("/api/paper/sessions/paper-1").status_code == 200
        with client.websocket_connect("/api/paper/sessions/paper-1/events") as websocket:
            assert websocket.receive_json()["type"] == "paper_clock"
            assert websocket.receive_json()["type"] == "run_end"
        artifact = client.get("/api/paper/sessions/paper-1/artifacts/events.jsonl")
        assert artifact.status_code == 200
        assert artifact.text.strip() == '{"sequence":1}'
        assert client.get("/api/paper/sessions/paper-1/artifacts/secret.txt").status_code == 400
        assert client.delete("/api/paper/sessions/paper-1").status_code == 202

    assert paper.started[0].poll_seconds == 60
    assert paper.started[0].agent_ids == ["momentum-dragon", "value-sage"]
    assert invalid_day.status_code == 422
    assert historical_live.status_code == 422


def test_demo_endpoint_starts_fixed_masked_replay(tmp_path):
    manager = FakeRunManager()
    app = create_app(
        run_manager=manager,
        dataset_path=tmp_path / "dataset",
        results_path=tmp_path / "results",
        agents_path=tmp_path / "agents",
    )
    with TestClient(app) as client:
        response = client.post("/api/demo")

    assert response.status_code == 202
    request = manager.started[0]
    assert request.replay is True
    assert request.agents == ["pit-fixed-policy"]
    assert request.start_date == "2022-03-14"
    assert request.end_date == "2022-03-15"
    assert request.mask_dates is True
    assert request.mask_entities is True
    assert request.entity_mask_seed == 42


def test_masking_showcase_is_available_without_credentials(tmp_path, monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    with _client(tmp_path) as client:
        response = client.get("/api/showcase/masking-ab")

    assert response.status_code == 200
    payload = response.json()
    assert payload["schema_version"] == 1
    assert set(payload["conditions"]) == {"masked", "unmasked"}
    assert payload["conditions"]["masked"]["mask_dates"] is True
    assert payload["conditions"]["masked"]["mask_entities"] is True
    assert payload["conditions"]["unmasked"]["mask_dates"] is False
    assert payload["conditions"]["unmasked"]["mask_entities"] is False
    assert "api_key" not in json.dumps(payload).lower()
