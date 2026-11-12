import json
import os
from types import SimpleNamespace

import pytest

from traderharness.codex.app_server import (
    CodexExecutionError,
    decision_schema,
    normalize_models,
    parse_decision,
    select_model,
    thread_parameters,
)


@pytest.mark.parametrize(
    "platform,path_hit,override,installed,legacy,expected",
    [
        ("nt", True, "valid", True, True, "override"),
        ("nt", True, "missing", True, True, "error"),
        ("nt", True, None, True, True, "path"),
        ("nt", False, None, True, True, "installed"),
        ("nt", False, None, True, False, "installed"),
        ("nt", False, None, False, True, "legacy_new"),
        ("nt", False, None, False, False, "error"),
        ("posix", True, None, True, True, "path"),
        ("posix", False, None, True, True, "error"),
    ],
    ids=[
        "explicit-override-first", "missing-explicit-override-refuses-fallback", "path-before-installed",
        "installed-before-legacy-cache", "installed-without-legacy-cache", "legacy-latest-mtime-fallback",
        "no-executable-refuses", "nonwindows-path", "nonwindows-no-windows-fallback",
    ],
)
def test_executable_discovery_contract(
    tmp_path, monkeypatch, platform, path_hit, override, installed, legacy, expected
):
    from traderharness.codex import app_server

    local = tmp_path / "Local"
    paths = {
        "override": tmp_path / "explicit" / "codex.exe",
        "path": tmp_path / "PATH" / "codex.exe",
        "installed": local / "Programs" / "Codex" / "resources" / "codex.exe",
        "legacy_old": local / "OpenAI" / "Codex" / "bin" / "cache-a" / "codex.exe",
        "legacy_new": local / "OpenAI" / "Codex" / "bin" / "cache-b" / "codex.exe",
    }
    present = (["override"] if override == "valid" else []) + (["path"] if path_hit else [])
    present += ["installed"] if installed else []
    present += ["legacy_old", "legacy_new"] if legacy else []
    for name in present:
        paths[name].parent.mkdir(parents=True, exist_ok=True)
        paths[name].write_bytes(b"discovery fixture; never execute")
    if legacy:
        os.utime(paths["legacy_old"], (1_000_000_000, 1_000_000_000))
        os.utime(paths["legacy_new"], (1_000_000_010, 1_000_000_010))
    environment = {"LOCALAPPDATA": str(local)}
    if override:
        environment["TRADERHARNESS_CODEX_EXECUTABLE"] = str(
            paths["override"] if override == "valid" else tmp_path / "missing.exe"
        )
    which_calls = []

    def which(name):
        which_calls.append(name)
        return str(paths["path"]) if path_hit else None

    # Replace only this module's dependencies, keeping the host OS and PATH intact.
    monkeypatch.setattr(app_server, "os", SimpleNamespace(name=platform, environ=environment))
    monkeypatch.setattr(app_server, "shutil", SimpleNamespace(which=which))
    if expected == "error":
        with pytest.raises(CodexExecutionError) as error:
            app_server.executable()
        assert error.value.code == "codex_not_found"
    else:
        assert app_server.executable() == str(paths[expected].resolve())
    assert which_calls == ([] if override else ["codex.exe" if platform == "nt" else "codex"])


def catalog():
    return normalize_models(
        [
            {
                "id": "sol",
                "model": "gpt-5.6-sol",
                "displayName": "GPT-5.6 Sol",
                "isDefault": True,
                "defaultReasoningEffort": "medium",
                "supportedReasoningEfforts": [
                    {"reasoningEffort": "low"},
                    {"reasoningEffort": "medium"},
                    {"reasoningEffort": "high"},
                    {"reasoningEffort": "ultra"},
                ],
            },
            {
                "id": "astra",
                "model": "gpt-6-astra",
                "displayName": "GPT-6 Astra",
                "defaultReasoningEffort": "high",
                "supportedReasoningEfforts": [{"reasoningEffort": "high"}],
            },
            {"model": "hidden-model", "hidden": True},
        ]
    )


