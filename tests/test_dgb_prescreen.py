import json
from collections import Counter
from dataclasses import asdict

import pytest
from pydantic import ValidationError
from test_robas_dgb_input import brief as complete_brief
from test_robas_dgb_input import fact, source_files  # noqa: F401 (shared DATA fixture)

from bearing_agent_system.dgb_geometry import GEOMETRY_RULE_ID, derive_dgb_geometry
from bearing_agent_system.dgb_prescreen import (
    PrescreenConfig,
    PrescreenError,
    build_dgb_candidate_pool,
)
from bearing_agent_system.dgb_prescreen_cli import main
from bearing_agent_system.models import DesignBrief, OptimizationSlot, Requirement
from bearing_agent_system.robas_dgb_input import build_dgb_data, supports_dgb_data_geometry

DIMS = {"d_mm": 50, "D_mm": 110, "B_mm": 27}
FIXED = {"Dw_mm": 18.0, "Dpw_mm": 80.0, "fi": 0.52, "fo": 0.53}


def design(dims=DIMS, **locked):
    return DesignBrief(
        dimensions={k: fact(v, "mm") for k, v in dims.items()},
        optimization_slots={k: {"mode": "locked", "value": v} for k, v in locked.items()},
    )


def pool(brief, **config):
    return build_dgb_candidate_pool(brief, PrescreenConfig(**config))


def bound(field, op, value, unit=None):
    return Requirement(field=field, operator=op, value=value, unit=unit, source={"kind": "user"})


def test_repeatable_coverage_and_every_candidate_is_data_eligible():
    brief = design()
    options = dict(sampling_budget=360, output_pool_max=30, seed=7)
    records, report = pool(brief, **options)
    assert (records, report) == pool(brief, **options)
    assert report["pool_sha256"] != pool(brief, **{**options, "seed": 8})[1]["pool_sha256"]
    assert len(records) == len({r["geometry_key"] for r in records}) == 30
    assert records[0]["reference"] and report["compressed_out"] > 0
    assert set(report["unique_z_distribution"]) == set(report["selected_z_distribution"])
    assert report["generated"] == (
        report["geometry_failed"]
        + report["software_entry_failed"]
        + report["user_bound_failed"]
        + report["duplicates"]
        + report["unique"]
    )
    assert report["attempts"] == report["generated"] + report["conditional_empty"]
    assert (
        sum(report["primary_rejections"].values())
        == report["attempts"] - report["unique"] - report["duplicates"]
    )
    for rec in records:
        geo = derive_dgb_geometry(DIMS, rec["raw_candidate"])
        assert asdict(geo) == rec["effective_geometry"]
        assert supports_dgb_data_geometry(geo)
        assert geo.rule_id == GEOMETRY_RULE_ID and geo.cage.inner_diameter_pocket_bridge_mm > 0
        assert rec["manufacturing_status"] == "UNVERIFIED" and rec["standard_ball_match"] is None


def test_integer_strata_include_seven_eight_nine_without_filling_angle_gate():
    brief = design(**FIXED)
    brief.optimization_slots.Z = OptimizationSlot(mode="bounded", bounds=(6.2, 9.8))
    records, report = pool(brief, sampling_budget=50)
    assert {r["raw_candidate"]["Z"] for r in records} == {7, 8, 9}
    assert all(type(r["raw_candidate"]["Z"]) is int for r in records)
    assert report["stop_reason"] == "SPACE_EXHAUSTED" and report["generated"] == 3


def test_historical_reference_outside_default_curvature_window():
    records, report = pool(design({"d_mm": 40, "D_mm": 68, "B_mm": 15}), sampling_budget=1)
    assert report["reference_status"] == "INCLUDED"
    geo = records[0]["effective_geometry"]
    assert geo["fi"] == 0.51 and geo["cage"]["inside_diameter_mm"] == 53.92
    assert geo["c0_geometry_clearance_mm"] == 0.013


