"""Public orchestration operations; experiment facts come only from saved engine results."""

from __future__ import annotations

import hashlib
import json
import math

from traderharness.codex.experiments import ExperimentStore
from traderharness.codex.gateway import ExternalProtocolError
from traderharness.core.checkpoint import atomic_write, read_checkpoint
from traderharness.result_review import build_review_pack
from traderharness.tools.decision_evidence import strategy_rule_ids


def _completed_exits(trades):
    quantities = {}
    completed = 0
    for review in trades:
        trade = review["trade"]
        code = trade["stock_code"]
        before = quantities.get(code, 0)
        if trade.get("action") == "buy":
            quantities[code] = before + trade["quantity"]
        elif trade.get("action") == "sell":
            quantities[code] = max(0, before - trade["quantity"])
            completed += before > 0 and quantities[code] == 0
    return completed


class ExperimentOperations:
    @property
    def experiments(self):
        return ExperimentStore()

    def create_experiment(
        self,
        *,
        baseline_id: str,
        discovery_start: str,
        discovery_end: str,
        validation_start: str,
        validation_end: str,
        initial_cash: int = 1_000_000,
        entity_mask_seed: int = 0,
        codex_model: str = "",
        codex_reasoning_effort: str = "",
        max_candidates: int = 3,
        max_runs: int = 5,
        max_decision_calls_per_run: int = 1000,
        max_total_decision_calls: int = 5000,
        min_validation_days: int = 20,
        min_completed_exits: int = 5,
        min_return_improvement_pct: float = 0,
        max_drawdown_increase_pct: float = 0,
    ) -> dict:
        arguments = {key: value for key, value in locals().items() if key != "self"}
        return {"success": True, "experiment": self.experiments.create(**arguments)}

    def get_experiment(self, *, experiment_id: str) -> dict:
        return {"success": True, "experiment": self._hydrate_decision_calls(self.experiments.read(experiment_id))}

    def _decision_call_metadata(self, run_id: str) -> dict:
        # action_count includes context, receipt and lifecycle events. Only
        # accepted gateway requests consume the experiment's decision budget.
        calls = (self.get_run_state(run_id).get("budget") or {}).get("accepted_calls")
        if type(calls) is not int or calls < 0:
            return {"actual_decision_calls": None, "decision_calls_source": "unavailable"}
        return {"actual_decision_calls": calls, "decision_calls_source": "gateway.accepted_calls"}

    def _hydrate_decision_calls(self, document: dict) -> dict:
        # Old assessments persisted event counts. Correct their read projection
        # from the original gateway without rewriting historical audit/review files.
        for run in document.get("runs", []):
            assessment = run.get("assessment")
            if not assessment or assessment.get("decision_calls_source") == "gateway.accepted_calls":
                continue
            try:
                metadata = self._decision_call_metadata(run["run_id"])
            except (OSError, ValueError, KeyError, ExternalProtocolError):
                metadata = {"actual_decision_calls": None, "decision_calls_source": "unavailable"}
            assessment.update(metadata)
        return document

    def list_experiments(self) -> dict:
        store = self.experiments
        return {
            "success": True,
            "experiments": [self._hydrate_decision_calls(store.read(path.parent.name))
                            for path in sorted(store.root.glob("*/experiment.json"))],
        }

    def propose_experiment_candidate(self, *, experiment_id: str, card_data: dict, hypothesis: str) -> dict:
        return {"success": True, **self.experiments.propose(experiment_id, card_data=card_data, hypothesis=hypothesis)}

    def start_experiment_run(self, *, experiment_id: str, stage: str, candidate_id: str = "") -> dict:
        reservation = self.experiments.start_run(
            experiment_id, stage=stage, candidate_id=candidate_id, launch=self.create_backtest
        )
        return {
            "success": True,
            "experiment_run": reservation,
            "run": self.get_run_state(reservation["run_id"]),
            "instruction": "Execute this run through get_current_phase/call_agent_tool using isolated decision "
            "workers. For validation, give workers only frozen cards and current masked observations.",
        }

    def build_run_review(self, *, run_id: str) -> dict:
        managed = self._require_run(run_id)
        if self.get_run_state(run_id)["status"] != "complete":
            raise ValueError("Finish the run before building a complete review")
        path = managed.runner.result_path
        document = json.loads(path.read_text(encoding="utf-8"))
        pack = build_review_pack(document, source_file=str(path))
        pack["source"]["result_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
        pack_path = managed.artifact_dir / "review-pack.json"
        atomic_write(pack_path, json.dumps(pack, ensure_ascii=False, allow_nan=False, default=str).encode("utf-8"))
        return {
            "success": True,
            "run_id": run_id,
            "review_file": str(pack_path),
            "review_sha256": hashlib.sha256(pack_path.read_bytes()).hexdigest(),
            "coverage": {key: value["review_coverage"] for key, value in pack["agents"].items()},
        }

    def export_run_share(self, *, run_id: str, output_directory: str) -> dict:
        from pathlib import Path

        from traderharness.result_share import export_share_package

        managed = self._require_run(run_id)
        if self.get_run_state(run_id)["status"] != "complete":
            raise ValueError("Complete the run before sharing its summary")
        return export_share_package(managed.runner.result_path, Path(output_directory).expanduser().resolve())

    def finish_experiment_run(self, *, experiment_id: str, run_id: str) -> dict:
        store = self.experiments
        experiment = store.read(experiment_id)
        reservation = next((run for run in experiment["runs"] if run["run_id"] == run_id), None)
        if reservation is None:
            raise ValueError("Run does not belong to this experiment")
        managed = self._require_run(run_id)
        if self.get_run_state(run_id)["status"] != "complete":
            raise ValueError("Run has not completed; resume it or conclude with insufficient evidence")
        prior = reservation.get("assessment")
        if prior and prior["result_sha256"] == hashlib.sha256(managed.runner.result_path.read_bytes()).hexdigest():
            prior.update(self._decision_call_metadata(run_id))
            return {"success": True, "assessment": prior}
        audit = self.audit_run(run_id=run_id, verify_replay=True)
        review = self.build_run_review(run_id=run_id)
        path = managed.artifact_dir / "review-pack.json"
        pack = json.loads(path.read_text(encoding="utf-8"))
        checkpoint = read_checkpoint(managed.artifact_dir / "engine-checkpoint.json")
        agents = {}
        for agent_id, agent in pack["agents"].items():
            metrics = agent["metrics"]
            values = [metrics.get("total_return_pct"), metrics.get("max_drawdown_pct")]
            if not all(isinstance(value, (float, int)) and math.isfinite(value) for value in values):
                raise ValueError("Required result metrics are missing or non-finite")
            agents[agent_id] = {
                "return_pct": values[0],
                "drawdown_pct": abs(values[1]),
                "completed_exits": _completed_exits(agent["trade_reviews"]),
                "trade_count": len(agent["trade_reviews"]),
            }
        assessment = {
            "audit_passed": bool(audit["passed"] and (audit.get("replay_verification") or {}).get("passed")),
            "audit": audit,
            "result_sha256": pack["source"]["result_sha256"],
            "result_file": managed.runner.result_path.name,
            **self._decision_call_metadata(run_id),
            "review_complete": False,
            "review_file": review["review_file"],
            "review_sha256": review["review_sha256"],
            "data_fingerprint": checkpoint["engine"]["data_fingerprint"],
            "trading_days": pack["run"]["trading_days"],
            "agents": agents,
        }
        store.record_assessment(experiment_id, run_id, assessment)
        return {
            "success": True,
            "assessment": assessment,
            "instruction": "Review every trade using its audit_id, frozen card rules and evidence_index. "
            "Submit record_experiment_review; matched references alone do not establish semantic compliance.",
        }

    def record_experiment_review(
        self, *, experiment_id: str, run_id: str, reviewer: str, reviews: list[dict], performance_summary: str
    ) -> dict:
        if not reviewer.strip() or len(performance_summary.strip()) < 20:
            raise ValueError("Name the reviewer and provide evidence-based performance attribution")
        store = self.experiments
        with store.locked(experiment_id) as document:
            run = next((run for run in document["runs"] if run["run_id"] == run_id), None)
            if run is None or not run.get("assessment"):
                raise ValueError("Audit the experiment run first")
            assessment = run["assessment"]
            from pathlib import Path

            path = Path(assessment["review_file"])
            if hashlib.sha256(path.read_bytes()).hexdigest() != assessment["review_sha256"]:
                raise ValueError("Review evidence changed; rebuild and audit before classifying")
            pack = json.loads(path.read_text(encoding="utf-8"))
            targets = {
                trade["audit_id"]: (agent, trade)
                for agent in pack["agents"].values()
                for trade in agent["trade_reviews"]
            }
            identifiers = [review.get("trade_id") for review in reviews]
            if len(identifiers) != len(set(identifiers)) or set(identifiers) != set(targets):
                raise ValueError("Review must classify every trade exactly once, using audit_id as trade_id")
            for review in reviews:
                agent, trade = targets[review["trade_id"]]
                classification = review.get("classification")
                if classification not in {"complies", "partial", "violates", "insufficient_evidence"}:
                    raise ValueError("Unknown compliance classification")
                if len(str(review.get("reason", "")).strip()) < 20:
                    raise ValueError("Every classification requires an explanation")
                evidence_ids = review.get("evidence_ids", [])
                rule_ids = review.get("rule_ids", [])
                known_rules = strategy_rule_ids((agent.get("agent_card") or {}).get("strategy_spec") or {})
                known_rules = known_rules | frozenset((agent.get("agent_card") or {}).keys())
                if not set(evidence_ids).issubset(agent["evidence_index"]) or not set(rule_ids).issubset(known_rules):
                    raise ValueError("Review cites unknown evidence or strategy rules")
                if classification != "insufficient_evidence" and (not evidence_ids or not rule_ids):
                    raise ValueError("A compliance judgment must cite visible evidence and a frozen rule")
            assessment["review_complete"] = all(review["classification"] == "complies" for review in reviews)
            assessment["review_coverage"] = {
                "total_trades": len(targets),
                "reviewed_trades": len(reviews),
                "complies": sum(review["classification"] == "complies" for review in reviews),
            }
            assessment["review"] = {
                "reviewer": reviewer,
                "reviews": reviews,
                "performance_summary": performance_summary,
                "authority": "Codex/user judgment; reference existence validated by environment",
            }
            document["status"] = "reviewed"
            store.save(document)
            return {
                "success": True,
                "coverage": assessment["review_coverage"],
                "compliance_passed": assessment["review_complete"],
            }

    def conclude_experiment(self, *, experiment_id: str) -> dict:
        document = self._hydrate_decision_calls(self.experiments.conclude(experiment_id))
        return {"success": True, "experiment": document, "verdict": document["verdict"]}
