"""A bounded, in-process DGB baseline using the shared engineering evaluator."""

from collections import Counter
from dataclasses import dataclass, field
from itertools import cycle
from math import asin, floor, isfinite, nextafter, pi
from random import Random
from typing import Protocol, TypeVar

from pydantic import Field, PositiveInt, PrivateAttr, model_validator

from .design_space import (
    _DIGITS,
    DesignSpaceError,
    GeometrySpace,
    RouteOptimizationProblem,
    checked_geometry,
)
from .design_task import CandidateParameters, GeometryField, RouteConfig, TaskModel
from .dgb_geometry import (
    CAGE_POCKET_EDGE_ALLOWANCE_MM,
    DGBGeometryError,
    _pocket_and_width,
    source_precision_ticks,
)
from .engineering_evaluation import (
    CandidateVerificationResult,
    PhysicalRunSettings,
    StageEvaluationSummary,
    evaluate_candidate,
    pareto_fronts,
    summarize_stage,
    task_signature,
    verify_candidate_evidence,
)

State = TypeVar("State")
_QUALIFIED = ("FULLY_VERIFIED_FEASIBLE", "CONDITIONALLY_FEASIBLE")


class StageLimits(TaskModel):
    max_proposals: PositiveInt
    max_evaluations: PositiveInt

    @model_validator(mode="after")
    def check_limits(self):
        if self.max_evaluations > self.max_proposals:
            raise ValueError("max_evaluations cannot exceed max_proposals")
        return self


class SearchCounts(TaskModel):
    stages: int = 0
    proposals: int = 0
    evaluations: int = 0
    solver_launches: int = 0
    cache_hits: int = 0


class OptimizationStage(StageEvaluationSummary):
    proposals: int
    evaluations: int
    rejected: dict[str, int]
    evaluated_sources: dict[str, int]
    imported: int
    cumulative: SearchCounts
    global_pareto: dict[str, tuple[str, ...]]
    best_objectives: dict[str, tuple[float, ...]]
    objective_progress: dict[str, tuple[dict, ...]] = Field(default_factory=dict)
    first_fully_verified: bool = False
    improved: bool
    failure_examples: tuple[CandidateVerificationResult, ...]
    stop_reason: str
    geometry_rejection_example: str | None = None
    _source_identity: tuple[str, str, RouteConfig] | None = PrivateAttr(default=None)
    _run_settings: PhysicalRunSettings | None = PrivateAttr(default=None)
    _source_search_space: tuple[GeometrySpace, GeometrySpace] | None = PrivateAttr(default=None)

    @property
    def source_identity(self) -> tuple[str, str, RouteConfig] | None:
        """In-process route and task provenance, including stages with no new evaluations."""
        return self._source_identity

    @property
    def run_settings(self) -> PhysicalRunSettings | None:
        return self._run_settings

    def matches_search_space(self, problem: RouteOptimizationProblem) -> bool | None:
        if self._source_search_space is None:
            return None
        return self._source_search_space == (problem.omega_hard, problem.omega_init)


class OptimizationEngine(Protocol[State]):
    def start(self, problem: RouteOptimizationProblem, seed: int, *,
              coarse_results: tuple[CandidateVerificationResult, ...] = ()) -> State: ...

    def import_results(self, problem: RouteOptimizationProblem, state: State,
                       results: tuple[CandidateVerificationResult, ...]) -> set[str]: ...

    def run_stage(self, problem: RouteOptimizationProblem, state: State,
                  limits: StageLimits) -> tuple[OptimizationStage, State]: ...


@dataclass
class BaselineState:
    _problem: RouteOptimizationProblem
    _settings: PhysicalRunSettings
    _rng: Random
    _history: dict[tuple, CandidateVerificationResult] = field(default_factory=dict)
    _counts: SearchCounts = field(default_factory=SearchCounts)