def test_user_bounds_override_heuristics_and_all_constraints_are_reported():
    brief = design(fo=0.51)
    brief.optimization_slots.fi = OptimizationSlot(mode="bounded", bounds=(0.55, 0.57))
    brief.requirements.geometric_bounds = [
        bound("dimensions.D_mm", "<=", 11, "cm"),
        bound("optimization_slots.fi", ">", 0.56),
    ]
    brief.requirements.constraints = [bound("life_h", ">=", 1000, "h")]
    records, report = pool(brief, fi_window=(0.52, 0.53), sampling_budget=20)
    assert records and report["reference_status"] == "OUTSIDE_REQUESTED_BOUNDS"
    assert all(
        r["raw_candidate"]["fo"] == 0.51 and 0.56 < r["raw_candidate"]["fi"] <= 0.57
        for r in records
    )
    assert report["performance_status"] == "NOT_EVALUATED"
    assert report["deferred_constraints"][0]["value"] == 1000


@pytest.mark.parametrize(
    ("name", "value", "code"),
    [
        ("Dw_mm", 18.0004, "LOCKED_VALUE_PRECISION_CONFLICT"),
        ("Dpw_mm", 80.001, "LOCKED_VALUE_PRECISION_CONFLICT"),
        ("Z", 7.2, "INVALID_BALL_COUNT"),
        ("Z", 0, "NO_VALID_Z"),
    ],
)
def test_conflicting_lock_is_never_rewritten(name, value, code):
    with pytest.raises(PrescreenError) as info:
        pool(design(**{name: value}))
    assert info.value.code == code


@pytest.mark.parametrize(
    ("field", "op", "value", "unit", "error"),
    [
        ("dimensions.B_mm", "<", 27, "mm", "DIMENSION_BOUND_CONFLICT"),
        ("ambiguous height", ">", 4, "mm", "UNSUPPORTED_GEOMETRIC_BOUND"),
        ("dimensions.d_mm", ">", 4, "rpm", "UNSUPPORTED_GEOMETRIC_BOUND"),
        ("fi", "text", "large", None, "UNSUPPORTED_GEOMETRIC_BOUND"),
    ],
)
def test_conflicting_or_uninterpretable_hard_bounds_block(field, op, value, unit, error):
    brief = design()
    brief.requirements.geometric_bounds = [bound(field, op, value, unit)]
    with pytest.raises(PrescreenError) as info:
        pool(brief)
    assert info.value.code == error


def test_dimensions_must_be_confirmed_and_finite():
    brief = design()
    brief.dimensions.B_mm.confirmed = False
    with pytest.raises(PrescreenError, match="DIMENSION_NOT_CONFIRMED"):
        pool(brief)
    for v in (float("nan"), float("inf")):
        with pytest.raises(PrescreenError, match="INVALID_DIMENSION"):
            pool(design({**DIMS, "d_mm": v}))
        with pytest.raises(ValidationError):
            PrescreenConfig(dw_window_mm=(1.0, v))


@pytest.mark.parametrize(
    ("dims", "choice", "code"),
    [
        (DIMS, {**FIXED, "Dpw_mm": 68.72, "Z": 8}, "EMPTY_DPW_INTERVAL"),
        (DIMS, {**FIXED, "Z": 18}, "NO_VALID_Z"),
        (
            DIMS,
            {**FIXED, "Dpw_mm": 77.95, "Dw_mm": 15.0, "Z": 16},
            "SOURCE_POCKET_BRIDGE_NONPOSITIVE",
        ),
    ],
)
def test_rejection_reports_first_real_failure(dims, choice, code):
    records, report = pool(design(dims, **choice))
    assert records == [] and report["primary_rejections"] == {code: 1}
    assert report["first_reason_examples"][code] and report["multi_reason_counts"] is None


def test_catalog_enumerates_nominal_diameters_and_keeps_separate_reference(tmp_path):
    catalog = tmp_path / "BallDB.csv"
    catalog.write_text("diameter(mm)\n14.2\n16\n", encoding="utf-8-sig")
    cfg = PrescreenConfig(dw_window_mm=(14, 17), sampling_budget=80, output_pool_max=100)
    records, report = build_dgb_candidate_pool(design(), cfg, catalog)
    assert {r["standard_ball_match"] for r in records} == {True, False}
    assert {r["raw_candidate"]["Dw_mm"] for r in records if r["standard_ball_match"]} == {14.2, 16}
    assert report["catalog_size"] == 2


