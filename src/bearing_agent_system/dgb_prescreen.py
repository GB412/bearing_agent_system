"""Deterministic single-row DGB candidate generation. All lengths are millimetres."""

from __future__ import annotations

import csv
import hashlib
import json
import math
import random
from collections import Counter, defaultdict, deque
from dataclasses import asdict
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .dgb_geometry import (
    GEOMETRY_RULE_ID,
    DGBGeometryError,
    _c0_clearance_mm,
    _dotnet_round,
    _pocket_and_width,
    derive_dgb_geometry,
)
from .models import DesignBrief
from .parameter_catalog import UNIT_FACTORS
from .robas_dgb_input import supports_dgb_data_geometry

NAMES = ("Dw_mm", "Z", "Dpw_mm", "fi", "fo")
CONTINUOUS = ("Dw_mm", "Dpw_mm", "fi", "fo")
# Recorded CALC-01 reference and Windows VG32 input, respectively. Both must pass current checks.
REFERENCES = {
    (40, 68, 15): (8.334, 11, 54.0, 0.51, 0.53),
    (50, 110, 27): (15.0, 12, 80.0, 0.52, 0.54),
}
PositiveInt = Annotated[int, Field(strict=True, gt=0)]
FiniteNumber = Annotated[float, Field(strict=True, allow_inf_nan=False)]
Window = tuple[FiniteNumber, FiniteNumber]


class PrescreenConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, frozen=True)
    seed: Annotated[int, Field(strict=True)] = 0
    sampling_budget: PositiveInt = 500_000
    output_pool_max: PositiveInt = 1000
    max_attempts: PositiveInt = 600_000
    curvature_step: Literal[0.01, 0.02] = 0.02
    dw_window_mm: Window | None = None
    dpw_window_mm: Window | None = None
    fi_window: Window | None = None
    fo_window: Window | None = None

    @model_validator(mode="after")
    def increasing_windows(self):
        for window in (self.dw_window_mm, self.dpw_window_mm, self.fi_window, self.fo_window):
            if window is not None and not 0 < window[0] < window[1]:
                raise ValueError("Search windows require positive, increasing endpoints")
        return self


class PrescreenError(ValueError):
    def __init__(self, code: str, detail: str):
        self.code = code
        super().__init__(f"{code}: {detail}")


def _digest(value):
    data = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def _catalog(path):
    if path is None:
        return ()
    with Path(path).open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if "diameter(mm)" not in (reader.fieldnames or ()):
            raise PrescreenError("INVALID_BALL_CATALOG", "Expected BallDB.csv column diameter(mm)")
        sizes = set()
        for row in reader:
            try:
                diameter = float(row["diameter(mm)"])
                if not math.isfinite(diameter) or diameter <= 0:
                    raise ValueError
            except (ValueError, TypeError) as exc:
                raise PrescreenError(
                    "INVALID_BALL_CATALOG", f"Invalid diameter on line {reader.line_num}"
                ) from exc
            sizes.add(diameter)
        return tuple(sorted(sizes))


def _dimensions(brief):
    result = {}
    for name in ("d_mm", "D_mm", "B_mm"):
        fact = getattr(brief.dimensions, name)
        if fact is None or not fact.confirmed or fact.precision != "exact":
            raise PrescreenError("DIMENSION_NOT_CONFIRMED", name)
        if (
            fact.unit not in (None, "mm")
            or type(fact.value) not in (int, float)
            or not math.isfinite(fact.value)
            or fact.value <= 0
        ):
            raise PrescreenError("INVALID_DIMENSION", f"{name} must be a positive finite mm value")
        result[name] = float(fact.value)
    if result["d_mm"] >= result["D_mm"]:
        raise PrescreenError("INVALID_ENVELOPE", "Require d < D")
    return result


