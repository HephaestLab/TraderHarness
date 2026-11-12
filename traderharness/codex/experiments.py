"""Frozen, budgeted strategy iteration. Codex supplies decisions, never result metrics."""

from __future__ import annotations

import copy
import math
import re
import uuid
from contextlib import contextmanager
from datetime import date, datetime, timezone
from pathlib import Path

from traderharness.codex.strategies import StrategyStore
from traderharness.core.calendar import TradingCalendar
from traderharness.core.checkpoint import read_checkpoint, state_digest, write_checkpoint
from traderharness.core.lease import FileLease
from traderharness.paths import codex_dir
from traderharness.tools.contracts import CURRENT_TOOL_CONTRACT_VERSION


def assess_candidate(baseline, candidate, *, validation_days, policy, evidence_complete, validation_fresh):
    """Conservative pre-registered gate, not a claim of statistical significance."""
    gaps = []
    if not validation_fresh:
        gaps.append("Validation overlaps a previously exposed period in this workspace")
    if not evidence_complete:
        gaps.append("Audit, control matching, or complete per-order compliance review is missing")
    if validation_days < policy["min_validation_days"]:
        gaps.append("Too few validation trading days")
    if min(baseline["completed_exits"], candidate["completed_exits"]) < policy["min_completed_exits"]:
        gaps.append("Too few completed exits to assess both strategies")
    improvement = candidate["return_pct"] - baseline["return_pct"]
    drawdown_change = candidate["drawdown_pct"] - baseline["drawdown_pct"]
    if gaps:
        verdict = "insufficient_evidence"
    elif improvement <= policy["min_return_improvement_pct"] or drawdown_change > policy["max_drawdown_increase_pct"]:
        verdict = "do_not_adopt"
    else:
        verdict = "adopt_for_further_paper_validation"
    return {
        "verdict": verdict,
        "reasons": gaps,
        "return_improvement_pct": improvement,
        "drawdown_change_pct": drawdown_change,
        "scope": "Pre-registered research gate; not statistical significance or future return assurance",
    }


