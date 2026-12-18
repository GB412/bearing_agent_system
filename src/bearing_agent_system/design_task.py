"""Structured DGB research tasks, independent of chat and any search algorithm."""

from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, StringConstraints, model_validator

from .dgb_geometry import ROBAS_MAX_BALL_COUNT

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Number = Annotated[FiniteFloat, Field(strict=True)]
Positive = Annotated[Number, Field(gt=0)]
Nonnegative = Annotated[Number, Field(ge=0)]
Temperature = Annotated[Number, Field(gt=-273.15, lt=2000)]
GeometryField = Literal["d_mm", "D_mm", "B_mm", "Dw_mm", "Z", "Dpw_mm", "fi", "fo",
                        "free_clearance_um"]
CaseField = Literal["radial_load_n", "axial_load_n", "inner_speed_rpm", "outer_speed_rpm",
                    "temperature_c"]
RouteField = Literal["ball_material_id", "outer_ring_material_id", "inner_ring_material_id",
                     "cage_material_id", "shaft_material_id", "housing_material_id", "lubricant_id",
                     "inner_fit_um", "outer_fit_um", "room_temperature_c"]
AdjustmentField = GeometryField | RouteField
DIMENSIONS = ("d_mm", "D_mm", "B_mm")
CANDIDATE_FIELDS = ("Dw_mm", "Z", "Dpw_mm", "fi", "fo")


class Role(StrEnum):
    OPERATING_CONDITION = "OPERATING_CONDITION"
    ROUTE_CHOICE = "ROUTE_CHOICE"
    OPTIMIZATION_VARIABLE = "OPTIMIZATION_VARIABLE"
    DERIVED_PARAMETER = "DERIVED_PARAMETER"
    REQUIREMENT_ITEM = "REQUIREMENT_ITEM"


class Authority(StrEnum):
    USER_FIXED = "USER_FIXED"
    USER_BOUNDED = "USER_BOUNDED"
    USER_SOFT_BOUND = "USER_SOFT_BOUND"
    USER_APPROXIMATE = "USER_APPROXIMATE"
    AGENT_DECIDED = "AGENT_DECIDED"
    ASSUMED_EXTERNAL = "ASSUMED_EXTERNAL"


class TaskModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Interval(TaskModel):
    lower: Number
    upper: Number

    @model_validator(mode="after")
    def ordered(self):
        if self.lower > self.upper:
            raise ValueError("Interval lower bound exceeds upper bound")
        return self

    def contains(self, value: float) -> bool:
        return self.lower <= value <= self.upper

    def encloses(self, interval: "Interval") -> bool:
        return self.contains(interval.lower) and self.contains(interval.upper)


class VariableSpec(Interval):
    role: Literal[Role.OPTIMIZATION_VARIABLE] = Role.OPTIMIZATION_VARIABLE
    authority: Literal[Authority.USER_FIXED, Authority.USER_BOUNDED, Authority.USER_SOFT_BOUND,
                       Authority.AGENT_DECIDED]
    source: Text
    discrete_values: tuple[Number, ...] | None = None
    absolute_bounds: Interval | None = None

    @model_validator(mode="after")
    def permitted_bounds(self):
        if self.authority == Authority.USER_FIXED and self.lower != self.upper:
            raise ValueError("USER_FIXED requires equal bounds")
        if self.absolute_bounds is not None and not self.absolute_bounds.encloses(self):
            raise ValueError("Active bounds exceed the absolute bounds")
        if self.discrete_values is not None and (
            not self.discrete_values or not all(self.contains(v) for v in self.discrete_values)
        ):
            raise ValueError("Discrete choices must be nonempty and inside the interval")
        return self


class OperatingRange(Interval):
    role: Literal[Role.OPERATING_CONDITION] = Role.OPERATING_CONDITION
    authority: Literal[Authority.USER_BOUNDED] = Authority.USER_BOUNDED
    source: Text


class OperatingBasis(TaskModel):
    role: Literal[Role.OPERATING_CONDITION] = Role.OPERATING_CONDITION
    authority: Literal[Authority.USER_FIXED, Authority.USER_BOUNDED, Authority.USER_APPROXIMATE,
                       Authority.ASSUMED_EXTERNAL]
    source: Text


class LoadCase(TaskModel):
    case_id: Text
    radial_load_n: Nonnegative
    axial_load_n: Nonnegative
    inner_speed_rpm: Number
    outer_speed_rpm: Number
    temperature_c: Temperature
    temperature_kind: Literal["PRESCRIBED_SOLID", "AMBIENT", "OIL_INLET"]
    basis: OperatingBasis
    field_basis: dict[CaseField, OperatingBasis] = Field(default_factory=dict)
    duty_weight: Annotated[Number, Field(ge=0, le=1)] | None = None


class RouteChoice(TaskModel):
    role: Literal[Role.ROUTE_CHOICE] = Role.ROUTE_CHOICE
    authority: Literal[Authority.USER_FIXED, Authority.USER_BOUNDED, Authority.AGENT_DECIDED]
    source: Text
    allowed_values: tuple[Text | Number, ...] = ()

    @model_validator(mode="after")
    def values_required(self):
        if self.authority == Authority.USER_FIXED and len(self.allowed_values) != 1:
            raise ValueError("A fixed route choice requires exactly one value")
        if self.authority == Authority.USER_BOUNDED and not self.allowed_values:
            raise ValueError("A bounded route choice requires allowed values")
        return self


