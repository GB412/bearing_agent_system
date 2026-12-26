"""Evaluate one candidate across task cases and compare complete objective vectors."""

import json
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from hashlib import sha256
from math import isfinite
from pathlib import Path
from typing import Literal

from pydantic import PrivateAttr

from .design_space import (
    DesignSpaceError,
    RouteOptimizationProblem,
    SampleBatch,
    checked_geometry,
    effective_candidate,
    search_layout_error,
)
from .design_task import (
    CANDIDATE_FIELDS,
    DIMENSIONS,
    CandidateParameters,
    ConstraintSpec,
    DesignTaskBrief,
    LoadCase,
    Number,
    ObjectiveTerm,
    TaskModel,
    TechnicalRoute,
)
from .dgb_geometry import DGBGeometryError
from .physical_metrics import MetricEvidence, geometry_metrics, robas_metrics
from .robas_dgb_input import DGBPoint, DGBProfile, RoBASInputError
from .robas_solve import evaluate_dgb_point
from .robas_solver import SolverProbeError

Qualification = Literal["FULLY_VERIFIED_FEASIBLE", "CONDITIONALLY_FEASIBLE",
                        "INFEASIBLE", "UNVERIFIED", "CALCULATION_INVALID", "OBJECTIVES_UNAVAILABLE"]
CheckState = Literal["PASS", "FAIL", "UNVERIFIED"]


@dataclass(frozen=True)
class PhysicalRunSettings:
    resources: Path
    reference_data: Path
    output_dir: Path
    cache_dir: Path | None = None
    timeout_s: int = 120


class ConstraintCheck(TaskModel):
    constraint_id: str
    state: CheckState
    scope: Literal["ENGINEERING", "RESEARCH"]
    observed: Number | None = None
    reason: str


class CaseEvaluation(TaskModel):
    case_id: str
    state: Literal["EVALUATED", "INVALID", "UNVERIFIED", "SKIPPED"]
    checks: tuple[ConstraintCheck, ...]
    metrics: dict[str, MetricEvidence]
    reason: str | None = None
    run_directory: str | None = None
    request_directory: str | None = None
    input_sha256: str | None = None
    process_exit_code: int | None = None
    process_status: str | None = None
    output_validity: str | None = None
    convergence_status: str = "UNKNOWN"
    cache_status: str | None = None
    solver_launched: bool = False


class ObjectiveValue(TaskModel):
    objective: ObjectiveTerm
    value: Number | None = None
    unit: str | None = None
    reason: str | None = None


class CandidateVerificationResult(TaskModel):
    candidate_id: str
    evaluation_id: str
    route_id: str
    task_signature: str
    candidate: CandidateParameters
    cases: tuple[CaseEvaluation]
    check_states: dict[str, CheckState]
    qualification: Qualification
    engineering_feasibility: Literal["TASK_CONSTRAINTS_VERIFIED", "FAILED", "UNVERIFIED"]
    objectives: tuple[ObjectiveValue, ...]
    objectives_complete: bool
    geometry_error: str | None = None
    _run_settings: PhysicalRunSettings | None = PrivateAttr(default=None)

    @property
    def run_settings(self) -> PhysicalRunSettings | None:
        """Settings of an in-process evaluation, separate from its report."""
        return self._run_settings

    @property
    def evidence_coverage(self) -> tuple[bool, bool, int, bool]:
        case, = self.cases
        return (case.state == "EVALUATED", self.objectives_complete,
                sum(check.state != "UNVERIFIED" for check in case.checks), case.state != "SKIPPED")


class StageEvaluationSummary(TaskModel):
    stage_id: str
    candidates: tuple[CandidateVerificationResult, ...]
    solver_launches: int
    cache_hits: int
    qualifications: dict[str, int]
    failed_checks: dict[str, int]
    calculation_issues: dict[str, int]
    pareto: dict[str, tuple[str, ...]]