def test_quantized_duplicates_and_raw_bounds_are_preserved():
    brief = design(Z=8, Dpw_mm=80.0, fi=0.52, fo=0.53)
    brief.optimization_slots.Dw_mm = OptimizationSlot(mode="bounded", bounds=(17.9999, 18.0001))
    records, report = pool(brief, sampling_budget=15)
    assert len(records) == 1 and report["duplicates"] == report["generated"] - 1 == 8
    assert records[0]["effective_geometry"]["ball_diameter_mm"] == 18
    assert records[0]["raw_candidate"]["Dw_mm"] != 18
    brief.optimization_slots.Dw_mm = OptimizationSlot(mode="bounded", bounds=(18.0001, 18.0002))
    records, report = pool(brief, sampling_budget=5)
    assert not records and report["user_bound_failed"] == 5


def test_attempt_limit_for_empty_conditional_domain():
    records, report = pool(design(Dpw_mm=55.0), dw_window_mm=(17, 19), max_attempts=6)
    assert not records and report["conditional_empty"] == 6
    assert report["stop_reason"] == "MAX_ATTEMPTS" and report["generated"] == 0


def test_cli_writes_only_pool_and_report(tmp_path):
    brief, config = tmp_path / "brief.json", tmp_path / "config.json"
    brief.write_text(design().model_dump_json(), encoding="utf-8")
    config.write_text('{"sampling_budget":16,"output_pool_max":4}', encoding="utf-8")
    dest = tmp_path / "out"
    assert main(["--brief", str(brief), "--config", str(config), "--out", str(dest)]) == 0
    rows = [json.loads(s) for s in (dest / "prescreen_candidates.jsonl").read_bytes().splitlines()]
    report = json.loads((dest / "prescreen_report.json").read_bytes())
    assert (
        len(rows) == 4
        and Counter(str(r["raw_candidate"]["Z"]) for r in rows) == report["selected_z_distribution"]
    )
    assert len(list(dest.iterdir())) == 2


def test_selected_raw_candidate_builds_39_data_rows_offline(source_files):  # noqa: F811
    brief = complete_brief()
    brief.optimization_slots.fo = OptimizationSlot(mode="locked", value=0.51)
    records, _ = pool(brief, sampling_budget=20, output_pool_max=4)
    ref, materials, oil = source_files
    result = build_dgb_data(
        brief=brief,
        candidate=records[0]["raw_candidate"],
        reference_data=ref,
        material_csv=materials,
        lubricant_csv=oil,
    )
    assert len(result.payload.splitlines()) == 39


def test_one_sided_user_limit_can_extend_past_default_exploration_window():
    brief = design(fo=0.54)
    brief.requirements.geometric_bounds = [bound("fi", ">=", 0.60)]
    records, report = pool(brief, sampling_budget=30)
    assert records and report["search_windows"]["fi"][0] == 0.60
    assert all(r["raw_candidate"]["fi"] >= 0.60 for r in records)


def test_prescreen_reports_source_geometry_domain_error(monkeypatch):
    # OPT-01 directly tests the invalid asin domain. Here verify propagation from
    # its evaluator; invalid primitive diameters need not be physically reachable.
    from bearing_agent_system import dgb_geometry

    def invalid_domain(inside_mm, pocket_mm, z):
        raise dgb_geometry.DGBGeometryError(
            "SOURCE_POCKET_BRIDGE_DOMAIN", "invalid cage pocket ratio"
        )

    monkeypatch.setattr(dgb_geometry, "_inner_diameter_pocket_bridge_mm", invalid_domain)
    records, report = pool(design(**FIXED, Z=8))
    assert records == [] and report["primary_rejections"] == {"SOURCE_POCKET_BRIDGE_DOMAIN": 1}
    assert report["geometry_failed"] == 1


def test_locked_float_integer_count_is_not_coerced():
    with pytest.raises(PrescreenError, match="INVALID_BALL_COUNT"):
        pool(design(Z=8.0))


def test_fully_locked_reference_is_tested_once():
    records, report = pool(design(Dw_mm=15.0, Z=12, Dpw_mm=80.0, fi=0.52, fo=0.54))
    assert records[0]["reference"]
    assert report["generated"] == report["attempts"] == 1 and report["duplicates"] == 0
    assert report["stop_reason"] == "SPACE_EXHAUSTED"