def test_model_selection_uses_host_catalog_and_never_silently_substitutes():
    models = catalog()
    assert [item["id"] for item in models] == ["gpt-5.6-sol", "gpt-6-astra"]
    assert select_model(models, "gpt-6-astra", "high") == {"model": "gpt-6-astra", "reasoning_effort": "high"}
    assert select_model(models, "gpt-5.6-sol", "")["reasoning_effort"] == "medium"
    with pytest.raises(CodexExecutionError, match="model_unavailable"):
        select_model(models, "made-up-model", "high")
    with pytest.raises(CodexExecutionError, match="effort_unavailable"):
        select_model(models, "gpt-6-astra", "low")
    with pytest.raises(CodexExecutionError, match="effort_unavailable"):
        select_model(models, "gpt-5.6-sol", "ultra")


def test_decision_has_no_environment_access_and_explicit_model(tmp_path):
    params = thread_parameters(tmp_path, "gpt-6-astra", "high")
    assert params["model"] == "gpt-6-astra"
    assert params["allowProviderModelFallback"] is False
    assert params["environments"] == []
    assert params["selectedCapabilityRoots"] == []
    assert params["dynamicTools"] == []
    assert params["config"]["features.shell_tool"] is False
    assert params["config"]["features.apps"] is False
    assert params["config"]["features.multi_agent"] is False


def test_structured_decision_preserves_native_arguments_and_rejects_unavailable_tools():
    tools = [{"type": "function", "function": {"name": "hold_cash", "parameters": {"type": "object"}}}]
    schema = decision_schema(tools)
    assert schema["properties"]["tool_name"]["enum"] == ["hold_cash"]
    answer = json.dumps(
        {
            "tool_name": "hold_cash",
            "arguments_json": '{"reason": "未满足条件"}',
            "decision_summary": "按冻结规则保持现金",
        }
    )
    assert parse_decision(answer, tools)["arguments"] == {"reason": "未满足条件"}
    with pytest.raises(CodexExecutionError, match="invalid_decision"):
        parse_decision(answer.replace("hold_cash", "place_order"), tools)
    with pytest.raises(CodexExecutionError, match="invalid_decision"):
        parse_decision(json.dumps({"tool_name": "hold_cash", "arguments_json": "{}", "decision_summary": 42}), tools)


@pytest.mark.parametrize("arguments", ["[]", "null", '{"quantity": NaN}', '{"quantity": Infinity}'])
def test_non_native_or_non_finite_arguments_fail_closed(arguments):
    tools = [{"function": {"name": "place_order"}}]
    with pytest.raises(CodexExecutionError, match="invalid_decision"):
        parse_decision(
            json.dumps({"tool_name": "place_order", "arguments_json": arguments, "decision_summary": "buy"}), tools
        )


@pytest.mark.parametrize("effort", ["low", "high"])
def test_decision_confirms_host_effort_and_sends_it_to_turn(tmp_path, effort):
    from traderharness.codex.app_server import CodexAppServer

    client = CodexAppServer(tmp_path)
    requests = []
    def request(method, params, **kwargs):
        requests.append((method, params))
        if method == "thread/start":
            return {"thread": {"id": "thread"}, "model": "gpt-5.6-sol", "reasoningEffort": effort}
        return {"turn": {"id": "turn"}}
    client.request = request
    answer = json.dumps({"tool_name": "hold_cash", "arguments_json": "{}", "decision_summary": "Cash"})
    client._events.extend([
        {"method": "item/completed",
         "params": {"threadId": "thread", "item": {"type": "agentMessage", "text": answer}}},
        {"method": "turn/completed", "params": {"threadId": "thread", "turn": {"status": "completed"}}},
    ])
    result = client.decide(
        {"tool_contracts": [{"function": {"name": "hold_cash"}}]}, model="gpt-5.6-sol", effort=effort
    )
    assert requests[0][1]["config"]["model_reasoning_effort"] == effort
    assert requests[1][1]["effort"] == effort
    assert result["provenance"]["resolved_reasoning_effort"] == effort
    assert result["provenance"]["requested_reasoning_effort"] == effort


@pytest.mark.parametrize("returned", ["low", None])
def test_unconfirmed_or_mismatched_effort_never_starts_a_decision(tmp_path, returned):
    from traderharness.codex.app_server import CodexAppServer

    client = CodexAppServer(tmp_path)
    requests = []
    def request(method, params, **kwargs):
        requests.append(method)
        return {"thread": {"id": "thread"}, "model": "gpt-5.6-sol", "reasoningEffort": returned}
    client.request = request
    with pytest.raises(CodexExecutionError, match="effort_mismatch"):
        client.decide({"tool_contracts": [{"function": {"name": "hold_cash"}}]}, model="gpt-5.6-sol", effort="high")
    assert requests == ["thread/start"]