def _search_space(brief, config, dimensions):
    d, outside, _ = dimensions.values()
    span = outside - d
    # Exploration heuristic only. Explicit bounds and locks replace these windows.
    windows = {
        "Dw_mm": config.dw_window_mm or (span / 6, span * 5 / 12),
        "Z": (3, 64),
        "Dpw_mm": config.dpw_window_mm or (d, outside),
        "fi": config.fi_window or (0.52, 0.58),
        "fo": config.fo_window or (0.52, 0.58),
    }
    hard = {k: (-math.inf, math.inf) for k in NAMES}
    for k in NAMES:
        slot = getattr(brief.optimization_slots, k)
        if slot.mode == "bounded":
            hard[k] = slot.bounds
        elif slot.mode == "locked":
            v = slot.value
            if k == "Z" and type(v) is not int:
                raise PrescreenError("INVALID_BALL_COUNT", "Locked Z must be an integer")
            digits = {"Dw_mm": 3, "Dpw_mm": 2}.get(k)
            if digits is not None and _dotnet_round(v, digits) != v:
                raise PrescreenError(
                    "LOCKED_VALUE_PRECISION_CONFLICT", f"{k}={v} changes at solver precision"
                )
            hard[k] = (v, v)

    for req in brief.requirements.geometric_bounds:
        field = req.field
        if field.startswith("dimensions.") and field.removeprefix("dimensions.") in dimensions:
            k = field.removeprefix("dimensions.")
        elif (
            field.startswith("optimization_slots.")
            and field.removeprefix("optimization_slots.") in NAMES
        ):
            k = field.removeprefix("optimization_slots.")
        else:
            k = field
        if k not in (*dimensions, *NAMES) or req.operator not in ("<", "<=", "=", ">=", ">"):
            raise PrescreenError("UNSUPPORTED_GEOMETRIC_BOUND", f"{field} {req.operator}")
        units = UNIT_FACTORS["mm"] if k.endswith("_mm") else {"1": 1.0}
        if type(req.value) not in (int, float) or (req.unit is not None and req.unit not in units):
            raise PrescreenError(
                "UNSUPPORTED_GEOMETRIC_BOUND", f"{field}: unsupported value or unit"
            )
        v = req.value * units.get(req.unit, 1.0)
        if not math.isfinite(v):
            raise PrescreenError("UNSUPPORTED_GEOMETRIC_BOUND", f"{field}: nonfinite limit")
        lo, hi = -math.inf, math.inf
        if req.operator in (">=", "="):
            lo = v
        elif req.operator == ">":
            lo = math.nextafter(v, math.inf)
        if req.operator in ("<=", "="):
            hi = v
        elif req.operator == "<":
            hi = math.nextafter(v, -math.inf)
        if k in dimensions:
            if not all(lo <= x <= hi for x in (dimensions[k], _dotnet_round(dimensions[k], 2))):
                raise PrescreenError(
                    "DIMENSION_BOUND_CONFLICT", f"{field} violates {req.operator} {v}"
                )
        else:
            hard[k] = (max(lo, hard[k][0]), min(hi, hard[k][1]))

    for k, (lo, hi) in hard.items():
        # A user-specified endpoint takes precedence over the heuristic at that end.
        a, b = windows[k]
        a = lo if math.isfinite(lo) else a
        b = hi if math.isfinite(hi) else b
        if k != "Z" and a > b and lo <= hi:
            # A one-sided user request may lie wholly beyond the exploration window.
            width = windows[k][1] - windows[k][0]
            if hi == math.inf:
                b = a + width
            elif lo == -math.inf:
                a = b - width
        if k == "Z":
            a, b = max(3, math.ceil(a)), min(64, math.floor(b))
        elif k in ("fi", "fo"):
            a = max(a, math.nextafter(0.5, math.inf))
        else:
            a = max(a, math.nextafter(0.0, math.inf))
        if a > b:
            raise PrescreenError("NO_VALID_Z" if k == "Z" else "EMPTY_INTERVAL", f"{k}: [{a}, {b}]")
        windows[k] = (a, b)
    return windows, hard


def _ticks(lo, hi, scale):
    """Inclusive integer ticks, comparing in original units at both endpoints."""
    first, last = math.floor(lo * scale), math.ceil(hi * scale)
    return first + (first / scale < lo), last - (last / scale > hi)