def _point(problem: RouteOptimizationProblem, candidate: CandidateParameters, case: LoadCase):
    route = problem.route.discrete_config
    values = candidate.model_dump()
    return DGBPoint(
        dimensions={key: values[key] for key in DIMENSIONS},
        candidate={key: values[key] for key in CANDIDATE_FIELDS},
        radial_load_n=case.radial_load_n, axial_load_n=case.axial_load_n,
        outer_speed_rpm=case.outer_speed_rpm, inner_speed_rpm=case.inner_speed_rpm,
        work_temperature_c=case.temperature_c, ball_material_id=route.ball_material_id,
        outer_ring_material_id=route.outer_ring_material_id,
        inner_ring_material_id=route.inner_ring_material_id, cage_material_id=route.cage_material_id,
        lubricant_id=route.lubricant_id,
        profile=DGBProfile(
            shaft_material_id=route.shaft_material_id, housing_material_id=route.housing_material_id,
            free_clearance_um=candidate.free_clearance_um, outer_fit_um=route.outer_fit_um,
            inner_fit_um=route.inner_fit_um, room_temperature_c=route.room_temperature_c,
            require_sourced_materials=True,
        ),
    )


def _usable(evidence: MetricEvidence, scope: str) -> bool:
    return evidence.value is not None and (
        evidence.use == "GEOMETRY" or (evidence.use == "MODEL_RESEARCH" and scope == "RESEARCH")
    )


def _checks(specs: tuple[ConstraintSpec, ...], metrics: dict[str, MetricEvidence],
            unavailable: str | None = None) -> tuple[ConstraintCheck, ...]:
    result = []
    for spec in specs:
        metric = metrics.get(spec.metric)
        state, reason = "UNVERIFIED", unavailable or "No metric evidence for this constraint"
        observed = None
        if unavailable is None and metric is not None:
            observed = metric.value
            if metric.unit != spec.unit:
                reason = f"Evidence unit {metric.unit} differs from required {spec.unit}"
            elif not spec.verifiable_by_robas and metric.use != "GEOMETRY":
                reason = "Task marks this constraint outside the verified RoBAS evidence"
            elif not _usable(metric, spec.scope):
                reason = f"{metric.status}; {metric.use} cannot verify the {spec.scope} constraint"
            else:
                passed = (observed <= spec.threshold if spec.operator == "<="
                          else observed >= spec.threshold)
                state, reason = ("PASS" if passed else "FAIL"), f"Compared {metric.use} evidence"
        result.append(ConstraintCheck(constraint_id=spec.constraint_id, state=state,
                                      scope=spec.scope, observed=observed, reason=reason))
    return tuple(result)


def _objective(term: ObjectiveTerm, case: CaseEvaluation) -> ObjectiveValue:
    obs = case.metrics.get(term.metric)
    if obs is None or not _usable(obs, term.scope):
        return ObjectiveValue(objective=term, reason="Required evidence is unavailable")
    return ObjectiveValue(objective=term, value=obs.value, unit=obs.unit)


def _run_case(problem: RouteOptimizationProblem, candidate: CandidateParameters, case: LoadCase,
              specs: tuple[ConstraintSpec, ...], base_metrics: dict[str, MetricEvidence],
              settings: PhysicalRunSettings) -> CaseEvaluation:
    if case.temperature_kind != "PRESCRIBED_SOLID":
        reason = f"{case.temperature_kind} has no verified mapping to prescribed solid temperature"
        return CaseEvaluation(case_id=case.case_id, state="UNVERIFIED", reason=reason,
                              checks=_checks(specs, base_metrics), metrics=base_metrics)
    try:
        run = evaluate_dgb_point(
            point=_point(problem, candidate, case), resources=settings.resources,
            reference_data=settings.reference_data, output_dir=settings.output_dir,
            cache_dir=settings.cache_dir, timeout_s=settings.timeout_s,
        )
    except (RoBASInputError, SolverProbeError) as exc:
        return CaseEvaluation(case_id=case.case_id, state="INVALID", reason=str(exc),
                              metrics=base_metrics, checks=_checks(specs, base_metrics))
    metrics = base_metrics
    valid = run["process_exit_code"] == 0 and run["output_validity"] == "VALID_CORE"
    if valid:
        parsed = json.loads((Path(run["run_directory"]) / "parsed_results.json").read_bytes())
        metrics = base_metrics | robas_metrics(parsed, outer_speed_rpm=case.outer_speed_rpm,
                                              inner_speed_rpm=case.inner_speed_rpm)
    return CaseEvaluation(
        case_id=case.case_id, state="EVALUATED" if valid else "INVALID",
        reason=None if valid else run.get("issue_type", run.get("reason", run["status"])), metrics=metrics,
        checks=_checks(specs, metrics), run_directory=run["run_directory"],
        request_directory=run.get("request_directory"), input_sha256=run["input_sha256"],
        process_exit_code=run["process_exit_code"], process_status=run["process_status"],
        output_validity=run["output_validity"], convergence_status=run["convergence_status"],
        cache_status=run.get("cache", {}).get("status"),
        solver_launched=run.get("solver_launched_for_request", run["process_exit_code"] is not None
                                or run["process_status"] == "TIMEOUT"),
    )