class RouteConfig(TaskModel):
    ball_material_id: Text
    outer_ring_material_id: Text
    inner_ring_material_id: Text
    cage_material_id: Text
    shaft_material_id: Text
    housing_material_id: Text
    lubricant_id: Text
    inner_fit_um: Number
    outer_fit_um: Number
    room_temperature_c: Temperature


class TechnicalRoute(TaskModel):
    route_id: Text
    discrete_config: RouteConfig
    route_status: Literal["ACTIVE", "SUSPENDED", "COMPLETED"] = "ACTIVE"
    source: Text


class CandidateParameters(TaskModel):
    d_mm: Positive
    D_mm: Positive
    B_mm: Positive
    Dw_mm: Positive
    Z: Annotated[int, Field(strict=True, ge=3, le=ROBAS_MAX_BALL_COUNT)]
    Dpw_mm: Positive
    fi: Annotated[Number, Field(gt=0.5)]
    fo: Annotated[Number, Field(gt=0.5)]
    free_clearance_um: Number


class ObjectiveTerm(TaskModel):
    role: Literal[Role.REQUIREMENT_ITEM] = Role.REQUIREMENT_ITEM
    metric: Text
    direction: Literal["MIN", "MAX"]
    case_aggregation: Literal["TARGET_CASE", "WORST_CASE", "TIME_WEIGHTED"]
    target_case_id: Text | None = None
    scope: Literal["ENGINEERING", "RESEARCH"]
    preference_source: Text

    @model_validator(mode="after")
    def target_only_when_required(self):
        if (self.target_case_id is not None) != (self.case_aggregation == "TARGET_CASE"):
            raise ValueError("target_case_id is required only for TARGET_CASE")
        return self


class ConstraintSpec(TaskModel):
    role: Literal[Role.REQUIREMENT_ITEM] = Role.REQUIREMENT_ITEM
    constraint_id: Text
    metric: Text
    unit: Text
    operator: Literal["<=", ">="]
    threshold: Number
    applicable_cases: Literal["ALL_CASES"] | tuple[Text, ...] = "ALL_CASES"
    verifiable_by_robas: bool
    scope: Literal["ENGINEERING", "RESEARCH"]
    source: Text


class PerformanceRequirements(TaskModel):
    user_preferences: tuple[Text, ...] = Field(min_length=1)
    objectives: tuple[ObjectiveTerm, ...] = Field(min_length=1)
    constraints: tuple[ConstraintSpec, ...]


class DesignTaskBrief(TaskModel):
    """Resolved specification for building an engineering optimization problem.

    This handoff requires mathematical objectives and resolved operating cases.
    Omitted internal geometry domains are derived when building the problem.
    """

    task_id: Text
    envelope_specs: dict[Literal["d_mm", "D_mm", "B_mm"], VariableSpec]
    internal_specs: dict[Literal["Dw_mm", "Z", "Dpw_mm", "fi", "fo", "free_clearance_um"],
                         VariableSpec] = Field(default_factory=dict)
    # The endpoint values were exercised in PR-01. This is an explicit study
    # window for a delegated clearance, not a solver or physical limit.
    clearance_study_bounds_um: Interval = Interval(lower=0, upper=5)
    operating_cases: tuple[LoadCase, ...] = Field(min_length=1)
    operating_ranges: dict[CaseField, OperatingRange] = Field(default_factory=dict)
    route_choices: dict[RouteField, RouteChoice]
    performance_requirements: PerformanceRequirements
    clarified_topics: tuple[Text, ...] = ()

    @model_validator(mode="after")
    def task_consistency(self):
        if set(self.envelope_specs) != set(DIMENSIONS):
            raise ValueError("Task requires d_mm, D_mm and B_mm specifications")
        if set(self.route_choices) != set(RouteConfig.model_fields):
            raise ValueError("Task requires explicit permission for each route choice")
        case_ids = {case.case_id for case in self.operating_cases}
        if len(case_ids) != len(self.operating_cases):
            raise ValueError("Case IDs must be unique")
        for case in self.operating_cases:
            for name, interval in self.operating_ranges.items():
                if not interval.contains(getattr(case, name)):
                    raise ValueError(f"Case {case.case_id} lies outside the declared {name} range")
        requirements = self.performance_requirements
        if any(obj.target_case_id is not None and obj.target_case_id not in case_ids
               for obj in requirements.objectives):
            raise ValueError("Objective refers to an unknown case")
        constraint_ids = {constraint.constraint_id for constraint in requirements.constraints}
        if len(constraint_ids) != len(requirements.constraints):
            raise ValueError("Constraint IDs must be unique")
        for constraint in requirements.constraints:
            ids = constraint.applicable_cases
            if ids != "ALL_CASES" and (
                not ids or len(set(ids)) != len(ids) or not set(ids) <= case_ids
            ):
                raise ValueError(f"Invalid case list for {constraint.constraint_id}")
        return self
