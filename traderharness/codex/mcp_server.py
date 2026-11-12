"""Bundled stdio MCP server for the TraderHarness Codex plugin."""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from typing import Any

from traderharness import __version__
from traderharness.agents.tool_agent import CONTRACT_VERSION, TOOL_DEFINITIONS
from traderharness.codex.gateway import ExternalProtocolError
from traderharness.codex.session import CodexSessionManager
from traderharness.codex.workbench import UI_RESOURCE_URI, load_workbench_html
from traderharness.tools.registry import ToolRegistry

CONTROL_TOOL_NAMES = frozenset(
    {
        "inspect_runtime",
        "get_workspace_state",
        "render_traderharness_workspace",
        "launch_full_workbench",
        "create_backtest",
        "check_backtest_data",
        "get_data_inventory",
        "check_data_coverage",
        "plan_data_pull",
        "plan_latest_data_pull",
        "start_data_pull",
        "list_data_jobs",
        "get_data_job",
        "control_data_job",
        "get_run_state",
        "get_current_phase",
        "submit_decision_summary",
        "checkpoint_run",
        "resume_from_checkpoint",
        "cancel_run",
        "audit_run",
        "open_result",
    }
)


def _safe(call: Callable[..., dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
    try:
        return call(**kwargs)
    except ExternalProtocolError as exc:
        return exc.to_dict()
    except Exception as exc:  # pragma: no cover - last-resort MCP boundary
        return {
            "success": False,
            "error": str(exc),
            "error_code": "internal_error",
            "retryable": False,
            "correction": {"instruction": "Inspect the local MCP server log and audit the run."},
        }


def _catalog() -> list[dict[str, Any]]:
    registry = ToolRegistry(contract_version=CONTRACT_VERSION)
    for definition in TOOL_DEFINITIONS:
        registry.register(definition)
    return registry.get_contract_catalog()


def _app_tool_meta(*, resource_uri: str | None = None) -> dict[str, Any]:
    meta: dict[str, Any] = {
        "ui": {"visibility": ["model", "app"]},
        "openai/widgetAccessible": True,
    }
    if resource_uri:
        meta["ui"]["resourceUri"] = resource_uri
        meta["openai/outputTemplate"] = resource_uri
    return meta


def build_server(manager: CodexSessionManager | None = None):
    """Build an MCPServer instance; dependency import stays optional."""
    try:
        from mcp.server.mcpserver import MCPServer
    except ImportError as exc:  # pragma: no cover - exercised by installation smoke
        raise ImportError("TraderHarness Codex support is not installed. Run: pip install -e '.[codex]'") from exc

    sessions = manager or CodexSessionManager()
    from mcp import types as mcp_types

    server = MCPServer(
        name="traderharness",
        title="TraderHarness",
        version=__version__,
        description=(
            "Run masked, point-in-time-safe A-share backtests with Codex as the decision Agent. "
            "TraderHarness remains the sole owner of tools, portfolio state, matching and audit artifacts."
        ),
        instructions=(
            "Call inspect_runtime first, then render_traderharness_workspace. Create a backtest, render its run view, "
            "then repeatedly read get_current_phase and "
            "call only one of its available_tools with the latest phase_token. Never invent prices, codes, "
            "tool results, phase tokens or request ids. Finish with audit_run, render the result view, and open_result."
        ),
    )

    for operation, description in {
        "get_data_inventory": "Inspect actual local data files, date ranges and supported pull modes.",
        "check_data_coverage": "Check selected data types, dates and optional securities for gaps.",
        "plan_data_pull": "Preview a selected data repair and its coverage and provider limits.",
        "plan_latest_data_pull": (
            "Plan catch-up to the latest closed market session or today for disclosures. "
            "Pass the returned ranges unchanged to start_data_pull."
        ),
        "start_data_pull": "Start a user-requested durable local data pull. Return its job ID, not a completion claim.",
        "list_data_jobs": "List saved data jobs, progress and failures.",
        "get_data_job": "Read one data job and its post-write coverage results.",
        "control_data_job": "Cancel a requested data pull safely or retry its unfinished sources.",
    }.items():
        server.tool(name=operation, description=description)(getattr(sessions, operation))

    @server.resource(
        UI_RESOURCE_URI,
        name="traderharness-workbench",
        title="TraderHarness Control Card",
        description="Compact Codex control card with authoritative status and a link to the full WebMCP workbench.",
        mime_type="text/html;profile=mcp-app",
        meta={
            "ui": {
                "prefersBorder": False,
                "csp": {"connectDomains": [], "resourceDomains": []},
            },
            "openai/widgetDescription": (
                "TraderHarness control card with current run status, latest result, replay status, "
                "and a Codex Browser link to the complete localhost WebUI."
            ),
            "openai/widgetPrefersBorder": False,
        },
    )
    def traderharness_workbench_resource() -> str:
        return load_workbench_html()

    @server.tool(
        name="inspect_runtime",
        description=(
            "Check TraderHarness version, local dataset readiness, installed Agent Cards, capabilities, "
            "and whether a separate LLM API key is needed. Call this before create_backtest."
        ),
    )
    def inspect_runtime() -> dict[str, Any]:
        return _safe(sessions.inspect_runtime)

    @server.tool(
        name="check_backtest_data",
        title="Check historical data before a backtest",
        description="Read-only period source checks before creating a run. No model calls or downloads.",
    )
    def check_backtest_data(agent_ids: list[str], start_date: str, end_date: str) -> dict[str, Any]:
        return _safe(sessions.check_backtest_data, agent_ids=agent_ids, start_date=start_date, end_date=end_date)

    @server.tool(
        name="get_workspace_state",
        title="Refresh TraderHarness workbench",
        description=(
            "Return a bounded authoritative snapshot for the TraderHarness MCP Apps UI. "
            "Use result_detail='trajectory' only when the user opens decision or tool evidence."
        ),
        meta={
            **_app_tool_meta(),
            "openai/toolInvocation/invoking": "Refreshing TraderHarness…",
            "openai/toolInvocation/invoked": "TraderHarness refreshed.",
        },
    )
    def get_workspace_state(
        run_id: str = "",
        result_file: str = "",
        result_detail: str = "summary",
    ) -> dict[str, Any]:
        return _safe(
            sessions.get_workspace_state,
            run_id=run_id,
            result_file=result_file,
            result_detail=result_detail,
        )

    @server.tool(
        name="render_traderharness_workspace",
        title="Open TraderHarness workbench",
        description=(
            "Render a compact TraderHarness control card inside the conversation and ensure the full localhost "
            "WebMCP workbench is ready in Codex Browser. Call after inspect_runtime, create_backtest, or audit_run."
        ),
        meta={
            **_app_tool_meta(resource_uri=UI_RESOURCE_URI),
            "openai/toolInvocation/invoking": "Opening TraderHarness…",
            "openai/toolInvocation/invoked": "TraderHarness is ready.",
        },
        structured_output=False,
    )
    def render_traderharness_workspace(
        run_id: str = "",
        result_file: str = "",
        initial_view: str = "overview",
    ) -> Any:
        workspace = _safe(
            sessions.launch_full_workbench,
            run_id=run_id,
            result_file=result_file,
        )
        snapshot = _safe(
            sessions.get_workspace_state,
            run_id=run_id,
            result_file=result_file,
            result_detail="summary",
        )
        snapshot["initial_view"] = initial_view
        snapshot["workspace"] = workspace
        selected = snapshot.get("selected_result") or {}
        message = "TraderHarness workbench is ready."
        if selected.get("file"):
            message = f"TraderHarness workbench opened result {selected['file']}."
        return mcp_types.CallToolResult(
            content=[mcp_types.TextContent(type="text", text=message)],
            structuredContent=snapshot,
        )

    @server.tool(
        name="launch_full_workbench",
        title="Open the full TraderHarness Web App",
        description=(
            "Start the localhost-only full TraderHarness WebUI in this MCP process and return a Codex Browser URL. "
            "The full page shares Codex-hosted run state, events and persisted results with the plugin."
        ),
        meta={
            **_app_tool_meta(),
            "openai/toolInvocation/invoking": "Starting the full TraderHarness workbench…",
            "openai/toolInvocation/invoked": "Full TraderHarness workbench is ready.",
        },
    )
    def launch_full_workbench(run_id: str = "", result_file: str = "") -> dict[str, Any]:
        return _safe(
            sessions.launch_full_workbench,
            run_id=run_id,
            result_file=result_file,
        )

    @server.tool(
        name="create_backtest",
        description=(
            "Create a Codex-hosted backtest and start the in-memory engine. Dates use YYYY-MM-DD. "
            "The selected Agent Cards control persona, tools and phase requirements. No provider API key is used."
        ),
    )
    def create_backtest(
        agent_ids: list[str],
        start_date: str,
        end_date: str,
        initial_cash: int = 1_000_000,
        mask_dates: bool = True,
        mask_entities: bool = True,
        entity_mask_seed: int = 0,
        codex_model: str = "",
        codex_reasoning_effort: str = "",
    ) -> dict[str, Any]:
        return _safe(
            sessions.create_backtest,
            agent_ids=agent_ids,
            start_date=start_date,
            end_date=end_date,
            initial_cash=initial_cash,
            mask_dates=mask_dates,
            mask_entities=mask_entities,
            entity_mask_seed=entity_mask_seed,
            codex_model=codex_model,
            codex_reasoning_effort=codex_reasoning_effort,
        )

    @server.tool(
        name="get_run_state",
        description="Read total run status, active Agent turns, waiting reason, action count and result filename.",
    )
    def get_run_state(run_id: str) -> dict[str, Any]:
        return _safe(sessions.get_run_state, run_id=run_id)

    @server.tool(
        name="get_current_phase",
        description=(
            "Read the latest frozen, masked decision context and exact v5 tool schemas for one Agent. "
            "Use after_revision to avoid processing the same turn twice; wait_seconds may be 0-30."
        ),
    )
    def get_current_phase(
        run_id: str,
        agent_id: str,
        after_revision: int = 0,
        wait_seconds: float = 0.0,
    ) -> dict[str, Any]:
        return _safe(
            sessions.get_current_phase,
            run_id=run_id,
            agent_id=agent_id,
            after_revision=after_revision,
            wait_seconds=wait_seconds,
        )

    @server.tool(
        name="submit_decision_summary",
        description=(
            "Submit a visible decision summary without a tool call. This never advances a required phase; "
            "use the phase completion tool when the current contract requires explicit completion."
        ),
    )
    def submit_decision_summary(
        run_id: str,
        agent_id: str,
        phase_token: str,
        request_id: str,
        summary: str,
    ) -> dict[str, Any]:
        return _safe(
            sessions.submit_decision_summary,
            run_id=run_id,
            agent_id=agent_id,
            phase_token=phase_token,
            request_id=request_id,
            summary=summary,
        )

    @server.tool(
        name="checkpoint_run",
        description="Write a durable hash-addressed handoff checkpoint without advancing market time.",
    )
    def checkpoint_run(run_id: str, agent_id: str) -> dict[str, Any]:
        return _safe(sessions.checkpoint_run, run_id=run_id, agent_id=agent_id)

    @server.tool(
        name="resume_from_checkpoint",
        description=(
            "Validate a checkpoint hash and rotate the pending phase lease. Re-read get_current_phase after success."
        ),
    )
    def resume_from_checkpoint(run_id: str, checkpoint_id: str, sha256: str) -> dict[str, Any]:
        return _safe(
            sessions.resume_from_checkpoint,
            run_id=run_id,
            checkpoint_id=checkpoint_id,
            sha256=sha256,
        )

    @server.tool(
        name="cancel_run",
        description="Request cooperative cancellation. Any model output still in flight is audited and not executed.",
        meta=_app_tool_meta(),
    )
    def cancel_run(run_id: str, reason: str = "cancelled by user") -> dict[str, Any]:
        return _safe(sessions.cancel_run, run_id=run_id, reason=reason)

    @server.tool(
        name="audit_run",
        description=(
            "Audit action sequence, phase revisions, decision linkage, replay manifest, result provenance and hashes. "
            "Set verify_replay=true for a slower no-model rerun that compares fills, equity, metrics and behavior."
        ),
        meta=_app_tool_meta(),
    )
    def audit_run(run_id: str, verify_replay: bool = False) -> dict[str, Any]:
        return _safe(sessions.audit_run, run_id=run_id, verify_replay=verify_replay)

    @server.tool(
        name="open_result",
        description="Return the persisted result path and localhost Results deep link after the run finishes.",
    )
    def open_result(
        run_id: str,
        web_base_url: str = "",
    ) -> dict[str, Any]:
        return _safe(sessions.open_result, run_id=run_id, web_base_url=web_base_url)

    for contract in _catalog():
        tool_name = str(contract["name"])
        native_schema = json.dumps(contract["input"], ensure_ascii=False, separators=(",", ":"))
        output_schema = json.dumps(contract["output"], ensure_ascii=False, separators=(",", ":"))
        example = json.dumps(contract["example"], ensure_ascii=False, separators=(",", ":"))

        def make_native_tool(name: str):
            def native_tool(
                run_id: str,
                agent_id: str,
                phase_token: str,
                arguments: dict[str, Any],
                request_id: str = "",
                decision_summary: str = "",
                wait_seconds: float = 30.0,
            ) -> dict[str, Any]:
                return _safe(
                    sessions.call_agent_tool,
                    run_id=run_id,
                    agent_id=agent_id,
                    phase_token=phase_token,
                    tool_name=name,
                    arguments=arguments,
                    request_id=request_id or f"mcp_{uuid.uuid4().hex}",
                    decision_summary=decision_summary or None,
                    wait_seconds=wait_seconds,
                )

            return native_tool

        description = (
            f"Execute TraderHarness v5 Agent tool '{tool_name}' in the current frozen phase. "
            "The tool is accepted only when get_current_phase lists it. Copy the latest phase_token; put only "
            f"the native tool fields inside arguments. Native arguments example: {example}. "
            f"Authoritative native JSON Schema: {native_schema}. Native result contract: {output_schema}"
        )
        server.add_tool(
            make_native_tool(tool_name),
            name=tool_name,
            description=description,
        )
        registered = server._tool_manager.get_tool(tool_name)
        if registered is not None:
            registered.parameters["properties"]["arguments"] = contract["input"]

    return server


def main() -> None:
    build_server().run(transport="stdio")


if __name__ == "__main__":  # pragma: no cover
    main()
