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
    FILLING_BOX_CONFLICT,
    MAX_SEARCH_ANGLE_DEG,
    DesignSpaceError,
    GeometrySpace,
    RouteOptimizationProblem,
    SampleBatch,
    _effective_limits,
    ball_limit_mm,
    coarse_sample,
    effective_candidate,
    max_ball_pitch_ratio,
    max_search_count,
    min_search_ball_mm,
    pitch_limits_mm,
    preferred_ball_ratios,
)
from .design_task import CandidateParameters, GeometryField, RouteConfig, TaskModel
from .dgb_geometry import (
    DGBGeometryError,
    _pocket_and_width,
    filling_angle_deg,
    source_precision_ticks,
)
from .engineering_evaluation import (
    CandidateVerificationResult,
    PhysicalRunSettings,
    StageEvaluationSummary,
    evaluate_candidate,
    merge_evaluations,
    objective_extrema,
    pareto_fronts,
    summarize_stage,
    task_signature,
)

State = TypeVar("State")
_PRIORITY_PERIOD = 9  # Experimental proposal frequency after warm-up.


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
                       results: tuple[CandidateVerificationResult, ...]) -> dict[str, CandidateVerificationResult]: ...

    def run_stage(self, problem: RouteOptimizationProblem, state: State,
                  limits: StageLimits) -> tuple[OptimizationStage, State]: ...


@dataclass
class BaselineState:
    _problem: RouteOptimizationProblem
    _settings: PhysicalRunSettings
    _rng: Random
    _history: dict[CandidateParameters, CandidateVerificationResult] = field(default_factory=dict)
    _counts: SearchCounts = field(default_factory=SearchCounts)


def _pick(space: GeometrySpace, key: GeometryField, rng: Random, center: dict,
          *, lower: float = 0.0, upper: float = float("inf"), quantile: float | None = None) -> float:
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
            return rng.choice(allowed) if quantile is None else allowed[int(quantile * len(allowed))]
    elif lo <= hi:
        scale = 10 ** _DIGITS[key] if key in _DIGITS else None
        if anchor is not None:
            radius = (hi - lo) * 0.1
            if scale is not None:
                radius = 1 / scale if key == "Z" else max(radius, 1 / scale)
            lo, hi = max(lo, anchor - radius), min(hi, anchor + radius)
        if lo <= hi:
            if scale is None:
                return rng.uniform(lo, hi) if quantile is None else lo + quantile * (hi - lo)
            first, last = source_precision_ticks(lo, hi, scale)
            if first <= last:
                tick = rng.randint(first, last) if quantile is None else first + int(quantile * (last - first + 1))
                return tick / scale
    raise DesignSpaceError(f"No representable proposal for {key}")


def _propose(space: GeometrySpace, rng: Random, anchor: CandidateParameters | None,
             *, quantiles: dict[GeometryField, float] | None = None):
    center = anchor.model_dump() if anchor is not None else {}

    def pick(key: GeometryField, *, lower=0.0, upper=float("inf"), preferred=None):
        u = quantiles[key] if quantiles is not None else None
        if preferred and quantiles is not None:
            try:
                return _pick(space, key, rng, center, quantile=u,
                             lower=max(lower, preferred[0]), upper=min(upper, preferred[1]))
            except DesignSpaceError:
                pass  # Keep the user's interval/discrete choices when the reference band misses.
        return _pick(space, key, rng, center, quantile=u, lower=lower, upper=upper)

    d = pick("d_mm")
    outside = pick("D_mm", lower=nextafter(d, float("inf")))
    width = pick("B_mm")
    min_z, _ = _effective_limits(space, "Z")
    _, max_pitch = _effective_limits(space, "Dpw_mm")
    min_ball, max_ball = _effective_limits(space, "Dw_mm")
    floor_mm = min_search_ball_mm(d, outside)
    if max_ball < floor_mm:
        raise DGBGeometryError("BALL_SIZE_OUTSIDE_STUDY",
                               f"Dw <= {max_ball:g} below search floor {floor_mm:g} mm at d={d:g}, D={outside:g}")
    ratio = max_ball_pitch_ratio(int(min_z))
    if min_ball > ratio * max_pitch:
        raise DGBGeometryError(FILLING_BOX_CONFLICT,
                               f"Z >= {min_z:g}, Dw >= {min_ball:g} and Dpw <= {max_pitch:g} "
                               f"cannot meet the {MAX_SEARCH_ANGLE_DEG}° search limit")
    span = outside - d
    kw_lo, kw_hi = preferred_ball_ratios(d)
    ball = pick("Dw_mm", lower=floor_mm,
                upper=min(ball_limit_mm(d, outside, width), nextafter(ratio * max_pitch, float("inf"))),
                preferred=(round(kw_lo * span, 4), round(kw_hi * span, 4)))
    pocket, cage_width = _pocket_and_width(ball, width)
    if cage_width >= width:
        raise DesignSpaceError("No space for the source cage width")
    lower, upper = pitch_limits_mm(d, outside, ball)
    middle = (d + outside) / 2
    pitch = pick("Dpw_mm", lower=max(lower, nextafter(ball / ratio, 0)), upper=upper,
                 preferred=(middle, min(middle + 1.5, 1.03 * middle)))
    if not 0 < pocket < pitch:
        raise DesignSpaceError("No space for the source cage pockets")
    max_z = min(floor(pi / asin(pocket / pitch)), max_search_count(ball, pitch))
    count = pick("Z", upper=max_z, preferred=(1 + 180 / filling_angle_deg(ball, pitch, 2), max_z))
    fi = pick("fi", upper=(pitch - d) / (2 * ball))
    fo = pick("fo", upper=(outside - pitch) / (2 * ball))
    lower, upper = space.clearance_limits(d)
    clearance = pick("free_clearance_um", lower=lower, upper=upper)
    return CandidateParameters(d_mm=d, D_mm=outside, B_mm=width, Dw_mm=ball, Dpw_mm=pitch,
                               Z=int(count), fi=fi, fo=fo, free_clearance_um=clearance)


