"""Build a portable Skill ZIP with one matching runtime wheel; never publish it."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import zipfile
from email.parser import Parser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / ".agents/skills/traderharness"


def build(wheel: Path, output: Path) -> dict:
    version = re.search(r'^version = "([^"]+)"', (ROOT / "pyproject.toml").read_text(encoding="utf-8"), re.M)[1]
    with zipfile.ZipFile(wheel) as archive:
        metadata_paths = [name for name in archive.namelist() if name.endswith(".dist-info/METADATA")]
        if len(metadata_paths) != 1:
            raise ValueError("Expected one wheel metadata record")
        metadata = Parser().parsestr(archive.read(metadata_paths[0]).decode("utf-8"))
        if metadata["Name"] != "traderharness" or metadata["Version"] != version:
            raise ValueError("Wheel version must match this source checkout")
    files = {}
    for source in sorted(SKILL.rglob("*")):
        relative = source.relative_to(SKILL)
        if source.is_file() and source.suffix in {".md", ".py", ".yaml"} and "__pycache__" not in relative.parts:
            files["traderharness/" + relative.as_posix()] = source.read_bytes()
    files["traderharness/assets/runtime/" + wheel.name] = wheel.read_bytes()
    files["traderharness/LICENSE"] = (ROOT / "LICENSE").read_bytes()
    instructions = (
        "# TraderHarness Codex Skill\n\n"
        f"Runtime version: {version}. This is a local release candidate, not a published stable release.\n\n"
        "Copy the traderharness folder into your project's .agents/skills/, then open a fresh Codex task.\n"
        "Ask: Use $traderharness to check the environment and turn my trading idea into a strategy version.\n\n"
        "Requires Python 3.10–3.12. Setup installs the included wheel into a dedicated environment and may\n"
        "download Python dependencies. New backtests require canonical market data. Codex account usage applies.\n"
        "Choose background execution to keep jobs running after the Codex window closes; the machine must stay awake.\n"
        "Manual conversation execution still needs its active Codex session. Windows login startup is optional.\n\n"
        "中文：将 traderharness 文件夹放进当前项目的 .agents/skills/，打开新 Codex 会话后调用。\n"
        "先检查环境，再设计策略；首次运行会准备 Python 依赖，历史回测另需完整行情数据。\n"
    )
    files["INSTALL.md"] = instructions.encode("utf-8")
    manifest = {"schema": "traderharness-skill-bundle-v1", "version": version,
                "files": {name: hashlib.sha256(body).hexdigest() for name, body in sorted(files.items())}}
    files["bundle-manifest.json"] = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")
    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output, "x", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, body in sorted(files.items()):
            info = zipfile.ZipInfo(name, date_time=(2020, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, body)
    digest = hashlib.sha256(output.read_bytes()).hexdigest()
    output.with_suffix(output.suffix + ".sha256").write_text(f"{digest}  {output.name}\n", encoding="ascii")
    return {"archive": str(output.resolve()), "version": version, "sha256": digest, "files": len(files)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wheel", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(build(args.wheel, args.output), ensure_ascii=False))