def _signature(values: dict) -> str:
    return sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()


def task_signature(task: DesignTaskBrief) -> str:
    return _signature(task.model_dump(mode="json"))


def candidate_identity(route: TechnicalRoute, candidate: CandidateParameters) -> str:
    config_signature = _signature({
        "route_config": route.discrete_config.model_dump(mode="json"),
        "candidate": candidate.model_dump(mode="json"),
    })
    return f"{route.route_id}:{config_signature}"


def verify_candidate_evidence(candidate: CandidateVerificationResult, problem: RouteOptimizationProblem,
                              settings: PhysicalRunSettings, *, signature: str | None = None) -> None:
    """Check identity and in-process provenance before sharing an evaluation."""
    signature = signature or task_signature(problem.task)
    if (candidate.task_signature != signature or candidate.route_id != problem.route.route_id
            or candidate.candidate_id != candidate_identity(problem.route, candidate.candidate)
            or candidate.evaluation_id != _signature({"candidate_id": candidate.candidate_id,
                                                       "task_signature": signature})):
        raise ValueError("Candidate evidence does not match the task, route and effective configuration "
                         "(different task or route, candidate or evaluation ID)")
    if candidate.run_settings != settings:
        raise ValueError("Candidate evidence lacks matching in-process physical run settings")


def merge_evaluations(problem, settings, history, rows):
    """Validate before updating one route. Failed solves also count as tried inputs."""
    signature = task_signature(problem.task)
    updates = {}
    for row in rows:
        verify_candidate_evidence(row, problem, settings, signature=signature)
        key = effective_candidate(row.candidate, problem.omega_hard)
        previous = updates.get(key) or history.get(key)
        if previous is None or row.evidence_coverage > previous.evidence_coverage:
            updates[key] = row
    history.update(updates)


