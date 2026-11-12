"""MCP Apps workbench resource assembly."""

from __future__ import annotations

from pathlib import Path

UI_RESOURCE_URI = "ui://traderharness/workbench-v2.html"


def workbench_asset_dir() -> Path:
    return Path(__file__).resolve().parent / "ui" / "dist"


def load_workbench_html() -> str:
    """Inline the frozen JS/CSS bundle so the sandbox needs no network access."""
    root = workbench_asset_dir()
    script_path = root / "widget.js"
    style_path = root / "style.css"
    if not script_path.is_file() or not style_path.is_file():
        raise RuntimeError("TraderHarness Codex UI assets are missing. Run `npm run build:codex` in webui.")
    script = script_path.read_text(encoding="utf-8").replace("</script", "<\\/script")
    style = style_path.read_text(encoding="utf-8")
    return (
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<style>{style}</style></head><body data-traderharness-codex-ui="v1">'
        f'<div id="root"></div><script>{script}</script></body></html>'
    )