def _pick(space: GeometrySpace, key: GeometryField, rng: Random, center: dict,
          *, lower: float = 0.0, upper: float = float("inf")) -> float:
    interval = space.bounds[key]
    lo, hi = max(lower, interval.lower), min(upper, interval.upper)
    choices = space.discrete_values.get(key)
    anchor = center.get(key)
    if choices is not None:
        if anchor is not None:
            nearest = min(range(len(choices)), key=lambda i: abs(choices[i] - anchor))
            choices = choices[max(0, nearest - 1):nearest + 2]
        allowed = [option for option in choices if lo <= option <= hi]
        if allowed:
            return rng.choice(allowed)
    elif lo <= hi:
        scale = 10 ** _DIGITS[key] if key in _DIGITS else None
        if anchor is not None:
            radius = (hi - lo) * 0.1
            if scale is not None:
                radius = 1 / scale if key == "Z" else max(radius, 1 / scale)
            lo, hi = max(lo, anchor - radius), min(hi, anchor + radius)
        if lo <= hi:
            if scale is None:
                return rng.uniform(lo, hi)
            first, last = source_precision_ticks(lo, hi, scale)
            if first <= last:
                return rng.randint(first, last) / scale
    raise DesignSpaceError(f"No representable proposal for {key}")


def _propose(space: GeometrySpace, rng: Random, anchor: CandidateParameters | None):
    center = anchor.model_dump() if anchor is not None else {}
    d = _pick(space, "d_mm", rng, center)
    outside = _pick(space, "D_mm", rng, center, lower=nextafter(d, float("inf")))
    width = _pick(space, "B_mm", rng, center)
    min_fi, min_fo = (space.bounds[key].lower for key in ("fi", "fo"))
    ball = _pick(space, "Dw_mm", rng, center, upper=min(
        (outside - d) / (2 * (min_fi + min_fo)), width - CAGE_POCKET_EDGE_ALLOWANCE_MM + 0.005,
    ))
    pocket, cage_width = _pocket_and_width(ball, width)
    if cage_width >= width:
        raise DesignSpaceError("No space for the source cage width")
    pitch = _pick(space, "Dpw_mm", rng, center,
                  lower=d + 2 * min_fi * ball, upper=outside - 2 * min_fo * ball)
    if not 0 < pocket < pitch:
        raise DesignSpaceError("No space for the source cage pockets")
    count = _pick(space, "Z", rng, center, upper=floor(pi / asin(pocket / pitch)))
    fi = _pick(space, "fi", rng, center, upper=(pitch - d) / (2 * ball))
    fo = _pick(space, "fo", rng, center, upper=(outside - pitch) / (2 * ball))
    clearance = _pick(space, "free_clearance_um", rng, center, lower=-float("inf"))
    return CandidateParameters(d_mm=d, D_mm=outside, B_mm=width, Dw_mm=ball, Dpw_mm=pitch,
                               Z=int(count), fi=fi, fo=fo, free_clearance_um=clearance)


def propose_dgb_geometry(space: GeometrySpace, rng: Random) -> CandidateParameters:
    """Draw a global proposal using the baseline engine's conditional geometry."""
    return _propose(space, rng, None)


def _effective_key(problem: RouteOptimizationProblem, candidate: CandidateParameters) -> tuple:
    geometry = checked_geometry(candidate, problem.omega_hard)
    return (
        *problem.route.discrete_config.model_dump().values(),
        geometry.bore_d_mm, geometry.outside_d_mm, geometry.bearing_width_mm,
        geometry.ball_diameter_mm, geometry.ball_count, geometry.pitch_diameter_mm,
        geometry.fi, geometry.fo, candidate.free_clearance_um / 1e6,
    )


def _failure_deltas(result, constraints):
    if result.qualification != "INFEASIBLE" or any(case.state == "INVALID" for case in result.cases):
        return
    for case in result.cases:
        for check in case.checks:
            if check.state != "FAIL" or check.observed is None:
                continue
            spec = constraints[check.constraint_id]
            delta = check.observed - spec.threshold if spec.operator == "<=" else spec.threshold - check.observed
            if delta > 0 and isfinite(delta):
                yield check.constraint_id, delta


