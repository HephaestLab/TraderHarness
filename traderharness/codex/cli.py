"""Structured commands used by the portable Skill, without an MCP dependency."""

import json
from pathlib import Path

import click


def _output(value):
    click.echo(json.dumps(value, ensure_ascii=False, default=str, allow_nan=False))


@click.group()
def codex():
    """Use the persistent localhost Skill runtime."""


@codex.command()
def start():
    """Start or reuse the local runtime and workbench."""
    from traderharness.codex.runtime import ensure_runtime

    _output(ensure_runtime())


@codex.command()
def status():
    """Report runtime availability without starting it."""
    from traderharness.codex.runtime import runtime_status

    _output(runtime_status())


@codex.command()
def stop():
    """Stop the local runtime; committed experiment state remains recoverable."""
    from traderharness.codex.runtime import request_runtime

    _output(request_runtime("/runtime/shutdown", {}))


@codex.command()
def operations():
    """List callable operations and their parameters."""
    from traderharness.codex.runtime import ensure_runtime, request_runtime

    ensure_runtime()
    _output(request_runtime("/runtime/operations"))


@codex.command()
@click.argument("operation")
@click.option("--input-file", type=click.Path(exists=True, path_type=Path), help="UTF-8 JSON argument object")
def call(operation: str, input_file: Path | None):
    """Call one runtime operation with structured arguments."""
    from traderharness.codex.runtime import ensure_runtime, request_runtime

    arguments = json.loads(input_file.read_text(encoding="utf-8-sig")) if input_file else {}
    ensure_runtime()
    result = request_runtime("/runtime/call", {"operation": operation, "arguments": arguments}, timeout=300)
    _output(result)
    if result.get("success") is False:
        raise click.exceptions.Exit(1)
