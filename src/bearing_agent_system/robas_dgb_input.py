"""Build a single-row DGB RoBAS quasi-static DATA.txt from DesignBrief/v2.

Compatibility-first: preserve original model defaults, overwrite only user facts,
five candidate variables, original material CSV properties and source-backed DGB
geometry. This module does not evaluate engineering fitness or run RoBAS_v2.exe.

Source layout: RoBAS/Core/BallBearing/BallBearingAnalysis.cs;
geometry: RoBAS DGBGeometry/SingleRowDeepGroove*Race/StraightPocketCage.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import math
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from .dgb_geometry import DerivedDGBGeometry, DGBGeometryError, derive_dgb_geometry
from .models import DesignBrief

# Original d=40/D=68/B=15 DATA template.
ORIGINAL_DGB_SHA256 = "b6610d150b0b8b05f0d024fe0c6fb90c1d4b270d5ef20f95398d48a6aa165a0f"

# Field order is the physical DATA contract, not alphabetical order.
# Repeated 'rec 7.2.x' lines have different fields and unique row indices.
_LAYOUT_TEXT = """
rec 1|Mode kDCR kDOF klcOpt kFnOpt kPrtOpt kPrtFreq kPltFreq kAGraf kLifeFreq kTherm maxStps nStps intMet
rec 2.1|stpInit stpMin stpMax fTime Tol qFac
rec 2.2|kFD11 kFD21 kFD31 kFD12 kFD22 kFD32 kMD11 kMD21 kMD31 kMD12 kMD22 kMD32
rec 2.3|finName pltNames1 pltNames2 pltNames3 pltNames4 pltNames5 pltNames6 pltNames7 pltNames8 pltNames9
rec 3.1|runId
rec 3.2|kUnit kBrg nRe nCseg kRaceFlex kReGeoImp kRaceGeoImp1 kRaceGeoImp2 kFlngInd11 kFlngInd12 kFlngInd21 kFlngInd22
rec 3.3|kStaticConstraint1 kStaticConstraint2 kStaticConstraint3 kStaticConstraint4 kStaticConstraint5 kAngVel kStif kChrn kReMat kRaceMat1 kRaceMat2 kHsngMat kShftMat kLifeCons
rec 3.4|kRotLoad kRotFrame kReIP kRaceIP1 kRaceIP2 kNumPltElem kPltElemInd1 kPltElemInd2 kPltElemInd3 kPltElemInd4 kPltElemInd5 kPltElemInd6
rec 3.5|kCoolant kBaseTemp kHTC kGeoMod kMatPropMod
rec 4|brgBore brgOD shftID hsngOD raceWidth1 raceWidth2
rec 5A|bReDia pitchDia freeConAngDeg freeIntCls raceCurFac1 raceCurFac2 shoulderDia1 shoulderDia2 shimThickness1 shimThickness2 rmsAspHt1 rmsAspHt2
rec 7.0|kPoctype kCagePocImp kCageGsImp kRaceGsImp kPocHydro kGsHydro kCageMat kCageIP nGL iCageGuide1 iCageGuide2 iCageGuide3 iCageGuide4
rec 7.1|cageDia1 cageDia2 cageWidth cageCls1 cageCls2 bPocCls1 bPocCls2 cageAngCut cageConeAng
rec 7.2.x|cageGsDia1 cageGsWidth1 cageGsPos1 cageGsCls1
rec 7.2.x|cageGsDia2 cageGsWidth2 cageGsPos2 cageGsCls2
rec 8.1|density elasticModules poissonRatio thermalExpansion specificHeat conductivity strainLimit hardness wearCoeff misis
rec 8.2.1|density elasticModules poissonRatio thermalExpansion specificHeat conductivity strainLimit hardness wearCoeff misis
rec 8.2.2|density elasticModules poissonRatio thermalExpansion specificHeat conductivity strainLimit hardness wearCoeff misis
rec 8.3|density elasticModules poissonRatio thermalExpansion conductivity
rec 8.4|density elasticModules poissonRatio thermalExpansion conductivity
rec 8.5|density elasticModules poissonRatio thermalExpansion specificHeat conductivity strainLimit hardness wearCoeff misis
rec 8.6.0|sProb brgWbDis
rec 8.6.1|fcO1 fcLP1 shExLP1 depExLP1 fcGZ1 shExGZ1 fcIH1 shExIH1 depExIH1 wbDis1
rec 8.6.2|fcO1 fcLP1 shExLP1 depExLP1 fcGZ1 shExGZ1 fcIH1 shExIH1 depExIH1 wbDis1
rec 8.6.3|fcO1 fcLP1 shExLP1 depExLP1 fcGZ1 shExGZ1 fcIH1 shExIH1 depExIH1 wbDis1
rec 8.6.4|rmsAspSlp1 shearLmt1 aspTrac1 facMat1 facCont1 facProc1 facMatLF1 facProcLF1 hardnessLF1
rec 8.6.5|rmsAspSlp1 shearLmt1 aspTrac1 facMat1 facCont1 facProc1 facMatLF1 facProcLF1 hardnessLF1
rec 8.6.6|facMatRe facContRe facProcRe facMatLFre facProcLFre hardnessLFre
rec 9.0|roomTemp raceFit1 raceFit2 angVelOrt resStress1 resStress2 facStrLimit
rec 9.1.1|appLoadX appLoadY appLoadZ appDispX appDispY appDispZ
rec 9.1.2|appMomY appMomZ appMis11 appMis21 appMis12 appMis22 rpm1 rpm2
rec 9.1.3|hsngTemp shftTemp raceTemp1 raceTemp2 reTemp cageTemp
rec 9.2|pctDisp rpmRange11 rpmRange21 rpmRange12 rpmRange22
rec 9.5|pocLubFilm wvRatio avRatio cageGcPosX cageGcPosY cageGcPosZ cageAngPosX cageAngPosY cageAngPosZ
rec 9.6|baseTemp cFlowRate cPres reHTC cageHTC aveTime skipTime
rec 9.7|xRo xMu xCp xK
rec 10.0|kTrac kTracType kCPTrac kCPTracType kCRTrac kCRTracType kRFTrac kRFTracType kRRTrac kRRTracType iTherm
rec 10.1C|reRaceTC1 reRaceTC2 reRaceTC3 reRaceTC4
rec 10.3|reRaceFilm strParam
rec 10.5.1B|reCageTC1 reCageTC2 reCageTC3 reCageTC4 reCageFilm
rec 10.5.2B|cageRaceTC1 cageRaceTC2 cageRaceTC3 cageRaceTC4 cageRaceFilm
rec 10.6|pocVis gsVis
rec 11|gravityVecX gravityVecY gravityVecZ
"""
LAYOUT = tuple((label, tuple(fields.split())) for label, fields in (
    line.split("|", 1) for line in _LAYOUT_TEXT.strip().splitlines()
))
assert len(LAYOUT) == 43 and sum(len(fields) for _, fields in LAYOUT) == 324
# Reference DATA from original C# is 43 rows; builtin RoBAS 8.11 life uses 39.
_BUILTIN_LIFE_OMIT = frozenset({
    "rec 8.6.0", "rec 8.6.1", "rec 8.6.2", "rec 8.6.3",
})
BUILTIN_LAYOUT = tuple(row for row in LAYOUT if row[0] not in _BUILTIN_LIFE_OMIT)
assert len(BUILTIN_LAYOUT) == 39 and sum(len(f) for _, f in BUILTIN_LAYOUT) == 292
_TEXT_ROWS = {3, 4}  # zero-based: rec 2.3, rec 3.1
_FIELDS = {(i, key): col for i, (_, keys) in enumerate(LAYOUT)
           for col, key in enumerate(keys, start=1)}
_ROW_BY_LABEL = {label: i for i, (label, _) in enumerate(LAYOUT)
                 if label != "rec 7.2.x"}


class RoBASInputError(ValueError):
    """Input missing, incompatible with original DATA, or invalid geometry."""


def _number(value: object, name: str) -> float:
    if type(value) not in (float, int) or not math.isfinite(value):
        raise RoBASInputError(f"{name}: expected a finite number")
    return float(value)


def _confirmed(brief: DesignBrief, path: str, unit: str | None = None) -> object:
    obj: object = brief
    for segment in path.split("."):
        obj = getattr(obj, segment)
    if obj is None or not obj.confirmed:  # type: ignore[attr-defined]
        raise RoBASInputError(f"DesignBrief.{path}: missing or not confirmed")
    if unit and obj.unit not in (None, unit):  # type: ignore[attr-defined]
        raise RoBASInputError(f"DesignBrief.{path}: expected unit {unit}")
    return obj.value  # type: ignore[attr-defined]


def _parse_rows(raw: bytes, layout: tuple) -> list[list[str]]:
    try:
        parsed = list(csv.reader(io.StringIO(raw.decode("utf-8-sig"), newline=""),
                                 skipinitialspace=True))
    except (UnicodeError, csv.Error) as exc:
        raise RoBASInputError("Reference DATA is not valid UTF-8/CSV") from exc
    if len(parsed) != len(layout):
        raise RoBASInputError(f"Expected {len(layout)} records; got {len(parsed)}")
    for i, ((label, keys), row) in enumerate(zip(layout, parsed, strict=True)):
        if not row or row[0].strip().strip("'\"") != label or len(row) != len(keys) + 1:
            raise RoBASInputError(f"DATA row {i+1} has incorrect label/field count")
        for raw_value in row[1:]:
            value = raw_value.strip().strip("'\"")
            if i in _TEXT_ROWS:
                if not value:
                    raise RoBASInputError(f"Empty text at DATA row {i+1}")
            elif not value:
                raise RoBASInputError(f"Empty numeric field at DATA row {i+1}")
            else:
                try:
                    if not math.isfinite(float(value)):
                        raise ValueError("non-finite")
                except ValueError as exc:
                    raise RoBASInputError(f"Non-finite/invalid number at row {i+1}") from exc
    if float(parsed[0][1]) != -1 or float(parsed[5][1]) != 1 or float(parsed[5][2]) != 1:
        raise RoBASInputError("Reference must be DGB, SI units, quasi-static Mode=-1")
    return parsed


def _read_reference(path: Path) -> tuple[list[list[str]], str]:
    raw = path.read_bytes()
    return _parse_rows(raw, LAYOUT), hashlib.sha256(raw).hexdigest()


def builtin_ball_count(raw: bytes) -> int:
    rows = _parse_rows(raw, BUILTIN_LAYOUT)
    names = [value.strip("'") for value in rows[3][1:]]
    if any(not name or not all(c.isascii() and (c.isalnum() or c in "_-") for c in name)
           for name in names):
        raise RoBASInputError("Expected local output names in rec 2.3")
    if float(rows[6][-1]) != 0:
        raise RoBASInputError("39-row builtin life DATA requires kLifeCons=0")
    count = int(rows[5][3])
    if count < 1:
        raise RoBASInputError("Invalid ball count")
    return count


def _catalog_rows(path: Path, name_column: str, invalid: str) -> dict[str, dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        records: dict[str, dict[str, str]] = {}
        for row in reader:
            name = row.get(name_column, "")
            if not name or name in records:
                raise RoBASInputError(invalid)
            records[name] = row
    return records


def catalog_kinematic_viscosity_m2_s(row: Mapping[str, str], temperature_c: float) -> float:
    """Original Lubricant.cs two-point viscosity equation, with an SI result."""
    t1 = float(row["t1(degC)"]) + 273
    t2 = float(row["t2(degC)"]) + 273
    v1 = float(row["v1(m^2/s)"]) * 1e6
    v2 = float(row["v2(m^2/s)"]) * 1e6
    tk = temperature_c + 273
    shift = 0.95 if min(v1, v2) < 0.3 else 0.7
    exponent = (math.log(math.log(v2 + shift)) - math.log(math.log(v1 + shift))) / (
        math.log(t1) - math.log(t2)
    )
    intercept = math.log(math.log(v2 + shift)) + exponent * math.log(t2)
    return (math.exp(math.exp(intercept - exponent * math.log(tk))) - shift) / 1e6


def _lubricant_properties(row: Mapping[str, str], temperature_c: float) -> dict[str, float]:
    nu = catalog_kinematic_viscosity_m2_s(row, temperature_c)
    density = float(row["density0"]) + float(row["slopeDensity"]) * temperature_c
    specific_heat = (
        float(row["specificHeat0(J/kg/degC)"])
        + float(row["slopeCp"]) * temperature_c
    )
    return {
        "temperature_c": temperature_c,
        "kinematic_viscosity_m2_s": nu,
        "dynamic_viscosity_pa_s": nu * density,
        "density_kg_m3": density,
        "specific_heat_j_kg_k": specific_heat,
    }


def _material_name(value: object, prefix: str) -> str:
    if not isinstance(value, str) or not value.startswith(prefix) or not value[len(prefix):]:
        raise RoBASInputError(f"Expected catalog ID starting with {prefix}")
    return value[len(prefix):]


_MATERIAL_COLUMNS = {
    "density": "density(kg/m3)",
    "elasticModules": "elsaModules(Pa)",
    "poissonRatio": "poisson",
    "thermalExpansion": "linearExpan(1/k)",
    "specificHeat": "specificHeat",
    "conductivity": "heatConductivity(w/m/k)",
}

# Only the bulk properties written by _MATERIAL_COLUMNS are covered.
# This catalog is explicit and does not alias names from the legacy CSV.
_JTEKT = "https://www.jtekt.co.jp/products/bearing/en/support/catalog-download/uploads/catba004en.pdf#page=7"
_CARPENTER = (
    "https://www.carpentertechnology.com/hubfs/7407324/Material%20Saftey%20Data%20Sheets/M-50.pdf#page=1"
)
_NASA = "https://ntrs.nasa.gov/api/citations/20160001346/downloads/20160001346.pdf?attachment=true#page=21"
_BHADESHIA = "https://www.phase-trans.msm.cam.ac.uk/2011/Bearings/index.html"
_SOURCED_MATERIALS = {
    "100Cr6-IBC": (
        ("rec 8.1", "rec 8.2.1", "rec 8.2.2"),
        "https://www.ibc-waelzlager.com/images/PDF/Kataloge/EN/"
        "05_IBC%20Prec.%20Roll.%20Bear.%20for%20Ball%20Screws_TI-I-5010.3.pdf#page=71",
        "IBC TI-I-5010.3 §6.1, nominal bulk properties of rolling elements and rings",
        {"density": 7830.0, "elasticModules": 208e9, "poissonRatio": 0.3,
         "thermalExpansion": 12e-6, "specificHeat": 470.0, "conductivity": 46.0},
    ),
    "C45-OVAKO": (
        ("rec 8.3", "rec 8.4", "rec 8.5"),
        "https://steelnavigator.ovako.com/steel-grades/c45/",
        "Ovako C45 typical bulk properties; CTE averaged over 20–300 °C; "
        "specific heat and room-temperature conductivity use the published range midpoints",
        {"density": 7800.0, "elasticModules": 210e9, "poissonRatio": 0.3,
         "thermalExpansion": 12e-6, "specificHeat": 470.0, "conductivity": 42.5},
    ),
    "Si3N4-JTEKT": (
        ("rec 8.1",), _JTEKT,
        "JTEKT EXSEV CAT.BA004 EN Table 1-1, nominal bearing-grade silicon nitride. "
        "The six constants have no stated temperature curves or certified lot values.",
        {"density": 3200.0, "elasticModules": 320e9, "poissonRatio": 0.29,
         "thermalExpansion": 3.2e-6, "specificHeat": 680.0, "conductivity": 20.0},
    ),
    "M50-VIMVAR-NOMINAL": (
        ("rec 8.1", "rec 8.2.1", "rec 8.2.2"), _CARPENTER,
        "Nominal M50 bulk-property configuration from multiple published samples. "
        "Uses room-temperature constants and a 21–93 °C mean CTE. The heat-treated "
        "thermal data do not identify the Carpenter heat. Fatigue and high-temperature "
        "service applicability are unverified.",
        {"density": 7972.0, "elasticModules": 203.4e9, "poissonRatio": 0.28,
         "thermalExpansion": 11.2e-6, "specificHeat": 448.1, "conductivity": 25.0},
    ),
}
_M50_PROPERTY_SOURCES = {
    "density": (_CARPENTER, "0.2880 lb/in³, nominal; temperature unstated"),
    "elasticModules": (_CARPENTER, "29,500 ksi, nominal; temperature unstated"),
    "thermalExpansion": (_CARPENTER, "mean, 21–93 °C"),
    "poissonRatio": (_NASA, "VIM-VAR M-50 column of the specimen properties table"),
    "specificHeat": (_BHADESHIA, "Table 11, heat-treated M50 at 20 °C"),
    "conductivity": (_BHADESHIA, "Table 11, heat-treated M50 at 20 °C"),
}


@dataclass(frozen=True)
class DGBProfile:
    """Explicit solver settings and legacy reference defaults for one working case."""
    geometry_clearance_mm: float | None = None
    room_temperature_c: float = 25.0
    reference_sha256: str | None = None
    # Optional engineering profile choices. None means inherited reference values.
    shaft_material_id: str | None = None
    housing_material_id: str | None = None
    free_clearance_um: float | None = None
    outer_fit_um: float | None = None
    inner_fit_um: float | None = None
    require_sourced_materials: bool = False


@dataclass(frozen=True, kw_only=True)
class DGBPoint:
    """Resolved, single-case physical inputs for the existing 39-record profile."""

    dimensions: Mapping[str, float]
    candidate: Mapping[str, float | int]
    radial_load_n: float
    axial_load_n: float
    outer_speed_rpm: float
    inner_speed_rpm: float
    work_temperature_c: float
    ball_material_id: str
    outer_ring_material_id: str
    inner_ring_material_id: str
    cage_material_id: str
    lubricant_id: str
    profile: DGBProfile = DGBProfile(require_sourced_materials=True)


@dataclass(frozen=True)
class PreparedData:
    payload: bytes
    manifest: dict[str, object]

    def write(self, directory: str | Path) -> Path:
        folder = Path(directory)
        folder.mkdir(parents=True, exist_ok=True)
        file = folder / "DATA.txt"
        file.write_bytes(self.payload)
        (folder / "input_manifest.json").write_text(
            json.dumps(self.manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        (folder / "field_diff.json").write_text(
            json.dumps(self.manifest["changed_fields"], ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        return file


def supports_dgb_data_geometry(geom: DerivedDGBGeometry) -> bool:
    """Candidate-only limits of the current 39-row DATA profile."""
    return geom.ball_count >= 3 and geom.cage.width_mm < geom.bearing_width_mm


def build_dgb_data(
    *, brief: DesignBrief, candidate: Mapping[str, float | int],
    reference_data: str | Path, material_csv: str | Path,
    lubricant_csv: str | Path, profile: DGBProfile | None = None,
) -> PreparedData:
    """Produce isolated DATA bytes; never edit the reference DATA or RoBAS resources."""
    profile = profile or DGBProfile()
    if brief.schema_version != "DGBDesignBrief/v2" or brief.bearing.type != "DGB":
        raise RoBASInputError("Only DGBDesignBrief/v2 is supported")
    for name in ("axial_load_direction", "rotation_direction", "misalignment",
                 "moments", "mounting_orientation"):
        if getattr(brief.operating, name) is not None:
            raise RoBASInputError(f"Additional operating field {name} needs an explicit mapping")
    if set(candidate) != {"Dw_mm", "Z", "Dpw_mm", "fi", "fo"}:
        raise RoBASInputError("Candidate must supply exactly Dw_mm, Z, Dpw_mm, fi, fo")
    # Candidate values are chosen by a future optimizer, but must respect any
    # explicit user locks and bounds already present in DesignBrief/v2.
    for name, raw in candidate.items():
        value = _number(raw, f"candidate.{name}")
        slot = getattr(brief.optimization_slots, name)
        if slot.mode == "locked" and value != float(slot.value):
            raise RoBASInputError(f"Candidate {name} conflicts with locked user value")
        if slot.mode == "bounded":
            lower, upper = slot.bounds
            if not lower <= value <= upper:
                raise RoBASInputError(f"Candidate {name} outside user bounds")

    dimensions = {name: _confirmed(brief, f"dimensions.{name}", "mm")
                  for name in ("d_mm", "D_mm", "B_mm")}
    radial = _confirmed(brief, "operating.radial_load_n", "N")
    axial = _confirmed(brief, "operating.axial_load_n", "N")
    rpm_outer = _confirmed(brief, "operating.outer_speed_rpm", "rpm")
    rpm_inner = _confirmed(brief, "operating.inner_speed_rpm", "rpm")
    temp = _confirmed(brief, "operating.temperature_c", "degC")
    if _confirmed(brief, "engineering.lubrication.mode") != "oil":
        raise RoBASInputError("V1 original profile supports oil lubrication only")
    point = DGBPoint(
        dimensions=dimensions, candidate=candidate, radial_load_n=radial, axial_load_n=axial,
        outer_speed_rpm=rpm_outer, inner_speed_rpm=rpm_inner, work_temperature_c=temp,
        ball_material_id=_confirmed(brief, "engineering.materials.ball_id"),
        outer_ring_material_id=_confirmed(brief, "engineering.materials.outer_ring_id"),
        inner_ring_material_id=_confirmed(brief, "engineering.materials.inner_ring_id"),
        cage_material_id=_confirmed(brief, "engineering.cage.material_id"),
        lubricant_id=_confirmed(brief, "engineering.lubrication.lubricant_id"),
        profile=profile,
    )
    return build_dgb_point_data(
        point=point, reference_data=reference_data, material_csv=material_csv,
        lubricant_csv=lubricant_csv, input_origin="design_brief",
    )


def build_dgb_point_data(
    *, point: DGBPoint, reference_data: str | Path, material_csv: str | Path,
    lubricant_csv: str | Path, input_origin: str = "resolved_point",
) -> PreparedData:
    """Serialize a resolved physical point using the sole DATA production path."""
    profile = point.profile
    d, outside, width = (_number(point.dimensions.get(name), name)
                         for name in ("d_mm", "D_mm", "B_mm"))
    radial = _number(point.radial_load_n, "Fr")
    axial = _number(point.axial_load_n, "Fa")
    rpm_outer = _number(point.outer_speed_rpm, "rpm1")
    rpm_inner = _number(point.inner_speed_rpm, "rpm2")
    temp = _number(point.work_temperature_c, "temperature_c")
    if not 0 < d < outside or width <= 0 or not -273.15 < temp < 2000:
        raise RoBASInputError("Invalid basic dimensions or temperature")
    if radial < 0 or axial < 0:
        raise RoBASInputError("Expected nonnegative radial (+Z) and axial (+X) loads")
    room = _number(profile.room_temperature_c, "room_temperature_c")
    if room <= -273.15:
        raise RoBASInputError("Invalid room temperature")
    try:
        geom = derive_dgb_geometry(
            {"d_mm": d, "D_mm": outside, "B_mm": width}, point.candidate,
            geometry_clearance_mm=profile.geometry_clearance_mm,
        )
    except DGBGeometryError as exc:
        raise RoBASInputError(str(exc)) from exc
    if not supports_dgb_data_geometry(geom):
        raise RoBASInputError("Candidate outside the supported DATA profile")
    d, outside, width = geom.bore_d_mm, geom.outside_d_mm, geom.bearing_width_mm
    cage = geom.cage

    reference = Path(reference_data)
    rows, reference_sha = _read_reference(reference)
    if profile.reference_sha256 and reference_sha != profile.reference_sha256:
        raise RoBASInputError("Reference DATA SHA-256 does not match selected profile")
    original = [row.copy() for row in rows]
    provenance: dict[tuple[int, str], str] = {}

    def set_field(label: str, key: str, value: float | int, origin: str) -> None:
        i = _ROW_BY_LABEL[label]
        if (i, key) not in _FIELDS:
            raise RoBASInputError(f"Unknown DATA field {label}.{key}")
        if (i, key) in provenance:
            raise RoBASInputError(f"Duplicate ownership: {label}.{key}")
        if isinstance(value, bool) or not math.isfinite(float(value)):
            raise RoBASInputError(f"Invalid update: {label}.{key}")
        rows[i][_FIELDS[i, key]] = str(value)
        provenance[i, key] = origin

    direct = {
        ("rec 4", "brgBore"): d / 1000,
        ("rec 4", "brgOD"): outside / 1000,
        ("rec 4", "raceWidth1"): width / 1000,
        ("rec 4", "raceWidth2"): width / 1000,
        ("rec 9.1.1", "appLoadX"): axial,
        ("rec 9.1.1", "appLoadY"): 0,
        ("rec 9.1.1", "appLoadZ"): radial,
        ("rec 9.1.2", "rpm1"): rpm_outer,
        ("rec 9.1.2", "rpm2"): rpm_inner,
    }
    for (label, key), value in direct.items():
        set_field(label, key, value, input_origin)
    cand_updates = {
        ("rec 3.2", "nRe"): geom.ball_count,
        ("rec 5A", "bReDia"): geom.ball_diameter_mm / 1000,
        ("rec 5A", "pitchDia"): geom.pitch_diameter_mm / 1000,
        ("rec 5A", "raceCurFac1"): geom.fo,
        ("rec 5A", "raceCurFac2"): geom.fi,
    }
    for (label, key), value in cand_updates.items():
        set_field(label, key, value, "candidate")
    derived = {
        ("rec 3.2", "kBrg"): 1,
        ("rec 4", "shftID"): d / 5000,
        ("rec 4", "hsngOD"): outside * 1.14 / 1000,
        ("rec 5A", "freeConAngDeg"): 0,
        ("rec 5A", "shoulderDia1"): geom.outer_shoulder_diameter_mm / 1000,
        ("rec 5A", "shoulderDia2"): geom.inner_shoulder_diameter_mm / 1000,
        ("rec 7.0", "kPoctype"): 0,
        ("rec 7.1", "cageDia1"): cage.outside_diameter_mm / 1000,
        ("rec 7.1", "cageDia2"): cage.inside_diameter_mm / 1000,
        ("rec 7.1", "cageWidth"): cage.width_mm / 1000,
        ("rec 7.1", "cageCls1"): cage.outer_guide_clearance_mm / 1000,
        ("rec 7.1", "cageCls2"): cage.inner_guide_clearance_mm / 1000,
        ("rec 7.1", "bPocCls1"): cage.pocket_radial_clearance_mm / 1000,
        ("rec 9.2", "rpmRange21"): rpm_outer,
        ("rec 9.2", "rpmRange12"): rpm_inner,
    }
    for (label, key), value in derived.items():
        set_field(label, key, value, "original_derived")
    for i, idx in enumerate(geom.plot_element_indices, start=1):
        set_field("rec 3.4", f"kPltElemInd{i}", idx, "original_derived")
    guide_records = [i for i, (label, _) in enumerate(LAYOUT) if label == "rec 7.2.x"]
    for record, suffix in zip(guide_records, ("1", "2"), strict=True):
        for key, val in (
            (f"cageGsDia{suffix}", cage.inside_diameter_mm / 1000),
            (f"cageGsWidth{suffix}", cage.guide_width_mm / 1000),
            (f"cageGsPos{suffix}", cage.guide_position_mm / 1000),
            (f"cageGsCls{suffix}", cage.inner_guide_clearance_mm / 1000),
        ):
            if (record, key) not in _FIELDS:
                raise RoBASInputError(f"Missing original guide field {record}:{key}")
            rows[record][_FIELDS[record, key]] = str(val)
            provenance[record, key] = "original_derived"

    # The unloaded solver input is independent of the C0 geometry clearance.
    fit_and_clearance = {}
    for name, record, field, override in (
        ("free_clearance", "rec 5A", "freeIntCls", profile.free_clearance_um),
        ("outer_fit", "rec 9.0", "raceFit1", profile.outer_fit_um),
        ("inner_fit", "rec 9.0", "raceFit2", profile.inner_fit_um),
    ):
        index = _ROW_BY_LABEL[record]
        column = _FIELDS[index, field]
        if override is not None:
            set_field(record, field, _number(override, name + "_um") / 1e6, "explicit_profile")
        elif field == "freeIntCls":
            set_field(record, field, 0, "original_fixed_profile")
        fit_and_clearance[name] = {
            "record": record, "field": field, "unit": "m",
            "value": float(rows[index][column]),
            "source": provenance.get((index, field), "reference_template"),
        }
    set_field("rec 9.0", "roomTemp", room + 273.15, "work_temperature_assumption")
    for key in ("hsngTemp", "shftTemp", "raceTemp1", "raceTemp2", "reTemp", "cageTemp"):
        set_field("rec 9.1.3", key, temp + 273.15, "work_temperature_assumption")

    materials = _catalog_rows(Path(material_csv), "materialName", "Missing/duplicate material record")
    selected_materials = [
        (point.ball_material_id, "rec 8.1"),
        (point.outer_ring_material_id, "rec 8.2.1"),
        (point.inner_ring_material_id, "rec 8.2.2"),
        (point.cage_material_id, "rec 8.5"),
    ]
    optional_materials = (
        (profile.shaft_material_id, "rec 8.3"),
        (profile.housing_material_id, "rec 8.4"),
    )
    selected_materials.extend((identifier, rec) for identifier, rec in optional_materials
                              if identifier is not None)
    material_names = {}
    material_sources = {}
    for identifier, record in selected_materials:
        name = _material_name(identifier, "material:")
        material_names[record] = name
        in_support = record in ("rec 8.3", "rec 8.4")
        entry = _SOURCED_MATERIALS.get(name)
        if entry is not None:
            supported_records, source_url, scope, values = entry
            if record not in supported_records:
                raise RoBASInputError(f"{name} has no sourced configuration for {record}")
            origin = "sourced_nominal_material"
            material_sources[record] = {
                "status": "SOURCED_NOMINAL", "reference": source_url, "scope": scope,
            }
            if name == "M50-VIMVAR-NOMINAL":
                material_sources[record]["property_sources"] = {
                    key: {"reference": ref, "conditions": conditions}
                    for key, (ref, conditions) in _M50_PROPERTY_SOURCES.items()
                }
        else:
            if name not in materials:
                raise RoBASInputError(f"Unknown material: {name}")
            values = materials[name]
            origin = "engineering_material_profile" if in_support else "original_material_csv"
            material_sources[record] = {
                "status": "LEGACY_UNVERIFIED", "reference": str(Path(material_csv)),
            }
        for field, csv_column in _MATERIAL_COLUMNS.items():
            if in_support and field == "specificHeat":
                continue
            try:
                n = float(values[field if entry is not None else csv_column])
            except (ValueError, KeyError, TypeError) as exc:
                raise RoBASInputError(f"Missing material property {name}.{field}") from exc
            set_field(record, field, n, origin)

    inherited_materials = [record for identifier, record in optional_materials
                           if identifier is None]
    for record in inherited_materials:
        material_sources[record] = {
            "status": "INHERITED_UNVERIFIED", "reference": str(reference),
        }
    unsourced = [f"{record} ({source['status']})" for record, source in material_sources.items()
                 if source["status"] != "SOURCED_NOMINAL"]
    if profile.require_sourced_materials and unsourced:
        raise RoBASInputError("Sourced materials required for every component: " + ", ".join(unsourced))

    oil = _material_name(point.lubricant_id, "lubricant:")
    oils = _catalog_rows(Path(lubricant_csv), "oilName", "Invalid lubricant CSV")
    if not oils:
        raise RoBASInputError("Invalid lubricant CSV")
    if oil not in oils:
        raise RoBASInputError(f"Unknown lubricant in original CSV: {oil}")
    oil_properties = _lubricant_properties(oils[oil], temp)
    # RoBAS 8.11 prints option 2 as "Arbitrary" viscosity (Pa.s) for
    # each cage interface. The ball/race EHD lubricant is a separate model.
    cage_row = _ROW_BY_LABEL["rec 7.0"]
    oil_fields = []
    for option, field in (("kPocHydro", "pocVis"), ("kGsHydro", "gsVis")):
        if float(rows[cage_row][_FIELDS[cage_row, option]]) == 2:
            set_field("rec 10.6", field, oil_properties["dynamic_viscosity_pa_s"],
                      "catalog_oil_at_work_temperature")
            oil_fields.append(f"rec 10.6.{field}")

    set_field("rec 3.3", "kLifeCons", 0, "robas_811_builtin_life")
    effective_rows = [
        row for i, row in enumerate(rows) if LAYOUT[i][0] not in _BUILTIN_LIFE_OMIT
    ]

    buf = io.StringIO(newline="")
    writer = csv.writer(buf, lineterminator="\r\n", quoting=csv.QUOTE_MINIMAL)
    writer.writerows(effective_rows)
    payload = buf.getvalue().encode("utf-8")
    if len(payload) == 0 or b"\x00" in payload:
        raise RoBASInputError("Invalid serialized DATA")
    # Round-trip validation: reject count, missing fields and invalid mode.
    # Use a small generated temporary-free read path by validating in memory.
    parsed = list(csv.reader(io.StringIO(payload.decode("utf-8")), skipinitialspace=True))
    if len(parsed) != len(BUILTIN_LAYOUT) or any(
        row[0].strip().strip("'").strip('"') != label or len(row) != len(fields) + 1
        for row, (label, fields) in zip(parsed, BUILTIN_LAYOUT, strict=True)
    ):
        raise RoBASInputError("Serialized DATA does not match builtin-life 39-record layout")
    # Report actual generated positions, retaining the original reference row too.
    generated_row_number = {
        i: number for number, i in enumerate(
            (i for i, (label, _) in enumerate(LAYOUT)
             if label not in _BUILTIN_LIFE_OMIT), start=1
        )
    }
    diffs = [
        {"record": LAYOUT[i][0], "row": generated_row_number[i],
         "source_row": i + 1, "field": key,
         "before": original[i][_FIELDS[i, key]],
         "after": rows[i][_FIELDS[i, key]], "source": source}
        for (i, key), source in sorted(provenance.items())
        if original[i][_FIELDS[i, key]] != rows[i][_FIELDS[i, key]]
    ]
    return PreparedData(payload, {
        "schema_version": "DGB_RoBAS_DATA_v2",
        "reference_sha256": reference_sha,
        "output_sha256": hashlib.sha256(payload).hexdigest(),
        "life_mode": "builtin_default",
        "kLifeCons": 0,
        "omitted_records": sorted(_BUILTIN_LIFE_OMIT),
        "record_count": 39,
        "field_count": 292,
        "changed_fields": diffs,
        "mapped_field_count": len(provenance),
        "material_names_by_record": material_names,
        "material_sources_by_record": material_sources,
        "inherited_material_records": inherited_materials,
        "material_use": "REGRESSION_OR_EXPLORATION_ONLY" if unsourced else "SOURCED_NOMINAL_ONLY",
        "material_provenance_scope": "bulk_properties_only",
        "material_property_temperature_model": "NOMINAL_CONSTANTS_APPLICABILITY_UNVERIFIED",
        "material_reference_work_temperature_c": temp,
        "fatigue_model_applicability": "UNVERIFIED_FOR_SELECTED_MATERIALS",
        "lubricant_catalog_record": oil,
        "lubricant_properties_at_work_temperature": oil_properties,
        "lubricant_data_mode": ("cage_interface_viscosity_at_work_temperature" if oil_fields
                                else "properties_derived_model_defaults_preserved"),
        "lubricant_properties_written_to_data": bool(oil_fields),
        "lubricant_data_fields": oil_fields,
        "catalog_oil_scope": "enabled_cage_interfaces_only",
        "fixed_free_int_cls_m": 0 if profile.free_clearance_um is None else None,
        "fit_and_clearance_inputs": fit_and_clearance,
        "geometry_clearance_mm": geom.c0_geometry_clearance_mm,
        # Derived groove bottoms, not the two shoulder diameters written to rec 5A.
        "inner_groove_diameter_mm": geom.inner_groove_diameter_mm,
        "outer_groove_diameter_mm": geom.outer_groove_diameter_mm,
        "analysis_inner_race_outside_diameter_mm": geom.inner_shoulder_diameter_mm,
        "thermal_boundary_mode": "prescribed_uniform_solid_temperature_not_predicted",
        "engineer_validated": False,
    })
