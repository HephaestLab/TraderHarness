from __future__ import annotations

import importlib.util
import json
import shutil
import sys
from pathlib import Path

import pytest

mcp = pytest.importorskip("mcp")


def _load_launcher(path: Path):
    spec = importlib.util.spec_from_file_location("traderharness_plugin_launcher", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_bundled_mcp_launcher_resolves_repo_after_plugin_is_cached(tmp_path: Path):
    repo_root = Path(__file__).resolve().parents[2]
    source_launcher = repo_root / "plugins" / "traderharness" / "scripts" / "launch_mcp.py"
    cached_plugin = tmp_path / "cache" / "personal" / "traderharness" / "0.1.0"
    cached_launcher = cached_plugin / "scripts" / "launch_mcp.py"
    cached_launcher.parent.mkdir(parents=True)
    shutil.copy2(source_launcher, cached_launcher)
    (cached_plugin / ".traderharness-runtime.json").write_text(
        json.dumps({"repo_root": str(repo_root)}),
        encoding="utf-8",
    )

    launcher = _load_launcher(cached_launcher)

    assert launcher.resolve_repo_root(cached_launcher, {}) == repo_root
    checkout = tmp_path / "runtime"
    interpreter = checkout / ".venv" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    interpreter.parent.mkdir(parents=True)
    interpreter.touch()
    assert launcher.resolve_python(checkout, {}) == interpreter


@pytest.mark.asyncio
async def test_bundled_mcp_stdio_lists_all_tools_and_inspects_runtime():
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    repo_root = Path(__file__).resolve().parents[2]
    launcher = repo_root / "plugins" / "traderharness" / "scripts" / "launch_mcp.py"
    params = StdioServerParameters(command=sys.executable, args=[str(launcher)])

    async with stdio_client(params) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            listing = await session.list_tools()
            names = {tool.name for tool in listing.tools}
            resources = await session.list_resources()
            widget = await session.read_resource("ui://traderharness/workbench-v2.html")
            result = await session.call_tool("inspect_runtime", {})
            rendered = await session.call_tool("render_traderharness_workspace", {})
            inventory = await session.call_tool("get_data_inventory", {})
            latest = await session.call_tool("plan_latest_data_pull", {"datasets": ["benchmark"]})

    assert len(names) == 52
    assert not latest.is_error
    assert set(latest.structured_content["ranges"]) == {"benchmark"}
    assert {
        "get_data_inventory",
        "check_data_coverage",
        "plan_data_pull",
        "start_data_pull",
        "list_data_jobs",
        "get_data_job",
        "control_data_job",
    } <= names
    assert not inventory.is_error
    assert len(inventory.structured_content["datasets"]) == 12
    assert any(item["id"] == "fundamentals_summary" for item in inventory.structured_content["datasets"])
    assert {"check_backtest_data", "create_backtest", "get_current_phase", "audit_run", "place_order"} <= names
    assert {"get_workspace_state", "render_traderharness_workspace", "launch_full_workbench"} <= names
    assert any(str(resource.uri) == "ui://traderharness/workbench-v2.html" for resource in resources.resources)
    assert "data-traderharness-codex-ui" in widget.contents[0].text
    assert result.is_error is False
    assert result.structured_content["decision_provider"] == "codex_host"
    assert result.structured_content["llm_api_key_required"] is False
    assert rendered.is_error is False
    assert rendered.structured_content["schema_version"] == 1
    assert rendered.structured_content["workspace"]["ready"] is True