def evaluate_candidate(problem: RouteOptimizationProblem, candidate: CandidateParameters,
                       settings: PhysicalRunSettings) -> CandidateVerificationResult:
    """Evaluate a candidate. Research thresholds never certify physical performance."""
    task = problem.task
    requirements = task.performance_requirements
    route = problem.route
    candidate_id = candidate_identity(route, candidate)
    signature = task_signature(task)
    evaluation_id = _signature({"candidate_id": candidate_id, "task_signature": signature})
    try:
        geometry = checked_geometry(candidate, problem.omega_hard)
    except (DGBGeometryError, DesignSpaceError) as exc:
        base_metrics = {}
        geometry_error = stop_reason = str(exc)
    else:
        base_metrics, geometry_error = geometry_metrics(geometry), None
        exclusion = search_layout_error(geometry)
        stop_reason = str(exclusion) if exclusion else None

    case, = task.operating_cases
    specs = requirements.constraints
    prechecks = _checks(specs, base_metrics, stop_reason)
    if stop_reason is not None:
        result = CaseEvaluation(case_id=case.case_id, state="SKIPPED", reason=stop_reason,
                                checks=prechecks, metrics={})
    elif any(check.state == "FAIL" for check in prechecks):
        result = CaseEvaluation(case_id=case.case_id, state="SKIPPED", metrics=base_metrics,
                                checks=prechecks, reason="Failed a geometric threshold")
    else:
        result = _run_case(problem, candidate, case, specs, base_metrics, settings)
    checks = result.checks
    check_states = {check.constraint_id: check.state for check in checks}
    engineering = tuple(check for check in checks if check.scope == "ENGINEERING")
    if geometry_error or any(check.state == "FAIL" for check in engineering):
        engineering_feasibility = "FAILED"
    elif engineering and len(engineering) == len(checks) and all(
        check.state == "PASS" for check in engineering
    ):
        engineering_feasibility = "TASK_CONSTRAINTS_VERIFIED"
    else:
        engineering_feasibility = "UNVERIFIED"

    objectives = tuple(_objective(term, result) for term in requirements.objectives)
    objectives_complete = bool(objectives) and all(obj.value is not None for obj in objectives)
    if geometry_error or "FAIL" in check_states.values():
        qualification = "INFEASIBLE"
    elif result.state == "INVALID":
        qualification = "CALCULATION_INVALID"
    elif result.state != "EVALUATED":
        qualification = "UNVERIFIED"
    elif not objectives_complete:
        qualification = "OBJECTIVES_UNAVAILABLE"
    elif all(check.state == "PASS" for check in checks):
        qualification = "FULLY_VERIFIED_FEASIBLE"
    else:
        qualification = "CONDITIONALLY_FEASIBLE"
    result = CandidateVerificationResult(
        candidate_id=candidate_id, evaluation_id=evaluation_id, route_id=route.route_id,
        task_signature=signature, candidate=candidate, cases=(result,),
        check_states=check_states, qualification=qualification,
        engineering_feasibility=engineering_feasibility, geometry_error=geometry_error,
        objectives=objectives, objectives_complete=objectives_complete,
    )
    result._run_settings = settings
    return result


def pareto_fronts(results: tuple[CandidateVerificationResult, ...]) -> dict[str, tuple[str, ...]]:
    """Compare complete vectors within the same task, separately by qualification."""
    if len({result.task_signature for result in results}) > 1:
        raise ValueError("Pareto comparison requires the same task and case definitions")
    fronts = {}
    for qualification in ("FULLY_VERIFIED_FEASIBLE", "CONDITIONALLY_FEASIBLE"):
        vectors = {}
        for result in results:
            if (result.qualification != qualification or not result.objectives_complete
                    or any(obj.value is None for obj in result.objectives)):
                continue
            vectors[result.candidate_id] = tuple(
                obj.value if obj.objective.direction == "MIN" else -obj.value
                for obj in result.objectives
            )
        fronts[qualification] = tuple(
            key for key, vector in vectors.items()
            if not any(
                all(a <= b for a, b in zip(other, vector, strict=True)) and other != vector
                for other in vectors.values()
            )
        )
    return fronts


def objective_extrema(rows, fronts) -> dict[str, tuple[float, ...]]:
    """Best value on each axis, potentially from different candidates."""
    return {group: tuple(
        (min if term.objective.direction == "MIN" else max)(rows[cid].objectives[i].value for cid in ids)
        for i, term in enumerate(rows[ids[0]].objectives)
    ) for group, ids in fronts.items() if ids}


def pareto_representatives(results, fronts):
    """Select real endpoints and, in two dimensions, one interior compromise per qualification."""
    by_id = {row.candidate_id: row for row in results}
    selected = {}
    for group, ids in fronts.items():
        if not ids:
            selected[group] = ()
            continue
        vectors = {cid: tuple(item.value if item.objective.direction == "MIN" else -item.value
                              for item in by_id[cid].objectives) for cid in ids}
        axes = range(len(vectors[ids[0]]))
        endpoints = dict.fromkeys(min(ids, key=lambda cid: (vectors[cid][axis], cid)) for axis in axes)
        if len(axes) == 2:
            endpoint_vectors = {vectors[cid] for cid in endpoints}
            middle = [cid for cid in ids if vectors[cid] not in endpoint_vectors]
            limits = [(min(v[axis] for v in vectors.values()), max(v[axis] for v in vectors.values()))
                      for axis in axes]
            # Select an actual interior point. A flat dimension contributes no distance.
            if middle and all(high > low for low, high in limits):
                best = min(middle, key=lambda cid: (sum(((x - low) / (high - low)) ** 2
                                                        for x, (low, high) in zip(vectors[cid], limits, strict=True)), cid))
                endpoints[best] = None
        selected[group] = tuple(endpoints)
    return selected