def _zero_scales(history, constraints):
    """Scale each zero-limit violation by the largest observed miss of that constraint."""
    scales = {key: 0.0 for key, spec in constraints.items() if spec.threshold == 0}
    if scales:
        for row in history:
            for key, delta in _failure_deltas(row, constraints):
                if key in scales:
                    scales[key] = max(scales[key], delta)
    return scales


def _violation(result: CandidateVerificationResult, constraints: dict, zero_scales=None) -> float | None:
    """Anchor heuristic over observed failures, which can omit unchecked cases."""
    violations = []
    for key, delta in _failure_deltas(result, constraints):
        scale = abs(constraints[key].threshold) or (zero_scales or {}).get(key) or delta
        relative = delta / scale
        if isfinite(relative):
            violations.append(relative)
    return max(violations, default=None)


def _best(history, fronts) -> dict[str, tuple[float, ...]]:
    by_id = {result.candidate_id: result for result in history}
    return {
        qualification: tuple(
            (min if objective.objective.direction == "MIN" else max)(
                by_id[cid].objectives[i].value for cid in ids
            )
            for i, objective in enumerate(by_id[ids[0]].objectives)
        )
        for qualification, ids in fronts.items() if ids
    }


def _front_vectors(history, fronts) -> set[tuple]:
    by_id = {r.candidate_id: r for r in history}
    return {(qualification, tuple(obj.value for obj in by_id[cid].objectives))
            for qualification, ids in fronts.items() for cid in ids}


def _objective_progress(terms, previous, current):
    progress = {}
    for group, values in current.items():
        rows = []
        for index, (term, value) in enumerate(zip(terms, values, strict=True)):
            before = previous[group][index] if group in previous else None
            delta = None if before is None else (before - value if term.direction == "MIN" else value - before)
            relative = delta / abs(before) if delta is not None and before else None
            rows.append({"metric": term.metric, "direction": term.direction, "previous": before, "current": value,
                         "case_aggregation": term.case_aggregation, "target_case_id": term.target_case_id,
                         "delta": delta if delta is not None and isfinite(delta) else None,
                         "relative": relative if relative is not None and isfinite(relative) else None})
        progress[group] = tuple(rows)
    return progress


