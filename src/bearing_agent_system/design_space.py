"""DGB legal domains and deterministic, bounded coarse sampling."""

from collections import Counter
from collections.abc import Callable
from math import nextafter
from random import Random

from pydantic import Field, PositiveInt, PrivateAttr, model_validator

from .design_task import (
    CANDIDATE_FIELDS,
    DIMENSIONS,
    Authority,
    CandidateParameters,
    DesignTaskBrief,
    GeometryField,
    Interval,
    TaskModel,
    TechnicalRoute,
    Text,
    VariableSpec,
)
from .dgb_geometry import (
    C0_BORE_LIMITS_MM,
    CAGE_POCKET_EDGE_ALLOWANCE_MM,
    GEOMETRY_RULE_ID,
    ROBAS_MAX_BALL_COUNT,
    DerivedDGBGeometry,
    DGBGeometryError,
    derive_dgb_geometry,
    source_precision_ticks,
)
from .robas_dgb_input import supports_dgb_data_geometry

_DIGITS = {"d_mm": 2, "D_mm": 2, "B_mm": 2, "Dw_mm": 3, "Dpw_mm": 2, "Z": 0}


class DesignSpaceError(ValueError):
    """Inconsistent design limits or candidate geometry."""


class GeometrySpace(TaskModel):
    bounds: dict[GeometryField, Interval]
    discrete_values: dict[GeometryField, tuple[float, ...]] = Field(default_factory=dict)
    rule_id: str = GEOMETRY_RULE_ID


class StageControl(TaskModel):
    sample_count: PositiveInt
    seed: int
    max_proposals: PositiveInt = 200

    @model_validator(mode="after")
    def enough_proposals(self):
        if self.sample_count > self.max_proposals:
            raise ValueError("max_proposals cannot be smaller than sample_count")
        return self


class RouteOptimizationProblem(TaskModel):
    task: DesignTaskBrief
    route: TechnicalRoute
    omega_hard: GeometrySpace
    omega_llm: dict[GeometryField, Interval]
    omega_init: GeometrySpace
    recommendation_notes: tuple[str, ...]
    recommendation_source: Text
    stage_control: StageControl
    _task_at_construction: str | None = PrivateAttr(default=None)

    @model_validator(mode="after")
    def verify_domains(self):
        task_json = self.task.model_dump_json()
        if self._task_at_construction is not None and task_json != self._task_at_construction:
            raise DesignSpaceError("Task changed after problem construction; build a new problem")
        task = (DesignTaskBrief.model_validate_json(task_json)
                if self._task_at_construction is None else self.task)
        route = TechnicalRoute.model_validate(self.route.model_dump())
        if self.omega_llm != _recommendations(task, self.omega_llm):
            raise DesignSpaceError("Problem recommendation is missing declared preferences")
        hard, initial, _ = _problem_spaces(task, route, self.omega_llm)
        if self.omega_hard != hard or self.omega_init != initial:
            raise DesignSpaceError("Problem spaces differ from the task and recommendation")
        self._task_at_construction = task_json
        return self

    def same_search(self, other: "RouteOptimizationProblem") -> bool:
        """Route prose can change without changing the search."""
        return (self.task == other.task and self.route.route_id == other.route.route_id
                and self.route.discrete_config == other.route.discrete_config
                and self.route.route_status == other.route.route_status
                and self.omega_hard == other.omega_hard and self.omega_init == other.omega_init)

    def check_consistency(self) -> None:
        if self._task_at_construction is None:
            raise DesignSpaceError("Problem must be validated before use")
        self.verify_domains()

    @classmethod
    def restore(cls, snapshot: dict, *, task: DesignTaskBrief) -> "RouteOptimizationProblem":
        """Restore a saved problem against its independently supplied task."""
        problem = cls.model_validate(snapshot)
        if problem.task != task:
            raise DesignSpaceError("Saved problem differs from the authoritative task")
        return problem


class SampleBatch(TaskModel):
    candidates: tuple[CandidateParameters, ...]
    proposals: int
    rejected: dict[str, int]
    space_used: str
    notes: tuple[str, ...]