def test_search_covers_off_center_pitch_and_independent_curvatures():
    records, _ = pool(design(), seed=11, sampling_budget=180, output_pool_max=60)
    raw = [r["raw_candidate"] for r in records]
    assert min(c["Dpw_mm"] for c in raw) < 80 < max(c["Dpw_mm"] for c in raw)
    assert any(c["fi"] > c["fo"] for c in raw) and any(c["fi"] < c["fo"] for c in raw)
    for r in records:
        g = r["effective_geometry"]
        assert g["pitch_diameter_mm"] > g["bore_d_mm"] + 2 * g["fi"] * g["ball_diameter_mm"]
        assert g["pitch_diameter_mm"] < g["outside_d_mm"] - 2 * g["fo"] * g["ball_diameter_mm"]


@pytest.mark.parametrize(
    ("bounds", "expected"),
    [
        ((80.4, 81.2), [80.8]),
        ((80.403, 80.411), [80.41]),
        ((80.001, 80.009), []),
        ((79.5, 82.0), [80.0, 82.0]),
    ],
)
def test_pitch_grid_uses_source_precision_only_when_regular_lattice_misses(bounds, expected):
    brief = design(Dw_mm=18, fi=0.52, fo=0.53, Z=8)
    brief.optimization_slots.Dpw_mm = OptimizationSlot(mode="bounded", bounds=bounds)
    rows, report = pool(brief)
    assert sorted(r["raw_candidate"]["Dpw_mm"] for r in rows) == expected
    assert report["grid"]["midpoint_count"] == int(len(expected) == 1)
    assert report["primary_rejections"] == ({} if expected else {"NO_REPRESENTABLE_DPW": 1})


def test_pitch_fallback_respects_strict_user_bound():
    brief = design(Dw_mm=18, fi=0.52, fo=0.53, Z=8)
    brief.requirements.geometric_bounds = [
        bound("Dpw_mm", ">", 80.80, "mm"), bound("Dpw_mm", "<", 80.82, "mm")
    ]
    rows, _ = pool(brief)
    assert [r["raw_candidate"]["Dpw_mm"] for r in rows] == [80.81]


@pytest.mark.parametrize(("step", "levels"), [(0.02, 4), (0.01, 7)])
def test_catalog_grid_exhaustive_curvatures_width_and_material(tmp_path, step, levels):
    brief = design(Dpw_mm=80, Z=8)
    brief.engineering.materials.ball_id = fact("material:GCr15", None)
    catalog = tmp_path / "balls.csv"
    catalog.write_text("diameter(mm)\n9\n17.4625\n19.05\n24.60625\n25\n")
    cfg = PrescreenConfig(curvature_step=step, output_pool_max=200)
    rows, report = build_dgb_candidate_pool(brief, cfg, catalog)
    assert report["diameters_in_window_mm"] == [17.4625, 19.05, 24.60625, 25]
    assert report["width_rejected_mm"] == [24.60625, 25]
    assert report["diameters_after_width_mm"] == [17.4625, 19.05]
    assert report["generated"] == report["selected"] == 2 * levels**2
    assert report["stop_reason"] == "SPACE_EXHAUSTED"
    assert all(r["standard_ball_match"] and r["ball_material_id"] == "material:GCr15" for r in rows)
    assert {r["raw_candidate"]["Dw_mm"] for r in rows} == {17.4625, 19.05}
    assert report["material_size_availability"] == "UNVERIFIED"
    assert report["geometry_rule_id"] == GEOMETRY_RULE_ID
    assert report["prescreen_rule_id"] == "dgb-prescreen-grid-v2"


def test_width_equal_to_b_prevents_proposing_the_entire_diameter():
    rows, report = pool(design({**DIMS, "B_mm": 20.7}, **FIXED, Z=8))
    assert not rows and report["generated"] == 0
    assert report["width_rejected_mm"] == [18] and report["diameters_after_width_mm"] == []


def test_cli_finds_local_catalog_and_does_not_substitute_when_window_has_no_match(
    tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    catalog = tmp_path / "local_resources/RoBAS_Resources/Resource/BallDB.csv"
    catalog.parent.mkdir(parents=True)
    catalog.write_text("diameter(mm)\n30\n")
    brief = tmp_path / "brief.json"
    brief.write_text(design(Z=8).model_dump_json())
    assert main(["--brief", str(brief), "--out", "run"]) == 0
    report = json.loads((tmp_path / "run/prescreen_report.json").read_text())
    assert report["diameter_source"] == "CATALOG"
    assert not report["diameters_in_window_mm"] and report["generated"] == 0
