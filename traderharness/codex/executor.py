"""Independent background supervisor and bounded, point-in-time Codex workers."""

from __future__ import annotations

import argparse
import logging
import os
import threading
import time
import uuid

from traderharness import __version__
from traderharness.codex.app_server import CodexAppServer, CodexExecutionError, select_model
from traderharness.codex.executor_store import ExecutorStore, now_iso, read_json, write_json
from traderharness.core.lease import FileLease


def runtime_call(operation, arguments):
    from traderharness.codex.runtime import request_runtime

    result = request_runtime(
        "/runtime/call",
        {"operation": operation, "arguments": arguments},
        timeout=330 if operation == "audit_run" else 45,
    )
    if result.get("success") is False:
        raise CodexExecutionError(
            result.get("error_code", "runtime_error"),
            result.get("error", "运行请求失败"),
            retryable=bool(result.get("retryable")),
        )
    return result


class ExecutorWorker:
    def __init__(self, store: ExecutorStore, job_id: str, *, rpc=None, client_factory=None, stop=None):
        self.store = store
        self.job_id = job_id
        self.rpc = rpc or runtime_call
        self.client_factory = client_factory or CodexAppServer
        self.stop = stop or threading.Event()
        self.client = None
        self.thread = None

    def cancelled(self):
        return self.stop.is_set() or self.store.get(self.job_id)["desired"] != "running"

    def status(self, status, **values):
        previous = self.store.get(self.job_id)
        if previous.get("status") != status or any(previous.get(key) != value for key, value in values.items()):
            self.store.update(self.job_id, status=status, **values)

    def start(self):
        self.thread = threading.Thread(target=self.run, name=f"executor-{self.job_id[-8:]}", daemon=True)
        self.thread.start()

    def run(self):
        lease = FileLease(self.store.directory(self.job_id) / "worker.lock")
        try:
            lease.acquire()
        except RuntimeError:
            return
        failures = 0
        try:
            while not self.cancelled():
                try:
                    job = self.store.get(self.job_id)
                    # These patches repair persistence/settings and thread isolation;
                    # v12 visible inputs/actions and frozen budgets are unchanged.
                    compatible = {__version__}
                    persistence_releases = {f"1.2.0rc{i}" for i in range(18, 27)}
                    if job.get('tool_contract') == 'v12' and __version__ in persistence_releases:
                        compatible.update({'1.2.0rc13', '1.2.0rc14', '1.2.0rc15', '1.2.0rc16', '1.2.0rc17'})
                    if job.get('tool_contract') == 'v13' and __version__ in persistence_releases - {'1.2.0rc18'}:
                        compatible.add('1.2.0rc18')  # New-run preflight does not change paper execution.
                    if __version__ in {f"1.2.0rc{i}" for i in range(20, 27)}:
                        compatible.add('1.2.0rc19')  # Data management does not change active phase contracts.
                    if __version__ in {f"1.2.0rc{i}" for i in range(21, 27)}:
                        compatible.add('1.2.0rc20')  # Data catch-up adds no decision-visible tools or inputs.
                    if __version__ in {f"1.2.0rc{i}" for i in range(22, 27)}:
                        compatible.add('1.2.0rc21')  # Parallel data imports preserve active decision contracts.
                    if __version__ in {'1.2.0rc23', '1.2.0rc24', '1.2.0rc25', '1.2.0rc26'}:
                        compatible.add('1.2.0rc22')  # Acquisition does not alter loaded trading data.
                    if __version__ in {'1.2.0rc24', '1.2.0rc25', '1.2.0rc26'}:
                        compatible.add('1.2.0rc23')  # State-file coordination preserves decision contracts.
                    if __version__ in {'1.2.0rc25', '1.2.0rc26'}:
                        compatible.add('1.2.0rc24')  # Acquisition preserves loaded data and phase contracts.
                    if __version__ == '1.2.0rc26':
                        compatible.add('1.2.0rc25')  # Data repairs preserve acknowledged account state.
                    if job["package_version"] not in compatible and not self.store.paper_recovery_accepted(self.job_id):
                        raise CodexExecutionError(
                            "executor_version_mismatch", "任务使用不同版本，请保留原环境完成或显式重新验收。"
                        )
                    if job.get("pending"):
                        self.submit_pending()
                    else:
                        phase = self.next_phase(job)
                        if phase is False:
                            return
                        if phase:
                            self.decide(phase)
                            failures = 0
                        else:
                            self.stop.wait(1)
                except CodexExecutionError as exc:
                    if exc.code == "execution_cancelled":
                        if self.cancelled():
                            break
                        self.status("waiting", last_discard_reason="window_expired")
                        if self.client:
                            self.client.close()
                            self.client = None
                        self.stop.wait(1)
                        continue
                    if self.client:
                        self.client.close()
                        self.client = None
                    failures += 1
                    if exc.retryable and failures < 3:
                        self.status(
                            "retrying", error=exc.message, error_code=exc.code, retry_at=time.time() + 5 * failures
                        )
                        self.stop.wait(5 * failures)
                        continue
                    self.block(exc.code, exc.message)
                    return
                except (OSError, RuntimeError, ValueError) as exc:
                    if self.client:
                        self.client.close()
                        self.client = None
                    failures += 1
                    if failures < 3:
                        self.status(
                            "retrying",
                            error="本地执行连接中断，正在恢复。",
                            error_code="connection_lost",
                            retry_at=time.time() + 5 * failures,
                        )
                        self.stop.wait(5 * failures)
                        continue
                    self.block("connection_lost", str(exc)[:800])
                    return
                except Exception as exc:
                    self.block(
                        "unexpected_executor_error", f"后台遇到异常，已暂停：{type(exc).__name__}: {str(exc)[:500]}"
                    )
                    return
            job = self.store.get(self.job_id)
            if job.get("status") not in {"blocked", "complete", "failed"}:
                self.status("cancelled" if job["desired"] == "cancelled" else "paused")
        finally:
            if self.client:
                self.client.close()
                self.client = None
            lease.release()

    def block(self, code, message):
        job = self.store.get(self.job_id)
        self.store.control(self.job_id, "paused")
        try:
            self.rpc(
                "pause_run" if job["kind"] == "backtest" else "pause_paper_account",
                {"run_id" if job["kind"] == "backtest" else "account_id": job["target_id"]},
            )
        except (CodexExecutionError, RuntimeError, OSError):
            pass
        self.status("blocked", error=message, error_code=code, retry_at=None)
        target = (
            f"/live?run={job['target_id']}"
            if job["kind"] == "backtest"
            else f"/paper/accounts?account={job['target_id']}"
        )
        notice = self.store.notify(
            f"{self.job_id}:{job['revision']}:{code}", title="策略执行已暂停", message=message, target=target
        )
        self.system_notification(notice)

    def system_notification(self, notice):
        if self.store.settings().get("desktop_notifications"):
            try:
                from traderharness.codex.system_notifications import notify

                notify(notice["title"], notice["message"])
            except (ImportError, OSError, RuntimeError):
                pass  # The durable notification remains available in the UI.

    def next_phase(self, job):
        if job["kind"] == "paper":
            result = self.rpc("get_paper_phase", {"account_id": job["target_id"], "wait_seconds": 0})
            account = result.get("account")
            if account:
                if account.get("desired") == "paused":
                    self.store.control(self.job_id, "paused")
                    self.status("paused")
                    return False
                if account.get("status") == "failed":
                    raise CodexExecutionError(
                        "paper_failed", account.get("error") or "模拟账户运行中断，请检查行情和执行记录。"
                    )
                if account.get("recovery_required"):
                    self.rpc("recover_paper_account", {"account_id": job["target_id"]})
                coverage = account.get("decision_coverage") or {}
                if coverage and (coverage.get("expired_phases") or not coverage.get("agent_summary_received")):
                    self.store.notify(
                        f"{self.job_id}:coverage:{account.get('current_date')}",
                        title="模拟账户存在执行缺口",
                        message="有交易窗口未完成决策，请查看执行覆盖。",
                        target=f"/paper/accounts?account={job['target_id']}",
                        severity="warning",
                    )
            if not result.get("phase_ready"):
                self.status("waiting", error=None, error_code=None, retry_at=None)
                return None
            return result
        state = self.rpc("get_run_state", {"run_id": job["target_id"]})
        status = state["status"]
        if status == "complete":
            self.finish(state)
            return False
        if status == "failed":
            raise CodexExecutionError("backtest_failed", state.get("error") or "回测环境中断，请检查运行记录。")
        if status in {"paused", "pausing"}:
            self.store.control(self.job_id, "paused")
            self.status("paused")
            return False
        if status in {"interrupted", "cancelled"}:
            if not self.cancelled():
                self.rpc("resume_run", {"run_id": job["target_id"]})
            self.status("recovering")
            return None
        for agent_id in job["config"]["models"]:
            try:
                return self.rpc(
                    "get_current_phase", {"run_id": job["target_id"], "agent_id": agent_id, "wait_seconds": 0}
                )
            except CodexExecutionError as exc:
                if exc.code not in {"turn_not_ready", "turn_wait_timeout", "run_terminal"}:
                    raise
        self.status("preparing" if not state.get("current_turns") else "waiting")
        return None

    def decide(self, phase):
        job = self.store.get(self.job_id)
        day_key = str(phase.get("date")) if job["kind"] == "paper" else "run"
        attempts = dict(job.get("attempts") or {})
        if attempts.get(day_key, 0) >= job["config"]["max_calls"]:
            raise CodexExecutionError("call_budget_exhausted", "本次决策预算已用尽，任务已暂停；失败尝试也计入预算。")
        if self.cancelled():
            return
        deadline = phase.get("deadline_at")
        if deadline is not None and time.time() >= deadline:
            return
        selection = job["config"]["models"][phase["agent_id"]]
        if self.client is None:
            self.client = self.client_factory(self.store.directory(self.job_id) / "empty-workspace").start()
            catalog = self.client.catalog()
            if not catalog["available"]:
                raise CodexExecutionError("login_required", "本机 Codex 登录已失效，请重新登录后恢复任务。")
            select_model(catalog["models"], selection["model"], selection["reasoning_effort"])
        identifier = uuid.uuid4().hex
        attempt_root = self.store.directory(self.job_id) / "attempts" / identifier
        attempts[day_key] = attempts.get(day_key, 0) + 1
        self.store.update(
            self.job_id,
            attempts=attempts,
            status="thinking",
            active_agent=phase["agent_id"],
            stage=phase.get("stage"),
            date=phase.get("date"),
            error=None,
            error_code=None,
            retry_at=None,
        )
        write_json(
            attempt_root / "request.json",
            {
                "agent_id": phase["agent_id"],
                "selection": selection,
                "observation_digest": phase.get("observation_digest"),
                "revision": phase.get("revision"),
                "phase": {key: phase.get(key) for key in ("date", "stage", "phase", "sub_window")},
                "created_at": now_iso(),
            },
        )

        def started(provenance, text):
            write_json(attempt_root / "codex-input.json", {"provenance": provenance, "input": text})
            self.store.update(self.job_id, last_provenance=provenance)

        decision = self.client.decide(
            phase,
            model=selection["model"],
            effort=selection["reasoning_effort"],
            cancel=lambda: self.cancelled() or (deadline is not None and time.time() >= deadline),
            timeout=min(240, max(1, deadline - time.time())) if deadline is not None else 240,
            on_started=started,
        )
        write_json(attempt_root / "codex-output.json", decision)
        if self.cancelled() or (deadline is not None and time.time() >= deadline):
            self.store.update(self.job_id, last_discard_reason="cancelled_or_expired")
            return
        arguments = {
            "phase_token": phase["phase_token"],
            "request_id": "background_" + identifier,
            "tool_name": decision["tool_name"],
            "arguments": decision["arguments"],
            "decision_summary": decision["decision_summary"],
            "wait_seconds": 0,
        }
        if job["kind"] == "paper":
            arguments.update(account_id=job["target_id"], execution_id=phase["execution_id"])
            operation = "call_paper_tool"
        else:
            arguments.update(run_id=job["target_id"], agent_id=phase["agent_id"])
            operation = "call_agent_tool"
        provenance = dict(job.get("model_provenance") or {})
        provenance[phase["agent_id"]] = decision["provenance"]
        tokens = dict(job.get("tokens") or {})
        total = (decision.get("usage") or {}).get("total") or {}
        for key in ("inputTokens", "outputTokens", "cachedInputTokens", "reasoningOutputTokens", "totalTokens"):
            if isinstance(total.get(key), int):
                tokens[key] = tokens.get(key, 0) + total[key]
        self.store.update(
            self.job_id,
            status="submitting",
            last_provenance=decision["provenance"],
            model_provenance=provenance,
            tokens=tokens,
            pending={"operation": operation, "arguments": arguments, "attempt": identifier},
        )
        self.submit_pending()

    def submit_pending(self):
        job = self.store.get(self.job_id)
        pending = job.get("pending")
        if not pending or self.cancelled():
            return
        attempt_root = self.store.directory(self.job_id) / "attempts" / pending["attempt"]
        try:
            receipt = self.rpc(pending["operation"], pending["arguments"])
        except CodexExecutionError as exc:
            if exc.code in {"stale_phase_token", "paper_execution_replaced", "paper_window_expired", "run_terminal"}:
                write_json(attempt_root / "discarded.json", {"error_code": exc.code, "message": exc.message})
                self.store.update(self.job_id, pending=None, last_discard_reason=exc.code, status="waiting")
                return
            raise
        write_json(attempt_root / "receipt.json", receipt)
        if not receipt.get("accepted"):
            raise CodexExecutionError("receipt_not_accepted", "环境未确认本次动作，已停止继续提交。")
        if pending["operation"] == "call_paper_tool" and receipt.get("pending"):
            self.stop.wait(0.2)
            return
        self.store.update(
            self.job_id,
            pending=None,
            status="running",
            last_decision_at=now_iso(),
            error=None,
            error_code=None,
            retry_at=None,
        )

    def finish(self, state):
        job = self.store.get(self.job_id)
        self.status("verifying", result_file=state.get("result_file"))
        audit = self.rpc("audit_run", {"run_id": job["target_id"], "verify_replay": True})
        write_json(self.store.directory(self.job_id) / "audit.json", audit)
        if not audit.get("passed"):
            self.block("audit_failed", "回测运行已结束，但重放或证据审计未通过。请查看审计记录。")
            return
        self.status(
            "complete",
            result_file=state.get("result_file"),
            audit={"passed": bool(audit.get("passed")), "findings": len(audit.get("findings") or [])},
        )
        notice = self.store.notify(
            f"{self.job_id}:complete",
            title="回测已完成",
            message="可以查看结果、逐笔证据和重放审计；收益不等于策略已通过验证。",
            target=f"/results?file={state.get('result_file', '')}",
            severity="info",
        )
        self.system_notification(notice)


