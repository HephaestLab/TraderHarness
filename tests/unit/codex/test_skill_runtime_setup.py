import runpy
from pathlib import Path
from types import SimpleNamespace

REPO = Path(__file__).resolve().parents[3]


def _helper(tmp_path, monkeypatch, *, current=True, probes=None):
    namespace = runpy.run_path(str(REPO / ".agents/skills/traderharness/scripts/runtime.py"))
    setup = namespace["setup"]
    root = tmp_path / "home"
    python = namespace["interpreter"](root / "runtime/.venv")
    python.parent.mkdir(parents=True)
    python.touch()
    runtime = {"python": str(python), "version": "1.2.0rc28", "operations": []}
    calls = []
    values = iter(probes or [runtime, runtime])
    monkeypatch.setitem(setup.__globals__, "STATE_ROOT", root)
    monkeypatch.setitem(setup.__globals__, "SKILL", tmp_path / "skill")
    monkeypatch.setitem(setup.__globals__, "resolve", lambda: runtime if current else None)
    monkeypatch.setitem(setup.__globals__, "probe", lambda *args: next(values))
    monkeypatch.setitem(setup.__globals__, "remember", lambda result: None)
    monkeypatch.setattr(namespace["subprocess"], "run", lambda argv, **kwargs: (
        calls.append(argv) or SimpleNamespace(returncode=0)))
    return setup, runtime, calls


def test_explicit_same_version_source_replaces_package_without_reinstalling_dependencies(tmp_path, monkeypatch):
    setup, runtime, calls = _helper(tmp_path, monkeypatch)
    wheel = tmp_path / "traderharness-1.2.0rc28-py3-none-any.whl"
    wheel.touch()
    result = setup(str(wheel))
    requirement = str(wheel.resolve()) + "[data,ui]"
    assert result["installed"] is True and result["version"] == runtime["version"]
    assert calls == [
        [runtime["python"], "-m", "pip", "install", requirement],
        [runtime["python"], "-m", "pip", "install", "--force-reinstall", "--no-deps", requirement],
    ]


def test_automatic_setup_keeps_existing_healthy_runtime_without_pip(tmp_path, monkeypatch):
    setup, runtime, calls = _helper(tmp_path, monkeypatch)
    assert setup(None) == {"success": True, "reused": True, **runtime}
    assert calls == []


def test_automatic_initial_setup_does_not_force_an_already_matching_install(tmp_path, monkeypatch):
    setup, runtime, calls = _helper(tmp_path, monkeypatch, current=False)
    monkeypatch.setitem(setup.__globals__, "checkout", lambda: None)
    assert setup(None)["installed"] is True
    assert len(calls) == 1 and "--force-reinstall" not in calls[0]
