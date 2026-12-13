"""Reference viscosity for the DGB inner-rotating, outer-fixed research profile."""

from collections.abc import Mapping
from math import isfinite
from typing import Literal

from .robas_dgb_input import catalog_kinematic_viscosity_m2_s

DiameterBasis = Literal["PITCH", "MEAN"]


def viscosity_ratio(
    *, inner_speed_rpm: float, outer_speed_rpm: float, work_temperature_c: float,
    pitch_diameter_mm: float, bore_mm: float, outside_mm: float,
    diameter_basis: DiameterBasis = "PITCH", viscosity_mm2_s_at_temperature: float | None = None,
    oil_record: Mapping[str, str] | None = None,
) -> dict:
    """Return κ plus method and both viscosities in mm²/s, or an explicit reason.

    NSK's ISO 281 reference equations use pitch diameter. The mean diameter
    option is an explicit handbook approximation. Catalog interpolation
    uses the existing C# equation only within the two recorded temperatures.
    """
    if diameter_basis == "PITCH":
        diameter = pitch_diameter_mm
    elif diameter_basis == "MEAN":
        if not (0 < bore_mm < outside_mm):
            raise ValueError("Mean diameter requires a positive bore smaller than the OD")
        diameter = (bore_mm + outside_mm) / 2
    else:
        raise ValueError("Unsupported diameter basis")
    if not isfinite(diameter) or diameter <= 0:
        raise ValueError("Reference diameter must be finite and positive")
    if not all(isfinite(v) for v in (inner_speed_rpm, outer_speed_rpm, work_temperature_c)):
        raise ValueError("Speed and working temperature must be finite")
    if work_temperature_c <= -273.15:
        raise ValueError("Working temperature must be above absolute zero")
    result = {"kappa": None, "reference_mm2_s": None, "working_mm2_s": None,
              "diameter_basis": diameter_basis, "diameter_mm": diameter,
              "speed_rpm": abs(inner_speed_rpm), "work_temperature_c": work_temperature_c,
              "reference_method": "ISO 281:2007 / NSK reference viscosity"}
    if not inner_speed_rpm or outer_speed_rpm:
        return result | {"status": "NOT_APPLICABLE", "reason": "requires moving inner and fixed outer"}
    speed = abs(inner_speed_rpm)
    if speed < 1000:
        reference = 45000 * speed ** -0.83 * diameter ** -0.5
    else:
        reference = 4500 * speed ** -0.5 * diameter ** -0.5
    result["reference_mm2_s"] = reference
    if viscosity_mm2_s_at_temperature is not None:
        working = viscosity_mm2_s_at_temperature
        method = "SUPPLIED_AT_WORKING_TEMPERATURE"
    elif oil_record is not None:
        t1, t2 = (float(oil_record[f"t{i}(degC)"]) for i in (1, 2))
        v1, v2 = (float(oil_record[f"v{i}(m^2/s)"]) for i in (1, 2))
        if not all(isfinite(v) for v in (t1, t2, v1, v2)) or t1 == t2 or min(t1, t2) <= -273:
            raise ValueError("Invalid catalog temperatures or viscosities")
        if min(v1, v2) <= 0:
            raise ValueError("Catalog viscosity must be positive")
        if not min(t1, t2) <= work_temperature_c <= max(t1, t2):
            return result | {"status": "UNVERIFIED", "reason": "outside catalog temperature interval"}
        try:
            working = catalog_kinematic_viscosity_m2_s(oil_record, work_temperature_c) * 1e6
        except (ValueError, OverflowError) as exc:
            raise ValueError("Catalog values outside the existing interpolation formula") from exc
        method = "ROBAS_CSHARP_TWO_POINT_INTERPOLATION"
        result["oil_catalog_record"] = oil_record.get("oilName")
        result["oil_temperature_interval_c"] = sorted((t1, t2))
    else:
        return result | {"status": "UNVERIFIED", "reason": "missing working viscosity"}
    ratio = working / reference
    if not all(isfinite(v) and v > 0 for v in (working, ratio)):
        raise ValueError("Working viscosity and κ must be finite and positive")
    return result | {"status": "VALID", "working_method": method,
                     "working_mm2_s": working, "kappa": ratio}