def _heartbeat(store, stopping, describe):
    while not stopping.is_set():
        try:
            write_json(store.root / "daemon.json", describe())
        except OSError:
            # A status-write failure must not permanently kill the heartbeat.
            logging.getLogger(__name__).warning("后台心跳暂时无法保存，将重试。", exc_info=True)
        stopping.wait(2)


def serve(*, startup=False):
    from traderharness.codex.runtime import ensure_runtime

    store = ExecutorStore()
    owner = FileLease(store.root / "daemon.lock")
    try:
        owner.acquire()
    except RuntimeError:
        return
    if startup:
        write_json(store.root / "daemon-control.json", {"desired": "running"})
    stopping = threading.Event()
    workers = {}
    error = None

    def describe():
        return {
            "pid": os.getpid(), "status": "running", "version": __version__,
            "heartbeat": time.time(), "updated_at": now_iso(), "error": error,
            "detached": os.environ.get("TRADERHARNESS_EXECUTOR_DETACHED") == "1" or startup,
        }

    pulse = threading.Thread(target=_heartbeat, args=(store, stopping, describe), daemon=True)
    pulse.start()
    try:
        while read_json(store.root / "daemon-control.json", {"desired": "running"}).get("desired") == "running":
            try:
                ensure_runtime()
                error = None
                for job in store.list():
                    identifier = job["id"]
                    active = workers.get(identifier)
                    if active and active.thread.is_alive():
                        continue
                    if job.get("desired") != "running" or job.get("status") in {
                        "complete",
                        "blocked",
                        "corrupt",
                        "cancelled",
                    }:
                        continue
                    worker = ExecutorWorker(store, identifier, stop=stopping)
                    workers[identifier] = worker
                    worker.start()
            except (RuntimeError, OSError, ValueError) as exc:
                error = str(exc)[:800]
                store.notify("runtime-unavailable", title="本地服务尚未恢复", message=error, target="/settings")
            stopping.wait(2)
    finally:
        stopping.set()
        for worker in workers.values():
            if worker.thread:
                worker.thread.join(timeout=5)
        pulse.join(timeout=3)
        write_json(
            store.root / "daemon.json",
            {
                "pid": os.getpid(),
                "status": "stopped",
                "version": __version__,
                "heartbeat": time.time(),
                "updated_at": now_iso(),
                "error": error,
            },
        )
        owner.release()


def main():
    parser = argparse.ArgumentParser(description="TraderHarness independent background executor")
    parser.add_argument("--home")
    parser.add_argument("--startup", action="store_true")
    args = parser.parse_args()
    if args.home:
        os.environ["TRADERHARNESS_HOME"] = args.home
    from traderharness._hashseed import ensure_fixed_hash_seed

    ensure_fixed_hash_seed()
    serve(startup=args.startup)


if __name__ == "__main__":
    main()
