from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from traderharness.server.executor_api import attach_executor_api


def test_model_endpoint_and_launch_preserve_per_agent_choice_and_reject_cross_origin():
    calls = []
    service = SimpleNamespace(
        models=lambda **kwargs: {"available": True, "models": []},
        start_backtest=lambda **kwargs: calls.append(kwargs) or {"id": "run_1"},
    )
    app = FastAPI()
    attach_executor_api(app, None, service=service)
    with TestClient(app) as client:
        assert client.get("/api/executor/models").json()["available"]
        payload = {
            "agent_ids": ["aa"],
            "models": {"aa": {"model": "gpt-6-astra", "reasoning_effort": "high"}},
            "start_date": "2024-03-14",
            "end_date": "2024-03-14",
            "request_id": "stable",
        }
        assert (
            client.post(
                "/api/executor/backtests", json=payload, headers={"origin": "https://unrelated.invalid"}
            ).status_code
            == 403
        )
        assert not calls
        assert client.post("/api/executor/backtests", json=payload).status_code == 202
        assert calls[0]["models"] == payload["models"]
        assert calls[0]["request_id"] == "stable"
        assert client.post("/api/executor/backtests", json={**payload, "max_decision_calls": 0}).status_code == 422


def test_api_only_server_explains_how_to_open_codex_runtime():
    app = FastAPI()
    attach_executor_api(app, None)
    with TestClient(app) as client:
        response = client.get("/api/executor/models")
        assert response.status_code == 409
        assert "Skill" in response.json()["detail"]


def test_paper_recovery_requires_exact_preview_and_local_origin():
    calls = []
    service = SimpleNamespace(paper_recovery=lambda account_id, **kwargs: calls.append((account_id, kwargs))
                              or {"preview_digest": "a" * 64, "accepted": bool(kwargs.get("apply"))})
    app = FastAPI()
    attach_executor_api(app, None, service=service)
    with TestClient(app) as client:
        url = "/api/executor/paper/" + "f" * 32 + "/recovery"
        assert client.get(url).json()["preview_digest"] == "a" * 64
        assert client.post(url, json={"expected_digest": "bad"}).status_code == 422
        assert client.post(url, json={"expected_digest": "a" * 64},
                           headers={"origin": "https://elsewhere.invalid"}).status_code == 403
        assert len(calls) == 1
        assert client.post(url, json={"expected_digest": "a" * 64}).json()["accepted"]
        assert calls[-1][1] == {"apply": True, "expected_digest": "a" * 64}
