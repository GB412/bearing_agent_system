"""DGB legal domains and deterministic, bounded coarse sampling."""

from collections import Counter
from collections.abc import Callable
from math import nextafter, radians, sin
from random import Random
from typing import Literal

from pydantic import Field, PositiveInt, model_validator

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
    _c0_clearance_mm,
    derive_dgb_geometry,
    filling_angle_deg,
    source_precision_ticks,
)
from .robas_dgb_input import supports_dgb_data_geometry

# Conventional single-row DGB study limits (groove radius / ball diameter).
# These restrict optimization, not the RoBAS file format or archival replay.
DGB_GROOVE_CURVATURE_BOUNDS = {"fi": (0.505, 0.520), "fo": (0.515, 0.530)}

# Chakraborty et al., Eq. (11) for the outer ring. Same floor on the inner
# ring is a project study assumption. This is not a strength verification.
MIN_WALL_TO_BALL = 0.10

# DGBOptimizer.cs SetCoeffccient, envelope of series 60/62/63 before
# catalogue mapping. Study settings for automatic search, not assembly proof.
MIN_SEARCH_KW = 0.24
MAX_SEARCH_ANGLE_DEG = 195
FILLING_BOX_CONFLICT = "FILLING_ANGLE_BOX_CONFLICT"
_ANGLE_LIMIT = MAX_SEARCH_ANGLE_DEG + 1e-10  # floating-point roundoff at equality


def preferred_ball_ratios(d: float) -> tuple[float, float]:
    if d <= 35:
        return MIN_SEARCH_KW, 0.32
    return (0.30, 0.33) if d <= 120 else (0.28, 0.33)


def min_search_ball_mm(d: float, outside: float) -> float:
    # Source diameters and the study ratio both have two decimal places.
    return round(MIN_SEARCH_KW * (outside - d), 4)


def max_ball_pitch_ratio(count: int) -> float:
    """Invert the filling angle to condition Dw and Dpw on the lowest allowed Z."""
    return sin(radians(_ANGLE_LIMIT / (2 * (count - 1))))


def max_search_count(ball: float, pitch: float) -> int:
    return 1 + int(_ANGLE_LIMIT / filling_angle_deg(ball, pitch, 2))


# NSK E1103c Table 8.10, standard single-row DGB. Upper bore inclusive,
# CN and C3 radial internal clearance in micrometres. Separate from DATA C0.
_CLEARANCES = (
    (10, 2, 13, 8, 23), (18, 3, 18, 11, 25), (24, 5, 20, 13, 28),
    (30, 5, 20, 13, 28), (40, 6, 20, 15, 33), (50, 6, 23, 18, 36),
    (65, 8, 28, 23, 43), (80, 10, 30, 25, 51), (100, 12, 36, 30, 58),
    (120, 15, 41, 36, 66), (140, 18, 48, 41, 81), (160, 18, 53, 46, 91),
    (180, 20, 61, 53, 102), (200, 25, 71, 63, 117),
)


def clearance_groups(d: float) -> tuple[Interval, Interval]:
    if not 10 <= d < 200:
        raise DesignSpaceError("Bore outside the supported DGB clearance table")
    _, lo, hi, c3_lo, c3_hi = next(row for row in _CLEARANCES if d <= row[0])
    return Interval(lower=lo, upper=hi), Interval(lower=c3_lo, upper=c3_hi)


_DIGITS = {"d_mm": 2, "D_mm": 2, "B_mm": 2, "Dw_mm": 3, "Dpw_mm": 2, "Z": 0}


class DesignSpaceError(ValueError):
    """Inconsistent design limits or candidate geometry."""


class GeometrySpace(TaskModel):
    bounds: dict[GeometryField, Interval]
    discrete_values: dict[GeometryField, tuple[float, ...]] = Field(default_factory=dict)
    rule_id: str = GEOMETRY_RULE_ID
    catalog_clearance: Literal["CN", "CN-C3"] | None = None

    def clearance_limits(self, d: float) -> tuple[float, float]:
        if self.catalog_clearance:
            cn, c3 = clearance_groups(d)
            return cn.lower, cn.upper if self.catalog_clearance == "CN" else c3.upper
        bounds = self.bounds["free_clearance_um"]
        return bounds.lower, bounds.upper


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

    @model_validator(mode="after")
    def verify_domains(self):
        if self.omega_llm != _recommendations(self.task, self.omega_llm):
            raise DesignSpaceError("Problem recommendation is missing declared preferences")
        hard, initial, _ = _problem_spaces(self.task, self.route, self.omega_llm)
        if self.omega_hard != hard or self.omega_init != initial:
            raise DesignSpaceError("Problem spaces differ from the task and recommendation")
        return self

    def same_search(self, other: "RouteOptimizationProblem") -> bool:
        """Route prose can change without changing the search."""
        return (self.task == other.task and self.route.route_id == other.route.route_id
                and self.route.discrete_config == other.route.discrete_config
                and self.route.route_status == other.route.route_status
                and self.omega_hard == other.omega_hard and self.omega_init == other.omega_init)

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
        raise DesignSpaceError(f"{field}: empty interval (要求下限 {lower:g} 超过允许上限 {upper:g})")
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


def ball_limit_mm(d: float, outside: float, width: float) -> float:
    # Each rounded groove diameter may gain 0.005 mm of diametral room.
    span = outside - d - _c0_clearance_mm(d) + 0.01
    return min(span / (2 + 4 * MIN_WALL_TO_BALL), width - CAGE_POCKET_EDGE_ALLOWANCE_MM + 0.005)


