from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]


def test_repo_codex_config_wires_the_local_traderharness_server():
    config_path = REPO_ROOT / ".codex" / "config.toml"
    config = config_path.read_text(encoding="utf-8")

    assert "[mcp_servers.traderharness]" in config
    assert 'command = "python"' in config
    launcher = "plugins/traderharness/scripts/launch_mcp.py"
    assert f'args = ["{launcher}"]' in config
    assert (REPO_ROOT / launcher).is_file()
    assert "tool_timeout_sec = 3600" in config


def test_repo_skill_and_execution_contract_are_discoverable():
    skill = REPO_ROOT / ".agents" / "skills" / "traderharness" / "SKILL.md"
    contract = (
        REPO_ROOT
        / "plugins"
        / "traderharness"
        / "skills"
        / "traderharness-backtest"
        / "references"
        / "execution-contract.md"
    )

    assert skill.is_file()
    assert contract.is_file()


def test_skill_markdown_links_work_when_only_skill_folder_is_installed(tmp_path):
    import re
    import shutil

    source = REPO_ROOT / ".agents/skills/traderharness"
    installed = tmp_path / "skills/traderharness"
    shutil.copytree(source, installed)
    for markdown in installed.rglob("*.md"):
        for link in re.findall(r"\]\(([^)]+)\)", markdown.read_text(encoding="utf-8")):
            if "://" in link or link.startswith("#"):
                continue
            target = (markdown.parent / link.split("#")[0]).resolve()
            assert target.is_relative_to(installed.resolve()), f"Skill escapes installation: {link}"
            assert target.is_file(), f"Broken installed Skill reference: {link}"


def test_runtime_probe_rejects_partial_install_without_ui_dependencies(tmp_path):
    import runpy
    import subprocess
    import sys

    helper = runpy.run_path(str(REPO_ROOT / ".agents/skills/traderharness/scripts/runtime.py"))
    # Reproduce an editable core install where OPERATIONS imports but FastAPI is absent.
    script = """
import importlib.abc
import sys
class MissingUI(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path, target=None):
        if fullname in {'fastapi', 'uvicorn'}:
            raise ModuleNotFoundError('UI dependency unavailable: ' + fullname)
sys.meta_path.insert(0, MissingUI())
""" + helper["PROBE"]
    result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True)
    assert result.returncode != 0, "An incomplete environment must not be reported runtime_ready"


def test_installed_skill_requires_its_bundled_package_version_even_with_same_tool_contract(tmp_path, monkeypatch):
    import json
    import runpy
    import subprocess
    import zipfile

    helper = runpy.run_path(str(REPO_ROOT / ".agents/skills/traderharness/scripts/runtime.py"))
    probe = helper["probe"]
    monkeypatch.setitem(probe.__globals__, "SKILL", tmp_path)
    wheels = tmp_path / "assets/runtime"
    wheels.mkdir(parents=True)
    with zipfile.ZipFile(wheels / "traderharness-1.2.0rc4-py3-none-any.whl", "w") as archive:
        archive.writestr("traderharness-1.2.0rc4.dist-info/METADATA", "Name: traderharness\nVersion: 1.2.0rc4\n")
    for version in ("1.2.0rc3", "1.2.0rc4"):
        monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: subprocess.CompletedProcess(
            args, 0, json.dumps({"python": "fixture", "version": version, "operations": []}), ""))
        assert (probe("fixture") is not None) == (version == "1.2.0rc4")
