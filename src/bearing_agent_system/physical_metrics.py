"""Decision-facing observations backed by the existing RoBAS parser."""

from decimal import Decimal, InvalidOperation
from math import isfinite, pi
from typing import Literal

from .design_task import Number, Role, TaskModel
from .dgb_geometry import DerivedDGBGeometry, filling_angle_deg

Use = Literal["GEOMETRY", "MODEL_RESEARCH", "DIAGNOSTIC", "UNVERIFIED"]

SUPPORT_METRICS = {
    "axial_stiffness_n_m": ("stiffness_xx", "N/m"),
    "radial_stiffness_y_n_m": ("stiffness_yy", "N/m"),
    "radial_stiffness_z_n_m": ("stiffness_zz", "N/m"),
    "axial_relative_displacement_abs_m": ("displacement_x", "m"),
    "radial_relative_displacement_y_abs_m": ("displacement_y", "m"),
    "radial_relative_displacement_z_abs_m": ("displacement_z", "m"),
}


class MetricEvidence(TaskModel):
    role: Literal[Role.DERIVED_PARAMETER] = Role.DERIVED_PARAMETER
    value: Number | None
    unit: str
    status: str
    use: Use
    source: str
    aggregation: str
    limitation: str = ""
    line: int | None = None
    contact: str | None = None


def geometry_metrics(geometry: DerivedDGBGeometry) -> dict[str, MetricEvidence]:
    dimensions = {"bore_diameter_mm": geometry.bore_d_mm,
                  "outside_diameter_mm": geometry.outside_d_mm, "width_mm": geometry.bearing_width_mm}
    result = {
        metric: MetricEvidence(value=value, unit="mm", status="VALID", use="GEOMETRY",
                               source=geometry.rule_id, aggregation="effective solver dimension")
        for metric, value in dimensions.items()
    }
    section = (geometry.outside_d_mm - geometry.bore_d_mm) / 2
    cage = geometry.cage
    angle = filling_angle_deg(geometry.ball_diameter_mm, geometry.pitch_diameter_mm, geometry.ball_count)
    for name, value, unit, basis in (
        ("ball_diameter_ratio", geometry.ball_diameter_mm / (2 * section), "1", "Dw / (D - d)"),
        ("filling_angle_deg", angle, "°", "2 (Z - 1) asin(Dw / Dpw) in degrees"),
        ("cage_inner_bridge_mm", cage.inner_diameter_pocket_bridge_mm, "mm", "Bridge at cage inner diameter"),
        ("cage_radial_thickness_mm", (cage.outside_diameter_mm - cage.inside_diameter_mm) / 2, "mm",
         "Half the difference of effective cage diameters"),
    ):
        result[name] = MetricEvidence(value=value, unit=unit, status="VALID", use="GEOMETRY",
                                      source=geometry.rule_id, aggregation=basis,
                                      limitation="Assembly and cage strength remain unverified")
    for ring, thickness in (("inner", geometry.inner_wall_mm), ("outer", geometry.outer_wall_mm)):
        for metric, value, unit in ((f"{ring}_groove_wall_mm", thickness, "mm"),
                                    (f"{ring}_groove_wall_ratio", thickness / section, "1")):
            result[metric] = MetricEvidence(
                value=value, unit=unit, status="VALID", use="GEOMETRY", source=geometry.rule_id,
                aggregation="source-rounded geometry; H = (D - d) / 2 for ratios",
                limitation="Groove wall thickness is geometric only; structural strength is unverified",
            )
    result["envelope_volume_mm3"] = MetricEvidence(
        value=pi / 4 * (geometry.outside_d_mm**2 - geometry.bore_d_mm**2) * geometry.bearing_width_mm,
        unit="mm³", status="VALID", use="GEOMETRY", source=geometry.rule_id,
        aggregation="pi / 4 × (effective outside diameter² − effective bore²) × effective width",
        limitation="Annular envelope including internal spaces within the annulus",
    )
    return result


def _metric(item: dict, *, source: str, unit: str, use: Use, aggregation: str,
            limitation: str = "", line: int | None = None,
            contact: str | None = None) -> MetricEvidence:
    value = item.get("value")
    status = item.get("status", "NOT_REPORTED")
    if status == "VALID":
        if item.get("unit") != unit:
            status = "UNEXPECTED_UNIT"
        elif type(value) not in (int, float) or not isfinite(value):
            status = "INVALID"
    return MetricEvidence(
        value=value if status == "VALID" else None, status=status, unit=unit,
        use=use, source=f"parsed_results.json:{source}", aggregation=aggregation,
        limitation=limitation, line=item.get("line", line), contact=contact,
    )


