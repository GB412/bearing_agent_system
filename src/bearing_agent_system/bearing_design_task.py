"""Compile a design proposal against the original user requirements."""

import json
import re
from hashlib import sha256
from typing import Annotated, Literal, get_args

from pydantic import BeforeValidator, ConfigDict, Field, model_validator

from .design_space import (
    DGB_GROOVE_CURVATURE_BOUNDS,
    MAX_SEARCH_ANGLE_DEG,
    MIN_SEARCH_KW,
    MIN_WALL_TO_BALL,
    build_engineering_space,
    clearance_groups,
    preferred_ball_ratios,
)
from .design_task import (
    DIMENSIONS,
    AdjustmentField,
    Authority,
    CandidateParameters,
    ConstraintSpec,
    DesignTaskBrief,
    GeometryField,
    Interval,
    LoadCase,
    Number,
    ObjectiveTerm,
    OperatingBasis,
    PerformanceRequirements,
    RouteChoice,
    RouteConfig,
    TaskModel,
    Text,
    VariableSpec,
)
from .dgb_geometry import C0_BORE_LIMITS_MM, CAGE_POCKET_EDGE_ALLOWANCE_MM
from .requirement_agent import fit_measurement
from .requirement_models import (
    Dimension,
    DisplacementLimit,
    ObjectivePreference,
    RequirementBrief,
    StiffnessMetric,
    UserSource,
)
from .robas_dgb_input import _SOURCED_MATERIALS
from .route_choice_values import (
    MATERIAL_CATEGORIES,
    MATERIAL_FAMILIES,
    MATERIAL_PARTS,
    applicable_materials,
    label_key,
    lubrication_mode,
    material_record,
    oil_key,
)

_OPERATING = {"radial_load_n": "N", "axial_load_n": "N",
              "inner_speed_rpm": "rpm", "outer_speed_rpm": "rpm"}
_MATERIAL_PARTS = {f"{name}_id": applicability for name, applicability in MATERIAL_PARTS.items()}
_RACES_AND_BALL = ("ball_material_id", "inner_ring_material_id", "outer_ring_material_id")
_SUPPORT = ("shaft_material_id", "housing_material_id", "cage_material_id")
# NSK E1103c Tables 7.2.1, 8.1, 8.3, 8.5. Tight endpoint for a normal-load study.
# Upper bore inclusive, shaft class, upper shaft deviation, absolute lower bore deviation (µm).
_SHAFT_FITS = (
    (10, "js6", 4.5, 8), (18, "js6", 5.5, 8), (30, "k6", 15, 10),
    (50, "k6", 18, 12), (80, "k6", 21, 15), (100, "k6", 25, 20),
    (120, "m6", 35, 20), (180, "m6", 40, 25), (200, "m6", 46, 30),
)
# N7 housing, normal outer ring at nominal OD.
_HOUSING_FITS = ((18, 23), (30, 28), (50, 33), (80, 39), (120, 45), (180, 52),
                 (250, 60), (315, 66), (400, 73), (500, 80))
_FIT_STUDY = "NSK 参考工况假设普通载荷、径向力方向固定，旋转圈偏紧端、静止圈零配合，适用性未验证"
_FIT_CHOICES = {"inner_fit_um": "inner_fit", "outer_fit_um": "outer_fit", "room_temperature_c": "assembly_temperature"}
_ROUTE_BASIS_FIELDS = Literal["inner_fit_um", "outer_fit_um", "room_temperature_c",
                              "shaft_material_id", "housing_material_id", "cage_material_id"]
REFERENCE_PROFILE = "PR-02 common-geometry Windows RoBAS research profile"
LIFE_METRICS = tuple(f"life_{model}_{method}_h" for model in ("current_lp", "gz")
                     for method in ("basic", "tallian", "stle"))
_GEOMETRY_OBJECTIVES = ("bore_diameter_mm", "outside_diameter_mm", "width_mm", "envelope_volume_mm3")


