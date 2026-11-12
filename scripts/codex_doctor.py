"""Check a source checkout before connecting Codex; no install, download or server startup."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MARKET_FILES = (
    "daily.parquet", "announcements.parquet", "news_cls.parquet", "fundamentals.parquet",
    "valuation.parquet", "dividends.parquet", "index_300.parquet", "metadata.json",
)
REQUIRED_FILES = (
    "pyproject.toml", ".codex/config.toml", ".agents/skills/traderharness/SKILL.md",
    "plugins/traderharness/scripts/launch_mcp.py", "traderharness/ui/static/index.html",
)
PROBE = """
import importlib, json, sys
try:
    for name in ('mcp.server.mcpserver', 'pandas', 'pyarrow', 'fastapi', 'uvicorn', 'flashtext'):
        importlib.import_module(name)
    from mcp.server.mcpserver import MCPServer
    print(json.dumps({'ok': True, 'python_version': list(sys.version_info[:3])}))
except Exception as exc:
    print(json.dumps({'ok': False, 'error': type(exc).__name__ + ': ' + str(exc)}))
"""


def runtime_probe(python: Path) -> dict:
    try:
        process = subprocess.run(
            [str(python), "-c", PROBE], cwd=ROOT, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=30,
        )
        if process.returncode:
            return {"ok": False, "error": process.stderr.strip()[-1000:]}
        return json.loads(process.stdout)
    except (OSError, subprocess.TimeoutExpired, ValueError) as exc:
        return {"ok": False, "error": str(exc)}


def inspect_checkout(root: Path, *, home: Path | None = None, probe=runtime_probe) -> dict:
    root = root.resolve()
    explicit = os.environ.get("TRADERHARNESS_PYTHON")
    candidates = [root / ".venv/Scripts/python.exe", root / ".venv/bin/python"]
    python = Path(explicit).expanduser().resolve() if explicit else next(
        (path for path in candidates if path.is_file()), Path(sys.executable),
    )
    dependencies = probe(python)
    version = dependencies.get("python_version", list(sys.version_info[:3]))
    supported = (3, 10) <= tuple(version[:2]) <= (3, 12)
    missing = [name for name in REQUIRED_FILES if not (root / name).is_file()]
    broken = []
    for source in (root / ".agents/skills/traderharness").rglob("*.md"):
        for target in re.findall(r"\]\(([^)]+)\)", source.read_text(encoding="utf-8")):
            if "://" in target or target.startswith("#"):
                continue
            if not (source.parent / target.split("#", 1)[0]).is_file():
                broken.append(f"{source.relative_to(root).as_posix()}: {target}")
    state = home if home is not None else Path(os.environ.get("TRADERHARNESS_HOME", "~/.traderharness")).expanduser()
    dataset = state / "dataset"
    missing_market = [name for name in MARKET_FILES if not (dataset / name).is_file()]
    if not next((dataset / "5min_clean").rglob("*.parquet"), None):
        missing_market.append("5min_clean/**/*.parquet")
    runtime_ready = bool(dependencies.get("ok") and supported and not missing and not broken)
    steps = []
    if not supported:
        steps.append("Use Python 3.10-3.12 and recreate the project virtual environment.")
    if not dependencies.get("ok"):
        steps.append(f'Install into the selected Python: "{python}" -m pip install -e ".[codex,data,ui]"')
    if missing or broken:
        steps.append("Use a complete source checkout; restore the missing files or skill references.")
    if missing_market:
        steps.append("Preview the recorded experiment without data, or run traderharness data download --full.")
    steps.append("In Codex, trust this project and verify inspect_runtime is available in a new task.")
    steps.append("Before a backtest, run traderharness data doctor --start YYYY-MM-DD --end YYYY-MM-DD.")
    return {
        "runtime_ready": runtime_ready, "python": str(python), "python_supported": supported,
        "dependencies": dependencies, "missing_files": missing, "broken_skill_links": broken,
        "market_files_present": not missing_market, "missing_market_files": missing_market,
        "dataset": str(dataset), "data_coverage": "not_checked", "codex_connection": "not_checked",
        "preview_url": "https://hephaestlab.github.io/TraderHarness/zh/masking-ab-showcase/",
        "next_steps": steps,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="Print a machine-readable diagnostic report")
    args = parser.parse_args()
    report = inspect_checkout(ROOT)
    if args.json:
        print(json.dumps(report, ensure_ascii=True, indent=2))
    else:
        print("TraderHarness / Codex setup check")
        print(f"Python: {report['python']}")
        print(f"Local runtime: {'ready' if report['runtime_ready'] else 'needs attention'}")
        print(f"Market files: {'present' if report['market_files_present'] else 'incomplete'} (coverage not checked)")
        print("Codex tool connection: verify inside Codex")
        for name in ("missing_files", "broken_skill_links", "missing_market_files"):
            if report[name]:
                print(f"{name}: {', '.join(report[name])}")
        if report["dependencies"].get("error"):
            print(report["dependencies"]["error"])
        for step in report["next_steps"]:
            print(f"- {step}")
    return 0 if report["runtime_ready"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