def _contact_extreme(parsed: dict, field: str, unit: str, use: Use, limitation: str, *,
                     sides: tuple[str, ...] = ("outer", "inner"), mode: str = "MAX",
                     loaded_only: bool = False) -> MetricEvidence:
    rows = parsed["contacts"]
    samples = [(row, side, row[side].get(field, {}))
               for row in rows for side in sides
               if not loaded_only or row[side]["load"]["value"] > 0]
    aggregation = f"{mode} of {'loaded' if loaded_only else 'all printed'} {'/'.join(sides)} contacts"
    location = f"contacts[].{'|'.join(sides)}.{field}"
    if not samples or len(rows) != parsed["rolling_element_count"]:
        return _metric({}, source=location, unit=unit, use=use, aggregation=aggregation,
                       limitation=limitation)
    evidence = [
        _metric(item, source=location, unit=unit, use=use, aggregation=aggregation,
                limitation=limitation, line=row["line"] if field == "stress" else None,
                contact=f"{side}, rolling element {row['rolling_element']}")
        for row, side, item in samples
    ]
    if any(obs.value is None for obs in evidence):
        return _metric({"status": "INCOMPLETE_COVERAGE"}, source=location, unit=unit,
                       use=use, aggregation=aggregation, limitation=limitation)
    if mode == "MIN":
        return min(evidence, key=lambda obs: obs.value)
    if mode == "MAX_ABSOLUTE_RETAIN_SIGN":
        return max(evidence, key=lambda obs: abs(obs.value))
    return max(evidence, key=lambda obs: obs.value)


def _matches_speed(item: dict, rpm: float) -> bool:
    value = item.get("value")
    if item.get("status") != "VALID" or item.get("unit") != "rpm" or type(value) not in (float, int):
        return False
    if value == rpm:
        return True
    # A scientific-notation token preserves the final printed digit. Reject ties and nonzero
    # inputs against printed zero, which has no applicable relative rounding interval.
    raw = item.get("raw", "")
    if not value or not isfinite(value) or not isinstance(raw, str) or "e" not in raw.lower():
        return False
    try:
        printed = Decimal(raw)
        return (float(printed) == value and abs(Decimal(str(rpm)) - printed)
                < Decimal(1).scaleb(printed.as_tuple().exponent) / 2)
    except (InvalidOperation, ValueError):
        return False


def _support_metrics(parsed: dict, outer_rpm: float, inner_rpm: float) -> dict[str, MetricEvidence]:
    rows = parsed.get("stiffness_sweep", ())
    matches = [row for row in rows if _matches_speed(row.get("outer_speed", {}), outer_rpm)
               and _matches_speed(row.get("inner_speed", {}), inner_rpm)]
    row = matches[0] if len(matches) == 1 else {}
    status = "AMBIGUOUS_SPEED" if matches else "NO_SPEED_MATCH" if rows else "NOT_REPORTED"
    limitation = parsed.get("stiffness_sweep_error")
    if limitation:
        status = "INVALID_SWEEP"
    else:
        limitation = "RoBAS quasi-static bearing result; convergence and rotor-system response unverified"
    result = {}
    for name, (field, unit) in SUPPORT_METRICS.items():
        absolute = unit == "m"
        value = _metric(
            row.get(field, {}) if row else {"status": status}, source=f"stiffness_sweep[].{field}",
            unit=unit, use="MODEL_RESEARCH", line=row.get("line"), limitation=limitation,
            aggregation=("absolute relative race displacement component" if absolute else "printed incremental stiffness"),
        )
        if absolute and value.value is not None:
            value = value.model_copy(update={"value": abs(value.value)})
        result[name] = value
    return result


