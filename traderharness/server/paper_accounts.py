"""Continuous paper account API lifecycle, separate from legacy one-day experiments."""

from __future__ import annotations

import json
import os
import threading
import uuid
from pathlib import Path

from traderharness.agents.agent_card import load_card, validate_card_data
from traderharness.core.continuous_paper import ContinuousPaperRunner
from traderharness.core.live_feed import LiveFeed
from traderharness.core.paper_account import PaperAccountStore


class PaperAccountManager:
    def __init__(self, *, storage_root: Path, dataset_root: Path, agent_root: Path, runner_factory=None):
        self.store = PaperAccountStore(storage_root)
        self.dataset_root = dataset_root
        self.agent_root = agent_root
        self._factory = runner_factory or ContinuousPaperRunner
        self._runners = {}
        self._snapshots = {}
        self._clocks = {}
        self._saved_displays = {}
        self._lock = threading.RLock()

    def create(
        self,
        *,
        agent_id: str,
        name: str,
        initial_cash=1_000_000,
        poll_seconds=60,
        max_attention_codes=8,
        decision_provider="codex",
        max_decision_calls_per_day=150,
        execution_mode="manual",
        codex_model="",
        codex_reasoning_effort="",
    ):
        card = load_card(agent_id, self.agent_root) or load_card(agent_id)
        if card is None:
            raise ValueError("未找到策略版本")
        validate_card_data(card.to_dict())
        if max_attention_codes < card.max_positions:
            raise ValueError("行情关注容量必须覆盖策略的最大持仓数")
        if not 15 <= poll_seconds <= 300 or not 1 <= max_attention_codes <= 20:
            raise ValueError("行情轮询间隔或关注容量无效")
        if decision_provider not in {"codex", "api"} or not 1 <= max_decision_calls_per_day <= 10000:
            raise ValueError("决策来源或每日调用预算无效")
        if execution_mode not in {"manual", "background"}:
            raise ValueError("执行方式无效")
        if execution_mode == "background" and (
            decision_provider != "codex" or not codex_model or not codex_reasoning_effort
        ):
            raise ValueError("后台执行需要选择 Codex 模型和推理强度")
        account = self.store.create(
            name=name,
            card=card.to_dict(),
            initial_cash=initial_cash,
            poll_seconds=poll_seconds,
            max_attention_codes=max_attention_codes,
            decision_provider=decision_provider,
            max_decision_calls_per_day=max_decision_calls_per_day,
            execution_mode=execution_mode,
            codex_model=codex_model,
            codex_reasoning_effort=codex_reasoning_effort,
        )
        from traderharness.core.paper_execution_epoch import PaperExecutionEpochStore

        PaperExecutionEpochStore(self.store, account["id"]).initialize_genesis(account)
        return self.get(account["id"])

    def get(self, account_id):
        document = self.store.read(account_id)
        state = document.get("state") or {}
        bus = state.get("bus") or {}
        portfolio = bus.get("portfolio") or {}
        if account_id not in self._saved_displays:
            from traderharness.server.paper_insights import saved_display
            self._saved_displays[account_id] = saved_display(self.store.directory(account_id))
        snapshot = self._snapshots.get(account_id) or self._saved_displays[account_id].get('snapshot', {})
        runner = self._runners.get(account_id)
        public = {
            "id": account_id,
            "name": document["name"],
            "created_at": document["created_at"],
            "agent_id": document["card"]["id"],
            "agent_name": document["card"].get("name", ""),
            "initial_cash": document["initial_cash"],
            "desired": document["desired"],
            "status": document["status"],
            "revision": document["revision"],
            "error": document["error"],
            "current_date": state.get("current_date"),
            "completed_date": state.get("completed_date"),
            "cash": portfolio.get("cash", document["initial_cash"]),
            "positions": portfolio.get("positions", {}),
            "trades": bus.get("trade_history", []),
            "equity_curve": portfolio.get("equity_history", []),
            "conditional_orders": bus.get("conditional_orders", []),
            "snapshot": snapshot,
            "snapshot_restored": bool(snapshot) and account_id not in self._snapshots,
            "clock": self._clocks.get(account_id),
            "data_preparation": document.get("data_preparation"),
            "process_active": bool(runner and runner.running),
            "recovery_required": document["desired"] == "running" and not (runner and runner.running),
            "decision_provider": document["options"].get("decision_provider", "api"),
            "execution_mode": document["options"].get("execution_mode", "manual"),
            "codex_model": document["options"].get("codex_model", ""),
            "codex_reasoning_effort": document["options"].get("codex_reasoning_effort", ""),
            "max_decision_calls_per_day": document["options"].get("max_decision_calls_per_day", 150),
            "decision_coverage": state.get("decision_coverage"),
            "research_data": self._research_data(),
            "executor_status": (
                runner.gateway.snapshot(include_context=False)["status"]
                if getattr(runner, "gateway", None) is not None
                else None
            ),
        }
        return LiveFeed._json_value(public)

    def _research_data(self):
        from datetime import datetime

        from traderharness.core.paper_execution import MARKET_TIMEZONE
        from traderharness.server.paper_insights import source_coverage

        return source_coverage(self.dataset_root, str(datetime.now(MARKET_TIMEZONE).date()))

    def list(self):
        result = []
        for document in self.store.list():
            if "card" not in document:
                result.append(document)
            else:
                result.append(self.get(document["id"]))
        return result

    def review(self, account_id, *, section="trades", offset=0, limit=20, revision=None):
        """Page acknowledged evidence; optional revision prevents mixed-state reviews."""
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 200:
            raise ValueError("offset must be nonnegative and limit must be an integer from 1 to 200")
        if revision is not None and (type(revision) is not int or revision < 0):
            raise ValueError("revision must be a nonnegative integer")
        document = self.store.read(account_id)
        if revision is not None and revision != document["revision"]:
            raise ValueError("Account revision changed; reload the review before continuing")
        state = document.get("state") or {}
        bus, agent = state.get("bus") or {}, state.get("agent") or {}
        if section == "trades":
            rows, kind = bus.get("trade_history", []), "trade"
        elif section == "orders":
            rows, kind = bus.get("conditional_order_events", []), "order-event"
        elif section == "memory":
            rows, kind = agent.get("memory_events", []), "memory"
        elif section == "decisions":
            rows, kind = agent.get("trajectory", {}).get("steps", []), "decision"
        elif section == "coverage":
            rows = [{"date": day, **value} for day, value in sorted(state.get("coverage_history", {}).items())]
            kind = "coverage"
        else:
            raise ValueError("Unknown review section")
        selected = rows[offset : offset + limit]
        return LiveFeed._json_value(
            {
                "account_id": account_id,
                "revision": document["revision"],
                "section": section,
                "offset": offset,
                "limit": limit,
                "total": len(rows),
                "next_offset": offset + len(selected) if offset + len(selected) < len(rows) else None,
                "items": [
                    {"id": f"paper-{account_id}-{kind}-{index}", "index": index, "data": row}
                    for index, row in enumerate(selected, start=offset)
                ],
            }
        )

    def analysis(self, account_id, *, date=None, offset=0, limit=200, revision=None):
        from traderharness.server.paper_insights import analysis
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 200:
            raise ValueError('Invalid analysis page')
        document = self.store.read(account_id)
        if revision is not None and revision != document['revision']:
            raise ValueError('Account revision changed; reload the review before continuing')
        return LiveFeed._json_value(analysis(document, self.dataset_root, date, offset, limit))

    def resume(self, account_id, *, require_running=False):
        with self._lock:
            if require_running and self.store.read(account_id)["desired"] != "running":
                return self.get(account_id)
            existing = self._runners.get(account_id)
            if existing and existing.running:
                if self.store.read(account_id)["desired"] == "paused":
                    raise ValueError("账户仍在完成暂停，请等待停止后再恢复")
                return self.get(account_id)
            owner = self.store.claim(account_id)
            try:
                self.store.set_desired(account_id, "running")
                runner = self._factory(owner, dataset_root=self.dataset_root)
                journal = self.store.directory(account_id) / "events" / f"{uuid.uuid4().hex}.jsonl"
                journal.parent.mkdir(parents=True, exist_ok=True)
                sequence = 0

                def observe(event):
                    nonlocal sequence
                    sequence += 1
                    entry = {"sequence": sequence, "type": event.type, "ts": event.ts, "data": event.data}
                    payload = (json.dumps(entry, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")
                    with journal.open("ab") as stream:
                        stream.write(payload)
                        stream.flush()
                        os.fsync(stream.fileno())
                    if event.type == "paper_snapshot":
                        self._snapshots[account_id] = event.data
                        from traderharness.codex.executor_store import write_json
                        write_json(self.store.directory(account_id) / 'display.json', {'snapshot': event.data})
                    elif event.type == "paper_clock":
                        self._clocks[account_id] = event.data

                runner.feed.set_audit_sink(observe)
                self._runners[account_id] = runner
                runner.start()
            except BaseException:
                owner.release()
                raise
        return self.get(account_id)

    def pause(self, account_id):
        with self._lock:
            self.store.set_desired(account_id, "paused")
            runner = self._runners.get(account_id)
            if runner and runner.running:
                runner.stop()
        return self.get(account_id)

    def recover_running(self):
        """Resume only the user's persisted running intent after service restart."""
        for document in self.store.list():
            if document.get("desired") == "running" and document.get("status") != "failed":
                try:
                    self.resume(document["id"], require_running=True)
                except (RuntimeError, OSError, ValueError):
                    continue  # Another local process may already own this account.

    def shutdown(self):
        # Keep desired=running for process recovery; user pause is a separate operation.
        for runner in self._runners.values():
            if runner.running:
                runner.stop()
