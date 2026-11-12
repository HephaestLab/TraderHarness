"""Environment-owned continuous paper accounts, with atomic acknowledged state."""

from __future__ import annotations

import copy
import re
import uuid
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from traderharness.core.checkpoint import read_checkpoint, state_digest, write_checkpoint
from traderharness.core.lease import FileLease


class PaperAccountStore:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def directory(self, account_id: str) -> Path:
        if not re.fullmatch(r"[0-9a-f]{32}", account_id):
            raise ValueError("Invalid paper account id")
        return self.root / account_id

    def create(self, *, name: str, card: dict, initial_cash: float, **options) -> dict:
        cash = Decimal(str(initial_cash))
        if not cash.is_finite() or cash <= 0:
            raise ValueError("Initial cash must be positive and finite")
        if not str(name).strip() or len(name) > 100:
            raise ValueError("Account name must contain 1-100 characters")
        account_id = uuid.uuid4().hex
        document = {
            "schema": "paper-account-v1",
            "id": account_id,
            "name": name.strip(),
            "created_at": datetime.now(timezone.utc).isoformat(),
            "card": copy.deepcopy(card),
            "card_sha256": state_digest(card),
            "initial_cash": cash,
            "options": options,
            "revision": 0,
            "head_sha256": None,
            "state": None,
            "status": "paused",
            "error": None,
        }
        directory = self.directory(account_id)
        write_checkpoint(directory / "control.json", {"desired": "paused"})
        write_checkpoint(directory / "account.json", document)
        return self.read(account_id)

    def read(self, account_id: str) -> dict:
        directory = self.directory(account_id)
        document = read_checkpoint(directory / "account.json")
        if (
            document.get("schema") != "paper-account-v1"
            or document.get("id") != account_id
            or state_digest(document["card"]) != document["card_sha256"]
        ):
            raise ValueError("Paper account identity or frozen card was changed")
        if document["revision"]:
            receipt = read_checkpoint(directory / "receipts" / f"{document['revision']:08d}.json")
            if state_digest(receipt) != document["head_sha256"] or receipt["state_sha256"] != state_digest(
                document["state"]
            ):
                raise ValueError("Paper account receipt does not match acknowledged state")
        return {**document, "desired": read_checkpoint(directory / "control.json")["desired"]}

    def list(self) -> list[dict]:
        accounts = []
        for path in self.root.glob("*/account.json"):
            try:
                accounts.append(self.read(path.parent.name))
            except (ValueError, OSError, KeyError) as exc:
                # Preserve and surface corrupt accounts; never silently create a fresh balance.
                accounts.append({"id": path.parent.name, "status": "failed", "error": str(exc)})
        return sorted(accounts, key=lambda item: item.get("created_at", ""), reverse=True)

    def recovery_manifest(self, account_id: str) -> tuple[dict, dict]:
        """Validate the complete acknowledged history before accepting an upgrade."""
        document = self.read(account_id)
        directory = self.directory(account_id)
        revision = document["revision"]
        if type(revision) is not int or revision < 1 or not isinstance(document.get("state"), dict):
            raise ValueError("Paper recovery requires an acknowledged account history")
        expected, hashes = document["head_sha256"], []
        for index in range(revision, 0, -1):
            receipt = read_checkpoint(directory / "receipts" / f"{index:08d}.json")
            digest = state_digest(receipt)
            if digest != expected or receipt.get("revision") != index or receipt.get("account_id") != account_id:
                raise ValueError("Paper recovery receipt chain is damaged")
            hashes.append(digest)
            expected = receipt["previous_sha256"]
        if expected is not None:
            raise ValueError("Paper recovery receipt chain does not reach its origin")
        manifest = {
            "account_id": account_id,
            "account_revision": revision,
            "head_sha256": document["head_sha256"],
            "receipt_chain_sha256": state_digest(hashes),
            "card_sha256": document["card_sha256"],
            "options_sha256": state_digest(document["options"]),
            "initial_cash_sha256": state_digest(document["initial_cash"]),
            "state_sha256": state_digest(document["state"]),
            "account_sha256": state_digest(document),
        }
        return document, manifest

    def tool_receipt(self, account_id: str, call_id: str) -> dict | None:
        """Read only acknowledged receipts, verifying their chain back from the head."""
        if not re.fullmatch(r"codex_[0-9a-f]{24}", call_id):
            raise ValueError("Invalid tool call id")
        directory = self.directory(account_id)
        index = directory / "tool-receipts" / f"{call_id}.json"
        if not index.exists():
            return None
        document = self.read(account_id)
        target = read_checkpoint(index)["revision"]
        if target > document["revision"]:
            return None  # Prepared receipt; the account did not acknowledge it.
        expected = document["head_sha256"]
        for revision in range(document["revision"], target - 1, -1):
            receipt = read_checkpoint(directory / "receipts" / f"{revision:08d}.json")
            if (
                state_digest(receipt) != expected
                or receipt["account_id"] != account_id
                or receipt["revision"] != revision
            ):
                raise ValueError("Paper receipt chain is damaged")
            expected = receipt["previous_sha256"]
            if revision == target:
                if receipt["operation"].get("tool_call_id") != call_id:
                    raise ValueError("Paper tool receipt index does not match the acknowledged operation")
                return receipt
        return None

    def set_desired(self, account_id: str, desired: str) -> None:
        if desired not in {"running", "paused"}:
            raise ValueError("desired must be running or paused")
        directory = self.directory(account_id)
        self.read(account_id)
        lease = FileLease(directory / "control.lock")
        lease.acquire()
        try:
            write_checkpoint(directory / "control.json", {"desired": desired})
        finally:
            lease.release()

    def claim(self, account_id: str) -> PaperAccountOwner:
        lease = FileLease(self.directory(account_id) / "runner.lock")
        lease.acquire()
        try:
            return PaperAccountOwner(self, account_id, lease, self.read(account_id))
        except BaseException:
            lease.release()
            raise