def robas_metrics(parsed: dict, *, outer_speed_rpm: float | None = None,
                  inner_speed_rpm: float | None = None) -> dict[str, MetricEvidence]:
    """Expose decision observations with original parsed rows still available by reference."""
    summary = parsed["summary"]
    convergence = "RoBAS 8.11 quasi-static numerical output; convergence and physical calibration unverified"
    metrics = {
        "power_loss_w": _metric(summary["total_power_loss"], source="summary.total_power_loss",
                                unit="W", use="MODEL_RESEARCH", aggregation="printed bearing total",
                                limitation=convergence),
        "working_clearance_m": _metric(
            summary["internal_clearance"], source="summary.internal_clearance", unit="m",
            use="MODEL_RESEARCH", aggregation="printed signed working clearance",
            limitation="Depends on prescribed solid temperatures and fits. Separate from initial "
                       "DIA PLAY and groove-geometry clearance; service clearance unverified",
        ),
        "churning_loss_fraction": _metric(
            summary["churning_loss_fraction"], source="summary.churning_loss_fraction", unit="1",
            use="DIAGNOSTIC", aggregation="printed bearing fraction",
            limitation="depends on enabled churning mode; zero is not independent verification",
        ),
        "peak_contact_stress_mpa": _contact_extreme(
            parsed, "stress", "MPa", "MODEL_RESEARCH", convergence,
        ),
        "peak_local_film_temperature_c": _contact_extreme(
            parsed, "film_temperature", "degC", "MODEL_RESEARCH",
            "Local contact oil film result under prescribed solid temperatures and the built-in "
            "rolling-contact oil model. Whole-bearing thermal balance is not solved",
            loaded_only=True,
        ),
        "steady_bearing_temperature_c": MetricEvidence(
            value=None, unit="degC", status="NOT_SOLVED", use="UNVERIFIED",
            source="DATA rec 9.1.3", aggregation="none",
            limitation="Prescribed solid temperature is a boundary condition",
        ),
    }
    for side in ("outer", "inner"):
        metrics[f"peak_{side}_contact_stress_mpa"] = _contact_extreme(
            parsed, "stress", "MPa", "MODEL_RESEARCH", convergence, sides=(side,),
        )
        for name, field in (("contact_edge_depth", "outer_contact_edge_depth"),
                            ("contact_edge_chord", "inner_contact_edge_chord")):
            metrics[f"min_{side}_{name}_m"] = _contact_extreme(
                parsed, field, "m", "DIAGNOSTIC",
                "Printed depth or chord; sign and relation to a permissible shoulder margin unverified",
                sides=(side,), loaded_only=True, mode="MIN",
            )
        metrics[f"peak_{side}_spin_roll_ratio"] = _contact_extreme(
            parsed, "spin_roll_ratio", "1", "DIAGNOSTIC", "Signed ratio at reported contact",
            sides=(side,), loaded_only=True, mode="MAX_ABSOLUTE_RETAIN_SIGN",
        )
    ratios = summary["film_ratio_at_heaviest_loaded_element"]["metrics"]
    for part in ("outer_race", "inner_race", "rolling_element"):
        metrics[f"film_ratio_{part}"] = _metric(
            ratios.get(part, {}), source=f"summary.film_ratio_at_heaviest_loaded_element.metrics.{part}",
            unit="1", use="DIAGNOSTIC", aggregation="printed LAMDA at heaviest loaded rolling element",
            limitation="Uses the printed rolling-contact oil model, independent of κ",
        )
    tables = {table["id"]: {row["model"]: row for row in table["rows"]}
              for table in parsed["model_tables"]}
    for model, suffix in (("Original LP", "original_lp"), ("Current LP", "current_lp"),
                          ("GZ", "gz"), ("IH", "ih")):
        use = "MODEL_RESEARCH" if model in ("Current LP", "GZ") else "DIAGNOSTIC"
        for method, table, column in (("basic", "basic_life", "bearing"),
                                      ("tallian", "modified_life", "tallian_bearing"),
                                      ("stle", "modified_life", "stle_bearing")):
            row = tables.get(table, {}).get(model, {})
            observation = row.get("metrics", {}).get(column, {})
            if observation.get("value") == 9.999e99:
                observation = observation | {"status": "LIFE_LIMIT_SPECIAL", "value": None}
            metrics[f"life_{suffix}_{method}_h"] = _metric(
                observation, unit="h", use=use,
                source=f"model_tables.{table}.{model}.{column}", line=row.get("line"),
                aggregation=f"printed bearing life, {model}, {method}",
                limitation="Built-in fatigue model, material and operating applicability unverified",
            )
    if outer_speed_rpm is not None and inner_speed_rpm is not None:
        metrics.update(_support_metrics(parsed, outer_speed_rpm, inner_speed_rpm))
    return metrics