def propose_dgb_geometry(space: GeometrySpace, rng: Random) -> CandidateParameters:
    """Draw a global proposal using the baseline engine's conditional geometry."""
    return _propose(space, rng, None)


def _latin_hypercube(size: int, rng: Random):
    """One independent permutation of jittered strata per conditional geometry coordinate."""
    columns = {
        key: [(i + rng.random()) / size for i in rng.sample(range(size), size)]
        for key in CandidateParameters.model_fields
    }
    for i in range(size):
        yield {key: column[i] for key, column in columns.items()}


def sample_initial_geometry(problem: RouteOptimizationProblem) -> SampleBatch:
    """Use LHS for the first batch and ordinary conditional draws to replace rejected points."""
    rows = None
    previous_space = None

    def propose(space, rng):
        nonlocal rows, previous_space
        if previous_space is not space:
            previous_space = space
            rows = _latin_hypercube(problem.stage_control.sample_count, rng)
        return _propose(space, rng, None, quantiles=next(rows, None))

    return coarse_sample(problem, proposal=propose)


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


def _front_snapshot(history):
    fronts = pareto_fronts(history)
    rows = {r.candidate_id: r for r in history}
    vectors = {(group, tuple(obj.value for obj in rows[cid].objectives))
               for group, ids in fronts.items() for cid in ids}
    return fronts, objective_extrema(rows, fronts), vectors


def _objective_progress(terms, previous, current):
    progress = {}
    for group, values in current.items():
        rows = []
        for index, (term, value) in enumerate(zip(terms, values, strict=True)):
            before = previous[group][index] if group in previous else None
            delta = None if before is None else (before - value if term.direction == "MIN" else value - before)
            relative = delta / abs(before) if delta is not None and before else None
            rows.append({"metric": term.metric, "direction": term.direction, "previous": before, "current": value,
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
        if coarse_results:
            merge_evaluations(problem, self.settings, state._history, coarse_results)
        return state

    def _check_state(self, problem, state):
        if problem != state._problem:
            raise ValueError("Optimization problem changed; start a new search")
        if self.settings != state._settings:
            raise ValueError("Physical run settings changed; start a new search")

    def import_results(self, problem: RouteOptimizationProblem, state: BaselineState,
                       results: tuple[CandidateVerificationResult, ...]) -> dict[str, CandidateVerificationResult]:
        """Merge without charging the search and return its current portfolio by original ID."""
        self._check_state(problem, state)
        merge_evaluations(problem, self.settings, state._history, results)
        return {row.candidate_id: row for row in state._history.values()}

    def run_stage(self, problem: RouteOptimizationProblem, state: BaselineState,
                  limits: StageLimits) -> tuple[OptimizationStage, BaselineState]:
        """Advance the supplied in-process state and return one bounded stage."""
        self._check_state(problem, state)
        history = tuple(state._history.values())
        previous_fronts, previous_best, previous_vectors = _front_snapshot(history)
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
        stop_reason = "PROPOSAL_LIMIT"
        for attempt in range(limits.max_proposals):
            anchor = None
            # After warm-up, rotate one priority slot per nine proposals for short stages.
            if first_stage:
                priority = attempt - last_initial <= initial_stall_limit
            else:
                priority = (attempt + state._counts.stages) % _PRIORITY_PERIOD == 3
            if priority and FILLING_BOX_CONFLICT not in rejected:
                source, space = "INITIAL", problem.omega_init
            else:
                source, space = "GLOBAL", problem.omega_hard
                if anchors and attempt % 2 == 1:
                    source = "NEIGHBORHOOD"
                    anchor = next(neighbors)
            try:
                candidate = _propose(space, state._rng, anchor)
                key = effective_candidate(candidate, problem.omega_hard)
            except DGBGeometryError as exc:
                rejected[exc.code] += 1
                geometry_rejection_example = geometry_rejection_example or str(exc)
                if exc.code == FILLING_BOX_CONFLICT and space == problem.omega_hard:
                    stop_reason = FILLING_BOX_CONFLICT
                    break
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
                stop_reason = "EVALUATION_LIMIT"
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
        fronts, best, vectors = _front_snapshot(history)
        examples = {}
        for result in results:
            if result.qualification not in fronts:
                examples.setdefault(result.qualification, result)
        outcome = OptimizationStage(
            **stage.model_dump(exclude={"candidates"}), candidates=stage.candidates,
            proposals=proposals, evaluations=len(results), rejected=dict(rejected),
            evaluated_sources=dict(sources), imported=len(history) - state._counts.evaluations,
            cumulative=state._counts,
            global_pareto=fronts, best_objectives=best,
            objective_progress=_objective_progress(problem.task.performance_requirements.objectives, previous_best, best),
            first_fully_verified="FULLY_VERIFIED_FEASIBLE" in best and "FULLY_VERIFIED_FEASIBLE" not in previous_best,
            improved=bool(vectors - previous_vectors),
            failure_examples=tuple(examples.values()),
            stop_reason=stop_reason,
            geometry_rejection_example=geometry_rejection_example,
        )
        outcome._source_identity = (task_signature(problem.task), problem.route.route_id, problem.route.discrete_config)
        outcome._run_settings = state._settings
        outcome._source_search_space = (state._problem.omega_hard, state._problem.omega_init)
        return outcome, state