class PaperAccountOwner:
    def __init__(self, store, account_id, lease, document) -> None:
        self.store = store
        self.account_id = account_id
        self._lease = lease
        self.document = document

    @property
    def desired(self) -> str:
        return read_checkpoint(self.store.directory(self.account_id) / "control.json")["desired"]

    def commit(self, state: dict, *, operation: dict, events: list[dict], status="running", error=None) -> dict:
        if self._lease is None:
            raise RuntimeError("Paper account ownership has been released")
        revision = self.document["revision"] + 1
        recorded_events = copy.deepcopy(events)
        for index, event in enumerate(recorded_events):
            event["data"]["account_event_id"] = f"{revision}:{index}"
        receipt = {
            "account_id": self.account_id,
            "revision": revision,
            "previous_sha256": self.document["head_sha256"],
            "state_sha256": state_digest(state),
            "operation": copy.deepcopy(operation),
            "events": recorded_events,
            "committed_at": datetime.now(timezone.utc).isoformat(),
        }
        document = {
            **self.document,
            "revision": revision,
            "head_sha256": state_digest(receipt),
            "state": copy.deepcopy(state),
            "status": status,
            "error": error,
        }
        document.pop("desired", None)
        directory = self.store.directory(self.account_id)
        # A prepared receipt beyond the acknowledged account revision is an orphan,
        # never a fill. Publish financial events only after the second write succeeds.
        write_checkpoint(directory / "receipts" / f"{revision:08d}.json", receipt)
        call_id = operation.get("tool_call_id")
        if isinstance(call_id, str) and re.fullmatch(r"codex_[0-9a-f]{24}", call_id):
            write_checkpoint(directory / "tool-receipts" / f"{call_id}.json", {"revision": revision})
        write_checkpoint(directory / "account.json", document)
        self.document = document
        events[:] = recorded_events
        return receipt

    def release(self) -> None:
        if self._lease is not None:
            self._lease.release()
            self._lease = None


