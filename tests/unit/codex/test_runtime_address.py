import json
import socket

from traderharness.codex import runtime


def test_restart_reuses_the_workbench_address_and_never_takes_an_occupied_port(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path))
    with socket.socket() as previous:
        previous.bind(("127.0.0.1", 0))
        port = previous.getsockname()[1]
    runtime.descriptor_path().parent.mkdir(parents=True, exist_ok=True)
    runtime.descriptor_path().write_text(json.dumps({"base_url": f"http://127.0.0.1:{port}", "token": "test-only"}))
    with runtime.runtime_listener() as first:
        assert first.getsockname()[1] == port
        with runtime.runtime_listener() as next_listener:
            assert next_listener.getsockname()[1] != port
