"""Portable standard-library launcher. Resolve one runtime from any cwd."""

import argparse
import json
import os
import subprocess
import sys
import zipfile
from email.parser import Parser
from pathlib import Path

SKILL = Path(__file__).resolve().parents[1]
STATE_ROOT = Path(os.environ.get("TRADERHARNESS_HOME", Path.home() / ".traderharness"))
POINTER = STATE_ROOT / "skill-runtime.json"
PROBE = (
    "import json,sys; import fastapi,uvicorn,pyarrow; "
    "from traderharness import __version__; "
    "from traderharness.server.app import create_app; "
    "from traderharness.codex.runtime import OPERATIONS; "
    "from traderharness.codex.session import CodexSessionManager; "
    "from traderharness.tools.contracts import CURRENT_TOOL_CONTRACT_VERSION; "
    "assert CURRENT_TOOL_CONTRACT_VERSION == 'v13'; "
    "assert {'get_data_inventory','plan_latest_data_pull','start_data_pull',"
    "'check_data_coverage','check_backtest_data',"
    "'create_experiment','finish_experiment_run','call_paper_tool'}.issubset(OPERATIONS); "
    "assert all(hasattr(CodexSessionManager,n) for n in OPERATIONS); "
    "print(json.dumps({'python':sys.executable,'version':__version__,'operations':sorted(OPERATIONS)}))"
)


def interpreter(root):
    return root / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def checkout():
    for root in [Path.cwd(), *SKILL.parents]:
        if (root / "pyproject.toml").is_file() and (root / "traderharness/codex/runtime.py").is_file():
            return root
    return None


def probe(python):
    try:
        process = subprocess.run(
            [str(python), "-c", PROBE], capture_output=True, text=True, encoding="utf-8", timeout=20
        )
        if process.returncode == 0:
            result = json.loads(process.stdout)
            wheels = sorted((SKILL / "assets/runtime").glob("*.whl"))
            if wheels:
                with zipfile.ZipFile(wheels[-1]) as archive:
                    metadata_path = next(name for name in archive.namelist() if name.endswith(".dist-info/METADATA"))
                    metadata = Parser().parsestr(archive.read(metadata_path).decode("utf-8"))
                if result.get("version") != metadata["Version"]:
                    return None
            return result
    except (OSError, subprocess.TimeoutExpired, ValueError):
        pass
    return None


def resolve():
    candidates = []
    if POINTER.is_file():
        try:
            candidates.append(Path(json.loads(POINTER.read_text(encoding="utf-8"))["python"]))
        except (OSError, ValueError, KeyError):
            pass
    repo = checkout()
    if repo:
        candidates.append(interpreter(repo / ".venv"))
    candidates.extend([interpreter(STATE_ROOT / "runtime/.venv"), Path(sys.executable)])
    visited = set()
    for candidate in candidates:
        key = str(candidate.resolve())
        if key in visited or not candidate.is_file():
            continue
        visited.add(key)
        result = probe(candidate)
        if result:
            return result
    return None


def remember(runtime):
    POINTER.parent.mkdir(parents=True, exist_ok=True)
    temporary = POINTER.with_suffix(".tmp")
    temporary.write_text(json.dumps({"python": runtime["python"]}), encoding="utf-8")
    temporary.replace(POINTER)


def setup(source):
    current = resolve()
    if current and not source:
        remember(current)
        return {"success": True, "reused": True, **current}
    if not (3, 10) <= sys.version_info[:2] <= (3, 12):
        raise RuntimeError("Setup requires Python 3.10–3.12; rerun with a supported interpreter")
    root = STATE_ROOT / "runtime/.venv"
    python = interpreter(root)
    if not python.exists():
        subprocess.run([sys.executable, "-m", "venv", str(root)], check=True)
    wheels = sorted((SKILL / "assets/runtime").glob("*.whl"))
    selected = source or checkout() or (wheels[-1] if wheels else None)
    if selected:
        path = Path(selected).expanduser().resolve()
        if not path.exists():
            raise RuntimeError(f"Source or wheel not found: {path}")
        requirement = str(path) + "[data,ui]"
    else:
        requirement = "traderharness[data,ui] @ git+https://github.com/HephaestLab/TraderHarness.git"
    subprocess.run([str(python), "-m", "pip", "install", requirement], check=True, stdout=sys.stderr)
    installed = probe(python)
    if source or not installed:
        # An explicit source is an update request, including a newer build with
        # the same version. Pip otherwise skips it, and a version probe cannot
        # detect stale code. Reinstall only this package after resolving deps.
        subprocess.run(
            [str(python), "-m", "pip", "install", "--force-reinstall", "--no-deps", requirement],
            check=True,
            stdout=sys.stderr,
        )
        installed = probe(python)
    if not installed:
        raise RuntimeError("Source lacks the Skill runtime. Use the matching release bundle or --source checkout-path.")
    remember(installed)
    return {"success": True, "installed": True, **installed}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("doctor")
    install = commands.add_parser("setup")
    install.add_argument("--source", help="Matching source checkout or release wheel")
    for name in ("start", "status", "operations", "stop"):
        commands.add_parser(name)
    call = commands.add_parser("call")
    call.add_argument("operation")
    call.add_argument("--input-file")
    data = commands.add_parser("data")
    data.add_argument("args", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if args.command == "setup":
        print(json.dumps(setup(args.source), ensure_ascii=False))
        return
    runtime = resolve()
    if args.command == "doctor":
        print(
            json.dumps(
                {
                    "success": True,
                    "runtime_ready": runtime is not None,
                    "runtime": runtime,
                    "skill_root": str(SKILL),
                    "state_root": str(STATE_ROOT),
                    "setup_python_supported": (3, 10) <= sys.version_info[:2] <= (3, 12),
                    "next_step": "start" if runtime else "setup",
                },
                ensure_ascii=False,
            )
        )
        return
    if not runtime:
        raise RuntimeError("Runtime missing: run this helper with setup first")
    remember(runtime)
    command = [runtime["python"], "-m", "traderharness.cli"]
    if args.command == "data":
        command.extend(["data", *args.args])
    else:
        command.extend(["codex", args.command])
        if args.command == "call":
            command.append(args.operation)
            if args.input_file:
                command.extend(["--input-file", str(Path(args.input_file).resolve())])
    env = {**os.environ, "PYTHONHASHSEED": "0", "PYTHONIOENCODING": "utf-8"}
    raise SystemExit(subprocess.run(command, env=env).returncode)


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
        print(json.dumps({"success": False, "error": str(exc)}, ensure_ascii=False))
        raise SystemExit(1)
