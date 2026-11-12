import pytest
from fastapi.testclient import TestClient

from traderharness.agents.agent_card import AgentCard, save_card
from traderharness.core.live_feed import LiveFeed
from traderharness.server.app import create_app
from traderharness.server.paper_accounts import PaperAccountManager


class FakeContinuousRunner:
    def __init__(self, owner, **kwargs):
        self.owner = owner
        self.feed = LiveFeed()
        self.running = False

    def start(self):
        self.running = True
        self.feed.push("paper_snapshot", account={"cash": 10000})

    def stop(self):
        self.running = False
        self.owner.release()


def test_background_model_is_persisted_and_recovery_never_resumes_user_pause(tmp_path):
    save_card(AgentCard(id="price-v001", name="Price"), tmp_path / "agents")
    accounts = PaperAccountManager(storage_root=tmp_path / "accounts", dataset_root=tmp_path,
                                  agent_root=tmp_path / "agents", runner_factory=FakeContinuousRunner)
    account = accounts.create(agent_id="price-v001", name="Background", execution_mode="background",
                              codex_model="gpt-6-astra", codex_reasoning_effort="high")
    assert accounts.get(account["id"])["codex_model"] == "gpt-6-astra"
    assert accounts.get(account["id"])["execution_mode"] == "background"
    accounts.resume(account["id"], require_running=True)
    assert accounts.get(account["id"])["desired"] == "paused"
    assert accounts.get(account["id"])["process_active"] is False


def test_account_api_create_pause_and_recover_preserves_identity(tmp_path):
    agent_root = tmp_path / "agents"
    save_card(AgentCard(id="price-v001", name="Price", persona="Visible data"), agent_root)

    def manager():
        return PaperAccountManager(
            storage_root=tmp_path / "accounts",
            dataset_root=tmp_path / "dataset",
            agent_root=agent_root,
            runner_factory=FakeContinuousRunner,
        )

    accounts = manager()
    app = create_app(
        dataset_path=tmp_path / "dataset",
        agents_path=agent_root,
        results_path=tmp_path / "results",
        paper_accounts=accounts,
    )
    with TestClient(app) as client:
        response = client.post(
            "/api/paper/accounts", json={"agent_id": "price-v001", "name": "My account", "initial_cash": 10000}
        )
        assert response.status_code == 201, response.text
        account = response.json()
        assert account["desired"] == "paused"
        account_id = account["id"]
        from traderharness.core.paper_execution_epoch import PaperExecutionEpochStore

        genesis = PaperExecutionEpochStore(accounts.store, account_id).describe()["genesis"]
        assert genesis["epoch"]["policies"] == {
            "security_resolution_policy": "unmasked_exchange_suffix_v2",
            "phase_input_policy": "phase_visible_context_v2",
        }
        assert genesis["epoch"]["account_origin"]["revision"] == 0
        assert accounts.store.read(account_id)["revision"] == 0
        url = f"/api/paper/accounts/{account_id}"
        running = client.post(url + "/resume").json()
        assert running["process_active"] and running["desired"] == "running"
        accounts._runners[account_id].feed.push("paper_clock", state="waiting", phase="close_1",
                                               cutoff="2026-09-07T14:45:00+08:00")
        assert client.get(url).json()["clock"]["cutoff"] == "2026-09-07T14:45:00+08:00"
        assert client.post(url + "/resume").status_code == 202  # Idempotent start.
        assert client.post(url + "/pause").json()["desired"] == "paused"
        assert manager().get(account_id)["cash"] == 10000
        assert client.get("/api/paper/accounts").json()[0]["id"] == account_id
        assert len(list((tmp_path / "accounts" / account_id / "events").glob("*.jsonl"))) == 1
        assert client.get("/api/paper/accounts/invalid").status_code == 409


def test_corrupt_account_and_insufficient_quote_capacity_are_visible(tmp_path):
    save_card(AgentCard(id="price-v001", name="Price", max_positions=10), tmp_path / "agents")
    accounts = PaperAccountManager(
        storage_root=tmp_path / "accounts", dataset_root=tmp_path / "dataset", agent_root=tmp_path / "agents"
    )
    app = create_app(
        dataset_path=tmp_path / "dataset",
        results_path=tmp_path / "results",
        agents_path=tmp_path / "agents",
        paper_accounts=accounts,
    )
    with TestClient(app) as client:
        assert (
            client.post("/api/paper/accounts", json={"agent_id": "price-v001", "name": "Too small"}).status_code == 400
        )


def test_paper_review_pages_cover_full_history_and_reject_mixed_revisions(tmp_path):
    from datetime import date

    from traderharness.trajectory.collector import TrajectoryCollector

    accounts = PaperAccountManager(storage_root=tmp_path / "accounts", dataset_root=tmp_path, agent_root=tmp_path)
    account_id = accounts.store.create(name="Review fixture", card={"id": "frozen"}, initial_cash=10000)["id"]
    owner = accounts.store.claim(account_id)
    trajectory = TrajectoryCollector("frozen")
    trajectory.record_step(date(2024, 3, 1), "tool_call", {"name": "get_portfolio", "result": {"cash": 10000}})
    state = {
        "bus": {
            "trade_history": [
                {"stock_code": "600519", "quantity": 100, "reasoning": f"evidence {i}"} for i in range(25)
            ]
        },
        "agent": {
            "trajectory": trajectory.export_state(),
            "memory_events": [{"event": "daily_journal", "date": "2024-03-01", "summary": "Keep the frozen rule"}],
        },
    }
    owner.commit(state, operation={"fixture": True}, events=[])
    first = accounts.review(account_id, section="trades", limit=20)
    second = accounts.review(account_id, section="trades", offset=20, limit=20, revision=first["revision"])
    assert first["total"] == 25 and first["next_offset"] == 20
    assert second["next_offset"] is None
    assert [r["index"] for r in first["items"] + second["items"]] == list(range(25))
    assert first["items"][0]["id"] == f"paper-{account_id}-trade-0"
    assert accounts.review(account_id, section="memory")["items"][0]["data"]["summary"] == "Keep the frozen rule"
    assert accounts.review(account_id, section="decisions")["items"][0]["data"]["data"]["name"] == "get_portfolio"
    owner.commit(state, operation={"fixture": True}, events=[])
    with pytest.raises(ValueError, match="revision"):
        accounts.review(account_id, revision=first["revision"])
    for invalid in (0, -1, 201, True, 1.5):
        with pytest.raises(ValueError):
            accounts.review(account_id, limit=invalid)
    owner.release()
