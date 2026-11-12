import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def _load(path):
    spec = importlib.util.spec_from_file_location("onboarding_test_module", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_cached_launcher_finds_checkout_when_cwd_is_repo_root(tmp_path, monkeypatch):
    launcher = _load(ROOT / "plugins/traderharness/scripts/launch_mcp.py")
    checkout = tmp_path / "checkout"
    (checkout / "traderharness/codex").mkdir(parents=True)
    (checkout / "pyproject.toml").touch()
    (checkout / "traderharness/codex/mcp_server.py").touch()
    monkeypatch.chdir(checkout)

    assert launcher.resolve_repo_root(tmp_path / "cache/scripts/launch_mcp.py", {}) == checkout


def test_doctor_checks_runtime_without_claiming_data_or_host_readiness(tmp_path):
    doctor = _load(ROOT / "scripts/codex_doctor.py")
    report = doctor.inspect_checkout(ROOT, home=tmp_path, probe=lambda _: {"ok": True})

    assert report["runtime_ready"] is True
    assert report["market_files_present"] is False
    assert report["codex_connection"] == "not_checked"
    assert report["missing_market_files"]
    assert json.loads(json.dumps(report)) == report
    assert not list(tmp_path.iterdir())


def test_doctor_reports_broken_skill_links_and_missing_dependencies(tmp_path):
    doctor = _load(ROOT / "scripts/codex_doctor.py")
    skill = tmp_path / ".agents/skills/traderharness/SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("Read [contract](references/missing.md).", encoding="utf-8")
    report = doctor.inspect_checkout(
        tmp_path,
        home=tmp_path / "data",
        probe=lambda _: {
            "ok": False,
            "error": "ModuleNotFoundError: mcp",
        },
    )

    assert report["runtime_ready"] is False
    assert any("references/missing.md" in path for path in report["broken_skill_links"])
    assert "mcp" in report["dependencies"]["error"]
    assert report["next_steps"]