class PaperAccountDay:
    """Connect a frozen account to one environment day; never replay missed fills."""

    _CONTEXT_KEYS = (
        "_decision_evidence",
        "_agent_tool_results",
        "_visible_text_evidence_ids",
        "_sandbox_call_count",
        "_paper_expired_phases",
    )

    def __init__(self, owner: PaperAccountOwner) -> None:
        self.owner = owner
        self.state = copy.deepcopy(owner.document.get("state") or {})
        self.agent = None
        self.bus = None
        self.ctx = None

    def attach(self, agent, bus) -> None:
        if agent.agent_id != self.owner.document["card"]["id"]:
            raise ValueError("Continuous account must use its frozen strategy")
        self.agent, self.bus = agent, bus
        bus._continuous_paper = True
        if self.state:
            bus.restore_state(self.state["bus"])
            agent.restore_state(self.state["agent"])

    def begin_day(self, agent, bus, current_date, calendar, dividends) -> None:
        previous = bus.current_date
        if previous and current_date < previous:
            raise ValueError("A continuous account cannot move backwards in time")
        if self.state.get("completed_date") == current_date:
            raise ValueError("This account day has already settled")
        start = self.state.get("start_date", current_date)
        if previous != current_date:
            self.ctx = None
            self.state["context"] = {}
            self.state["day_trades"] = []
            bus._set_date(current_date)
            first_action_date = previous + timedelta(days=1) if previous else current_date
            actions = []
            for action_date in calendar.get_trading_days(first_action_date, current_date):
                daily_actions = dividends.process_day(action_date, bus._portfolio)
                self._adjust_protection(daily_actions)
                self._cancel_ex_date_entries(dividends, action_date)
                actions.extend(daily_actions)
            bus._corporate_actions_today = actions
        bus._day_index = len(calendar.get_trading_days(start, current_date)) - 1
        bus._total_days = bus._day_index + 1
        self.state.update({"schema": "paper-account-day-v1", "start_date": start, "current_date": current_date})
        self.save(operation={"type": "day_started", "date": current_date, "resumed": previous == current_date})

    def _cancel_ex_date_entries(self, dividends, action_date):
        frame = getattr(dividends, "_dividends", None)
        if frame is None or frame.empty:
            return
        codes = set(frame.loc[frame["ex_date"] == action_date, "stock_code"])
        for order in self.bus._conditional_orders.values():
            if order["status"] == "active" and order["side"] == "buy" and order["stock_code"] in codes:
                # Day initialization is one account commit; do not publish an order
                # acknowledgement before its state has reached disk.
                order["status"] = "cancelled"
                order["cancel_reasoning"] = "除权除息后需重新确认买入依据"
                order["revisions"].append({"type": "corporate_action_cancel", "date": str(action_date)})

    def _adjust_protection(self, actions):
        for action in actions:
            code = action["stock_code"]
            ratio = Decimal("1") + Decimal(str(action.get("share_ratio", 0)))
            dividend = Decimal(str(action.get("cash_dividend", 0))) / Decimal(action["original_quantity"])

            def price(value):
                adjusted = ((Decimal(str(value)) - dividend) / ratio).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                if adjusted <= 0:
                    raise ValueError("除权后保护价格无效，请审阅账户保护条件")
                return float(adjusted)

            changes = []
            for order in self.bus._conditional_orders.values():
                if order["stock_code"] != code or order["status"] != "active" or order["side"] != "sell":
                    continue
                before = {key: order[key] for key in ("trigger_price", "quantity")}
                order["trigger_price"] = price(order["trigger_price"])
                # Zero means the entire sellable position, including bonus shares.
                order["quantity"] = int(Decimal(order["quantity"]) * ratio)
                revision = {
                    "type": "corporate_action",
                    "date": action["date"],
                    "before": before,
                    "after": {key: order[key] for key in before},
                }
                order["revisions"].append(revision)
                changes.append({"order_id": order["order_id"], **revision})
            plan = self.agent._position_plans.get(code)
            if plan:
                fields = ("original_structural_stop", "current_protective_stop", "confirmation_level", "entry_price")
                before = {key: plan[key] for key in fields if key in plan}
                for key in before:
                    plan[key] = price(plan[key])
                plan.setdefault("corporate_adjustments", []).append(
                    {"date": action["date"], "before": before, "after": {key: plan[key] for key in before}}
                )
            action["protective_adjustments"] = changes

    def bind_context(self, ctx) -> None:
        self.ctx = ctx
        if self.state.get("current_date") == ctx.current_date:
            ctx.tool_call_cache.update(copy.deepcopy(self.state.get("context", {})))
            ctx.trade_results[:] = copy.deepcopy(self.state.get("day_trades", []))
            ctx.traded_today.update(ctx._bus._traded_today)
        self.agent._loop.remaining_trading_days = None
        self.agent._loop.total_trading_days = None

    def save(self, *, operation: dict, events=None, completed=False, status="running") -> dict:
        if self.agent is None or self.bus is None:
            raise RuntimeError("Account environment is not attached")
        context = copy.deepcopy(self.state.get("context", {}))
        if self.ctx is not None:
            self.agent.capture_context_state(self.ctx)
            context = {
                key: copy.deepcopy(self.ctx.tool_call_cache[key])
                for key in self._CONTEXT_KEYS
                if key in self.ctx.tool_call_cache
            }
        state = {
            **self.state,
            "bus": self.bus.export_state(),
            "agent": self.agent.export_state(),
            "context": context,
            "day_trades": copy.deepcopy(self.ctx.trade_results) if self.ctx else self.state.get("day_trades", []),
        }
        if completed:
            state["completed_date"] = self.bus.current_date
            cache = self.ctx.tool_call_cache if self.ctx else {}
            state["decision_coverage"] = {
                "expired_phases": sorted(cache.get("_paper_expired_phases", [])),
                "completed_phases": sorted(cache.get("_completed_phases", {})),
                "agent_summary_received": bool(cache.get("finish_day_summary"))
                and not bool(cache.get("_finish_day_protocol_failure")),
            }
            state.setdefault("coverage_history", {})[self.bus.current_date.isoformat()] = state["decision_coverage"]
        receipt = self.owner.commit(state, operation=operation, events=events or [], status=status)
        self.state = state
        return receipt