class DGBBaselineEngine:
    def __init__(self, settings: PhysicalRunSettings):
        self.settings = settings

    def start(self, problem: RouteOptimizationProblem, seed: int, *,
              coarse_results: tuple[CandidateVerificationResult, ...] = ()) -> BaselineState:
        """Import coarse evaluations from the same task, route and run settings."""
        if problem.route.route_status != "ACTIVE":
            raise DesignSpaceError("Search requires an active route")
        state = BaselineState(problem.model_copy(deep=True), self.settings, Random(seed))
        self.import_results(problem, state, coarse_results)
        return state

    def _check_state(self, problem, state):
        problem.check_consistency()
        if problem != state._problem:
            raise ValueError("Optimization problem changed; start a new search")
        if self.settings != state._settings:
            raise ValueError("Physical run settings changed; start a new search")

    def import_results(self, problem: RouteOptimizationProblem, state: BaselineState,
                       results: tuple[CandidateVerificationResult, ...]) -> set[str]:
        """Merge external evidence without advancing the search or charging it twice."""
        self._check_state(problem, state)
        updates = {}
        for row in results:
            verify_candidate_evidence(row, problem, state._settings)
            key = _effective_key(problem, row.candidate)
            if row.geometry_error or any(case.state == "INVALID" for case in row.cases):
                continue
            previous = updates.get(key) or state._history.get(key)
            if previous is None or row.evidence_coverage > previous.evidence_coverage:
                updates[key] = row
        state._history.update(updates)
        return {row.candidate_id for row in updates.values()}

    def run_stage(self, problem: RouteOptimizationProblem, state: BaselineState,
                  limits: StageLimits) -> tuple[OptimizationStage, BaselineState]:
        """Advance the supplied in-process state and return one bounded stage."""
        self._check_state(problem, state)
        history = tuple(state._history.values())
        previous_fronts = pareto_fronts(history)
        previous_best = _best(history, previous_fronts)
        previous_vectors = _front_vectors(history, previous_fronts)
        constraints = {spec.constraint_id: spec for spec in problem.task.performance_requirements.constraints}
        front_ids = {cid for ids in previous_fronts.values() for cid in ids}
        anchors = [r.candidate for r in history if r.candidate_id in front_ids]
        if not anchors:
            zero_scales = _zero_scales(history, constraints)
            ranked = [(score, i, r.candidate) for i, r in enumerate(history)
                      if (score := _violation(r, constraints, zero_scales)) is not None]
            anchors = [candidate for _, _, candidate in sorted(ranked)[:3]]

        neighbors = cycle(anchors)
        first_stage = state._counts.stages == 0
        initial_stall_limit = max(1, limits.max_proposals // 2)
        last_initial = -1
        rejected: Counter[str] = Counter()
        sources: Counter[str] = Counter()
        results = []
        geometry_rejection_example = None
        for attempt in range(limits.max_proposals):
            anchor = None
            # After warm-up, rotate one priority slot per nine proposals for short stages.
            if first_stage:
                priority = attempt - last_initial <= initial_stall_limit
            else:
                priority = (attempt + state._counts.stages) % 9 == 3
            if priority:
                source, space = "INITIAL", problem.omega_init
            else:
                source, space = "GLOBAL", problem.omega_hard
                if anchors and attempt % 2 == 1:
                    source = "NEIGHBORHOOD"
                    anchor = next(neighbors)
            try:
                candidate = _propose(space, state._rng, anchor)
                key = _effective_key(problem, candidate)
            except DGBGeometryError as exc:
                rejected[exc.code] += 1
                geometry_rejection_example = geometry_rejection_example or str(exc)
                continue
            except DesignSpaceError as exc:
                rejected["EMPTY_OR_INCOMPATIBLE_PROPOSAL"] += 1
                geometry_rejection_example = geometry_rejection_example or str(exc)
                continue
            if key in state._history:
                rejected["DUPLICATE"] += 1
                continue
            result = evaluate_candidate(problem, candidate, state._settings)
            state._history[key] = result
            results.append(result)
            sources[source] += 1
            if source == "INITIAL":
                last_initial = attempt
            if len(results) == limits.max_evaluations:
                break

        proposals = attempt + 1
        old = state._counts
        stage = summarize_stage(tuple(results), stage_id=f"stage-{old.stages + 1}")
        state._counts = SearchCounts(
            stages=old.stages + 1, proposals=old.proposals + proposals,
            evaluations=old.evaluations + len(results), solver_launches=old.solver_launches + stage.solver_launches,
            cache_hits=old.cache_hits + stage.cache_hits,
        )
        history = tuple(state._history.values())
        fronts = pareto_fronts(history)
        best = _best(history, fronts)
        examples = {}
        for result in results:
            if result.qualification not in _QUALIFIED:
                examples.setdefault(result.qualification, result)
        outcome = OptimizationStage(
            **stage.model_dump(exclude={"candidates"}), candidates=stage.candidates,
            proposals=proposals, evaluations=len(results), rejected=dict(rejected),
            evaluated_sources=dict(sources), imported=len(history) - state._counts.evaluations,
            cumulative=state._counts,
            global_pareto=fronts, best_objectives=best,
            objective_progress=_objective_progress(problem.task.performance_requirements.objectives, previous_best, best),
            first_fully_verified="FULLY_VERIFIED_FEASIBLE" in best and "FULLY_VERIFIED_FEASIBLE" not in previous_best,
            improved=bool(_front_vectors(history, fronts) - previous_vectors),
            failure_examples=tuple(examples.values()),
            stop_reason="EVALUATION_LIMIT" if len(results) == limits.max_evaluations else "PROPOSAL_LIMIT",
            geometry_rejection_example=geometry_rejection_example,
        )
        outcome._source_identity = (task_signature(problem.task), problem.route.route_id, problem.route.discrete_config)
        outcome._run_settings = state._settings
        outcome._source_search_space = (state._problem.omega_hard, state._problem.omega_init)
        return outcome, state
