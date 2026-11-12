"""Durable executor intent, receipts, status, and user-visible notifications."""

from __future__ import annotations

import hashlib
import json
import re
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from traderharness.core.checkpoint import atomic_write, read_checkpoint, read_state_text, state_digest, write_checkpoint
from traderharness.core.lease import FileLease
from traderharness.paths import codex_dir


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def read_json(path: Path, default=None):
    try:
        return json.loads(read_state_text(path))
    except FileNotFoundError:
        return default


def write_json(path: Path, value):
    atomic_write(path, json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2).encode("utf-8"))


@contextmanager
def locked(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    lease = FileLease(path)
    deadline = time.monotonic() + 5
    while True:
        try:
            lease.acquire()
            break
        except RuntimeError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.02)
    try:
        yield
    finally:
        lease.release()


class ExecutorStore:
    def __init__(self, root: Path | None = None):
        self.root = Path(root or codex_dir() / "executor")
        self.root.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def job_id(kind, target_id):
        if kind not in {"backtest", "paper"} or not isinstance(target_id, str) or not target_id:
            raise ValueError("Invalid executor target")
        return "job_" + hashlib.sha256(f"{kind}:{target_id}".encode()).hexdigest()[:24]

    def directory(self, job_id):
        if not re.fullmatch(r"job_[0-9a-f]{24}", job_id):
            raise ValueError("Invalid executor job id")
        return self.root / "jobs" / job_id

    def create(self, kind, target_id, config, *, desired="running"):
        if desired not in {"running", "paused"}:
            raise ValueError("Invalid initial executor intent")
        from traderharness import __version__
        from traderharness.tools.contracts import CURRENT_TOOL_CONTRACT_VERSION

        identifier = self.job_id(kind, target_id)
        directory = self.directory(identifier)
        with locked(directory / "definition.lock"):
            existing = read_json(directory / "definition.json")
            if existing:
                if existing["config"] != config:
                    raise ValueError("Executor configuration is frozen; create a new run or account to change it")
            else:
                write_json(
                    directory / "definition.json",
                    {
                        "id": identifier,
                        "kind": kind,
                        "target_id": target_id,
                        "config": config,
                        "created_at": now_iso(),
                        "package_version": __version__,
                        "tool_contract": CURRENT_TOOL_CONTRACT_VERSION,
                    },
                )
                write_json(directory / "control.json", {"desired": desired, "revision": 1})
                write_json(directory / "state.json", {"status": "queued", "attempts": {}, "updated_at": now_iso()})
        return self.get(identifier)

    def get(self, job_id):
        directory = self.directory(job_id)
        definition = read_json(directory / "definition.json")
        if not definition:
            raise FileNotFoundError("Executor job not found")
        state = read_json(directory / "state.json", {})
        control = read_json(directory / "control.json", {"desired": "paused", "revision": 0})
        result = {**definition, **state, **control}
        result["updated_at"] = max(state.get("updated_at", ""), control.get("updated_at", ""))
        return result

    def list(self):
        items = []
        for path in (self.root / "jobs").glob("job_*/definition.json"):
            try:
                items.append(self.get(path.parent.name))
            except (OSError, ValueError, KeyError):
                items.append(
                    {
                        "id": path.parent.name,
                        "status": "corrupt",
                        "desired": "paused",
                        "error": "执行任务记录损坏，已停止自动恢复。",
                    }
                )
        return sorted(items, key=lambda item: item.get("created_at", ""), reverse=True)

    def control(self, job_id, desired):
        if desired not in {"running", "paused", "cancelled"}:
            raise ValueError("Invalid executor intent")
        self.get(job_id)
        directory = self.directory(job_id)
        with locked(directory / "control.lock"):
            previous = read_json(directory / "control.json", {})
            write_json(
                directory / "control.json",
                {"desired": desired, "revision": previous.get("revision", 0) + 1, "updated_at": now_iso()},
            )
        return self.get(job_id)

    def update(self, job_id, **values):
        directory = self.directory(job_id)
        forbidden = {"id", "kind", "target_id", "config", "desired", "revision", "package_version", "tool_contract"}
        if forbidden.intersection(values):
            raise ValueError("State updates cannot change frozen configuration or user intent")
        with locked(directory / "state.lock"):
            state = read_json(directory / "state.json", {})
            write_json(directory / "state.json", {**state, **values, "updated_at": now_iso()})
        return self.get(job_id)

    def paper_recovery_binding(self, job_id):
        """Only this reviewed paper upgrade is eligible for explicit acceptance."""
        from traderharness import __version__
        from traderharness.tools.contracts import CURRENT_TOOL_CONTRACT_VERSION

        job = self.get(job_id)
        if (job.get("kind"), job.get("package_version"), __version__, job.get("tool_contract"),
                CURRENT_TOOL_CONTRACT_VERSION) != ("paper", "1.2.0rc18", "1.2.0rc28", "v13", "v13"):
            raise ValueError("No reviewed paper recovery path exists for this version or tool contract")
        definition = read_json(self.directory(job_id) / "definition.json")
        package = Path(__file__).resolve().parents[1]
        sources = (
            "codex/executor.py", "codex/executor_store.py", "codex/executor_service.py",
            "core/checkpoint.py", "core/paper_account.py", "core/continuous_paper.py",
        )
        return {
            "job_id": job_id, "account_id": job["target_id"],
            "source_version": job["package_version"], "accepted_version": __version__,
            "tool_contract": CURRENT_TOOL_CONTRACT_VERSION,
            "definition_sha256": state_digest(definition),
            "source_sha256": {name: hashlib.sha256((package / name).read_bytes()).hexdigest() for name in sources},
        }

    def record_paper_recovery(self, job_id, *, account_root, document, manifest, write_probe, preview_digest):
        """Append acceptance evidence; preserve the original frozen job definition."""
        binding = self.paper_recovery_binding(job_id)
        receipt = {
            "schema": "paper-upgrade-acceptance-v1", "accepted_at": now_iso(),
            "binding": binding, "account_root": str(Path(account_root).resolve()),
            "account_manifest": manifest, "account_snapshot": document,
            "write_probe": write_probe, "preview_digest": preview_digest,
            "scope": "Resume this continuous account; preserve prior decisions and do not backfill missed windows",
        }
        digest = state_digest(receipt)
        directory = self.directory(job_id)
        with locked(directory / "recovery.lock"):
            write_checkpoint(directory / "paper-recoveries" / f"{digest}.json", receipt)
            write_checkpoint(directory / "paper-recovery.json", {"receipt_sha256": digest})
            self.update(job_id, compatibility_acceptance={
                "receipt_sha256": digest, "accepted_at": receipt["accepted_at"],
                "source_version": binding["source_version"], "accepted_version": binding["accepted_version"],
                "account_revision": manifest["account_revision"],
            })
        return {"receipt_sha256": digest, "accepted_at": receipt["accepted_at"]}

    def paper_recovery_accepted(self, job_id):
        """Verify acceptance plus legitimate account successors, never a version wildcard."""
        from traderharness.core.paper_account import PaperAccountStore

        try:
            binding = self.paper_recovery_binding(job_id)
            directory = self.directory(job_id)
            index = read_checkpoint(directory / "paper-recovery.json")
            digest = index.get("receipt_sha256", "")
            if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
                return False
            receipt = read_checkpoint(directory / "paper-recoveries" / f"{digest}.json")
            if (state_digest(receipt) != digest or receipt.get("schema") != "paper-upgrade-acceptance-v1"
                    or receipt.get("binding") != binding or not receipt.get("write_probe", {}).get("preserved_bytes")):
                return False
            store = PaperAccountStore(Path(receipt["account_root"]))
            current, _ = store.recovery_manifest(binding["account_id"])
            accepted = receipt["account_manifest"]
            snapshot = receipt["account_snapshot"]
            if state_digest(snapshot) != accepted["account_sha256"]:
                return False
            if (current["revision"] < accepted["account_revision"]
                    or current["card_sha256"] != accepted["card_sha256"]
                    or state_digest(current["options"]) != accepted["options_sha256"]
                    or state_digest(current["initial_cash"]) != accepted["initial_cash_sha256"]):
                return False
            # Normal resume/day initialization legitimately appends revisions.
            # Prove that the accepted head is still an ancestor of the new head.
            expected = current["head_sha256"]
            for revision in range(current["revision"], accepted["account_revision"] - 1, -1):
                row = read_checkpoint(store.directory(binding["account_id"]) / "receipts" / f"{revision:08d}.json")
                if (state_digest(row) != expected or row.get("revision") != revision
                        or row.get("account_id") != binding["account_id"]):
                    return False
                if revision == accepted["account_revision"]:
                    return expected == accepted["head_sha256"]
                expected = row["previous_sha256"]
            return False
        except (OSError, ValueError, KeyError, TypeError):
            return False

    @staticmethod
    def public(job):
        fields = (
            "id",
            "kind",
            "target_id",
            "config",
            "created_at",
            "updated_at",
            "status",
            "desired",
            "error",
            "error_code",
            "attempts",
            "active_agent",
            "stage",
            "date",
            "last_decision_at",
            "last_provenance",
            "result_file",
            "retry_at",
            "tokens",
            "package_version",
            "tool_contract",
            "audit",
            "compatibility_acceptance",
        )
        return {key: job[key] for key in fields if key in job}

    def notify(self, key, *, title, message, target="/settings", severity="error"):
        identifier = "notice_" + hashlib.sha256(key.encode()).hexdigest()[:24]
        path = self.root / "notifications" / f"{identifier}.json"
        with locked(path.with_suffix(".lock")):
            existing = read_json(path)
            if existing:
                return existing
            value = {
                "id": identifier,
                "title": title,
                "message": message,
                "target": target,
                "severity": severity,
                "read": False,
                "created_at": now_iso(),
            }
            write_json(path, value)
            return value

    def notifications(self):
        rows = []
        for path in (self.root / "notifications").glob("notice_*.json"):
            try:
                rows.append(read_json(path))
            except (OSError, ValueError):
                continue
        return sorted(rows, key=lambda row: row["created_at"], reverse=True)[:100]

    def acknowledge(self, identifier):
        if not re.fullmatch(r"notice_[0-9a-f]{24}", identifier):
            raise ValueError("Invalid notification id")
        path = self.root / "notifications" / f"{identifier}.json"
        with locked(path.with_suffix(".lock")):
            value = read_json(path)
            if not value:
                raise FileNotFoundError("Notification not found")
            write_json(path, {**value, "read": True})

    def settings(self):
        return {"desktop_notifications": True, **read_json(self.root / "settings.json", {})}

    def save_settings(self, **values):
        if set(values) - {"desktop_notifications"} or any(type(value) is not bool for value in values.values()):
            raise ValueError("Invalid executor setting")
        with locked(self.root / "settings.lock"):
            write_json(self.root / "settings.json", {**self.settings(), **values})
        return self.settings()