def approve_soft_bound(
    task: DesignTaskBrief, field: GeometryField, interval: Interval, *, approval_source: str,
) -> DesignTaskBrief:
    """Apply a recorded user decision, then rebuild the problem when needed."""
    collection = "envelope_specs" if field in DIMENSIONS else "internal_specs"
    specs = getattr(task, collection)
    spec = specs.get(field)
    if spec is None or spec.authority != Authority.USER_SOFT_BOUND:
        raise DesignSpaceError(f"{field} is not a user soft bound")
    if not interval.encloses(spec):
        raise DesignSpaceError(f"{field}: approval must preserve the existing permitted interval")
    if spec.absolute_bounds is not None and not spec.absolute_bounds.encloses(interval):
        raise DesignSpaceError(f"{field}: proposed soft bounds exceed the absolute bounds")
    revised = VariableSpec(
        **(spec.model_dump() | interval.model_dump() | {"source": approval_source})
    )
    return DesignTaskBrief.model_validate(
        task.model_dump() | {collection: specs | {field: revised}}
    )


def _domain(space: GeometrySpace, field: GeometryField, lower: float, upper: float, *,
            preferred: tuple[float, ...] | None = None) -> None:
    """Intersect a newly constructed domain with an interval and solver precision."""
    previous = space.bounds.get(field)
    if previous is not None:
        lower, upper = max(lower, previous.lower), min(upper, previous.upper)
    if lower > upper:
        raise DesignSpaceError(f"{field}: empty interval")
    bounds = Interval(lower=lower, upper=upper)
    if field in _DIGITS:
        scale = 10 ** _DIGITS[field]
        first, last = source_precision_ticks(lower, upper, scale)
        if first > last:
            raise DesignSpaceError(f"{field}: no value at solver precision")
    current_choices = space.discrete_values.get(field)
    choices = current_choices
    if preferred is not None:
        choices = tuple(value for value in preferred if current_choices is None or value in current_choices)
    if choices is not None:
        choices = tuple(value for value in choices
                        if bounds.contains(value)
                        and (field not in _DIGITS or round(value * scale) / scale == value))
        if not choices:
            raise DesignSpaceError(f"{field}: no admissible discrete choices")
        space.discrete_values[field] = choices
    space.bounds[field] = bounds


def _authorized(spec: VariableSpec) -> Interval | None:
    if spec.authority == Authority.AGENT_DECIDED:
        return spec.absolute_bounds
    return Interval(lower=spec.lower, upper=spec.upper)


def _effective_limits(space: GeometrySpace, field: GeometryField) -> tuple[float, float]:
    choices = space.discrete_values.get(field)
    if choices:
        return choices[0], choices[-1]
    interval = space.bounds[field]
    scale = 10 ** _DIGITS[field]
    first, last = source_precision_ticks(interval.lower, interval.upper, scale)
    return first / scale, last / scale


