"""Durable paper accounts retain state, exclude competing owners, and fail closed."""

from decimal import Decimal

import pytest


def test_account_reopen_keeps_cash_positions_and_frozen_strategy(tmp_path):
    from traderharness.core.paper_account import PaperAccountStore

    store = PaperAccountStore(tmp_path)
    created = store.create(name="Continuous", card={"id": "v001", "name": "Test"}, initial_cash=1000)
    account_id = created["id"]
    owner = store.claim(account_id)
    owner.commit(
        {"cash": Decimal("879.42"), "positions": {"600519": {"quantity": 100}}, "memory": ["wait for exit"]},
        operation={"tool": "place_order"},
        events=[],
    )
    owner.release()
    reopened = PaperAccountStore(tmp_path).read(account_id)
    assert reopened["state"]["cash"] == Decimal("879.42")
    assert reopened["state"]["memory"] == ["wait for exit"]
    assert reopened["card"]["id"] == "v001"
    assert reopened["revision"] == 1


def test_competing_owner_is_rejected_and_pause_survives_reopen(tmp_path):
    from traderharness.core.paper_account import PaperAccountStore

    store = PaperAccountStore(tmp_path)
    account_id = store.create(name="Account", card={"id": "v001"}, initial_cash=1000)["id"]
    owner = store.claim(account_id)
    with pytest.raises(RuntimeError, match="owned"):
        PaperAccountStore(tmp_path).claim(account_id)
    store.set_desired(account_id, "paused")
    assert owner.desired == "paused"
    owner.release()
    assert PaperAccountStore(tmp_path).read(account_id)["desired"] == "paused"
    successor = store.claim(account_id)
    successor.release()


def test_failed_commit_preserves_last_acknowledged_revision(tmp_path, monkeypatch):
    from traderharness.core.paper_account import PaperAccountStore

    store = PaperAccountStore(tmp_path)
    account_id = store.create(name="Account", card={"id": "v001"}, initial_cash=1000)["id"]
    owner = store.claim(account_id)
    owner.commit({"cash": Decimal("1000")}, operation={}, events=[])
    monkeypatch.setattr(
        "traderharness.core.paper_account.write_checkpoint", lambda *a: (_ for _ in ()).throw(OSError("disk full"))
    )
    with pytest.raises(OSError, match="disk full"):
        owner.commit({"cash": Decimal("100")}, operation={}, events=[])
    assert store.read(account_id)["state"]["cash"] == Decimal("1000")
    assert owner.document["revision"] == 1
    owner.release()


def test_corrupt_account_is_not_reinitialized(tmp_path):
    from traderharness.core.paper_account import PaperAccountStore

    store = PaperAccountStore(tmp_path)
    account_id = store.create(name="Account", card={"id": "v001"}, initial_cash=1000)["id"]
    (tmp_path / account_id / "account.json").write_text("broken", encoding="utf-8")
    with pytest.raises(ValueError):
        store.read(account_id)