class DesignInputError(ValueError):
    """The proposal cannot be compiled without changing the user task or scope."""


class MaterialNotApplicable(DesignInputError):
    """A known material is unavailable for the selected bearing component."""


class StudyBound(Interval):
    source: Text


class _ConfigurationExplanation(TaskModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    reason: Text
    research_assumption: Text | None = None


def _configuration_explanation(value):
    if isinstance(value, dict):
        explanation = _ConfigurationExplanation.model_validate(value)
        # Values in explanatory metadata never supply effective route parameters.
        return "\n".join(filter(None, (explanation.reason, explanation.research_assumption)))
    return value


class RouteProposal(TaskModel):
    route_id: Text
    materials: dict[Literal["ball_material_id", "inner_ring_material_id", "outer_ring_material_id",
                            "cage_material_id", "shaft_material_id", "housing_material_id"], Text]
    lubricant_id: Text
    inner_fit_um: Number | None = None
    outer_fit_um: Number | None = None
    room_temperature_c: Number | None = None
    configuration_basis: dict[
        _ROUTE_BASIS_FIELDS, Annotated[Text, BeforeValidator(_configuration_explanation)]
    ] = Field(default_factory=dict)
    omega_llm: dict[GeometryField, Interval]
    rationale: Text


class FeedbackDecline(TaskModel):
    affected_fields: tuple[AdjustmentField, ...] = Field(min_length=1)
    reason: Text


class DesignProposal(TaskModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    solid_temperature_c: Number | None = None
    temperature_rationale: Text | None = None
    envelope_study: dict[Dimension, StudyBound] = Field(default_factory=dict)
    life_metric: Text = "life_current_lp_basic_h"
    routes: tuple[RouteProposal, ...]
    feedback_decline: FeedbackDecline | None = None

    @model_validator(mode="after")
    def routes_or_decline(self):
        if bool(self.routes) == (self.feedback_decline is not None):
            raise ValueError("Supply route proposals or an explicit feedback decline")
        return self


def _origin(source: UserSource) -> str:
    return f"User turn {source.turn}: {source.quote or source.message}"


def brief_identity(brief: RequirementBrief) -> str:
    payload = json.dumps(brief.model_dump(mode="json"), sort_keys=True).encode()
    return "requirement-" + sha256(payload).hexdigest()


def material_catalog() -> dict:
    return {
        f"material:{name}": {"parts": [field for field, record in _MATERIAL_PARTS.items() if record in entries],
                             "reference": ref, "scope": scope, "family": MATERIAL_FAMILIES[name],
                             "nominal_bulk": values.copy()}
        for name, (entries, ref, scope, values) in _SOURCED_MATERIALS.items()
    }


def _material(name: str, field: str, *, user: bool) -> tuple[str, str]:
    record = material_record(name, allow_alias=user)
    if record is None:
        raise DesignInputError(f"Unknown material {name!r}; no permitted sourced nominal record for {field}")
    canonical, mode = record
    entry = _SOURCED_MATERIALS[canonical]
    if _MATERIAL_PARTS[field] not in entry[0]:
        raise MaterialNotApplicable(f"Known material {name!r} is not applicable to {field}")
    return f"material:{canonical}", mode


def _oil_id(label: str, oils: dict) -> str:
    normalized = oil_key(label)
    for key in oils:
        if oil_key(key) == normalized:
            return f"lubricant:{key}"
    raise DesignInputError(f"No supported directory oil for {label!r}")


def _operating_point(brief: RequirementBrief, proposal: DesignProposal) -> LoadCase:
    if set(brief.operating) != {"default"}:
        raise DesignInputError("请在需求阶段确定一组转速和载荷")
    facts = brief.operating["default"].facts
    points, bases = {}, {}
    for name, unit in _OPERATING.items():
        fact = facts.get(name)
        if not fact or fact.value is None or fact.unit != unit or fact.authority not in (
            Authority.USER_FIXED, Authority.USER_APPROXIMATE,
        ):
            raise DesignInputError(f"请在需求阶段确定 {name} 的计算值")
        points[name] = fact.value
        source = _origin(fact.source)
        if fact.source.context_quote:
            source = f"{fact.source.context_quote} → {source}"
        bases[name] = OperatingBasis(authority=fact.authority, source=source)

    explicit = facts.get("requested_reference_temperature_c")
    temp = proposal.solid_temperature_c
    if explicit and explicit.has_number:
        lo, hi = explicit.bounds()
        if explicit.value is not None:
            temp = explicit.value
        if explicit.unit != "degC" or temp is None or (lo is not None and temp < lo) or (hi is not None and temp > hi):
            raise DesignInputError("Solid temperature falls outside user requirements")
        thermal_basis = OperatingBasis(authority=explicit.authority, source=_origin(explicit.source))
    else:
        if temp is None or not proposal.temperature_rationale:
            raise DesignInputError("Provide a prescribed solid reference and explain the research basis")
        thermal_sources = [f"{key} ({_origin(fact.source)})"
                           for key, fact in facts.items() if key.endswith("_temperature_c") and fact.has_number]
        basis = "; ".join(thermal_sources) or REFERENCE_PROFILE
        thermal_basis = OperatingBasis(
            authority=Authority.ASSUMED_EXTERNAL,
            source=f"{proposal.temperature_rationale}; source: {basis}; prescribed solid, thermal balance unverified",
        )
    return LoadCase(**points, case_id="default", basis=thermal_basis, temperature_kind="PRESCRIBED_SOLID",
                    temperature_c=temp, field_basis=bases | {"temperature_c": thermal_basis})


def _envelope(brief: RequirementBrief, proposal: DesignProposal):
    specifications = {}
    for dim in DIMENSIONS:
        size = brief.envelope.get(dim)
        if not size:
            raise DesignInputError(f"{dim} has no user boundary or delegation")
        requested, absolute = size.requested, size.absolute
        delegated = requested and requested.authority == Authority.AGENT_DECIDED
        if requested and not delegated and (
            requested.authority not in (Authority.USER_FIXED, Authority.USER_BOUNDED, Authority.USER_SOFT_BOUND)
            or not requested.has_number
        ):
            raise DesignInputError(f"{dim} is approximate or has unresolved authority")
        if absolute and (not absolute.has_number or absolute.authority != Authority.USER_BOUNDED):
            raise DesignInputError(f"{dim} has an unresolved absolute limit")
        if any(fact and fact.unit != "mm" for fact in (requested, absolute)):
            raise DesignInputError(f"{dim} must use millimetres")
        active_lo, active_hi = requested.bounds() if requested else (None, None)
        abs_lo, abs_hi = absolute.bounds() if absolute else (None, None)
        if ((active_lo is not None and abs_lo is not None and active_lo < abs_lo)
                or (active_hi is not None and abs_hi is not None and active_hi > abs_hi)):
            raise DesignInputError(f"{dim} current user range exceeds its absolute bounds")
        study = proposal.envelope_study.get(dim)
        fallback_lo = C0_BORE_LIMITS_MM[0] if dim == "d_mm" else 0.01
        fallback_hi = C0_BORE_LIMITS_MM[1] - 0.01 if dim == "d_mm" else None
        provided_lo = active_lo if active_lo is not None else abs_lo
        provided_hi = active_hi if active_hi is not None else abs_hi
        lo = provided_lo if provided_lo is not None else (study.lower if delegated and study else fallback_lo)
        hi = provided_hi if provided_hi is not None else (study.upper if study else fallback_hi)
        if hi is None or (delegated and provided_lo is None and provided_hi is None and not study):
            raise DesignInputError(f"{dim} needs a finite sourced research domain")
        if lo <= 0 or hi < lo:
            raise DesignInputError(f"{dim} permitted interval is empty or nonpositive")
        authority = (requested.authority if requested else Authority.USER_BOUNDED)
        sources = [_origin(fact.source) for fact in (requested, absolute) if fact]
        if provided_lo is None or provided_hi is None:
            used_study = study is not None and ((delegated and provided_lo is None) or provided_hi is None)
            sources.append("Finite calculation domain: " +
                           (study.source if used_study else "DATA bore table / positive DATA dimensions"))
        domain = None
        if absolute or delegated:
            domain = Interval(lower=abs_lo if abs_lo is not None else min(lo, fallback_lo),
                              upper=abs_hi if abs_hi is not None else hi)
            if delegated:
                domain = Interval(lower=lo, upper=hi)
        specifications[dim] = VariableSpec(
            lower=lo, upper=hi, authority=authority, absolute_bounds=domain, source="; ".join(sources),
        )
    return specifications


def _internal(brief: RequirementBrief):
    specs = {}
    for key, fact in brief.design_values.items():
        if fact.authority == Authority.AGENT_DECIDED:
            continue
        lo, hi = fact.bounds()
        if not fact.resolved_internal():
            raise DesignInputError(f"{key} needs a resolved fixed value or closed authorized interval")
        unit = "mm" if key.endswith("_mm") else None
        if fact.unit != unit:
            raise DesignInputError(f"Unexpected unit for {key}")
        scale = 1000 if key == "free_clearance_mm" else 1
        name = "free_clearance_um" if key == "free_clearance_mm" else key
        specs[name] = VariableSpec(lower=lo * scale, upper=hi * scale, authority=fact.authority,
                                  source=_origin(fact.source))
    return specs


def _fit_reference(envelope, case):
    # One fit per route. A size range uses its midpoint as the reference only.
    bore_range, od_range = envelope["d_mm"], envelope["D_mm"]
    lo, hi = C0_BORE_LIMITS_MM
    d = (max(lo, bore_range.lower) + min(hi - 0.01, bore_range.upper)) / 2
    outside = (od_range.lower + od_range.upper) / 2
    if not lo <= d < hi:
        raise DesignInputError("Reference bore outside supported DGB size range")
    _, grade, shaft, bore = next(row for row in _SHAFT_FITS if d <= row[0])
    inner_moves = case.inner_speed_rpm != 0
    outer_moves = case.outer_speed_rpm != 0
    outer = next((value for upper, value in _HOUSING_FITS if outside <= upper), None) if outer_moves else 0
    return {"inner_fit_um": shaft + bore if inner_moves else 0, "outer_fit_um": outer,
            "room_temperature_c": 25.0}, {
        "inner_fit_um": f"{_FIT_STUDY}，d={d:g} mm，{grade if inner_moves else '静止'}",
        "outer_fit_um": f"{_FIT_STUDY}，D={outside:g} mm，{'N7' if outer_moves else '静止'}",
        "room_temperature_c": "装配参考温度 25 °C",
    }


def engineering_context(brief: RequirementBrief, task: DesignTaskBrief | None = None) -> dict:
    internal = task.internal_specs if task else _internal(brief)
    clearance = internal.get("free_clearance_um")
    space = build_engineering_space(task) if task else None
    size = brief.envelope.get("d_mm")
    d = size.requested.value if size and size.requested else None
    groups = {}
    effective = None
    if d is not None and 10 <= d < 200:
        cn, c3 = clearance_groups(d)
        groups = {"CN": cn.model_dump(), "C3": c3.model_dump()}
        effective = Interval(lower=cn.lower, upper=c3.upper)
    if space:
        effective = space.bounds["free_clearance_um"]
    elif clearance:
        effective = Interval(lower=clearance.lower, upper=clearance.upper)
    fields = CandidateParameters.model_json_schema()["properties"]
    return {
        "bore_table_mm": C0_BORE_LIMITS_MM,
        "candidate_support": {
            "Z": fields["Z"],
            **{name: {"minimum": lo, "maximum": hi} for name, (lo, hi) in DGB_GROOVE_CURVATURE_BOUNDS.items()},
        },
        "min_groove_wall_per_Dw": MIN_WALL_TO_BALL,
        "ball_selection": {
            "min_Dw_over_D_minus_d": MIN_SEARCH_KW,
            "preferred_Dw_over_D_minus_d": preferred_ball_ratios(d) if d is not None else None,
            "max_filling_angle_deg": MAX_SEARCH_ANGLE_DEG,
        },
        "cage_pocket_edge_allowance_mm": CAGE_POCKET_EDGE_ALLOWANCE_MM,
        "authorized_internal_specs": {name: spec.model_dump(mode="json") for name, spec in internal.items()},
        "free_clearance_um": {"interval": effective.model_dump() if effective else None,
                              "groups_um": groups,
                              "authority": clearance.authority if clearance else "DEFAULT_STUDY_WINDOW",
                              "note": "NSK 8.10 by effective bore. Default CN first, CN through C3 allowed."},
        "active_legal_space": space.model_dump(mode="json") if space else None,
        "reference_configuration": {"basis": _FIT_STUDY, "room_temperature_c": 25.0,
                                    **(_fit_reference(task.envelope_specs, task.operating_cases[0])[0] if task else {})},
    }


def _material_options(names: tuple[str, ...], field: str, *, filter_group: bool):
    allowed = set()
    notes = []
    category_used = False
    for label in names:
        families = MATERIAL_CATEGORIES.get(label_key(label))
        if families is not None:
            category_used = True
            subset = sorted(f"material:{name}" for name in applicable_materials(field.removesuffix("_id"))
                            if MATERIAL_FAMILIES[name] in families)
            if not subset and not filter_group:
                raise MaterialNotApplicable(f"Known category {label!r} is not applicable to {field}")
            allowed.update(subset)
            notes.append(f"{label} -> {', '.join(subset) or 'excluded for this component'} (CATEGORY)")
            continue
        try:
            identifier, kind = _material(label, field, user=True)
        except MaterialNotApplicable:
            if not filter_group:
                raise
            notes.append(f"{label} excluded for {field} (component applicability)")
        else:
            allowed.add(identifier)
            notes.append(f"{label} -> {identifier} ({kind})")
    if not allowed:
        raise DesignInputError(f"No applicable sourced material remains for {field} after filtering: {names}")
    return allowed, category_used, notes


def _route_choices(brief: RequirementBrief, oils: dict):
    mode = brief.design_choices.get("lubrication_mode")
    if mode and mode.authority != Authority.AGENT_DECIDED:
        values = (mode.selection,) if mode.selection is not None else mode.options
        if not any(lubrication_mode(value) == "oil" for value in values):
            raise DesignInputError(f"The current RoBAS profile supports oil lubrication only. "
                                   f"User-requested mode {values!r} is preserved ({_origin(mode.source)})")
    choices = {}
    for field in (*_MATERIAL_PARTS, "lubricant_id"):
        keys = (field.removesuffix("_id"), "materials") if field in _RACES_AND_BALL else (field.removesuffix("_id"),)
        variants = []
        for key in keys:
            fact = brief.design_choices.get(key)
            if not fact or fact.authority == Authority.AGENT_DECIDED:
                continue
            names = (fact.selection,) if fact.selection is not None else fact.options
            if field in _MATERIAL_PARTS:
                allowed, category, notes = _material_options(
                    names, field, filter_group=key == "materials" and fact.authority == Authority.USER_BOUNDED,
                )
                authority = Authority.USER_BOUNDED if category else fact.authority
            else:
                allowed = {_oil_id(name, oils) for name in names}
                notes = ["Directory IDs: " + ", ".join(sorted(allowed))]
                authority = fact.authority
            variants.append((authority, allowed, f"{_origin(fact.source)}; " + "; ".join(notes)))
        if variants:
            allowed = set.intersection(*(values for _, values, _ in variants))
            if not allowed:
                raise DesignInputError(f"User material permissions conflict for {field}")
            authority = (Authority.USER_FIXED if any(item[0] == Authority.USER_FIXED for item in variants)
                         else Authority.USER_BOUNDED)
            source = "; ".join(item[2] for item in variants)
        else:
            authority, allowed = Authority.AGENT_DECIDED, set()
            source = (f"Unspecified; model may use {REFERENCE_PROFILE}" if field in _SUPPORT
                      else "Unspecified or delegated; the agent may select from the applicable directory")
        choices[field] = RouteChoice(authority=authority, source=source, allowed_values=tuple(sorted(allowed)))
    for field in _FIT_CHOICES:
        choices[field] = RouteChoice(authority=Authority.AGENT_DECIDED, source=_FIT_STUDY)
    return choices | _fit_choices(brief)


def _fit_choices(brief: RequirementBrief):
    choices = {}
    for field, key in _FIT_CHOICES.items():
        fact = brief.design_choices.get(key)
        if not fact or fact.authority == Authority.AGENT_DECIDED:
            continue
        if fact.authority != Authority.USER_FIXED or not fact.selection:
            raise DesignInputError(f"Cannot compile user fit for {field}: {_origin(fact.source)}")
        selection = fit_measurement(key, fact.selection)
        if selection is None:
            raise DesignInputError(f"Cannot compile user fit for {field}: expected a fixed value with unit")
        source = _origin(fact.source)
        if fact.source.context_quote:
            source = f"{source}; confirmed proposal: {fact.source.context_quote}"
        choices[field] = RouteChoice(authority=Authority.USER_FIXED, allowed_values=(selection,), source=source)
    return choices


def route_config(task: DesignTaskBrief, proposal: RouteProposal, oils: dict) -> RouteConfig:
    values = {}
    for field in _MATERIAL_PARTS:
        choice = task.route_choices[field]
        selected = proposal.materials.get(field)
        if selected is None and choice.authority == Authority.USER_FIXED:
            selected = choice.allowed_values[0]
        if selected is None and field in _SUPPORT:
            selected = "material:C45-OVAKO"
        if selected is None:
            raise DesignInputError(f"Route lacks {field}")
        values[field] = _material(selected, field, user=False)[0]
    values["lubricant_id"] = _oil_id(proposal.lubricant_id, oils)
    references, _ = _fit_reference(task.envelope_specs, task.operating_cases[0])
    for field, reference in references.items():
        value = getattr(proposal, field)
        choice = task.route_choices[field]
        if value is None:
            value = choice.allowed_values[0] if choice.authority == Authority.USER_FIXED else reference
        if value is None:
            raise DesignInputError(f"{field} requires a sourced proposal outside the fit table")
        values[field] = value
    for field in get_args(_ROUTE_BASIS_FIELDS):
        value = values[field]
        reference = "material:C45-OVAKO" if field in _SUPPORT else references[field]
        if (value != reference and task.route_choices[field].authority != Authority.USER_FIXED
                and field not in proposal.configuration_basis):
            raise DesignInputError(f"Non-reference {field} needs a configuration basis")
    return RouteConfig.model_validate(values)


def _compile_constraints(brief: RequirementBrief, life_metric: str):
    mapping = {
        "life_h": (life_metric, "h", "h", 1, True),
        "power_loss_w": ("power_loss_w", "W", "W", 1, True),
        "peak_contact_stress_mpa": ("peak_contact_stress_mpa", "MPa", "MPa", 1, True),
        "working_clearance_mm": ("working_clearance_m", "mm", "m", 0.001, True),
        "bearing_temperature_limit_c": ("steady_bearing_temperature_c", "degC", "degC", 1, False),
        "min_film_thickness_mm": ("min_film_thickness_mm", "mm", "mm", 1, False),
        "load_capacity_n": ("load_capacity_n", "N", "N", 1, False),
        **{name: (name, "N/m", "N/m", 1, True) for name in get_args(StiffnessMetric)},
        **{name: (name.removesuffix("_mm") + "_m", "mm", "m", 0.001, True)
           for name in get_args(DisplacementLimit)},
    }
    constraints = []
    # The model never decides whether to include a user's hard requirement.
    for index, requirement in enumerate(brief.quantitative_requirements, start=1):
        metric, source_unit, unit, scale, measurable = mapping[requirement.metric]
        if not requirement.limit.has_number or requirement.limit.unit != source_unit:
            raise DesignInputError(f"Hard requirement {index} is missing a valid {source_unit} threshold")
        if requirement.metric == "life_h":
            quote = (requirement.limit.source.quote or requirement.limit.source.message).casefold()
            methods = (("current lp", "current_lp"), ("gz", "gz"), ("tallian", "tallian"), ("stle", "stle"))
            basic = "_basic_" in metric
            if (any(re.search(rf"(?<![a-z0-9]){label}(?![a-z0-9])", quote) and token not in metric
                    for label, token in methods)
                    or ("修正寿命" in quote and basic)
                    or (re.search(r"基本(?:额定)?寿命", quote) and not basic)):
                raise DesignInputError("The proposed fatigue model conflicts with the user's lifetime threshold")
        if requirement.case:
            raise DesignInputError("请在需求阶段确认单工况对应的约束")
        lo, hi = requirement.limit.bounds()
        for label, operator, number in (("lower", ">=", lo), ("upper", "<=", hi)):
            if number is not None:
                constraints.append(ConstraintSpec(
                    constraint_id=f"user-{index}-{label}", metric=metric, unit=unit, operator=operator,
                    threshold=number * scale, verifiable_by_robas=measurable,
                    scope="RESEARCH" if measurable else "ENGINEERING",
                    source=f"{_origin(requirement.limit.source)}; original {requirement.metric} {operator} "
                           f"{number:g} {source_unit}; "
                           + ("RoBAS model correspondence only" if measurable else "unverified requirement"),
                ))
    return constraints


def _performance(brief: RequirementBrief, life_metric: str):
    if life_metric not in LIFE_METRICS:
        raise DesignInputError("Select a single supported lifetime model before comparing routes")
    sources = {}
    for preference in brief.preferences:
        if isinstance(preference, ObjectivePreference):
            goal = preference.objective
            metric = life_metric if goal.metric == "life_h" else goal.metric
            sources.setdefault((metric, goal.direction), []).append(_origin(preference.source))
    if not sources:
        raise DesignInputError("请在需求阶段确认优化指标和方向")
    return PerformanceRequirements(
        user_preferences=tuple(p.text for p in brief.preferences),
        objectives=tuple(ObjectiveTerm(
            metric=metric, direction=direction,
            scope="ENGINEERING" if metric in _GEOMETRY_OBJECTIVES else "RESEARCH",
            preference_source="; ".join(dict.fromkeys(origins)),
        ) for (metric, direction), origins in sources.items()),
        constraints=tuple(_compile_constraints(brief, life_metric)),
    )


def compile_task(brief: RequirementBrief, proposal: DesignProposal, oils: dict) -> DesignTaskBrief:
    case = _operating_point(brief, proposal)
    envelope = _envelope(brief, proposal)
    choices = _route_choices(brief, oils)
    _, sources = _fit_reference(envelope, case)
    for name, source in sources.items():
        if choices[name].authority == Authority.AGENT_DECIDED:
            choices[name] = RouteChoice(authority=Authority.AGENT_DECIDED, source=source)
    task = DesignTaskBrief(
        task_id=brief_identity(brief), envelope_specs=envelope, internal_specs=_internal(brief),
        operating_cases=(case,),
        route_choices=choices,
        performance_requirements=_performance(brief, proposal.life_metric),
    )
    build_engineering_space(task)
    return task