def constraint_summary(task: DesignTaskBrief, results) -> dict:
    """Count each candidate once. Rank only measured violations."""
    rows = {r.candidate_id: r for r in results}
    summary = {}
    for spec in task.performance_requirements.constraints:
        key = spec.constraint_id
        counts = Counter(row.check_states.get(key, "UNVERIFIED") for row in rows.values())
        nearest = None
        for row in rows.values():
            if row.check_states.get(key) != "FAIL" or row.geometry_error:
                continue
            case, = row.cases
            if case.state != "EVALUATED":
                continue
            observed = next((c.observed for c in case.checks if c.constraint_id == key and c.state == "FAIL"), None)
            if observed is None:
                continue
            gap = observed - spec.threshold if spec.operator == "<=" else spec.threshold - observed
            if isfinite(gap) and gap > 0 and (nearest is None or gap < nearest["excess"]):
                nearest = dict(candidate_id=row.candidate_id, case_id=case.case_id, observed=observed, excess=gap)
        summary[key] = dict(metric=spec.metric, unit=spec.unit, operator=spec.operator, limit=spec.threshold,
                            decided=counts["PASS"] + counts["FAIL"], failed=counts["FAIL"],
                            unknown=counts["UNVERIFIED"], nearest_failure=nearest)
    return summary


def calculation_issues(results: Iterable[CandidateVerificationResult]) -> dict[str, int]:
    """Count invalid operating cases, separately from failed engineering checks."""
    return dict(Counter(case.reason for row in results for case in row.cases
                        if case.state == "INVALID" and case.reason))


def summarize_stage(results: tuple[CandidateVerificationResult, ...], *,
                    stage_id: str) -> StageEvaluationSummary:
    cases = tuple(case for result in results for case in result.cases)
    return StageEvaluationSummary(
        stage_id=stage_id, candidates=results, pareto=pareto_fronts(results),
        solver_launches=sum(case.solver_launched for case in cases),
        cache_hits=sum(case.cache_status == "HIT" for case in cases),
        qualifications=dict(Counter(result.qualification for result in results)),
        failed_checks=dict(Counter(check.constraint_id for case in cases for check in case.checks
                                   if check.state == "FAIL")),
        calculation_issues=calculation_issues(results),
    )


def case_checks(row: CandidateVerificationResult, task: DesignTaskBrief) -> list[dict]:
    """Flatten per-case constraint checks with threshold gaps for reporting and UI."""
    specs = {spec.constraint_id: spec for spec in task.performance_requirements.constraints}
    result = []
    for case in row.cases:
        for check in case.checks:
            spec = specs[check.constraint_id]
            excess = None
            if check.state == "FAIL" and check.observed is not None:
                excess = (check.observed - spec.threshold if spec.operator == "<="
                          else spec.threshold - check.observed)
            result.append({"case": case.case_id, "constraint": spec.constraint_id, "metric": spec.metric,
                           "observed": check.observed, "limit": spec.threshold, "operator": spec.operator,
                           "unit": spec.unit, "state": check.state, "scope": check.scope,
                           "excess": excess, "reason": check.reason})
    return result


def evaluate_samples(problem: RouteOptimizationProblem, batch: SampleBatch,
                     settings: PhysicalRunSettings, *, stage_id: str) -> StageEvaluationSummary:
    results = tuple(evaluate_candidate(problem, candidate, settings) for candidate in batch.candidates)
    return summarize_stage(results, stage_id=stage_id)