class ExperimentStore:
    def __init__(self, root: Path | None = None, *, strategies=None):
        self.root = root or codex_dir() / "experiments"
        self.strategies = strategies or StrategyStore()

    def directory(self, experiment_id):
        if not re.fullmatch(r"[0-9a-f]{32}", experiment_id):
            raise ValueError("Invalid experiment id")
        return self.root / experiment_id

    def read(self, experiment_id):
        document = read_checkpoint(self.directory(experiment_id) / "experiment.json")
        if document["id"] != experiment_id or state_digest(document["plan"]) != document["plan_sha256"]:
            raise ValueError("Experiment plan integrity check failed")
        return document

    @contextmanager
    def locked(self, experiment_id):
        lease = FileLease(self.directory(experiment_id) / "experiment.lock")
        lease.acquire()
        try:
            yield self.read(experiment_id)
        finally:
            lease.release()

    def save(self, document):
        document["updated_at"] = datetime.now(timezone.utc).isoformat()
        write_checkpoint(self.directory(document["id"]) / "experiment.json", document)

    def create(
        self,
        *,
        baseline_id,
        discovery_start,
        discovery_end,
        validation_start,
        validation_end,
        initial_cash=1_000_000,
        entity_mask_seed=0,
        codex_model="",
        codex_reasoning_effort="",
        max_candidates=3,
        max_runs=5,
        max_decision_calls_per_run=1000,
        max_total_decision_calls=5000,
        min_validation_days=20,
        min_completed_exits=5,
        min_return_improvement_pct=0,
        max_drawdown_increase_pct=0,
    ):
        boundaries = [
            date.fromisoformat(value) for value in (discovery_start, discovery_end, validation_start, validation_end)
        ]
        if not boundaries[0] <= boundaries[1] < boundaries[2] <= boundaries[3]:
            raise ValueError("Discovery and validation must be ordered without overlap")
        calendar = TradingCalendar(strict=True)
        counts = [len(calendar.get_trading_days(boundaries[i], boundaries[i + 1])) for i in (0, 2)]
        if not all(counts) or max(counts) > 2520:
            raise ValueError("Each period must contain 1–2520 trading days")
        if (
            not 1 <= max_candidates <= 10
            or not 3 <= max_runs <= 30
            or not 1 <= max_decision_calls_per_run <= 100_000
            or not max_decision_calls_per_run * 3 <= max_total_decision_calls <= 3_000_000
        ):
            raise ValueError("Budget must fund a baseline, a candidate and a paired validation run")
        if (
            not 1 <= min_validation_days <= 2520
            or not 1 <= min_completed_exits <= 10000
            or not math.isfinite(initial_cash)
            or initial_cash <= 0
            or not math.isfinite(min_return_improvement_pct)
            or min_return_improvement_pct < 0
            or not math.isfinite(max_drawdown_increase_pct)
            or max_drawdown_increase_pct < 0
        ):
            raise ValueError("Acceptance thresholds and cash must be finite and within bounds")
        baseline = self.strategies.get(baseline_id)["card"]
        if not baseline.get("version_metadata"):
            raise ValueError("Freeze the baseline with create_agent_version first")
        plan = {
            "execution_contract": CURRENT_TOOL_CONTRACT_VERSION,
            "metrics_contract_version": 2,
            "baseline": baseline,
            "discovery": [discovery_start, discovery_end],
            "validation": [validation_start, validation_end],
            "trading_days": counts,
            "controls": {
                "initial_cash": initial_cash,
                "entity_mask_seed": entity_mask_seed,
                "mask_dates": True,
                "mask_entities": True,
                "codex_model": codex_model,
                "codex_reasoning_effort": codex_reasoning_effort,
            },
            "budget": {
                "max_candidates": max_candidates,
                "max_runs": max_runs,
                "calls_per_run": max_decision_calls_per_run,
                "total_calls": max_total_decision_calls,
            },
            "acceptance": {
                "min_validation_days": min_validation_days,
                "min_completed_exits": min_completed_exits,
                "min_return_improvement_pct": min_return_improvement_pct,
                "max_drawdown_increase_pct": max_drawdown_increase_pct,
            },
        }
        document = {
            "schema": "strategy-experiment-v1",
            "id": uuid.uuid4().hex,
            "plan": plan,
            "plan_sha256": state_digest(plan),
            "created_at": datetime.now(timezone.utc).isoformat(),
            "runs": [],
            "candidates": [],
            "reserved_decision_calls": 0,
            "holdout_opened": False,
            "validation_fresh": None,
            "verdict": None,
            "status": "baseline_needed",
        }
        self.save(document)
        return document

    def propose(self, experiment_id, *, card_data, hypothesis):
        with self.locked(experiment_id) as document:
            if document["holdout_opened"]:
                raise ValueError("Validation has been opened; freeze this experiment and use a new unseen period")
            if not any(
                run["stage"] == "baseline" and run.get("assessment", {}).get("audit_passed") for run in document["runs"]
            ):
                raise ValueError("Complete and audit the baseline before proposing a candidate")
            if len(document["candidates"]) >= document["plan"]["budget"]["max_candidates"]:
                raise ValueError("Candidate budget is exhausted")
            version = self.strategies.create(
                card_data, parent_id=document["plan"]["baseline"]["id"], hypothesis=hypothesis
            )
            if not version["changes"]:
                raise ValueError("A candidate must change the baseline")
            document["candidates"].append(
                {"card": version["card"], "changes": version["changes"], "hypothesis": hypothesis}
            )
            document["status"] = "candidate_needed"
            self.save(document)
            return version

    def _validation_exposure(self, document):
        """Workspace provenance only; cannot attest to a model's prior knowledge."""
        start, end = document["plan"]["validation"]
        exposed = []
        for path in codex_dir().glob("runs/*/run-config.json"):
            config = read_checkpoint(path)["config"]
            if str(config["start_date"]) <= end and str(config["end_date"]) >= start:
                exposed.append(path.parent.name)
        # A reservation is exposure too: a crash may happen after showing the holdout.
        for path in self.root.glob("*/experiment.json"):
            other = read_checkpoint(path)
            if other["id"] == document["id"] or not other.get("holdout_opened"):
                continue
            left, right = other["plan"]["validation"]
            if left <= end and right >= start:
                exposed.append("experiment:" + other["id"])
        return exposed

    def start_run(self, experiment_id, *, stage, launch, candidate_id=""):
        if stage not in {"baseline", "candidate", "validation"}:
            raise ValueError("Stage must be baseline, candidate, or validation")
        with self.locked(experiment_id) as document:
            key = f"{stage}:{candidate_id}"
            if document["plan"].get("execution_contract") != CURRENT_TOOL_CONTRACT_VERSION:
                raise ValueError("Execution contract changed; keep this experiment for review and create a new control")
            if document["plan"].get("metrics_contract_version", 1) != 2:
                raise ValueError("Metrics contract changed; retain this experiment and create a new control")
            existing = next((run for run in document["runs"] if run["key"] == key), None)
            if existing and existing.get("run_id"):
                return existing
            if existing:
                reservation = existing
            else:
                if any(not run.get("assessment") for run in document["runs"]):
                    raise ValueError("Finish and audit the current experiment run before starting another")
                plan = document["plan"]
                if document["holdout_opened"]:
                    raise ValueError("The validation stage is frozen; additional training runs are not allowed")
                if stage == "baseline":
                    if candidate_id or document["runs"]:
                        raise ValueError("The baseline is the first run")
                    agents = [plan["baseline"]["id"]]
                else:
                    candidate = next(
                        (item for item in document["candidates"] if item["card"]["id"] == candidate_id), None
                    )
                    if candidate is None:
                        raise ValueError("Candidate does not belong to this experiment")
                    agents = [candidate_id]
                if stage == "validation":
                    training = next(
                        (
                            run
                            for run in document["runs"]
                            if run["key"] == "candidate:" + candidate_id and run.get("assessment")
                        ),
                        None,
                    )
                    if training is None or not training["assessment"]["audit_passed"]:
                        raise ValueError("Complete and audit candidate discovery before opening validation")
                    agents = [plan["baseline"]["id"], candidate_id]
                budget = plan["budget"]
                reserve = budget["calls_per_run"]
                if len(document["runs"]) >= budget["max_runs"] or (
                    document["reserved_decision_calls"] + reserve > budget["total_calls"]
                ):
                    raise ValueError("Experiment run or decision budget is exhausted")
                # Verify the immutable strategies again before launching any decisions.
                for agent_id in agents:
                    frozen = plan["baseline"] if agent_id == plan["baseline"]["id"] else candidate["card"]
                    if self.strategies.get(agent_id)["card"] != frozen:
                        raise ValueError("Frozen strategy changed")
                period = plan["validation" if stage == "validation" else "discovery"]
                request_id = f"experiment:{experiment_id}:{key}"
                reservation = {
                    "key": key,
                    "stage": stage,
                    "candidate_id": candidate_id,
                    "run_id": None,
                    "request_id": request_id,
                    "arguments": {
                        "agent_ids": agents,
                        "start_date": period[0],
                        "end_date": period[1],
                        **plan["controls"],
                        "max_trading_days": max(plan["trading_days"]),
                        "max_decision_calls": reserve,
                        "request_id": request_id,
                    },
                }
                if stage == "validation":
                    # Serialize exposure decisions across experiments as well as per-experiment writes.
                    ledger = FileLease(self.root / "validation.lock")
                    ledger.acquire()
                    try:
                        exposures = self._validation_exposure(document)
                        document["validation_fresh"] = not exposures
                        document["validation_exposures"] = exposures
                        document["holdout_opened"] = True
                        document["runs"].append(reservation)
                        document["reserved_decision_calls"] += reserve
                        self.save(document)
                    finally:
                        ledger.release()
                else:
                    document["runs"].append(reservation)
                    document["reserved_decision_calls"] += reserve
                    self.save(document)
            # On a crash, the same request id finds the same run; never burn another budget slot.
            run = launch(**reservation["arguments"])
            reservation["run_id"] = run["run_id"]
            document["status"] = stage + "_running"
            self.save(document)
            return copy.deepcopy(reservation)

    def record_assessment(self, experiment_id, run_id, assessment):
        """Internal only: assessments are built from audited engine artifacts by the session."""
        with self.locked(experiment_id) as document:
            run = next((run for run in document["runs"] if run["run_id"] == run_id), None)
            if run is None:
                raise ValueError("Run does not belong to this experiment")
            run["assessment"] = copy.deepcopy(assessment)
            document["status"] = "review_needed" if assessment["audit_passed"] else "audit_failed"
            self.save(document)
            return document

    def conclude(self, experiment_id):
        with self.locked(experiment_id) as document:
            validation = next((run for run in document["runs"] if run["stage"] == "validation"), None)
            if not validation or not validation.get("assessment"):
                document["verdict"] = {"verdict": "insufficient_evidence", "reasons": ["Validation is incomplete"]}
            else:
                facts = validation["assessment"]
                baseline = document["plan"]["baseline"]["id"]
                candidate = validation["candidate_id"]
                relevant = [
                    run for run in document["runs"] if run["stage"] == "baseline" or run["candidate_id"] == candidate
                ]
                complete = all(
                    run.get("assessment", {}).get("audit_passed") and run["assessment"].get("review_complete")
                    for run in relevant
                )
                # The engine preloads period-specific minute/news frames. Compare
                # discovery runs with each other; validation is one paired run.
                fingerprints = {
                    run["assessment"].get("data_fingerprint") for run in relevant if run["stage"] != "validation"
                }
                complete = complete and None not in fingerprints and len(fingerprints) == 1
                document["verdict"] = assess_candidate(
                    facts["agents"][baseline],
                    facts["agents"][candidate],
                    validation_days=facts["trading_days"],
                    policy=document["plan"]["acceptance"],
                    evidence_complete=complete,
                    validation_fresh=document["validation_fresh"],
                )
                document["verdict"]["candidate_id"] = candidate
            document["status"] = "concluded"
            self.save(document)
            return document