def _pitch_grid(lo, hi):
    """2 mm lattice; if missed, use one interior source-representable 0.01 mm tick."""
    first, last = _ticks(lo, hi, 100)
    if first > last:
        return (), False
    grid = range(-(-first // 200) * 200, last + 1, 200)
    if grid:
        return grid, False
    return ((first + last) // 2,), True


def _rotated(values, rng):
    if values:
        start = rng.randrange(len(values))
        for i in range(len(values)):
            yield values[(start + i) % len(values)]


def _curvatures(bounds, step, rng):
    lo, hi = bounds
    if lo == hi:
        yield lo
        return
    first, last = _ticks(lo, hi, 100)
    stride = round(100 * step)
    ticks = range(-(-first // stride) * stride, last + 1, stride)
    if not ticks or ticks[0] / 100 != lo:
        yield lo
    for tick in _rotated(ticks, rng):
        yield tick / 100
    if not ticks or ticks[-1] / 100 != hi:
        yield hi


def _checked_effective_parameters(raw, dimensions, hard):
    """Always delegate complete-tuple geometry and source bridge checks to OPT-01."""
    geo = derive_dgb_geometry(dimensions, raw)
    if not supports_dgb_data_geometry(geo):
        raise PrescreenError("DATA_ENTRY_FAILED", "DATA requires Z >= 3 and cage width < B")
    effective = (geo.ball_diameter_mm, geo.ball_count, geo.pitch_diameter_mm, geo.fi, geo.fo)
    for name, value in zip(NAMES, effective, strict=True):
        lo, hi = hard[name]
        if not (lo <= raw[name] <= hi and lo <= value <= hi):
            raise PrescreenError(
                "USER_BOUND_CONFLICT", f"{name} violates its raw or effective bound"
            )
    return effective


def _select(unique, windows, limit, reference, rng):
    """Round-robin across Z strata, then occupied normalized geometry bins."""
    if len(unique) <= limit:
        return list(unique)
    groups = defaultdict(lambda: defaultdict(list))
    for key in unique:
        if key == reference:
            continue
        cell = []
        for k, value in zip(CONTINUOUS, (key[0], key[2], key[3], key[4]), strict=True):
            lo, hi = windows[k]
            cell.append(max(0, min(3, int(4 * (value - lo) / (hi - lo)))) if hi > lo else 0)
        groups[key[1]][tuple(cell)].append(key)
    layers = {}
    for z, bins in groups.items():
        cells = list(bins.values())
        for cell in cells:
            rng.shuffle(cell)
        rng.shuffle(cells)
        layers[z] = deque(cells)
    zs = list(layers)
    rng.shuffle(zs)
    if reference is not None and reference[1] in zs:
        zs.remove(reference[1])
        zs.append(reference[1])
    order = deque(zs)
    selected = [reference] if reference is not None else []
    while len(selected) < limit:
        z = order.popleft()
        cells = layers[z]
        cell = cells.popleft()
        selected.append(cell.pop())
        if cell:
            cells.append(cell)
        if cells:
            order.append(z)
    return selected


def build_dgb_candidate_pool(
    brief: DesignBrief, config: PrescreenConfig, ball_catalog=None, *, full_grid=False
):
    """Return records and audit report. full_grid retains IDs and raw inputs before compression."""
    dimensions = _dimensions(brief)
    windows, hard = _search_space(brief, config, dimensions)
    d, outside, width = (_dotnet_round(v, 2) for v in dimensions.values())
    if not 0 < d < outside or width <= 0:
        raise PrescreenError("INVALID_ROUNDED_GEOMETRY", "Invalid effective outer dimensions")
    clearance = _c0_clearance_mm(d)
    catalog = _catalog(ball_catalog)
    standards = set(catalog)
    eligible_sizes = [v for v in catalog if windows["Dw_mm"][0] <= v <= windows["Dw_mm"][1]]
    rng = random.Random(config.seed)
    reasons = Counter()
    explanations = {}
    unique = {}
    generated = attempts = duplicates = empty = software = geometry = user_failed = 0

    def reject(code, detail, proposal):
        reasons[code] += 1
        if code not in explanations:
            explanations[code] = {"reason": detail, "proposal": proposal}

    def consider(raw):
        nonlocal generated, duplicates, software, geometry, user_failed
        generated += 1
        try:
            key = _checked_effective_parameters(raw, dimensions, hard)
        except DGBGeometryError as exc:
            geometry += 1
            reject(exc.code, str(exc), raw)
            return None
        except PrescreenError as exc:
            if exc.code == "DATA_ENTRY_FAILED":
                software += 1
            else:
                user_failed += 1
            reject(exc.code, str(exc), raw)
            return None
        if key in unique:
            duplicates += 1
        else:
            unique[key] = raw
        return key

    reference = None
    ref_values = REFERENCES.get(tuple(dimensions.values()))
    reference_status = "NO_MATCHING_DIMENSIONS"
    if ref_values:
        raw = dict(zip(NAMES, ref_values, strict=True))
        # Reference may lie outside the heuristic curvature window (historical fi=0.51).
        # All user constraints and explicitly configured diameter windows still apply.
        compatible = all(hard[k][0] <= v <= hard[k][1] for k, v in raw.items())
        for k, specified in (
            ("Dw_mm", config.dw_window_mm),
            ("Dpw_mm", config.dpw_window_mm),
            ("fi", config.fi_window),
            ("fo", config.fo_window),
        ):
            if specified and getattr(brief.optimization_slots, k).mode == "optimize":
                compatible &= windows[k][0] <= raw[k] <= windows[k][1]
        if compatible:
            attempts += 1
            reference = consider(raw)
            reference_status = "INCLUDED" if reference is not None else "REJECTED"
        else:
            reference_status = "OUTSIDE_REQUESTED_BOUNDS"

    dw_lo, dw_hi = windows["Dw_mm"]
    if dw_lo == dw_hi:
        sizes, size_source = [dw_lo], "FIXED"
    elif ball_catalog is not None:
        sizes, size_source = eligible_sizes, "CATALOG"
    else:
        # A dimensions-only caller can still explore. No catalogue match is implied.
        sizes = [dw_lo + (dw_hi - dw_lo) * i / 8 for i in range(8)] + [dw_hi]
        size_source = "NO_CATALOG_EXPLORATION"
    eligible = []
    width_rejected = []
    for dw in sizes:
        _, cage_width = _pocket_and_width(_dotnet_round(dw, 3), width)
        if cage_width >= width:
            width_rejected.append(dw)
        else:
            eligible.append(dw)

    funnel = Counter(pitch_count=0, spacing_rejected=0, midpoint_count=0)
    z_range = range(windows["Z"][0], windows["Z"][1] + 1)
    sines = {z: math.sin(math.pi / z) for z in z_range}

    def proposals(dw):
        ball = _dotnet_round(dw, 3)
        for fi in _curvatures(windows["fi"], config.curvature_step, rng):
            for fo in _curvatures(windows["fo"], config.curvature_step, rng):
                shape = {"Dw_mm": dw, "fi": fi, "fo": fo}
                low = max(d + 2 * fi * ball, d + 0.6 * ball)
                high = min(outside - 2 * fo * ball, outside - 0.6 * ball - clearance)
                a = max(windows["Dpw_mm"][0], math.nextafter(low, math.inf))
                b = min(windows["Dpw_mm"][1], math.nextafter(high, -math.inf))
                if a > b:
                    yield shape, "EMPTY_DPW_INTERVAL"
                    continue
                ticks, supplemental = _pitch_grid(a, b)
                if not ticks:
                    yield shape, "NO_REPRESENTABLE_DPW"
                    continue
                funnel["midpoint_count"] += int(supplemental and a != b)
                for tick in _rotated(ticks, rng):
                    pitch = tick / 100
                    base = {**shape, "Dpw_mm": pitch}
                    counts = [z for z in z_range if pitch * sines[z] > ball]
                    funnel["pitch_count"] += 1
                    funnel["spacing_rejected"] += len(z_range) - len(counts)
                    if not counts:
                        yield base, "NO_VALID_Z"
                    rng.shuffle(counts)
                    for z in counts:
                        raw = {**base, "Z": z}
                        if reference is None or raw != unique[reference]:
                            yield raw, None

    messages = {
        "EMPTY_DPW_INTERVAL": "Conditional pitch interval and requested bounds do not intersect",
        "NO_REPRESENTABLE_DPW": "Pitch interval contains no source-representable 0.01 mm value",
        "NO_VALID_Z": "No requested integer ball count satisfies the pitch spacing",
    }
    # Rotate across diameters so a capped run does not consume its budget on one ball size.
    streams = deque(proposals(dw) for dw in eligible)
    stop = "SPACE_EXHAUSTED"
    while streams:
        if generated >= config.sampling_budget or attempts >= config.max_attempts:
            stop = "SAMPLING_BUDGET" if generated >= config.sampling_budget else "MAX_ATTEMPTS"
            break
        stream = streams.popleft()
        item = next(stream, None)
        if item is None:
            continue
        streams.append(stream)
        attempts += 1
        raw, error = item
        if error:
            empty += 1
            reject(error, messages[error], raw)
        else:
            consider(raw)

    selected = (
        list(unique) if full_grid else _select(unique, windows, config.output_pool_max, reference, rng)
    )
    material = brief.engineering.materials.ball_id
    material_id = material.value if material and material.confirmed else None
    records = []
    for key in selected:
        raw = unique[key]
        # Within one rule version, effective dimensions and the five effective inputs
        # determine the entire derived geometry. This digest is not a DATA hash.
        geometry_key = _digest([GEOMETRY_RULE_ID, d, outside, width, *key])
        if full_grid:
            records.append({"candidate_id": geometry_key, "raw_candidate": raw})
            continue
        geo = derive_dgb_geometry(dimensions, raw)
        records.append(
            {
                "candidate_id": geometry_key,
                "geometry_key": geometry_key,
                "raw_candidate": raw,
                "effective_geometry": asdict(geo),
                "standard_ball_match": raw["Dw_mm"] in standards
                if ball_catalog is not None
                else None,
                "reference": key == reference,
                "ball_material_id": material_id,
                "manufacturing_status": "UNVERIFIED",
            }
        )
    report = {
        "prescreen_rule_id": "dgb-prescreen-grid-v2",
        "geometry_rule_id": GEOMETRY_RULE_ID,
        "seed": config.seed,
        "config": config.model_dump(mode="json"),
        "dimensions_mm": dimensions,
        "slots": brief.optimization_slots.model_dump(mode="json"),
        "geometric_bounds": [
            r.model_dump(mode="json") for r in brief.requirements.geometric_bounds
        ],
        "search_windows": windows,
        "default_dw_window_source": "search_heuristic",
        "diameter_source": size_source,
        "ball_material_id": material_id,
        "material_size_availability": "UNVERIFIED",
        "diameters_in_window_mm": sizes,
        "diameters_after_width_mm": eligible,
        "width_rejected_mm": width_rejected,
        "width_rejection_reason": "DATA requires source-rounded cage width < B",
        "grid": dict(funnel),
        "catalog_size": len(catalog),
        "catalog_sha256_normalized_sizes": _digest(catalog) if ball_catalog else None,
        "reference_status": reference_status,
        "stop_reason": stop,
        "attempts": attempts,
        "generated": generated,
        "conditional_empty": empty,
        "geometry_failed": geometry,
        "software_entry_failed": software,
        "user_bound_failed": user_failed,
        "duplicates": duplicates,
        "unique": len(unique),
        "selected": len(selected),
        "compressed_out": len(unique) - len(selected),
        "unique_z_distribution": dict(sorted(Counter(k[1] for k in unique).items())),
        "selected_z_distribution": dict(sorted(Counter(k[1] for k in selected).items())),
        "primary_rejections": dict(reasons),
        "first_reason_examples": explanations,
        "multi_reason_counts": None,
        "reason_collection": "First failing check per conditional group or complete tuple; width exclusions listed separately",
        "manufacturing_status": "UNVERIFIED",
        "performance_status": "NOT_EVALUATED",
        "deferred_constraints": [r.model_dump(mode="json") for r in brief.requirements.constraints],
        "preferences": [r.model_dump(mode="json") for r in brief.requirements.preferences],
        "pool_sha256": _digest(records),
    }
    return records, report
