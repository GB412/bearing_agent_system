"""Compile a design proposal against the original user requirements."""

import json
import re
from hashlib import sha256
from math import isclose
from typing import Annotated, Literal, get_args

from pydantic import BeforeValidator, ConfigDict, Field, model_validator

from .design_space import build_engineering_space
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
    OperatingRange,
    PerformanceRequirements,
    RouteChoice,
    RouteConfig,
    TaskModel,
    Text,
    VariableSpec,
)
from .dgb_geometry import C0_BORE_LIMITS_MM, CAGE_POCKET_EDGE_ALLOWANCE_MM
from .requirement_agent import _numbers, fit_measurement
from .requirement_models import (
    Dimension,
    DisplacementLimit,
    DisplacementMetric,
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
_REFERENCE_FIT = {"inner_fit_um": 50.0, "outer_fit_um": 10.0, "room_temperature_c": 25.0}
_FIT_CHOICES = {"inner_fit_um": "inner_fit", "outer_fit_um": "outer_fit", "room_temperature_c": "assembly_temperature"}
_ROUTE_BASIS_FIELDS = Literal["inner_fit_um", "outer_fit_um", "room_temperature_c",
                              "shaft_material_id", "housing_material_id", "cage_material_id"]
REFERENCE_PROFILE = "PR-02 common-geometry Windows RoBAS research profile"
LIFE_METRICS = tuple(f"life_{model}_{method}_h" for model in ("current_lp", "gz")
                     for method in ("basic", "tallian", "stle"))
_GEOMETRY_OBJECTIVES = ("bore_diameter_mm", "outside_diameter_mm", "width_mm", "envelope_volume_mm3")
_SUPPORT_OBJECTIVES = (*get_args(StiffnessMetric), *get_args(DisplacementMetric))
RESEARCH_OBJECTIVES = ("power_loss_w", "peak_contact_stress_mpa", "peak_local_film_temperature_c",
                       "working_clearance_m", *LIFE_METRICS, *_SUPPORT_OBJECTIVES)


class DesignInputError(ValueError):
    """The proposal cannot be compiled without changing the user task or scope."""


class MaterialNotApplicable(DesignInputError):
    """A known material is unavailable for the selected bearing component."""


class StudyBound(Interval):
    source: Text


class CaseProposal(TaskModel):
    case_id: Text
    source_case: Text = "default"
    points: dict[Literal["radial_load_n", "axial_load_n", "inner_speed_rpm", "outer_speed_rpm"], Number]
    solid_temperature_c: Number | None = None
    rationale: Text
    duty_weight: Number | None = None
    duty_quote: Text | None = None


class ObjectiveProposal(TaskModel):
    metric: Text
    direction: Literal["MIN", "MAX"]
    aggregation: Literal["TARGET_CASE", "WORST_CASE", "TIME_WEIGHTED"]
    case_id: Text | None = None
    preference_index: int = Field(ge=0)
    reason: Text


class PreferenceTreatment(TaskModel):
    preference_index: int = Field(ge=0)
    kind: Literal["OBJECTIVE", "CONSTRAINT", "QUALITATIVE", "UNQUANTIFIABLE"]
    reason: Text
    constraint_ids: tuple[Text, ...] = ()


class FitInput(TaskModel):
    field: Literal["inner_fit_um", "outer_fit_um", "room_temperature_c"]
    quote: Text
    value: Number | None = None
    reason: Text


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

    cases: tuple[CaseProposal, ...] = Field(default=(), max_length=8)
    objectives: tuple[ObjectiveProposal, ...] = ()
    preference_treatments: tuple[PreferenceTreatment, ...] = ()
    fit_inputs: tuple[FitInput, ...] = ()
    envelope_study: dict[Dimension, StudyBound] = Field(default_factory=dict)
    life_metric: Text = "life_current_lp_basic_h"
    routes: tuple[RouteProposal, ...] = Field(max_length=4)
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


def operating_cases(brief: RequirementBrief, proposal: DesignProposal):
    original = {key: case.facts for key, case in brief.operating.items()}
    common = original.get("default", {})
    labels = {key for key in original if key != "default"} or {"default"}
    if {case.source_case for case in proposal.cases} != labels:
        raise DesignInputError("Representative cases must cover each original operating scenario")
    cases = []
    case_sources = {}
    for draft in proposal.cases:
        facts = common | original.get(draft.source_case, {})
        points = {}
        bases = {}
        for name, unit in _OPERATING.items():
            fact = facts.get(name)
            if not fact or not fact.has_number or fact.unit != unit:
                raise DesignInputError(f"Missing valid user operating condition: {draft.source_case}/{name}")
            lo, hi = fact.bounds()
            if fact.value is not None:
                value = fact.value
                if name in draft.points and not isclose(draft.points[name], value, rel_tol=1e-10, abs_tol=1e-9):
                    raise DesignInputError(f"Proposed case changed the user value of {name}")
            elif name in draft.points:
                value = draft.points[name]
                if (lo is not None and value < lo) or (hi is not None and value > hi):
                    raise DesignInputError(f"Proposed case lies outside user range for {name}")
            else:
                raise DesignInputError(f"Proposed case omits representative value for {name}")
            points[name] = value
            authority = fact.authority
            if authority not in (Authority.USER_FIXED, Authority.USER_BOUNDED, Authority.USER_APPROXIMATE):
                raise DesignInputError(f"{name} requires a user operating basis")
            bases[name] = OperatingBasis(authority=authority, source=_origin(fact.source))
        explicit = facts.get("requested_reference_temperature_c")
        if explicit and explicit.has_number:
            if explicit.unit != "degC":
                raise DesignInputError("Invalid explicit solid reference temperature unit")
            lo, hi = explicit.bounds()
            temp = explicit.value if explicit.value is not None else draft.solid_temperature_c
            if temp is None or (lo is not None and temp < lo) or (hi is not None and temp > hi):
                raise DesignInputError("Representative solid temperature falls outside user requirements")
            thermal_basis = OperatingBasis(authority=explicit.authority, source=_origin(explicit.source))
        else:
            temp = draft.solid_temperature_c
            if temp is None:
                raise DesignInputError("Provide a prescribed solid reference and explain the research basis")
            thermal_sources = [f"{key} ({_origin(fact.source)})"
                               for key, fact in facts.items() if key.endswith("_temperature_c") and fact.has_number]
            basis = "; ".join(thermal_sources) or REFERENCE_PROFILE
            thermal_basis = OperatingBasis(
                authority=Authority.ASSUMED_EXTERNAL,
                source=f"{draft.rationale}; source: {basis}; prescribed uniform solid boundary, thermal balance unverified",
            )
        if draft.duty_weight is not None:
            notes = (brief.operating[draft.source_case].notes if draft.source_case in brief.operating else ())
            quote = draft.duty_quote
            if not quote or len([note for note in notes if quote in note.source.message]) != 1:
                raise DesignInputError("Duty weight does not cite this scenario's original user note")
            # Compare numeric evidence using the same lexical reader as requirement capture.
            if not any(unit is None and (isclose(raw, draft.duty_weight)
                                        or ("%" in quote and isclose(raw / 100, draft.duty_weight)))
                       for raw, unit in _numbers(quote)):
                raise DesignInputError("Duty weight does not match the number in its source")
        cases.append(LoadCase(
            **points, case_id=draft.case_id, basis=thermal_basis, temperature_kind="PRESCRIBED_SOLID",
            temperature_c=temp, field_basis=bases | {"temperature_c": thermal_basis},
            duty_weight=draft.duty_weight,
        ))
        case_sources.setdefault(draft.source_case, []).append(draft.case_id)
    for label in labels:
        selected = [case for case in cases if case.case_id in case_sources[label]]
        for name, fact in (common | original.get(label, {})).items():
            if name in _OPERATING and fact.value is None:
                values = [getattr(case, name) for case in selected]
                lo, hi = fact.bounds()
                if lo is not None and hi is not None and (min(values), max(values)) != (lo, hi):
                    raise DesignInputError(f"Representative cases omit a stated endpoint of {label}/{name}")
    ranges = {
        name: OperatingRange(lower=fact.lower, upper=fact.upper, source=_origin(fact.source))
        for name, fact in common.items()
        if name in _OPERATING and fact.lower is not None and fact.upper is not None
        and fact.authority == Authority.USER_BOUNDED
        and all(name not in original.get(label, {}) for label in labels if label != "default")
    }
    return tuple(cases), ranges, {label: tuple(ids) for label, ids in case_sources.items()}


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


def engineering_context(brief: RequirementBrief, task: DesignTaskBrief | None = None) -> dict:
    internal = task.internal_specs if task else _internal(brief)
    clearance = internal.get("free_clearance_um")
    study = (task.clearance_study_bounds_um if task else DesignTaskBrief.model_fields["clearance_study_bounds_um"].default)
    effective = (Interval(lower=clearance.lower, upper=clearance.upper) if clearance else study)
    fields = CandidateParameters.model_json_schema()["properties"]
    return {
        "bore_table_mm": C0_BORE_LIMITS_MM,
        "candidate_support": {name: fields[name] for name in ("Z", "fi", "fo")},
        "cage_pocket_edge_allowance_mm": CAGE_POCKET_EDGE_ALLOWANCE_MM,
        "authorized_internal_specs": {name: spec.model_dump(mode="json") for name, spec in internal.items()},
        "free_clearance_um": {"interval": effective.model_dump(),
                              "authority": clearance.authority if clearance else "DEFAULT_STUDY_WINDOW",
                              "note": "The default is a task study window, not a general engineering limit."},
        "active_legal_space": build_engineering_space(task).model_dump(mode="json") if task else None,
        "geometry_objectives": _GEOMETRY_OBJECTIVES,
        "research_objectives": RESEARCH_OBJECTIVES,
        "reference_configuration": _REFERENCE_FIT.copy(),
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
    for field in _REFERENCE_FIT:
        choices[field] = RouteChoice(authority=Authority.AGENT_DECIDED, source=REFERENCE_PROFILE)
    return choices


def _fit_choices(brief: RequirementBrief, proposal: DesignProposal):
    by_field = {item.field: item for item in proposal.fit_inputs}
    if len(by_field) != len(proposal.fit_inputs):
        raise DesignInputError("Duplicate user fit inputs")
    choices = {}
    for field, key in _FIT_CHOICES.items():
        fact = brief.design_choices.get(key)
        parsed = by_field.get(field)
        if not fact or fact.authority == Authority.AGENT_DECIDED:
            if parsed:
                raise DesignInputError(f"Cannot compile asserted user fit for {field}: {parsed.reason}")
            continue
        original = fact.source.quote or fact.source.message
        if (fact.authority != Authority.USER_FIXED or not fact.selection or original not in fact.source.message):
            raise DesignInputError(f"Cannot compile user fit for {field}: {_origin(fact.source)}")
        evidence = original if _numbers(original) else fact.source.context_quote or original
        value = fit_measurement(key, evidence)
        selection = fit_measurement(key, fact.selection)
        if value is None or selection is None or not isclose(selection, value, rel_tol=1e-10, abs_tol=1e-9):
            raise DesignInputError(f"Cannot compile user fit for {field}: expected a fixed value supported by the source")
        if parsed and (parsed.quote not in evidence or parsed.value is None
                       or not isclose(parsed.value, value, rel_tol=1e-10, abs_tol=1e-9)):
            raise DesignInputError(f"Cannot compile user fit for {field}: proposed evidence, value or unit conflicts")
        source = _origin(fact.source)
        if evidence != original:
            source += f"; confirmed proposal: {evidence}"
        choices[field] = RouteChoice(authority=Authority.USER_FIXED, allowed_values=(value,), source=source)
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
    for field, reference in _REFERENCE_FIT.items():
        value = getattr(proposal, field)
        choice = task.route_choices[field]
        if value is None:
            value = choice.allowed_values[0] if choice.authority == Authority.USER_FIXED else reference
        values[field] = value
    for field in get_args(_ROUTE_BASIS_FIELDS):
        value = values[field]
        reference = "material:C45-OVAKO" if field in _SUPPORT else _REFERENCE_FIT[field]
        if (value != reference and task.route_choices[field].authority != Authority.USER_FIXED
                and field not in proposal.configuration_basis):
            raise DesignInputError(f"Non-reference {field} needs a configuration basis")
    return RouteConfig.model_validate(values)


_LEGACY_GOAL_TERMS = {
    "功耗": "power_loss_w", "体积": "envelope_volume_mm3", "外体积": "envelope_volume_mm3",
    "包络体积": "envelope_volume_mm3", "环形包络体积": "envelope_volume_mm3",
    "内径": "bore_diameter_mm", "外径": "outside_diameter_mm", "宽度": "width_mm",
    "寿命": "life_h", "基本寿命": "life_h", "接触应力": "peak_contact_stress_mpa",
    "峰值接触应力": "peak_contact_stress_mpa",
}
_GOAL_TERMS = "|".join(sorted(_LEGACY_GOAL_TERMS, key=len, reverse=True))
_LEGACY_GOAL = re.compile(
    rf"(?:(最小化|降低|缩小|最大化|提高|延长)({_GOAL_TERMS})|"
    rf"({_GOAL_TERMS})(?:尽量)?(越低越好|越小越好|最低|最小|紧凑|越高越好|越大越好|越长越好|最高|最长))"
)
_NEGATED_GOAL = re.compile(rf"(?:不追求|不要求|不考虑|无需优化)\s*(?:{_GOAL_TERMS}|紧凑)")


def _preference_goal(preference):
    if isinstance(preference, ObjectivePreference):
        return (preference.objective.metric, preference.objective.direction), False
    # Older briefs have only original text. Interpret a small set of unambiguous metric/direction forms.
    quote = preference.source.quote or preference.source.message
    if _NEGATED_GOAL.match(quote.strip()) or _NEGATED_GOAL.match(preference.text.strip()):
        return None, True
    text = preference.text.strip().strip("。.!！")
    if text not in quote:
        text = quote.strip().strip("。.!！")
    recognized = _LEGACY_GOAL.fullmatch(text)
    literal = None
    if recognized:
        verb, prefix_term, suffix_term, comparison = recognized.groups()
        direction = "MAX" if (verb or comparison) in {
            "最大化", "提高", "延长", "越高越好", "越大越好", "越长越好", "最高", "最长",
        } else "MIN"
        literal = (_LEGACY_GOAL_TERMS[prefix_term or suffix_term], direction)
    return literal, False


def _performance(brief: RequirementBrief, proposal: DesignProposal, cases, case_sources, envelope_specs):
    objectives: dict[tuple, ObjectiveTerm] = {}
    goals = [_preference_goal(item) for item in brief.preferences]
    structured = any(isinstance(p, ObjectivePreference) for p in brief.preferences)
    threshold_quotes = {(requirement.metric, requirement.limit.source.turn, requirement.limit.source.quote)
                        for requirement in brief.quantitative_requirements if requirement.limit.source.quote}
    if proposal.life_metric not in LIFE_METRICS:
        raise DesignInputError("Select a single supported lifetime model before comparing routes")
    for candidate in proposal.objectives:
        metric = proposal.life_metric if candidate.metric == "life_h" else candidate.metric
        if metric in LIFE_METRICS and metric != proposal.life_metric:
            raise DesignInputError("Lifetime objectives and constraints must use the declared lifetime model")
        if metric not in (*_GEOMETRY_OBJECTIVES, *RESEARCH_OBJECTIVES):
            raise DesignInputError(f"Unsupported objective: {metric}")
        if candidate.preference_index >= len(brief.preferences):
            raise DesignInputError("Objective does not cite an original preference")
        expected, negated = goals[candidate.preference_index]
        intent = ("life_h" if metric in LIFE_METRICS else metric, candidate.direction)
        if metric in _SUPPORT_OBJECTIVES and not isinstance(brief.preferences[candidate.preference_index],
                                                            ObjectivePreference):
            raise DesignInputError(f"Objective {metric} requires an explicit user objective")
        if negated or (expected is not None and intent != expected):
            raise DesignInputError(f"Objective {metric} {candidate.direction} conflicts with user preference "
                                   f"{candidate.preference_index}: {brief.preferences[candidate.preference_index].text}")
        preference = brief.preferences[candidate.preference_index]
        if (isinstance(preference, ObjectivePreference)
                and (intent[0], preference.source.turn, preference.source.quote) in threshold_quotes):
            raise DesignInputError("An objective must cite a statement of optimization intent, separate from the threshold")
        if structured and expected is None:
            raise DesignInputError(f"Qualitative preference {candidate.preference_index} cannot add objective {metric}")
        lifetime_preference = re.fullmatch(
            r"(?:同时)?(?:兼顾|追求|希望)(?:(?:更?长)(?:的)?寿命|寿命更?长)", preference.text,
        )
        if metric in LIFE_METRICS and expected is None and not (lifetime_preference and candidate.direction == "MAX"):
            raise DesignInputError("A lifetime objective requires a separate affirmative lifetime preference")
        if candidate.aggregation == "TIME_WEIGHTED" and (
            metric != "power_loss_w" or any(case.duty_weight is None for case in cases)
            or not isclose(sum(case.duty_weight for case in cases), 1.0, abs_tol=1e-9)
        ):
            raise DesignInputError("Time-weighted power requires complete verified user weights")
        objective = ObjectiveTerm(
            metric=metric, direction=candidate.direction, target_case_id=candidate.case_id,
            case_aggregation=candidate.aggregation, scope="RESEARCH" if metric in RESEARCH_OBJECTIVES else "ENGINEERING",
            preference_source=f"{_origin(preference.source)}; {candidate.reason}",
        )
        key = (metric, candidate.direction, candidate.aggregation, candidate.case_id)
        if key in objectives:
            objective = objective.model_copy(update={
                "preference_source": f"{objectives[key].preference_source}; {objective.preference_source}",
            })
        objectives[key] = objective
    mapping = {
        "life_h": (proposal.life_metric, "h", "h", 1, True),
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
        applicable = "ALL_CASES" if requirement.case is None else case_sources.get(requirement.case)
        if not applicable:
            raise DesignInputError(f"Hard requirement {index} names an unresolved operating case")
        lo, hi = requirement.limit.bounds()
        for label, operator, number in (("lower", ">=", lo), ("upper", "<=", hi)):
            if number is not None:
                constraints.append(ConstraintSpec(
                    constraint_id=f"user-{index}-{label}", metric=metric, unit=unit, operator=operator,
                    threshold=number * scale, applicable_cases=applicable, verifiable_by_robas=measurable,
                    scope="RESEARCH" if measurable else "ENGINEERING",
                    source=f"{_origin(requirement.limit.source)}; original {requirement.metric} {operator} "
                           f"{number:g} {source_unit}; "
                           + ("RoBAS model correspondence only" if measurable else "unverified requirement"),
                ))
    compiled_intents = {("life_h" if item.metric in LIFE_METRICS else item.metric, item.direction)
                        for item in objectives.values() if len(cases) == 1 or item.case_aggregation == "WORST_CASE"}
    compiled = {entry.preference_index for entry in proposal.objectives} | {
        index for index, (goal, _) in enumerate(goals) if goal in compiled_intents
    }
    covered = compiled.copy()
    valid_ids = {constraint.constraint_id for constraint in constraints}
    for treatment in proposal.preference_treatments:
        if treatment.preference_index >= len(brief.preferences):
            raise DesignInputError("Preference treatment does not cite an original preference")
        if treatment.kind == "CONSTRAINT":
            if not treatment.constraint_ids or not set(treatment.constraint_ids) <= valid_ids:
                raise DesignInputError("Preference treatment must cite compiled constraint IDs")
        elif treatment.constraint_ids:
            raise DesignInputError("Only a constraint treatment may cite constraint IDs")
        if treatment.kind == "OBJECTIVE" and treatment.preference_index not in compiled:
            raise DesignInputError("Objective treatment must cite a preference with a compiled objective")
        covered.add(treatment.preference_index)
    missing = set(range(len(brief.preferences))) - covered
    if missing:
        raise DesignInputError(f"Uncovered user optimization preferences: {sorted(missing)}")
    geometry_variables = {"bore_diameter_mm": ("d_mm",), "outside_diameter_mm": ("D_mm",),
                          "width_mm": ("B_mm",), "envelope_volume_mm3": DIMENSIONS}
    for index, (goal, _) in enumerate(goals):
        if goal is None or index in compiled:
            continue
        dimensions = geometry_variables.get(goal[0], ())
        if dimensions and all(envelope_specs[key].lower == envelope_specs[key].upper
                              or len(envelope_specs[key].discrete_values or ()) == 1 for key in dimensions):
            continue
        raise DesignInputError(f"User preference {index} requires the objective {goal[0]} {goal[1]}")
    return PerformanceRequirements(user_preferences=tuple(p.text for p in brief.preferences),
                                   objectives=tuple(objectives.values()), constraints=tuple(constraints))


def compile_task(brief: RequirementBrief, proposal: DesignProposal, oils: dict) -> DesignTaskBrief:
    cases, ranges, case_sources = operating_cases(brief, proposal)
    envelope = _envelope(brief, proposal)
    task = DesignTaskBrief(
        task_id=brief_identity(brief), envelope_specs=envelope, internal_specs=_internal(brief),
        operating_cases=cases, operating_ranges=ranges,
        route_choices=_route_choices(brief, oils) | _fit_choices(brief, proposal),
        performance_requirements=_performance(brief, proposal, cases, case_sources, envelope),
    )
    build_engineering_space(task)
    return task
