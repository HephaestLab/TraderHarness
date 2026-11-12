from fastapi import FastAPI
from fastapi.testclient import TestClient

from traderharness.data.management import DataManagement
from traderharness.server.data_api import attach_data_api


def test_data_jobs_validate_scope_origin_and_share_persisted_state(tmp_path):
    manager = DataManagement(tmp_path, launch=False)
    app = FastAPI()
    attach_data_api(app, manager)
    payload = {"datasets": ["benchmark"], "start_date": "2026-09-08", "end_date": "2026-09-08"}
    with TestClient(app) as client:
        inventory = client.get("/api/data/inventory").json()["datasets"]
        assert len(inventory) == 12
        assert any(item["id"] == "fundamentals_summary" for item in inventory)
        assert (
            client.post("/api/data/jobs", json=payload, headers={"origin": "https://foreign.invalid"}).status_code
            == 403
        )
        assert manager.list() == []
        assert client.post("/api/data/jobs", json={**payload, "datasets": ["../daily"]}).status_code == 422
        assert client.post("/api/data/jobs", json={**payload, "root": "/outside"}).status_code == 422
        job = client.post("/api/data/jobs", json={**payload, "request_id": "api-contract"}).json()
        assert DataManagement(tmp_path).get(job["id"])["datasets"] == ["benchmark"]
        assert client.post("/api/data/jobs", json=payload).status_code == 409
        assert client.post(f"/api/data/jobs/{job['id']}/cancel").json()["cancel_requested"]
        assert client.get("/api/data/jobs/invalid").status_code == 422


def test_skill_bridge_uses_same_job_store(tmp_path, monkeypatch):
    from traderharness.codex import data_bridge
    from traderharness.codex.runtime import OPERATIONS

    monkeypatch.setattr(data_bridge, "dataset_dir", lambda: tmp_path)
    monkeypatch.setattr(data_bridge, "DataManagement", lambda root: DataManagement(root, launch=False))
    bridge = data_bridge.DataOperations()
    job = bridge.start_data_pull(datasets=["news"], start_date="2026-09-08", end_date="2026-09-08")
    assert bridge.list_data_jobs()["jobs"][0]["id"] == job["id"]
    assert DataManagement(tmp_path).get(job["id"])["status"] == "queued"
    for operation in [
        "get_data_inventory",
        "check_data_coverage",
        "plan_data_pull",
        "plan_latest_data_pull",
        "start_data_pull",
        "get_data_job",
        "list_data_jobs",
        "control_data_job",
    ]:
        assert operation in OPERATIONS
        assert callable(getattr(bridge, operation))


def test_latest_plan_is_read_only_and_returns_executable_source_ranges(tmp_path):
    manager = DataManagement(tmp_path, launch=False)
    app = FastAPI()
    attach_data_api(app, manager)
    with TestClient(app) as client:
        assert client.post("/api/data/latest-plan", json={"datasets": []}).status_code == 422
        assert client.post("/api/data/latest-plan", json={"datasets": ["1min"]}).status_code == 422
        plan = client.post("/api/data/latest-plan", json={"datasets": ["benchmark", "news"]}).json()
        assert set(plan["ranges"]) == {"benchmark", "news"}
        assert manager.list() == []
        payload = {key: plan[key] for key in ["datasets", "start_date", "end_date", "codes", "ranges"]}
        created = client.post("/api/data/jobs", json={**payload, "request_id": "latest-contract"})
        assert created.status_code == 200
        assert manager.get(created.json()["id"])["ranges"] == plan["ranges"]
        payload.pop("ranges")
        assert client.post("/api/data/jobs", json={**payload, "request_id": "latest-contract"}).status_code == 422
