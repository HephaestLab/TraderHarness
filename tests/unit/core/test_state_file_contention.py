"""Transient Windows sharing conflicts must not stop durable jobs/accounts."""

import errno
import json

import pytest

from traderharness.core import checkpoint
from traderharness.data import governance, management


@pytest.mark.parametrize("writer", [management.write, governance.atomic_json])
def test_data_state_replace_retries_without_removing_old_file(tmp_path, monkeypatch, writer):
    path = tmp_path / "job.json"
    writer(path, {"saved": 5})
    replace = checkpoint.os.replace
    attempts = []

    def busy(source, destination):
        attempts.append(1)
        if len(attempts) < 3:
            assert json.loads(path.read_text()) == {"saved": 5}
            error = PermissionError(errno.EACCES, "sharing violation")
            error.winerror = 5
            raise error
        return replace(source, destination)

    monkeypatch.setattr(checkpoint.os, "replace", busy)
    monkeypatch.setattr(checkpoint.time, "sleep", lambda _: None)
    writer(path, {"saved": 6})
    assert json.loads(path.read_text()) == {"saved": 6}
    assert len(attempts) == 3
    assert not list(tmp_path.glob("*.tmp"))


@pytest.mark.parametrize("kind", ["account", "data", "executor", "budget"])
def test_read_sharing_conflict_does_not_turn_state_into_failure(tmp_path, monkeypatch, kind):
    from traderharness.codex.executor_store import read_json

    path = tmp_path / "account.json"
    state = {"revision": 7, "used": 12}
    if kind == "account":
        checkpoint.write_checkpoint(path, state)
        read = checkpoint.read_checkpoint
    else:
        management.write(path, state)
        read = management.read if kind == "data" else read_json
    if kind == "budget":
        budget = governance.ProviderBudget("account", root=tmp_path)

        def read(_):
            return budget._read()
    original = checkpoint._read_state_text_once
    attempts = []

    def read_while_replaced(self, *args, **kwargs):
        if self == path:
            attempts.append(1)
            if len(attempts) < 3:
                error = PermissionError(errno.EACCES, "Windows CRT open denied", str(path))
                error.winerror = 32
                raise error
        return original(self, *args, **kwargs)

    monkeypatch.setattr(checkpoint, "_read_state_text_once", read_while_replaced)
    monkeypatch.setattr(checkpoint.time, "sleep", lambda _: None)
    assert read(path) == state
    assert len(attempts) == 3


def test_permanent_read_failure_is_bounded_and_never_an_empty_account(tmp_path, monkeypatch):
    path = tmp_path / "account.json"
    checkpoint.write_checkpoint(path, {"revision": 7})
    attempts = []

    def denied(*args, **kwargs):
        attempts.append(1)
        error = PermissionError(errno.EACCES, "held by another process")
        error.winerror = 32
        raise error

    monkeypatch.setattr(checkpoint, "_read_state_text_once", denied)
    monkeypatch.setattr(checkpoint.time, "sleep", lambda _: None)
    with pytest.raises(PermissionError):
        checkpoint.read_checkpoint(path)
    assert 1 < len(attempts) <= 8
