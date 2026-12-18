"""Offline, source-layout-focused tests for the V1 DGB RoBAS DATA builder."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from bearing_agent_system.models import (
    DesignBrief,
    OptimizationSlot,
    ParameterValue,
    Source,
)
from bearing_agent_system.robas_dgb_cli import main as run_cli
from bearing_agent_system.robas_dgb_input import (
    BUILTIN_LAYOUT,
    LAYOUT,
    DGBPoint,
    DGBProfile,
    RoBASInputError,
    _read_reference,
    build_dgb_data,
    build_dgb_point_data,
)


def fact(value, unit=None):
    return ParameterValue(value=value, unit=unit, confirmed=True,
                          source=Source(kind="user"))


def brief():
    return DesignBrief(
        dimensions={"d_mm": fact(50, "mm"), "D_mm": fact(110, "mm"),
                    "B_mm": fact(27, "mm")},
        operating={"inner_speed_rpm": fact(6000, "rpm"),
                   "outer_speed_rpm": fact(0, "rpm"),
                   "radial_load_n": fact(5000, "N"),
                   "axial_load_n": fact(1000, "N"),
                   "temperature_c": fact(80, "degC")},
        engineering={
            "materials": {
                "inner_ring_id": fact("material:高碳铬轴承钢"),
                "outer_ring_id": fact("material:高碳铬轴承钢"),
                "ball_id": fact("material:高碳铬轴承钢"),
            },
            "cage": {"material_id": fact("material:中碳合金钢碳")},
            "lubrication": {"mode": fact("oil"), "lubricant_id": fact("lubricant:VG32")},
        },
    )


def candidate():
    return {"Dw_mm": 15.0, "Z": 12, "Dpw_mm": 80.0, "fi": 0.52, "fo": 0.54}


def reference_bytes():
    rows = [[label, *("0" for _ in fields)] for label, fields in LAYOUT]
    rows[0][1] = "-1"
    rows[5][1:3] = ["1", "1"]
    stream = io.StringIO(newline="")
    csv.writer(stream, lineterminator="\r\n").writerows(rows)
    return stream.getvalue().encode("utf-8")


@pytest.fixture
def source_files(tmp_path):
    reference = tmp_path / "reference_DATA.txt"
    reference.write_bytes(reference_bytes())
    materials = tmp_path / "materialDB.csv"
    materials.write_text(
        "materialName,elsaModules(Pa),density(kg/m3),heatConductivity(w/m/k),"
        "linearExpan(1/k),poisson,specificHeat\n"
        "高碳铬轴承钢,2.1e11,7800,35,1.2e-5,0.3,460\n"
        "中碳合金钢碳,2e11,7800,20,1e-5,0.3,460\n",
        encoding="utf-8-sig",
    )
    lubricant = tmp_path / "lubricantDB.csv"
    lubricant.write_text(
        "oilName,density0,t1(degC),v1(m^2/s),t2(degC),v2(m^2/s),"
        "slopeDensity,specificHeat0(J/kg/degC),slopeCp\n"
        "VG32,863,40,3.20E-05,100,5.61E-06,-0.593,1815.8,4.396\n"
        "VG46,867,40,4.60E-05,100,7.16E-06,-0.593,1810.1,4.404\n",
        encoding="utf-8-sig",
    )
    return reference, materials, lubricant


def build(files, design=None, choice=None, profile=None):
    reference, material, lubricant = files
    return build_dgb_data(
        brief=design or brief(),
        candidate=choice or candidate(),
        reference_data=reference,
        material_csv=material,
        lubricant_csv=lubricant,
        profile=profile or DGBProfile(),
    )


def value(payload, record, key):
    rows = list(csv.reader(io.StringIO(payload.decode("utf-8"))))
    matches = [i for i, (label, _) in enumerate(BUILTIN_LAYOUT) if label == record]
    assert len(matches) == 1
    i = matches[0]
    return float(rows[i][BUILTIN_LAYOUT[i][1].index(key) + 1])


@pytest.mark.parametrize(("ball", "ring", "density"), [
    ("100Cr6-IBC", "100Cr6-IBC", 7830),
    ("Si3N4-JTEKT", "100Cr6-IBC", 3200),
    ("M50-VIMVAR-NOMINAL", "M50-VIMVAR-NOMINAL", 7972),
])
def test_sourced_point_materials_and_shared_data_builder(source_files, ball, ring, density):
    reference, materials, lubricant = source_files
    cage = "material:C45-OVAKO"
    point = DGBPoint(
        dimensions={"d_mm": 50, "D_mm": 110, "B_mm": 27}, candidate=candidate(),
        radial_load_n=5000, axial_load_n=1000, outer_speed_rpm=0, inner_speed_rpm=6000,
        work_temperature_c=80, ball_material_id=f"material:{ball}", cage_material_id=cage,
        outer_ring_material_id=f"material:{ring}", inner_ring_material_id=f"material:{ring}",
        lubricant_id="lubricant:VG32",
        profile=DGBProfile(require_sourced_materials=True, shaft_material_id=cage,
                           housing_material_id=cage, outer_fit_um=10, inner_fit_um=50,
                           free_clearance_um=0),
    )
    files = {"reference_data": reference, "material_csv": materials, "lubricant_csv": lubricant}
    prepared = build_dgb_point_data(point=point, **files)
    assert value(prepared.payload, "rec 8.1", "density") == density
    assert prepared.manifest["material_use"] == "SOURCED_NOMINAL_ONLY"
    if ball == "M50-VIMVAR-NOMINAL":
        sources = prepared.manifest["material_sources_by_record"]["rec 8.1"]["property_sources"]
        assert set(sources) == {"density", "elasticModules", "poissonRatio", "thermalExpansion",
                                "specificHeat", "conductivity"}
    if ball == "Si3N4-JTEKT":
        with pytest.raises(RoBASInputError, match="no sourced configuration for rec 8.2.1"):
            build_dgb_point_data(point=replace(point, outer_ring_material_id=point.ball_material_id),
                                 **files)
    legacy = brief()
    legacy.engineering.materials.ball_id = fact(point.ball_material_id)
    legacy.engineering.materials.inner_ring_id = fact(point.inner_ring_material_id)
    legacy.engineering.materials.outer_ring_id = fact(point.outer_ring_material_id)
    legacy.engineering.cage.material_id = fact(point.cage_material_id)
    assert prepared.payload == build(source_files, legacy, profile=point.profile).payload


@pytest.mark.parametrize("bad_record", ["VG46", ""])
def test_oil_lookup_rejects_invalid_records_after_selected_oil(source_files, bad_record):
    oil_file = source_files[2]
    with oil_file.open("a", encoding="utf-8", newline="") as stream:
        csv.writer(stream).writerow([bad_record])
    with pytest.raises(RoBASInputError, match="Invalid lubricant CSV"):
        build(source_files)


def test_layout_contract_and_reference_roundtrip(source_files):
    assert len(LAYOUT) == 43
    assert sum(len(fields) for _, fields in LAYOUT) == 324
    assert len(BUILTIN_LAYOUT) == 39
    assert sum(len(fields) for _, fields in BUILTIN_LAYOUT) == 292
    rows, sha = _read_reference(source_files[0])
    assert len(rows) == 43
    assert sha == hashlib.sha256(reference_bytes()).hexdigest()
    assert rows[0][1] == "-1"


def test_explicit_clearance_and_fits_write_only_their_solver_fields(source_files):
    base = build(source_files)
    override = build(source_files, profile=DGBProfile(free_clearance_um=5, outer_fit_um=0,
                                                     inner_fit_um=-10))
    expected = {"free_clearance": ("rec 5A", "freeIntCls", 5e-6),
                "outer_fit": ("rec 9.0", "raceFit1", 0),
                "inner_fit": ("rec 9.0", "raceFit2", -1e-5)}
    for name, (record, key, metres) in expected.items():
        assert value(override.payload, record, key) == pytest.approx(metres)
        assert override.manifest["fit_and_clearance_inputs"][name]["source"] == "explicit_profile"
    assert base.manifest["geometry_clearance_mm"] == override.manifest["geometry_clearance_mm"]
    with pytest.raises(RoBASInputError, match="finite"):
        build(source_files, profile=DGBProfile(inner_fit_um=float("nan")))


def test_sourced_grade_requires_its_own_id_and_preserves_legacy_records(source_files):
    design = brief()
    design.engineering.materials.ball_id.value = "material:100Cr6-IBC"
    result = build(source_files, design=design)
    assert value(result.payload, "rec 8.1", "elasticModules") == 208e9
    assert value(result.payload, "rec 8.2.1", "elasticModules") == 210e9
    sources = result.manifest["material_sources_by_record"]
    assert sources["rec 8.1"]["status"] == "SOURCED_NOMINAL"
    assert sources["rec 8.1"]["reference"].startswith("https://www.ibc-waelzlager.com/")
    assert sources["rec 8.2.1"]["status"] == "LEGACY_UNVERIFIED"


def test_formal_material_policy_rejects_unverified_and_inherited_properties(source_files):
    design = brief()
    for part in ("ball_id", "inner_ring_id", "outer_ring_id"):
        getattr(design.engineering.materials, part).value = "material:100Cr6-IBC"
    replay = build(source_files, design=design)
    assert replay.manifest["material_use"] == "REGRESSION_OR_EXPLORATION_ONLY"
    assert replay.manifest["material_sources_by_record"]["rec 8.3"]["status"] == "INHERITED_UNVERIFIED"
    with pytest.raises(RoBASInputError, match=r"rec 8\.5 \(LEGACY_UNVERIFIED\).*rec 8\.3 \(INHERITED_UNVERIFIED\)"):
        build(source_files, design=design, profile=DGBProfile(require_sourced_materials=True))


def test_sourced_research_materials_reach_each_data_record(source_files):
    design = brief()
    for part in ("ball_id", "inner_ring_id", "outer_ring_id"):
        getattr(design.engineering.materials, part).value = "material:100Cr6-IBC"
    steel = "material:C45-OVAKO"
    design.engineering.cage.material_id.value = steel
    profile = DGBProfile(shaft_material_id=steel, housing_material_id=steel,
                         require_sourced_materials=True)
    result = build(source_files, design=design, profile=profile)
    for record in ("rec 8.3", "rec 8.4", "rec 8.5"):
        assert value(result.payload, record, "density") == 7800
        assert value(result.payload, record, "elasticModules") == 210e9
        assert value(result.payload, record, "thermalExpansion") == 12e-6
        assert value(result.payload, record, "conductivity") == 42.5
    assert value(result.payload, "rec 8.5", "specificHeat") == 470
    assert result.manifest["material_use"] == "SOURCED_NOMINAL_ONLY"
    assert result.manifest["material_provenance_scope"] == "bulk_properties_only"
    assert result.manifest["inherited_material_records"] == []
    design.engineering.materials.ball_id.value = steel
    with pytest.raises(RoBASInputError, match="C45-OVAKO has no sourced configuration for rec 8.1"):
        build(source_files, design=design, profile=profile)


def test_builder_maps_original_fields_and_never_mutates_reference(source_files, tmp_path):
    before = source_files[0].read_bytes()
    result = build(source_files)
    assert source_files[0].read_bytes() == before
    rows = list(csv.reader(io.StringIO(result.payload.decode("utf-8"))))
    assert len(rows) == 39
    assert sum(len(row) - 1 for row in rows) == 292
    assert all(row[0].strip("'") not in {"rec 8.6.0", "rec 8.6.1", "rec 8.6.2", "rec 8.6.3"} for row in rows)
    assert value(result.payload, "rec 3.3", "kLifeCons") == 0

    assert value(result.payload, "rec 4", "brgBore") == pytest.approx(0.050)
    assert value(result.payload, "rec 4", "brgOD") == pytest.approx(0.110)
    assert value(result.payload, "rec 3.2", "nRe") == 12
    assert value(result.payload, "rec 5A", "bReDia") == pytest.approx(0.015)
    assert value(result.payload, "rec 5A", "pitchDia") == pytest.approx(0.080)
    assert value(result.payload, "rec 5A", "raceCurFac1") == 0.54
    assert value(result.payload, "rec 5A", "raceCurFac2") == 0.52
    assert value(result.payload, "rec 5A", "shoulderDia2") == pytest.approx(0.071)
    assert value(result.payload, "rec 5A", "shoulderDia1") == pytest.approx(0.08902)
    assert value(result.payload, "rec 5A", "freeIntCls") == 0
    assert value(result.payload, "rec 9.1.1", "appLoadX") == 1000
    assert value(result.payload, "rec 9.1.1", "appLoadY") == 0
    assert value(result.payload, "rec 9.1.1", "appLoadZ") == 5000
    assert value(result.payload, "rec 9.1.2", "rpm2") == 6000
    assert value(result.payload, "rec 9.2", "rpmRange12") == 6000
    assert value(result.payload, "rec 9.0", "roomTemp") == pytest.approx(298.15)
    assert value(result.payload, "rec 9.1.3", "raceTemp2") == pytest.approx(353.15)
    assert value(result.payload, "rec 8.1", "density") == 7800
    assert value(result.payload, "rec 8.5", "density") == 7800
    assert value(result.payload, "rec 10.6", "pocVis") == 0
    assert value(result.payload, "rec 8.6.4", "shearLmt1") == 0

    load_change = next(change for change in result.manifest["changed_fields"]
                       if change["record"] == "rec 9.1.1" and change["field"] == "appLoadX")
    assert load_change["row"] == next(i + 1 for i, (name, _) in enumerate(BUILTIN_LAYOUT)
                                      if name == "rec 9.1.1")
    assert load_change["source_row"] == next(i + 1 for i, (name, _) in enumerate(LAYOUT)
                                             if name == "rec 9.1.1")
    assert result.manifest["analysis_inner_race_outside_diameter_mm"] == 71.0
    assert result.manifest["lubricant_data_mode"] == "properties_derived_model_defaults_preserved"
    assert result.manifest["lubricant_properties_written_to_data"] is False
    assert result.manifest["lubricant_properties_at_work_temperature"]["dynamic_viscosity_pa_s"] > 0
    file = result.write(tmp_path / "run")
    assert file.read_bytes() == result.payload


def test_only_ball_count_and_plot_indices_change(source_files):
    first = build(source_files)
    another = candidate()
    another["Z"] = 10
    second = build(source_files, choice=another)
    original = list(csv.reader(io.StringIO(first.payload.decode())))
    updated = list(csv.reader(io.StringIO(second.payload.decode())))
    changed = {(BUILTIN_LAYOUT[i][0], BUILTIN_LAYOUT[i][1][j - 1])
               for i, (a, b) in enumerate(zip(original, updated, strict=True))
               for j in range(1, len(a)) if a[j] != b[j]}
    assert changed == {("rec 3.2", "nRe"), ("rec 3.4", "kPltElemInd2")}


def test_inactive_cage_options_preserve_template_on_oil_change(source_files):
    first = build(source_files)
    second_brief = brief()
    second_brief.engineering.lubrication.lubricant_id = fact("lubricant:VG46")
    second = build(source_files, design=second_brief)
    assert first.payload == second.payload
    assert second.manifest["lubricant_catalog_record"] == "VG46"
    a = first.manifest["lubricant_properties_at_work_temperature"]
    b = second.manifest["lubricant_properties_at_work_temperature"]
    assert a["dynamic_viscosity_pa_s"] != b["dynamic_viscosity_pa_s"]


@pytest.mark.parametrize(("pocket", "guide"), [(2, 2), (2, 0), (0, 2)])
def test_catalog_viscosity_only_reaches_enabled_cage_interfaces(source_files, pocket, guide):
    reference = source_files[0]
    rows = list(csv.reader(io.StringIO(reference.read_text())))
    row = next(row for row in rows if row[0] == "rec 7.0")
    row[5:7] = [str(pocket), str(guide)]
    with reference.open("w", newline="") as stream:
        csv.writer(stream).writerows(rows)
    data = []
    for oil in ("VG32", "VG46"):
        design = brief()
        design.engineering.lubrication.lubricant_id = fact(f"lubricant:{oil}")
        result = build(source_files, design)
        props = result.manifest["lubricant_properties_at_work_temperature"]
        fields = []
        for option, field in ((pocket, "pocVis"), (guide, "gsVis")):
            expected = 0.0
            if option == 2:
                expected = props["dynamic_viscosity_pa_s"]
                fields.append(f"rec 10.6.{field}")
            assert value(result.payload, "rec 10.6", field) == expected
        assert result.manifest["lubricant_data_fields"] == fields
        assert result.manifest["lubricant_properties_written_to_data"] is True
        data.append(result.payload.splitlines())
    assert [a.split(b",")[0] for a, b in zip(*data, strict=True) if a != b] == [b"rec 10.6"]


def test_groove_bottoms_match_recorded_shoulders_and_effective_dimensions(source_files):
    design = brief()
    design.dimensions.d_mm = fact(80, "mm")
    design.dimensions.D_mm = fact(158.42, "mm")
    design.dimensions.B_mm = fact(41.05, "mm")
    choice = {"Dw_mm": 36.392, "Z": 7, "Dpw_mm": 119.1,
              "fi": 0.5007813538264748, "fo": 0.5283780430195237}
    prepared = build(source_files, design, choice)
    assert prepared.manifest["geometry_clearance_mm"] == .024
    assert prepared.manifest["inner_groove_diameter_mm"] == 82.71
    assert prepared.manifest["outer_groove_diameter_mm"] == 155.52
    for field, mm in (("brgBore", 80), ("brgOD", 158.42)):
        assert value(prepared.payload, "rec 4", field) == mm / 1000
    for field, mm in (("bReDia", 36.392), ("pitchDia", 119.1),
                      ("shoulderDia1", 140.96), ("shoulderDia2", 97.27)):
        assert value(prepared.payload, "rec 5A", field) == mm / 1000


def test_reference_sha_prevents_using_wrong_fixed_template(source_files):
    with pytest.raises(RoBASInputError, match="SHA-256"):
        build(source_files, profile=DGBProfile(reference_sha256="0" * 64))


@pytest.mark.parametrize("mutation,message", [
    ({"Dw_mm": 60.0}, "NONPOSITIVE_GROOVE_WALL"),
    ({"Dw_mm": 0.001}, "INVALID_SHOULDERS"),
    ({"Z": 24}, "Adjacent balls"),
    ({"fi": 0.49}, "INVALID_CURVATURE"),
    ({"Z": 12.0}, "integer"),
])
def test_invalid_candidate_blocks_before_solver(source_files, mutation, message):
    choice = candidate()
    choice.update(mutation)
    with pytest.raises(RoBASInputError, match=message):
        build(source_files, choice=choice)


def test_missing_required_user_fact_is_not_defaulted(source_files):
    draft = brief()
    draft.operating.axial_load_n = None
    with pytest.raises(RoBASInputError, match="axial_load_n"):
        build(source_files, design=draft)


def test_reference_wrong_record_count_is_rejected(source_files):
    source_files[0].write_bytes(reference_bytes() + b"rec extra,0\r\n")
    with pytest.raises(RoBASInputError, match="Expected 43 records"):
        build(source_files)


def test_optional_unmapped_moments_must_not_be_silently_ignored(source_files):
    draft = brief()
    draft.operating.moments = fact("user specified moment")
    with pytest.raises(RoBASInputError, match="moments"):
        build(source_files, design=draft)


def test_locked_and_bounded_candidate_requirements_are_respected(source_files):
    design = brief()
    design.optimization_slots.Z = OptimizationSlot(mode="locked", value=12)
    build(source_files, design=design)
    different = candidate()
    different["Z"] = 10
    with pytest.raises(RoBASInputError, match="locked"):
        build(source_files, design=design, choice=different)

    design = brief()
    design.optimization_slots.Dw_mm = OptimizationSlot(mode="bounded", bounds=(14.0, 16.0))
    build(source_files, design=design)
    outside_bounds = candidate()
    outside_bounds["Dw_mm"] = 17.0
    with pytest.raises(RoBASInputError, match="bounds"):
        build(source_files, design=design, choice=outside_bounds)


def test_uploaded_real_source_reference_when_supplied():
    """Optional integration regression; original DATA must remain outside public Git."""
    path = os.environ.get("ROBAS_DGB_REFERENCE_DATA")
    if not path:
        pytest.skip("Set ROBAS_DGB_REFERENCE_DATA to original DGB DATA.txt")
    raw = Path(path).read_bytes()
    rows, sha = _read_reference(Path(path))
    assert sha == "b6610d150b0b8b05f0d024fe0c6fb90c1d4b270d5ef20f95398d48a6aa165a0f"
    target = io.StringIO(newline="")
    csv.writer(target, lineterminator="\r\n", quoting=csv.QUOTE_MINIMAL).writerows(rows)
    assert target.getvalue().encode("utf-8") == raw
    assert rows[5][3] == "11"
    assert rows[10][1] == "0.008334"
    assert rows[10][7] == "0.05902"
    assert rows[10][8] == "0.049"
    assert rows[12][1] == "0.05892"
    assert rows[12][2] == "0.05392"
    assert rows[12][3] == "0.011"
    # Original constructor leaves this scan endpoint different from Rpm2.
    # Do not silently rewrite the untouched reference during baseline replay.
    assert rows[30][8] == "20000"
    assert rows[32][4] == "0"


def test_cli_writes_original_verified_artifacts(source_files, tmp_path):
    design = tmp_path / "brief.json"
    design.write_text(brief().model_dump_json(), encoding="utf-8")
    choice = tmp_path / "candidate.json"
    choice.write_text(json.dumps(candidate()), encoding="utf-8")
    out = tmp_path / "output"
    result = run_cli([
        "--brief", str(design),
        "--candidate", str(choice),
        "--reference-data", str(source_files[0]),
        "--resources", str(tmp_path),
        "--reference-sha256", hashlib.sha256(reference_bytes()).hexdigest(),
        "--out", str(out),
    ])
    assert result == 0
    assert (out / "DATA.txt").is_file()
    assert (out / "input_manifest.json").is_file()
    assert (out / "field_diff.json").is_file()
    payload = json.loads((out / "input_manifest.json").read_text(encoding="utf-8"))
    diff = json.loads((out / "field_diff.json").read_text(encoding="utf-8"))
    assert payload["field_count"] == 292
    assert payload["record_count"] == 39
    assert payload["life_mode"] == "builtin_default"
    assert payload["changed_fields"] == diff
    assert diff

def test_default_life_record_layout(source_files):
    result = build(source_files)
    rows = list(csv.reader(io.StringIO(result.payload.decode("utf-8"))))
    assert [row[0].strip("'") for row in rows] == [name for name, _ in BUILTIN_LAYOUT]
    assert value(result.payload, "rec 3.3", "kLifeCons") == 0
    for record in ("rec 8.6.4", "rec 8.6.5", "rec 8.6.6"):
        assert record in [row[0].strip("'") for row in rows]


def test_optional_shaft_housing_material_profile(source_files):
    profile = DGBProfile(
        shaft_material_id="material:高碳铬轴承钢",
        housing_material_id="material:中碳合金钢碳",
    )
    result = build(source_files, profile=profile)
    assert value(result.payload, "rec 8.3", "density") == 7800
    assert value(result.payload, "rec 8.4", "elasticModules") == 2e11
    assert result.manifest["inherited_material_records"] == []


def test_builder_serializes_rounded_groove_before_shoulder(source_files):
    choice = dict(candidate(), Dw_mm=15.007)
    result = build(source_files, choice=choice)
    assert value(result.payload, "rec 5A", "shoulderDia2") == pytest.approx(0.07099)
    assert value(result.payload, "rec 5A", "shoulderDia1") == pytest.approx(0.08902)

def test_candidates_use_one_fixed_exe_and_one_data_per_run(source_files, tmp_path, monkeypatch):
    from bearing_agent_system import robas_solver
    from bearing_agent_system.robas_solve import evaluate_dgb_candidate

    reference, materials, lubricant = source_files
    resources = tmp_path / "local_resources" / "RoBAS_Resources"
    catalog = resources / "Resource"
    catalog.mkdir(parents=True)
    for item in (materials, lubricant):
        item.rename(catalog / item.name)
    exe = resources / "exe" / "RoBAS_v2.exe"
    monkeypatch.setattr(robas_solver.platform, "system", lambda: "Windows")
    monkeypatch.setattr(robas_solver, "inspect_executable",
                        lambda root: {"relative_path": "exe/RoBAS_v2.exe", "sha256": "test"})
    launched = []
    def launch(program, cwd, timeout):
        assert program == exe and (cwd / "DATA.txt").is_file()
        assert not (cwd / "RoBAS_v2.exe").exists()
        launched.append(cwd)
        return subprocess.CompletedProcess([program], 408)
    monkeypatch.setattr(robas_solver, "_launch", launch)
    output = tmp_path / "runs"
    profile = DGBProfile(reference_sha256=hashlib.sha256(reference.read_bytes()).hexdigest())
    for z in (11, 12):
        result = evaluate_dgb_candidate(brief=brief(), candidate=dict(candidate(), Z=z),
                                        resources=resources, reference_data=reference,
                                        output_dir=output, profile=profile)
        folder = Path(result["run_directory"])
        assert folder.parent == output
        assert json.loads((folder / "candidate.json").read_bytes())["Z"] == z
        assert (folder / "input_manifest.json").is_file() and (folder / "brief.json").is_file()
        receipt = json.loads((folder / "solver_probe_report.json").read_bytes())
        assert receipt["exe"]["path"] == str(exe)
        assert result["process_exit_code"] == 408 and result["metrics"] is None
    assert len(set(launched)) == 2 and len(list(output.rglob("DATA.txt"))) == 2
    assert (launched[0] / "DATA.txt").read_bytes() != (launched[1] / "DATA.txt").read_bytes()
