import pandas as pd
from fastapi.testclient import TestClient

from traderharness.server.app import create_app


def test_backtest_preflight_returns_missing_sources_before_start(tmp_path):
    client = TestClient(create_app(dataset_path=tmp_path))
    response = client.post('/api/data/preflight', json={
        'agent_ids': ['behavioral-cycle'], 'start_date': '2025-09-15', 'end_date': '2025-11-14',
    })
    assert response.status_code == 200
    assert not response.json()['ready']
    assert any(item['dataset'] == 'business_segments' for item in response.json()['checks'])
    assert not list(tmp_path.iterdir())


def test_backtest_preflight_rejects_invalid_ranges_and_unknown_agents(tmp_path):
    client = TestClient(create_app(dataset_path=tmp_path))
    payload = {'agent_ids': ['does-not-exist'], 'start_date': '2025-09-15', 'end_date': '2025-11-14'}
    assert client.post('/api/data/preflight', json=payload).status_code == 404
    payload.update(agent_ids=['behavioral-cycle'], end_date='2025-09-14')
    assert client.post('/api/data/preflight', json=payload).status_code == 422


def test_business_coverage_reports_the_requested_date_without_backdating(tmp_path):
    dataset = tmp_path / "dataset"
    dataset.mkdir()
    pd.DataFrame(
        [
            {
                "stock_code": "600001",
                "segment_name": "产品甲",
                "revenue_pct": 0.6,
                "pub_date": "2026-09-08",
                "report_date": "2025-06-30",
            }
        ]
    ).to_parquet(dataset / "business_segments_v2.parquet")
    client = TestClient(create_app(dataset_path=dataset))
    before = client.get("/api/data/business-coverage?as_of=2025-09-18")
    assert before.status_code == 200
    assert before.json()["status"] == "unavailable"
    assert before.json()["first_usable_date"] == "2026-09-08"
    assert client.get("/api/data/business-coverage?as_of=2026-09-08").json()["status"] == "ready"
    assert client.get("/api/data/business-coverage?as_of=not-a-date").status_code == 422