def build_engineering_space(task: DesignTaskBrief) -> GeometrySpace:
    """Build conservative projections of the exact DGB geometry and DATA checks."""
    specs = task.envelope_specs | task.internal_specs
    authorized = {key: interval for key, spec in specs.items()
                  if (interval := _authorized(spec)) is not None}
    hard = GeometrySpace(
        bounds=authorized,
        discrete_values={key: tuple(sorted(set(spec.discrete_values)))
                         for key, spec in specs.items()
                         if spec.authority != Authority.AGENT_DECIDED and spec.discrete_values is not None},
    )
    if not all(field in authorized for field in DIMENSIONS):
        raise DesignSpaceError("Each envelope dimension needs a user range or absolute bounds")
    for field in ("D_mm", "B_mm"):
        _domain(hard, field, nextafter(0, 1), hard.bounds[field].upper)
    min_bore, max_bore = C0_BORE_LIMITS_MM
    # The C0 table applies to the bore after rounding to 0.01 mm.
    _domain(hard, "d_mm", nextafter(min_bore - 0.005, 0), nextafter(max_bore - 0.005, float("inf")))
    d_min, _ = _effective_limits(hard, "d_mm")
    _, d_outer_max = _effective_limits(hard, "D_mm")
    _, width_max = _effective_limits(hard, "B_mm")
    diametral_span = d_outer_max - d_min
    if diametral_span <= 0:
        raise DesignSpaceError("No envelope can satisfy d_mm < D_mm")

    # P - 2fi*w > d and P + 2fo*w < D, with both curvatures > 0.5.
    # The effective cage width is at least pocket + 2.5 mm, less up to
    # half a 0.01 mm width tick. A valid pocket is larger than the ball.
    ball_max = min(diametral_span / 2, width_max - CAGE_POCKET_EDGE_ALLOWANCE_MM + 0.005)
    # Widen the projections by half an input tick to retain raw values that
    # round onto legal effective points. The exact curved domain is checked later.
    _domain(hard, "Dw_mm", nextafter(0, 1), nextafter(ball_max + 0.0005, float("inf")))
    ball_min, _ = _effective_limits(hard, "Dw_mm")
    _domain(hard, "Dpw_mm", nextafter(d_min + ball_min - 0.005, 0),
            nextafter(d_outer_max - ball_min + 0.005, float("inf")))
    for field in ("fi", "fo"):
        _domain(hard, field, nextafter(0.5, 1), nextafter(diametral_span / (2 * ball_min), float("inf")))
    _domain(hard, "Z", 3, ROBAS_MAX_BALL_COUNT)
    clearance = specs.get("free_clearance_um")
    if clearance is None or clearance.authority == Authority.AGENT_DECIDED:
        study = task.clearance_study_bounds_um
        _domain(hard, "free_clearance_um", study.lower, study.upper)
    return hard


def _recommendations(
    task: DesignTaskBrief, omega_llm: dict[GeometryField, Interval],
) -> dict[GeometryField, Interval]:
    specs = task.envelope_specs | task.internal_specs
    return {key: Interval(lower=spec.lower, upper=spec.upper) for key, spec in specs.items()
            if spec.authority == Authority.AGENT_DECIDED} | omega_llm


def _problem_spaces(
    task: DesignTaskBrief, route: TechnicalRoute, omega_llm: dict[GeometryField, Interval],
) -> tuple[GeometrySpace, GeometrySpace, tuple[str, ...]]:
    for name, value in route.discrete_config.model_dump().items():
        allowed = task.route_choices[name].allowed_values
        if allowed and value not in allowed:
            raise DesignSpaceError(f"Route {route.route_id} conflicts with task choice {name}")
    hard = build_engineering_space(task)
    initial = hard.model_copy(deep=True)
    notes = []
    specs = task.envelope_specs | task.internal_specs
    for field, proposal in omega_llm.items():
        spec = specs.get(field)
        preferred = (tuple(sorted(set(spec.discrete_values)))
                     if spec and spec.authority == Authority.AGENT_DECIDED and spec.discrete_values
                     else None)
        try:
            _domain(initial, field, proposal.lower, proposal.upper, preferred=preferred)
        except DesignSpaceError as exc:
            notes.append(f"{exc}; retained legal domain for {field}")
    return hard, initial, tuple(notes)


def build_route_problem(
    task: DesignTaskBrief, route: TechnicalRoute, *,
    omega_llm: dict[GeometryField, Interval], recommendation_source: str, stage_control: StageControl,
) -> RouteOptimizationProblem:
    """Construct legal and recommended mixed-variable domains without an LLM."""
    omega_llm = _recommendations(task, omega_llm)
    hard, initial, notes = _problem_spaces(task, route, omega_llm)
    return RouteOptimizationProblem(
        task=task, route=route, omega_hard=hard, omega_llm=omega_llm, omega_init=initial,
        recommendation_source=recommendation_source, recommendation_notes=notes,
        stage_control=stage_control,
    )


def checked_geometry(candidate: CandidateParameters, space: GeometrySpace) -> DerivedDGBGeometry:
    """Check input and effective values using the same geometry kernel as DATA."""
    values = candidate.model_dump()
    for key, value in values.items():
        _check_bound(space, key, value)
    geometry = derive_dgb_geometry(
        {key: values[key] for key in DIMENSIONS}, {key: values[key] for key in CANDIDATE_FIELDS},
    )
    if not supports_dgb_data_geometry(geometry):
        raise DesignSpaceError("Geometry cannot be represented by the supported DATA profile")
    for key, value in {
        "d_mm": geometry.bore_d_mm, "D_mm": geometry.outside_d_mm,
        "B_mm": geometry.bearing_width_mm, "Dw_mm": geometry.ball_diameter_mm,
        "Dpw_mm": geometry.pitch_diameter_mm,
    }.items():
        _check_bound(space, key, value)
    return geometry


