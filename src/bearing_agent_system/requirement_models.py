"""User-layer DGB requirements, before a calculation problem is constructed."""

from typing import Any, Literal

from pydantic import Field, field_validator, model_validator

from .design_task import Authority, Interval, Number, TaskModel, Text

Dimension = Literal["d_mm", "D_mm", "B_mm"]
OperatingField = Literal[
    "inner_speed_rpm", "outer_speed_rpm", "radial_load_n", "axial_load_n",
    "ambient_temperature_c", "oil_inlet_temperature_c", "bearing_temperature_c",
    "requested_reference_temperature_c", "unspecified_temperature_c",
]
InternalField = Literal["Dw_mm", "Z", "Dpw_mm", "fi", "fo", "free_clearance_mm"]
ChoiceField = Literal[
    "inner_ring_material", "outer_ring_material", "ball_material", "cage_material",
    "shaft_material", "housing_material", "materials", "lubrication_mode", "lubricant",
    "internal_geometry", "reference_temperature", "inner_fit", "outer_fit", "assembly_temperature",
]
StiffnessMetric = Literal["axial_stiffness_n_m", "radial_stiffness_y_n_m", "radial_stiffness_z_n_m"]
DisplacementMetric = Literal["axial_relative_displacement_abs_m", "radial_relative_displacement_y_abs_m",
                             "radial_relative_displacement_z_abs_m"]
DisplacementLimit = Literal["axial_relative_displacement_abs_mm", "radial_relative_displacement_y_abs_mm",
                            "radial_relative_displacement_z_abs_mm"]
RequirementMetric = Literal[
    "life_h", "power_loss_w", "peak_contact_stress_mpa", "bearing_temperature_limit_c",
    "min_film_thickness_mm", "working_clearance_mm", "load_capacity_n",
    StiffnessMetric, DisplacementLimit,
]


class UserSource(TaskModel):
    turn: int
    message: Text
    quote: Text | None = None
    context_quote: Text | None = None


class Statement(TaskModel):
    text: Text
    source: UserSource


class ObjectiveIntent(TaskModel):
    """A recognized user optimization preference, before model or case aggregation selection."""

    metric: Literal["power_loss_w", "envelope_volume_mm3", "bore_diameter_mm", "outside_diameter_mm",
                    "width_mm", "life_h", "peak_contact_stress_mpa", "peak_local_film_temperature_c",
                    "working_clearance_m", StiffnessMetric, DisplacementMetric]
    direction: Literal["MIN", "MAX"]


class ObjectivePreference(Statement):
    objective: ObjectiveIntent


class Quantity(TaskModel):
    value: Number | None = None
    lower: Number | None = None
    upper: Number | None = None

    @model_validator(mode="after")
    def ordered(self):
        if self.value is not None and (self.lower is not None or self.upper is not None):
            raise ValueError("A point and a range are separate requirements")
        if self.lower is not None and self.upper is not None and self.lower > self.upper:
            raise ValueError("Lower bound exceeds upper bound")
        return self

    def bounds(self) -> tuple[float | None, float | None]:
        return (self.value, self.value) if self.value is not None else (self.lower, self.upper)

    @property
    def has_number(self) -> bool:
        return self.value is not None or self.lower is not None or self.upper is not None


class NumericFact(Quantity):
    authority: Authority | None
    unit: str | None
    reported_unit: str | None
    source: UserSource

    def resolved_internal(self) -> bool:
        return self.authority == Authority.AGENT_DECIDED or None not in self.bounds()


class SizeRequirement(TaskModel):
    requested: NumericFact | None = None
    absolute: NumericFact | None = None


class OperatingConditions(TaskModel):
    facts: dict[OperatingField, NumericFact] = Field(default_factory=dict)
    notes: tuple[Statement, ...] = ()


class RoutePreference(TaskModel):
    authority: Literal[Authority.USER_FIXED, Authority.USER_BOUNDED, Authority.AGENT_DECIDED]
    selection: Text | None = None
    options: tuple[Text, ...] = ()
    source: UserSource


class QuantitativeRequirement(TaskModel):
    metric: RequirementMetric
    case: Text | None = None
    limit: NumericFact


class RequirementBrief(TaskModel):
    """A revision of requested facts and permissions, independent of solver readiness."""

    schema_version: Literal["RequirementBrief/v1"] = "RequirementBrief/v1"
    revision: int = 0
    application: Statement | None = None
    envelope: dict[Dimension, SizeRequirement] = Field(default_factory=dict)
    operating: dict[str, OperatingConditions] = Field(default_factory=dict)
    design_values: dict[InternalField, NumericFact] = Field(default_factory=dict)
    design_choices: dict[ChoiceField, RoutePreference] = Field(default_factory=dict)
    quantitative_requirements: tuple[QuantitativeRequirement, ...] = ()
    preferences: tuple[ObjectivePreference | Statement, ...] = ()

    def pending_design_bounds(self) -> tuple[Dimension, ...]:
        """Envelope dimensions explicitly left for Design Agent to bound."""
        return tuple(key for key, size in self.envelope.items()
                     if size.requested and size.requested.authority == Authority.AGENT_DECIDED)


class EditRef(TaskModel):
    field: Text
    case: Text | None = None
    scope: Literal["active", "absolute"] = "active"


class RequirementQuestion(TaskModel):
    text: Text
    target: EditRef | None = None
    unit: Text | None = None
    permission_range: Interval | None = None


class ProposedEdit(Quantity):
    """Untrusted, current-turn JSON update proposed by the model."""

    field: Text
    quote: Text
    context_quote: Text | None = None
    implicit_zero: bool = False
    operation: Literal["set", "replace", "remove", "exclude"] = "set"
    case: Text | None = None
    scope: Literal["active", "absolute"] = "active"
    authority: Authority | None = None
    authorization: Literal["explicit", "ambiguous"] | None = None
    unit: Text | None = None
    text: Text | None = None
    target: Text | None = None
    options: tuple[Text, ...] = ()
    objective: ObjectiveIntent | None = None


class Clarification(TaskModel):
    question: Text
    quote: Text
    targets: tuple[EditRef, ...] = ()
    unit: Text | None = None


class TurnDraft(TaskModel):
    edits: tuple[dict[str, Any], ...] = ()
    questions: tuple[RequirementQuestion, ...] = Field(default=(), max_length=2)
    resolve_conflicts: tuple[Dimension, ...] = ()
    clarification: Clarification | None = None
    clarification_resolved: bool = False
    clarification_withdrawn: bool = False
    resolution_quote: Text | None = None
    reply: str = ""

    @field_validator("questions", mode="before")
    @classmethod
    def question_text(cls, value):
        if not isinstance(value, list):
            return value
        questions = []
        for item in value:
            if isinstance(item, str):
                item = {"text": item}
            elif isinstance(item, dict):
                item = {"text": item.get("text") or item.get("question"),
                        "target": item.get("target"), "unit": item.get("unit")}
            questions.append(item)
        return questions


class RejectedEdit(TaskModel):
    field: str
    reason: str


class RequirementTurn(TaskModel):
    brief: RequirementBrief
    ready_for_design: bool
    blockers: tuple[str, ...]
    pending_design_bounds: tuple[Dimension, ...] = ()
    questions: tuple[str, ...] = ()
    reply: str
    changed: tuple[str, ...] = ()
    rejected: tuple[RejectedEdit, ...] = ()
    usage: dict[str, int] = Field(default_factory=dict)
    error_type: str | None = None
    external_resolution: Literal["ACCEPTED", "DECLINED", "ANSWERED", "PENDING"] | None = None