def pitch_limits_mm(d: float, outside: float, ball: float) -> tuple[float, float]:
    offset = ball * (1 + 2 * MIN_WALL_TO_BALL) - 0.005
    return (nextafter(d + offset, 0),
            nextafter(outside - _c0_clearance_mm(d) - offset, float("inf")))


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
    d_min, d_max = _effective_limits(hard, "d_mm")
    _, d_outer_max = _effective_limits(hard, "D_mm")
    _, width_max = _effective_limits(hard, "B_mm")
    if d_outer_max <= d_min:
        raise DesignSpaceError("No envelope can satisfy d_mm < D_mm")

    ball_max = ball_limit_mm(d_min, d_outer_max, width_max)
    # Widen the projections by half an input tick to retain raw values that
    # round onto legal effective points. The exact curved domain is checked later.
    _domain(hard, "Dw_mm", nextafter(0, 1), nextafter(ball_max + 0.0005, float("inf")))
    ball_min, _ = _effective_limits(hard, "Dw_mm")
    lower, upper = pitch_limits_mm(d_min, d_outer_max, ball_min)
    _domain(hard, "Dpw_mm", nextafter(lower - 0.005, 0), nextafter(upper + 0.005, float("inf")))
    for field, (lower, upper) in DGB_GROOVE_CURVATURE_BOUNDS.items():
        _domain(hard, field, lower, upper)
    _domain(hard, "Z", 3, ROBAS_MAX_BALL_COUNT)
    clearance = specs.get("free_clearance_um")
    if clearance is None or clearance.authority == Authority.AGENT_DECIDED:
        study = task.clearance_study_bounds_um
        if study is None:
            hard = hard.model_copy(update={"catalog_clearance": "CN-C3"})
            _domain(hard, "free_clearance_um", clearance_groups(d_min)[0].lower, clearance_groups(d_max)[1].upper)
        else:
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
    recommend_cn = bool(hard.catalog_clearance)
    for field, proposal in omega_llm.items():
        spec = specs.get(field)
        preferred = (tuple(sorted(set(spec.discrete_values)))
                     if spec and spec.authority == Authority.AGENT_DECIDED and spec.discrete_values
                     else None)
        try:
            _domain(initial, field, proposal.lower, proposal.upper, preferred=preferred)
            if field == "free_clearance_um":
                recommend_cn = False
        except DesignSpaceError as exc:
            notes.append(f"{exc}; retained legal domain for {field}")
    if recommend_cn:
        lo, hi = _effective_limits(initial, "d_mm")
        try:
            _domain(initial, "free_clearance_um", clearance_groups(lo)[0].lower, clearance_groups(hi)[0].upper)
            initial = initial.model_copy(update={"catalog_clearance": "CN"})
        except DesignSpaceError:
            notes.append("CN outside authorized limits; retained the permitted clearance interval")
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
    lower, upper = space.clearance_limits(geometry.bore_d_mm)
    if not lower <= candidate.free_clearance_um <= upper:
        raise DesignSpaceError(f"free_clearance_um outside {lower:g}..{upper:g} at d={geometry.bore_d_mm:g} mm")
    minimum = round(MIN_WALL_TO_BALL * geometry.ball_diameter_mm, 4)
    if min(geometry.inner_wall_mm, geometry.outer_wall_mm) < minimum:
        raise DGBGeometryError(
            "INSUFFICIENT_GROOVE_WALL",
            f"Inner and outer groove walls must each be >= {minimum:g} mm "
            f"(ti={geometry.inner_wall_mm:g}, to={geometry.outer_wall_mm:g} mm)",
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


def search_layout_error(shape: DerivedDGBGeometry) -> DGBGeometryError | None:
    """Study exclusions are separate from physical geometry failures."""
    span = shape.outside_d_mm - shape.bore_d_mm
    if shape.ball_diameter_mm < min_search_ball_mm(shape.bore_d_mm, shape.outside_d_mm):
        return DGBGeometryError("BALL_SIZE_OUTSIDE_STUDY",
                                f"Dw/(D-d)={shape.ball_diameter_mm / span:.5g} below search floor {MIN_SEARCH_KW}")
    angle = filling_angle_deg(shape.ball_diameter_mm, shape.pitch_diameter_mm, shape.ball_count)
    if angle > _ANGLE_LIMIT:
        return DGBGeometryError("FILLING_ANGLE_OUTSIDE_STUDY",
                                f"Dw/Dpw and Z give {angle:.6g}° above search limit {MAX_SEARCH_ANGLE_DEG}°")
    return None


def effective_candidate(candidate: CandidateParameters, space: GeometrySpace) -> CandidateParameters:
    """Admission to automatic search, including diagnostic probes and imported history."""
    shape = checked_geometry(candidate, space)
    if error := search_layout_error(shape):
        raise error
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
        # Keep enough proposals to fill a partial batch outside a sparse recommendation.
        remaining = control.max_proposals - attempt
        if (attempt and space != problem.omega_hard and
                ((not candidates and attempt >= control.max_proposals // 2)
                 or remaining <= control.sample_count - len(candidates))):
            space = problem.omega_hard
            space_used = "OMEGA_HARD"
            notes.append("Recommended box did not fill the batch; continued in the authorized domain")
        try:
            candidate = proposal(space, rng) if proposal is not None else _draw(space, rng, midpoint=attempt == 0)
        except DGBGeometryError as exc:
            rejected[exc.code] += 1
            if exc.code == FILLING_BOX_CONFLICT:
                notes.append(str(exc))
                if space == problem.omega_hard:
                    break
                space, space_used = problem.omega_hard, "OMEGA_HARD"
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