def effective_candidate(candidate: CandidateParameters, space: GeometrySpace) -> CandidateParameters:
    """Hashable solver input within one route. Keep the original candidate for provenance."""
    shape = checked_geometry(candidate, space)
    return CandidateParameters(
        d_mm=shape.bore_d_mm, D_mm=shape.outside_d_mm, B_mm=shape.bearing_width_mm,
        Dw_mm=shape.ball_diameter_mm, Z=shape.ball_count, Dpw_mm=shape.pitch_diameter_mm,
        fi=shape.fi, fo=shape.fo, free_clearance_um=candidate.free_clearance_um,
    )


def _check_bound(space: GeometrySpace, field: GeometryField, value: float) -> None:
    choices = space.discrete_values.get(field)
    if not space.bounds[field].contains(value) or (choices is not None and value not in choices):
        raise DesignSpaceError(f"{field}={value} is outside the active domain")


def _draw(space: GeometrySpace, rng: Random, midpoint: bool) -> CandidateParameters:
    values = {}
    for field in CandidateParameters.model_fields:
        interval = space.bounds[field]
        if field in space.discrete_values:
            options = space.discrete_values[field]
            value = options[(len(options) - 1) // 2] if midpoint else rng.choice(options)
        elif field in _DIGITS:
            scale = 10 ** _DIGITS[field]
            first, last = source_precision_ticks(interval.lower, interval.upper, scale)
            value = ((first + last) // 2 if midpoint else rng.randint(first, last)) / scale
        else:
            fraction = 0.5 if midpoint else rng.random()
            value = (1 - fraction) * interval.lower + fraction * interval.upper
        values[field] = int(value) if field == "Z" else value
    return CandidateParameters.model_validate(values)


def coarse_sample(problem: RouteOptimizationProblem, *,
                  proposal: Callable[[GeometrySpace, Random], CandidateParameters] | None = None) -> SampleBatch:
    """Draw a reproducible small batch. Failure to sample is not an emptiness proof."""
    problem.check_consistency()
    if problem.route.route_status != "ACTIVE":
        raise DesignSpaceError("Coarse sampling requires an active route")
    control = problem.stage_control
    rng = Random(control.seed)
    candidates = {}
    rejected: Counter[str] = Counter()
    notes = list(problem.recommendation_notes)
    space_used = "OMEGA_INIT"
    space = problem.omega_init
    for attempt in range(control.max_proposals):
        # Reserve the second half for recovery only if the first space finds no legal point.
        if (attempt == control.max_proposals // 2 and attempt and not candidates
                and space != problem.omega_hard):
            space = problem.omega_hard
            space_used = "OMEGA_HARD"
            notes.append("No legal sample found in the recommended box; tried the legal domain")
        try:
            candidate = proposal(space, rng) if proposal is not None else _draw(space, rng, midpoint=attempt == 0)
        except DGBGeometryError as exc:
            rejected[exc.code] += 1
            continue
        except DesignSpaceError:
            rejected["NO_CONDITIONAL_PROPOSAL"] += 1
            continue
        try:
            identity = effective_candidate(candidate, space)
        except DGBGeometryError as exc:
            rejected[exc.code] += 1
        except DesignSpaceError:
            rejected["OUTSIDE_EFFECTIVE_DOMAIN"] += 1
        else:
            if identity in candidates:
                rejected["DUPLICATE"] += 1
                continue
            candidates[identity] = candidate
            if len(candidates) == control.sample_count:
                break
    if len(candidates) < control.sample_count:
        notes.append(f"Found {len(candidates)} legal samples of {control.sample_count} requested")
    return SampleBatch(candidates=tuple(candidates.values()), proposals=attempt + 1,
                       rejected=dict(rejected), space_used=space_used, notes=tuple(notes))
