"""Local process lifecycle for a paper account that spans market days."""

from __future__ import annotations

import asyncio
import json
import threading
import uuid
from datetime import datetime, time
from pathlib import Path

from traderharness.core.calendar import TradingCalendar
from traderharness.core.live_feed import LiveFeed
from traderharness.core.paper_account import PaperAccountDay, PaperAccountOwner
from traderharness.core.paper_execution import MARKET_TIMEZONE
from traderharness.core.paper_runner import PaperRunConfig, PaperTradingRunner


class ContinuousPaperRunner:
    def __init__(
        self, owner: PaperAccountOwner, *, dataset_root: Path, runner_factory=None, data_preparer=None
    ) -> None:
        self.owner = owner
        self.dataset_root = dataset_root
        self.feed = LiveFeed()
        self._factory = runner_factory or PaperTradingRunner
        if data_preparer is None and runner_factory is None:
            from traderharness.data.paper_preparation import prepare_paper_data

            data_preparer = prepare_paper_data
        self._prepare_data = data_preparer
        self._cancel = threading.Event()
        self._thread = None
        self._daily = None
        self.gateway = None
        self.error = None
        self.now = lambda: datetime.now(MARKET_TIMEZONE)

    @property
    def running(self):
        return self._thread is not None and self._thread.is_alive()

    def start(self):
        self._thread = threading.Thread(
            target=self._run, name=f"paper-account-{self.owner.account_id[:8]}", daemon=True
        )
        self._thread.start()

    def stop(self):
        self._cancel.set()
        if self.gateway is not None:
            self.gateway.cancel("Paper account paused or local service stopped")
        if self._daily is not None:
            self._daily.stop()

    def _stopped(self):
        self.feed.check_health()
        return self._cancel.is_set() or self.owner.desired != "running"

    def _status(self, status, error=None):
        from traderharness.core.checkpoint import write_checkpoint

        updated = {**self.owner.document, "status": status, "error": error}
        updated.pop("desired", None)
        write_checkpoint(self.owner.store.directory(self.owner.account_id) / "account.json", updated)
        self.owner.document = updated

    def _run(self):
        try:
            asyncio.run(self._run_days())
            self._status("paused")
        except Exception as exc:
            if self._cancel.is_set() and (self._daily is None or self._daily._fatal_error is None):
                self._status("paused")
            else:
                self.error = exc
                try:
                    self._status("failed", str(exc))
                    self.feed.push("error", message=str(exc), account_id=self.owner.account_id)
                except Exception:
                    pass  # The previous acknowledged state remains the recovery source.
        finally:
            self.owner.release()
            if not self.feed.done:
                self.feed.push("run_end", account_id=self.owner.account_id, paused=self.error is None)

    async def _run_days(self):
        calendar = TradingCalendar(strict=True)
        while not self._stopped():
            now = self.now().astimezone(MARKET_TIMEZONE)
            today = now.date()
            saved = self.owner.document.get("state") or {}
            if saved.get("completed_date") == today or now.time() >= time(15, 2):
                target = calendar.next_trading_day(today)
            elif calendar.is_trading_day(today):
                target = today
            else:
                target = calendar.next_trading_day(today)
            start = datetime.combine(target, time(9), MARKET_TIMEZONE)
            if now < start:
                self._status("waiting")
                self.feed.push("paper_clock", state="waiting_next_day", next_start=start.isoformat())
                while self.now() < start and not self._stopped():
                    await asyncio.sleep(1)
                if self._stopped():
                    return
            # A suspended machine or slow preparation can cross the session
            # boundary. Re-evaluate the exchange calendar before doing work.
            current = self.now().astimezone(MARKET_TIMEZONE)
            if current.date() != target or current.time() >= time(15, 2):
                continue
            if self._prepare_data is not None:
                self._status("waiting")

                def preparation_progress(**values):
                    self.owner.document["data_preparation"] = values
                    self._status("waiting")
                    self.feed.push("paper_clock", **values)

                prepared = await self._prepare_data(
                    self.dataset_root,
                    target,
                    stopped=self._stopped,
                    progress=preparation_progress,
                )
                if prepared is None or self._stopped():
                    return
                current = self.now().astimezone(MARKET_TIMEZONE)
                if current.date() != target or current.time() >= time(15, 2):
                    continue
            self._status("running")
            document = self.owner.document
            day = PaperAccountDay(self.owner)
            options = document["options"]
            self._daily = self._factory(
                PaperRunConfig(
                    session_id=document["id"],
                    agents=[document["card"]],
                    session_date=target,
                    initial_cash=float(document["initial_cash"]),
                    mode="live",
                    poll_seconds=options.get("poll_seconds", 60),
                    max_attention_codes=options.get("max_attention_codes", 8),
                    dataset_root=self.dataset_root,
                    artifact_root=self.owner.store.directory(document["id"]) / "days" / target.isoformat(),
                ),
                account_day=day,
                client_factory=self._codex_client_factory(target)
                if options.get("decision_provider") == "codex"
                else None,
            )
            self._daily._cancel = self._cancel

            def forward(event):
                # A day ending does not terminate the continuous account stream.
                name = "paper_day_end" if event.type == "run_end" else event.type
                self.feed.push(name, **{**event.data, "account_id": document["id"]})

            self._daily.feed.set_audit_sink(forward)
            try:
                await self._daily._async_run()
            except BaseException as exc:
                if self.gateway is not None:
                    self.gateway.mark_terminal("cancelled" if self._cancel.is_set() else "failed", error=str(exc))
                raise
            if self.gateway is not None:
                self.gateway.mark_terminal("cancelled" if self._cancel.is_set() else "complete")
            if self._stopped():
                return
            if (self.owner.document.get("state") or {}).get("completed_date") != target:
                raise RuntimeError("Paper day did not settle; account stopped for recovery")
            # The next loop selects the next exchange day and keeps the same account.
            await asyncio.sleep(0)

    def _codex_client_factory(self, target):
        from traderharness.codex.client import ExternalDecisionClient
        from traderharness.codex.gateway import DecisionGateway

        root = self.owner.store.directory(self.owner.account_id) / "executors" / target.isoformat()
        accepted = 0
        for path in root.glob("*/actions.jsonl"):
            for line in path.read_text(encoding="utf-8").splitlines():
                accepted += json.loads(line).get("type") == "response_accepted"
        maximum = int(self.owner.document["options"].get("max_decision_calls_per_day", 150))
        if accepted >= maximum:
            raise RuntimeError("今日 Codex 决策调用预算已耗尽；请审阅记录后再继续")
        epoch = uuid.uuid4().hex
        self.gateway = DecisionGateway(
            run_id=f"{self.owner.account_id}-{epoch}", artifact_dir=root / epoch, max_calls=maximum - accepted
        )
        return lambda config: ExternalDecisionClient(agent_id=config["id"], gateway=self.gateway)
