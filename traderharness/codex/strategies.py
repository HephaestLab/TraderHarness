"""Immutable strategy versions shared by Skill, experiments and the WebUI."""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path

from traderharness.agents.agent_card import AGENT_ID_PATTERN, load_card, save_card, validate_card_data
from traderharness.core.checkpoint import read_checkpoint, state_digest, write_checkpoint
from traderharness.core.lease import FileLease
from traderharness.paths import agents_dir


class StrategyStore:
    def __init__(self, root: Path | None = None) -> None:
        self.root = root or agents_dir()

    def get(self, card_id: str) -> dict:
        if not AGENT_ID_PATTERN.fullmatch(card_id):
            raise ValueError("invalid strategy id")
        card = load_card(card_id, self.root)
        if card is None:
            card = load_card(card_id)
        if card is None:
            raise ValueError(f"strategy not found: {card_id}")
        data = card.to_dict()
        metadata = data.get("version_metadata")
        if metadata:
            content = {key: value for key, value in data.items() if key != "version_metadata"}
            if state_digest(content) != metadata.get("content_sha256"):
                raise ValueError("strategy version integrity check failed")
            family, number = metadata.get("family", ""), metadata.get("number")
            if not AGENT_ID_PATTERN.fullmatch(family) or not isinstance(number, int) or number < 1:
                raise ValueError("invalid strategy version metadata")
            archive = read_checkpoint(self.root / "versions" / family / f"{number:04d}.json")
            if archive["card"] != data:
                raise ValueError("strategy archive integrity check failed")
        return {"success": True, "card": data}

    def create(self, card_data: dict, *, parent_id: str = "", hypothesis: str = "") -> dict:
        if not isinstance(card_data, dict):
            raise ValueError("card_data must be an object")
        parent = self.get(parent_id)["card"] if parent_id else None
        family = (
            str(parent.get("version_metadata", {}).get("family") or parent["id"])
            if parent
            else str(card_data.get("id", ""))
        )
        if not AGENT_ID_PATTERN.fullmatch(family) or len(family) > 55:
            raise ValueError("strategy family id must use 2–55 lowercase letters, digits or hyphens")
        if parent and not hypothesis.strip():
            raise ValueError("a new version needs an explicit change hypothesis")
        if "version_metadata" in card_data:
            raise ValueError("version metadata is assigned by the environment")
        base = {key: value for key, value in (parent or {}).items() if key != "version_metadata"}
        base.update(deepcopy(card_data))
        lease = FileLease(self.root / "versions" / family / "versions.lock")
        lease.acquire()
        try:
            existing = self.versions(family)
            number = max((item["version_metadata"]["number"] for item in existing), default=0) + 1
            while (self.root / f"{family}-v{number:03d}.json").exists():
                number += 1
            base["id"] = f"{family}-v{number:03d}"
            card = validate_card_data(base)
            card.version_metadata = {
                "family": family,
                "number": number,
                "parent_id": parent_id or None,
                "hypothesis": hypothesis.strip(),
                "created_at": datetime.now(timezone.utc).isoformat(),
                "content_sha256": state_digest(card.to_dict()),
            }
            write_checkpoint(self.root / "versions" / family / f"{number:04d}.json", {"card": card.to_dict()})
            save_card(card, self.root)
            return {
                "success": True,
                "card": card.to_dict(),
                "changes": self.compare(parent_id, card.id)["changes"] if parent else [],
            }
        finally:
            lease.release()

    def versions(self, family: str) -> list[dict]:
        if not AGENT_ID_PATTERN.fullmatch(family):
            raise ValueError("invalid strategy family")
        return [read_checkpoint(path)["card"] for path in sorted((self.root / "versions" / family).glob("*.json"))]

    def compare(self, left_id: str, right_id: str) -> dict:
        left, right = self.get(left_id)["card"], self.get(right_id)["card"]
        changes = []

        def visit(before, after, prefix=""):
            for key in sorted(set(before) | set(after)):
                if not prefix and key in {"id", "version_metadata"}:
                    continue
                old, new = before.get(key), after.get(key)
                name = f"{prefix}.{key}" if prefix else key
                if isinstance(old, dict) and isinstance(new, dict):
                    visit(old, new, name)
                elif old != new:
                    changes.append({"field": name, "before": old, "after": new})

        visit(left, right)
        return {"success": True, "left_id": left_id, "right_id": right_id, "changes": changes}
