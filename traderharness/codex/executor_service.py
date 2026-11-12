"""Application-facing operations for managed Codex execution."""

from __future__ import annotations

import time

from traderharness.codex.app_server import CodexAppServer, CodexExecutionError, select_model
from traderharness.codex.background import daemon_status, ensure_daemon, request_stop, startup_status
from traderharness.codex.executor_store import ExecutorStore, locked, read_json, write_json


class ExecutorService:
    def __init__(self, manager, *, store=None, launcher=None):
        self.manager = manager
        self.store = store or ExecutorStore()
        self.launcher = launcher or (lambda: ensure_daemon(self.store.root))

    def models(self, *, refresh=False):
        path = self.store.root / "models.json"
        with locked(self.store.root / "models.lock"):
            saved = read_json(path, {})
            if not refresh and time.time() - saved.get("checked_at", 0) < 120:
                return saved
            try:
                with CodexAppServer(self.store.root / "catalog-workspace") as client:
                    result = client.catalog()
            except (CodexExecutionError, OSError) as exc:
                result = {
                    "available": False,
                    "models": [],
                    "error": str(exc),
                    "error_code": getattr(exc, "code", "codex_unavailable"),
                    "auth_mode": None,
                }
            result["checked_at"] = time.time()
            write_json(path, result)
            return result

    def validate_models(self, models):
        catalog = self.models(refresh=True)
        if not catalog.get("available"):
            raise ValueError(catalog.get("error") or "Codex 尚未连接，请在设置中检查登录。")
        try:
            return {
                agent: select_model(
                    catalog["models"], selection.get("model", ""), selection.get("reasoning_effort", "")
                )
                for agent, selection in models.items()
            }
        except CodexExecutionError as exc:
            raise ValueError(str(exc)) from exc

    def start_backtest(
        self,
        *,
        agent_ids,
        models,
        start_date,
        end_date,
        initial_cash=1_000_000,
        mask_dates=True,
        mask_entities=True,
        entity_mask_seed=42,
        max_decision_calls=150,
        max_trading_days=20,
        request_id="",
    ):
        if set(models) != set(agent_ids):
            raise ValueError("请为每个策略选择独立的模型和推理强度")
        choices = self.validate_models(models)
        self.launcher()
        same = len({(item["model"], item["reasoning_effort"]) for item in choices.values()}) == 1
        first = next(iter(choices.values()))
        result = self.manager.create_backtest(
            agent_ids=agent_ids,
            start_date=start_date,
            end_date=end_date,
            initial_cash=initial_cash,
            mask_dates=mask_dates,
            mask_entities=mask_entities,
            entity_mask_seed=entity_mask_seed,
            max_decision_calls=max_decision_calls,
            max_trading_days=max_trading_days,
            request_id=request_id,
            codex_model=first["model"] if same else "",
            codex_reasoning_effort=first["reasoning_effort"] if same else "",
            codex_models=choices,
        )
        job = self.store.create("backtest", result["run_id"], {"models": choices, "max_calls": max_decision_calls})
        return {**result, "id": result["run_id"], "executor": self.store.public(job)}

    def start_paper(self, account_id):
        account = self.manager.paper_accounts.get(account_id)
        if account.get("execution_mode") != "background":
            return self.manager.paper_accounts.resume(account_id)
        choices = self.validate_models(
            {
                account["agent_id"]: {
                    "model": account.get("codex_model", ""),
                    "reasoning_effort": account.get("codex_reasoning_effort", ""),
                }
            }
        )
        job = self.store.create(
            "paper",
            account_id,
            {"models": choices, "max_calls": account["max_decision_calls_per_day"]},
            desired="paused",
        )
        self._accept_paper_recovery_on_resume(job)
        self.launcher()
        if job["desired"] == "running" and account.get("process_active"):
            return {**account, "executor": self.store.public(job)}
        account = self.manager.paper_accounts.resume(account_id)
        self.store.update(job["id"], status="queued", error=None, error_code=None, retry_at=None)
        self.store.control(job["id"], "running")
        return {**account, "executor": self.store.public(self.store.get(job["id"]))}

    def paper_recovery(self, account_id, *, apply=False, expected_digest=None):
        """Preview or explicitly accept one reviewed paper upgrade without starting it.

        This keeps all frozen account/job metadata unchanged. An acceptance is
        separate evidence, bound to the checked history and actual source files.
        """
        from traderharness.agents.agent_card import validate_card_data
        from traderharness.core.checkpoint import probe_state_file, state_digest

        job_id = self.store.job_id("paper", account_id)
        accounts = self.manager.paper_accounts.store

        def inspect():
            job = self.store.get(job_id)
            binding = self.store.paper_recovery_binding(job_id)
            document, manifest = accounts.recovery_manifest(account_id)
            validate_card_data(document["card"])
            options = document["options"]
            expected_config = {
                "models": {document["card"]["id"]: {
                    "model": options.get("codex_model"),
                    "reasoning_effort": options.get("codex_reasoning_effort"),
                }},
                "max_calls": options.get("max_decision_calls_per_day"),
            }
            if (options.get("execution_mode") != "background" or options.get("decision_provider") != "codex"
                    or type(expected_config["max_calls"]) is not int or not 1 <= expected_config["max_calls"] <= 10000
                    or not options.get("codex_model") or not options.get("codex_reasoning_effort")
                    or job["config"] != expected_config):
                raise ValueError("Paper recovery requires the original frozen model, effort and daily budget")
            accepted = self.store.paper_recovery_accepted(job_id)
            if document["desired"] != "paused" or job["desired"] != "paused":
                raise ValueError("Pause the account and executor before accepting paper recovery")
            if self.manager.paper_accounts.get(account_id).get("process_active"):
                raise ValueError("Wait for the paper account to stop before accepting recovery")
            preserved = {key: job.get(key) for key in ("attempts", "tokens", "pending", "status", "desired")}
            preview = {
                "schema": "paper-recovery-preview-v1", "binding": binding,
                "account_manifest": manifest, "executor_state_sha256": state_digest(preserved),
            }
            portfolio = (document["state"].get("bus") or {}).get("portfolio") or {}
            return document, manifest, {
                "account_id": account_id, "job_id": job_id,
                "source_version": binding["source_version"], "accepted_version": binding["accepted_version"],
                "tool_contract": binding["tool_contract"], "account_revision": manifest["account_revision"],
                "head_sha256": manifest["head_sha256"], "card_sha256": manifest["card_sha256"],
                "models": job["config"]["models"], "max_calls_per_day": job["config"]["max_calls"],
                "attempts": job.get("attempts", {}), "cash": str(portfolio.get("cash", document["initial_cash"])),
                "positions": portfolio.get("positions", {}),
                "requires_acceptance": not accepted, "can_accept": True, "accepted": accepted,
                "preview_digest": state_digest(preview),
                "message": "保留原账户、冻结策略、资金持仓和调用预算；核验全部回执及 Windows 原子保存后记录兼容验收。",
            }

        document, manifest, preview = inspect()
        if not apply:
            return preview
        if not isinstance(expected_digest, str) or preview["preview_digest"] != expected_digest:
            raise ValueError("Recovery preview changed; reload before accepting（账户状态已变化）")
        # The runner lease prevents account initialization or state commits
        # between the acceptance check, exact-byte write probe and receipt.
        owner = accounts.claim(account_id)
        try:
            document, manifest, checked = inspect()
            if checked["preview_digest"] != expected_digest:
                raise ValueError("Recovery preview changed; reload before accepting（账户状态已变化）")
            write_probe = probe_state_file(accounts.directory(account_id) / "account.json")
            write_probe["control"] = probe_state_file(accounts.directory(account_id) / "control.json")
            result = self.store.record_paper_recovery(
                job_id, account_root=accounts.root, document=document, manifest=manifest,
                write_probe=write_probe, preview_digest=expected_digest,
            )
            return {**checked, "accepted": True, "requires_acceptance": False,
                    "write_probe": write_probe, "acceptance": result}
        finally:
            owner.release()

    def _accept_paper_recovery_on_resume(self, job):
        from traderharness import __version__

        if job.get("package_version") == __version__:
            return
        if self.store.paper_recovery_accepted(job["id"]):
            return
        preview = self.paper_recovery(job["target_id"])
        self.paper_recovery(job["target_id"], apply=True, expected_digest=preview["preview_digest"])

    def control(self, job_id, action):
        job = self.store.get(job_id)
        if action not in {"pause", "resume", "cancel"}:
            raise ValueError("Unknown executor action")
        if action == "resume":
            self.validate_models(job["config"]["models"])
            if job["kind"] == "paper":
                self._accept_paper_recovery_on_resume(job)
            self.launcher()
        if action != "resume":
            self.store.control(job_id, {"pause": "paused", "cancel": "cancelled"}[action])
        if job["kind"] == "backtest":
            getattr(self.manager, {"pause": "pause_run", "resume": "resume_run", "cancel": "cancel_run"}[action])(
                run_id=job["target_id"]
            )
        else:
            getattr(self.manager.paper_accounts, "resume" if action == "resume" else "pause")(job["target_id"])
        if action == "resume":
            self.store.update(job_id, status="queued", error=None, error_code=None, retry_at=None)
            self.store.control(job_id, "running")
        return self.store.public(self.store.get(job_id))

    def pause_paper(self, account_id):
        identifier = self.store.job_id("paper", account_id)
        try:
            self.store.control(identifier, "paused")
        except FileNotFoundError:
            pass
        return self.manager.paper_accounts.pause(account_id)

    def status(self):
        return {
            "daemon": daemon_status(self.store.root),
            "startup": startup_status(),
            "settings": self.store.settings(),
            "jobs": [self.store.public(item) for item in self.store.list()],
            "notifications": self.store.notifications(),
        }

    def stop(self):
        failures = []
        for job in self.store.list():
            if job.get("desired") == "running" and job.get("status") not in {"complete", "cancelled", "corrupt"}:
                try:
                    self.control(job["id"], "pause")
                except (RuntimeError, ValueError, OSError) as exc:
                    failures.append(str(exc))
        request_stop(self.store.root)
        return {"success": not failures, "errors": failures, **self.status()}
