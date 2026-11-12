from types import SimpleNamespace

import pytest

from traderharness.codex.gateway import ExternalProtocolError
from traderharness.codex.session import CodexSessionManager
from traderharness.core.paper_account import PaperAccountStore


def manager(tmp_path):
    sessions = CodexSessionManager()
    store = PaperAccountStore(tmp_path)
    account_id = store.create(name="Paper", card={"id": "strategy-v001"}, initial_cash=1000)["id"]
    sessions._paper_accounts = SimpleNamespace(store=store, _runners={}, get=lambda key: {"id": key})
    return sessions, store, account_id


def test_committed_tool_retry_after_restart_returns_receipt_without_running_again(tmp_path):
    import hashlib

    sessions, store, account_id = manager(tmp_path)
    call_id = "codex_" + hashlib.sha256(b"epoch:strategy-v001:phase:order-1").hexdigest()[:24]
    owner = store.claim(account_id)
    owner.commit(
        {"cash": 900},
        operation={
            "tool_call_id": call_id,
            "tool": "place_order",
            "arguments": {"quantity": 100},
            "result": {"success": True, "filled": 100},
        },
        events=[],
    )
    owner.commit({"cash": 900}, operation={"type": "phase_ready"}, events=[])
    owner.release()
    result = sessions.call_paper_tool(
        account_id=account_id,
        execution_id="epoch",
        phase_token="phase",
        request_id="order-1",
        tool_name="place_order",
        arguments={"quantity": 100},
    )
    assert result["deduplicated"] is True
    assert result["tool_result"]["filled"] == 100
    assert result["account_revision"] == 1
    assert store.read(account_id)["revision"] == 2
    with pytest.raises(ExternalProtocolError, match="different"):
        sessions.call_paper_tool(
            account_id=account_id,
            execution_id="epoch",
            phase_token="phase",
            request_id="order-1",
            tool_name="place_order",
            arguments={"quantity": 200},
        )


def test_uncommitted_old_execution_is_not_replayed_at_new_market_price(tmp_path):
    sessions, _, account_id = manager(tmp_path)
    with pytest.raises(ExternalProtocolError) as error:
        sessions.call_paper_tool(
            account_id=account_id,
            execution_id="old",
            phase_token="phase",
            request_id="order-1",
            tool_name="place_order",
            arguments={},
        )
    assert error.value.code == "paper_execution_replaced"


def test_paused_account_phase_does_not_start_it(tmp_path):
    sessions, store, account_id = manager(tmp_path)
    result = sessions.get_paper_phase(account_id=account_id)
    assert result["phase_ready"] is False
    assert store.read(account_id)["desired"] == "paused"