@pytest.mark.parametrize("method", ["account/read", "model/list", "thread/start"])
@pytest.mark.parametrize("detail", ["workspace routing discovery timed out", "workspace routing discovery failed"])
def test_only_pre_inference_workspace_discovery_timeout_is_retryable(tmp_path, method, detail):
    from traderharness.codex.app_server import CodexAppServer

    client = CodexAppServer(tmp_path, binary="fixture-codex")
    client.send = lambda message: None
    client._read = lambda timeout: {"id": 1, "error": {"code": -32603, "message": detail}}
    with pytest.raises(CodexExecutionError) as failed:
        client.request(method, {})
    assert failed.value.code == "codex_routing_unavailable"
    assert failed.value.retryable is True


@pytest.mark.parametrize("method,detail", [("turn/start", "workspace routing discovery timed out"),
                                            ("account/read", "permission denied"),
                                            ("model/list", "invalid model")])
def test_rejected_turn_or_permanent_metadata_error_is_not_retried(tmp_path, method, detail):
    from traderharness.codex.app_server import CodexAppServer

    client = CodexAppServer(tmp_path, binary="fixture-codex")
    client.send = lambda message: None
    client._read = lambda timeout: {"id": 1, "error": {"code": -32603, "message": detail}}
    with pytest.raises(CodexExecutionError) as failed:
        client.request(method, {})
    assert failed.value.code == "codex_rejected"
    assert failed.value.retryable is False


def test_catalog_retries_only_safe_metadata_on_same_connection_and_keeps_actual_models(tmp_path, monkeypatch):
    from traderharness.codex import app_server

    client = app_server.CodexAppServer(tmp_path, binary="fixture-codex")
    calls, waits = [], []

    def request(method, params, **kwargs):
        calls.append(method)
        if calls == ["account/read"]:
            raise CodexExecutionError(
                "codex_routing_unavailable", "workspace routing discovery timed out", retryable=True
            )
        if method == "account/read":
            return {"account": {"type": "chatgpt"}}
        return {"data": [{"model": "gpt-6-astra", "defaultReasoningEffort": "medium",
                           "supportedReasoningEfforts": [{"reasoningEffort": "high"}]}]}

    client.request = request
    monkeypatch.setattr(app_server.time, "sleep", lambda seconds: waits.append(seconds))
    available = client.catalog()
    assert available["available"] is True
    assert select_model(available["models"], "gpt-6-astra", "high")["reasoning_effort"] == "high"
    assert calls == ["account/read", "account/read", "model/list"]
    assert waits == [1]


def test_catalog_persistent_routing_error_is_bounded_and_never_uses_a_stale_catalog(tmp_path, monkeypatch):
    from traderharness.codex import app_server

    client = app_server.CodexAppServer(tmp_path, binary="fixture-codex")
    calls = []

    def request(method, params, **kwargs):
        calls.append(method)
        raise CodexExecutionError("codex_routing_unavailable", "workspace routing discovery timed out", retryable=True)

    client.request = request
    monkeypatch.setattr(app_server.time, "sleep", lambda seconds: None)
    with pytest.raises(CodexExecutionError, match="codex_routing_unavailable"):
        client.catalog()
    assert calls == ["account/read", "account/read"]


@pytest.mark.parametrize("when", ["before_thread", "after_thread", "after_started_callback"])
def test_cancelled_or_expired_phase_never_starts_a_model_turn(tmp_path, when):
    from traderharness.codex.app_server import CodexAppServer

    client = CodexAppServer(tmp_path, binary="fixture-codex")
    cancelled = [when == "before_thread"]
    calls = []

    def request(method, params, **kwargs):
        calls.append(method)
        if method == "thread/start":
            if when == "after_thread":
                cancelled[0] = True
            return {"thread": {"id": "unused"}, "model": "gpt-6-astra", "reasoningEffort": "high"}
        pytest.fail("An expired/cancelled phase must never start a model turn")

    def started(provenance, text):
        if when == "after_started_callback":
            cancelled[0] = True

    client.request = request
    with pytest.raises(CodexExecutionError, match="execution_cancelled"):
        client.decide({"tool_contracts": [{"function": {"name": "hold_cash"}}]},
                      model="gpt-6-astra", effort="high", cancel=lambda: cancelled[0], on_started=started)
    assert calls == ([] if when == "before_thread" else ["thread/start"])
