"""Launch the bundled MCP from either a source checkout or an installed package."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

RUNTIME_HINT = ".traderharness-runtime.json"


def _is_repo_root(path: Path) -> bool:
    return (
        (path / "pyproject.toml").is_file()
        and (path / "traderharness" / "codex" / "mcp_server.py").is_file()
    )


def _hinted_repo_root(plugin_root: Path) -> Path | None:
    hint = plugin_root / RUNTIME_HINT
    if not hint.is_file():
        return None
    try:
        payload = json.loads(hint.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    value = payload.get("repo_root") if isinstance(payload, dict) else None
    if not isinstance(value, str) or not value.strip():
        return None
    return Path(value).expanduser().resolve()


def resolve_repo_root(script_path: Path, environment: dict[str, str]) -> Path | None:
    """Resolve the checkout even after Codex copies the plugin into its cache."""

    plugin_root = script_path.resolve().parent.parent
    candidates: list[Path] = []
    explicit = environment.get("TRADERHARNESS_REPO_ROOT")
    if explicit:
        candidates.append(Path(explicit).expanduser())
    hinted = _hinted_repo_root(plugin_root)
    if hinted is not None:
        candidates.append(hinted)
    for key in ("CODEX_WORKSPACE_ROOT", "INIT_CWD", "PWD"):
        if environment.get(key):
            candidates.append(Path(environment[key]).expanduser())
    candidates.extend(script_path.resolve().parents)
    candidates.append(Path.cwd().resolve())
    candidates.extend(Path.cwd().resolve().parents)

    seen: set[Path] = set()
    for candidate in candidates:
        resolved = candidate.resolve()
        if resolved in seen:
            continue
        seen.add(resolved)
        if _is_repo_root(resolved):
            return resolved
    return None


def resolve_python(repo_root: Path, environment: dict[str, str]) -> Path:
    explicit = environment.get("TRADERHARNESS_PYTHON")
    if explicit:
        path = Path(explicit).expanduser().resolve()
        if path.is_file():
            return path
    candidates = (
        repo_root / ".venv" / "Scripts" / "python.exe",
        repo_root / ".venv" / "bin" / "python",
    )
    return next((path for path in candidates if path.is_file()), Path(sys.executable))


def main() -> int:
    environment = os.environ.copy()
    repo_root = resolve_repo_root(Path(__file__), environment)
    if repo_root is not None:
        python = resolve_python(repo_root, environment)
        existing = environment.get("PYTHONPATH")
        environment["PYTHONPATH"] = str(repo_root) + (os.pathsep + existing if existing else "")
        return subprocess.call(
            [str(python), "-m", "traderharness.codex.mcp_server"],
            cwd=repo_root,
            env=environment,
        )

    installed = shutil.which("traderharness-mcp")
    if installed:
        return subprocess.call([installed], env=environment)

    uv = shutil.which("uv")
    if uv:
        return subprocess.call(
            [uv, "tool", "run", "--from", "traderharness[codex]", "traderharness-mcp"],
            env=environment,
        )

    print(
        "TraderHarness MCP could not locate a source checkout or installed traderharness-mcp. "
        "Set TRADERHARNESS_REPO_ROOT or install traderharness[codex].",
        file=sys.stderr,
    )
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
