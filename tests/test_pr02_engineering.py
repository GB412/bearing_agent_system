import json
from itertools import product
from math import pi
from pathlib import Path

import pytest
from pydantic import ValidationError

from bearing_agent_system import engineering_evaluation as evaluation
from bearing_agent_system.design_space import (
    DesignSpaceError,
    RouteOptimizationProblem,
    approve_soft_bound,
    build_engineering_space,
    build_route_problem,
    checked_geometry,
    coarse_sample,
)
from bearing_agent_system.design_task import CandidateParameters, DesignTaskBrief, Interval
from bearing_agent_system.dgb_geometry import DGBGeometryError, derive_dgb_geometry
from bearing_agent_system.lubrication import viscosity_ratio
from bearing_agent_system.physical_metrics import SUPPORT_METRICS, robas_metrics
from bearing_agent_system.robas_dgb_input import supports_dgb_data_geometry
from examples.pr02_engineering_acceptance import gearbox_task, route_problem


def _task(**updates):
    data = gearbox_task().model_dump(mode="json")
    data["performance_requirements"].update(updates)
    return DesignTaskBrief.model_validate(data)


def _rebuild(problem, **updates):
    return build_route_problem(
        problem.task, problem.route,
        **({"omega_llm": problem.omega_llm,
            "recommendation_source": problem.recommendation_source,
            "stage_control": problem.stage_control} | updates),
    )


def test_space_preserves_soft_limit_and_authorized_expansion():
    task = gearbox_task()
    data = task.model_dump(mode="json")
    data["envelope_specs"]["D_mm"].update(
        lower=98, upper=100, absolute_bounds={"lower": 98, "upper": 112},
    )
    data["performance_requirements"]["constraints"][0]["threshold"] = 112
    original = DesignTaskBrief.model_validate(data)
    before = route_problem(original, "all-steel")
    wider = approve_soft_bound(original, "D_mm", Interval(lower=98, upper=112),
                               approval_source="Explicit user approval to 112 mm")
    after = route_problem(wider, "all-steel")
    assert before.omega_hard.bounds["D_mm"] == Interval(lower=98, upper=100)
    assert after.omega_hard.bounds["D_mm"] == Interval(lower=98, upper=112)
    assert after.omega_init.bounds["D_mm"] == Interval(lower=107, upper=110)
    assert after.task.envelope_specs["D_mm"].absolute_bounds == Interval(lower=98, upper=112)
    assert any("retained legal domain" in note for note in before.recommendation_notes)
    with pytest.raises(DesignSpaceError, match="not a user soft bound"):
        approve_soft_bound(task, "d_mm", Interval(lower=49, upper=52), approval_source="test")
    with pytest.raises(DesignSpaceError, match="exceed the absolute bounds"):
        approve_soft_bound(original, "D_mm", Interval(lower=98, upper=113),
                           approval_source="Request exceeds the installation limit")
    data["envelope_specs"]["D_mm"]["upper"] = 113
    with pytest.raises(ValidationError, match="exceed the absolute bounds"):
        DesignTaskBrief.model_validate(data)


def test_single_operating_point_and_permissions():
    task = gearbox_task()
    data = task.model_dump(mode="json")
    data["operating_cases"].append(data["operating_cases"][0] | {"case_id": "second"})
    with pytest.raises(ValidationError, match="operating_cases"):
        DesignTaskBrief.model_validate(data)
    data = task.model_dump(mode="json")
    data["route_choices"]["ball_material_id"].update(
        authority="USER_FIXED", allowed_values=["material:100Cr6-IBC"])
    with pytest.raises(DesignSpaceError, match="ball_material_id"):
        route_problem(DesignTaskBrief.model_validate(data), "hybrid")
    data = task.model_dump(mode="json")
    data["envelope_specs"]["d_mm"]["upper"] = 51
    with pytest.raises(ValidationError, match="USER_FIXED"):
        DesignTaskBrief.model_validate(data)
    with pytest.raises(ValidationError, match="extra"):
        Interval.model_validate({"lower": 1, "upper": 2, "rpm": 6000})


def test_integer_domain_rounded_locks_and_geometry_fallback():
    problem = route_problem(gearbox_task(), "all-steel")
    recommended = _rebuild(problem, omega_llm={
        "Z": Interval(lower=6.1, upper=6.9), "d_mm": Interval(lower=51, upper=52),
    })
    assert recommended.omega_init.bounds["Z"] == problem.omega_hard.bounds["Z"]
    assert len(recommended.recommendation_notes) == 2
    data = problem.task.model_dump(mode="json")
    data["internal_specs"]["Z"].update(lower=6.1, upper=6.9, authority="USER_BOUNDED")
    with pytest.raises(DesignSpaceError, match="solver precision"):
        route_problem(DesignTaskBrief.model_validate(data), "all-steel")
    data = problem.task.model_dump(mode="json")
    data["envelope_specs"]["d_mm"].update(lower=50.001, upper=50.001)
    with pytest.raises(DesignSpaceError, match="solver precision"):
        route_problem(DesignTaskBrief.model_validate(data), "all-steel")
    data = problem.task.model_dump(mode="json")
    data["internal_specs"]["Dpw_mm"].update(lower=70, upper=82, authority="USER_BOUNDED")
    data["internal_specs"]["Dw_mm"]["authority"] = "USER_BOUNDED"
    data["internal_specs"]["fi"]["authority"] = "USER_BOUNDED"
    data["internal_specs"]["fo"]["authority"] = "USER_BOUNDED"
    wide = route_problem(DesignTaskBrief.model_validate(data), "all-steel")
    obstructed = _rebuild(wide, omega_llm={
        "Dpw_mm": Interval(lower=76.5, upper=76.5), "Dw_mm": Interval(lower=22.5, upper=22.5),
    })
    batch = coarse_sample(obstructed)
    assert batch.space_used == "OMEGA_HARD" and batch.candidates
    assert batch == coarse_sample(obstructed)
    with pytest.raises(DGBGeometryError):
        checked_geometry(batch.candidates[0].model_copy(update={"Dpw_mm": 76.5, "Dw_mm": 22.5}),
                         wide.omega_hard)


def _geometry(outside, width, ball, pitch, *, bore=50.0, count=6, fi=0.52, fo=0.52, free=0):
    return CandidateParameters(d_mm=bore, D_mm=outside, B_mm=width, Dw_mm=ball, Dpw_mm=pitch,
                               Z=count, fi=fi, fo=fo, free_clearance_um=free)


@pytest.mark.parametrize(("field", "lo", "hi"), [("fi", 0.505, 0.520), ("fo", 0.515, 0.530)])
def test_curvature_respects_authority_and_clips_only_the_recommendation(field, lo, hi):
    data = gearbox_task().model_dump()
    spec = data["internal_specs"][field]
    spec.update(lower=lo - 0.001, upper=hi - 0.002, authority="USER_BOUNDED")
    task = DesignTaskBrief.model_validate(data)
    problem = _rebuild(route_problem(task, "m50"), omega_llm={field: Interval(lower=lo + 0.001, upper=0.64)})
    assert problem.omega_hard.bounds[field] == Interval(lower=lo, upper=hi - 0.002)
    assert problem.omega_init.bounds[field] == Interval(lower=lo + 0.001, upper=hi - 0.002)
    assert task.internal_specs[field].lower == lo - 0.001

    for value in (lo, hi, lo - 0.001, hi + 0.001):
        spec.update(lower=value, upper=value, authority="USER_FIXED")
        fixed = DesignTaskBrief.model_validate(data)
        if value in (lo, hi):
            assert build_engineering_space(fixed).bounds[field] == Interval(lower=value, upper=value)
        else:
            with pytest.raises(DesignSpaceError, match=field):
                build_engineering_space(fixed)


def test_robas_ball_limit_and_user_bounds_are_intersected():
    data = gearbox_task().model_dump(mode="json")
    data["internal_specs"]["Z"].update(lower=39, upper=42, authority="USER_BOUNDED")
    space = build_engineering_space(DesignTaskBrief.model_validate(data))
    assert space.bounds["Z"] == Interval(lower=39, upper=40)
    data["internal_specs"]["Z"].update(lower=41, upper=41, authority="USER_FIXED")
    with pytest.raises(DesignSpaceError, match="Z: empty interval"):
        build_engineering_space(DesignTaskBrief.model_validate(data))

    # Archived boundary control 1c0556f passed the other DATA geometry checks at Z=40.
    point = _geometry(154.25, 40.4, 7.892, 145.6, bore=80, count=40,
                      fi=1.4684799999834288, fo=0.5316099837252266)
    dims = point.model_dump(include={"d_mm", "D_mm", "B_mm"})
    geometry = point.model_dump(include={"Dw_mm", "Z", "Dpw_mm", "fi", "fo"})
    assert supports_dgb_data_geometry(derive_dgb_geometry(dims, geometry))
    with pytest.raises(ValidationError, match="Z"):
        CandidateParameters.model_validate(point.model_dump() | {"Z": 41})
    with pytest.raises(DGBGeometryError, match="INVALID_BALL_COUNT"):
        derive_dgb_geometry(dims, geometry | {"Z": 41})


def test_agent_recommendations_are_not_permission_limits():
    task = gearbox_task()
    problem = route_problem(task, "all-steel")
    assert problem.omega_llm["Dw_mm"] == Interval(lower=22, upper=22.5)
    assert "Dw_mm" not in problem.omega_hard.discrete_values
    assert problem.omega_init.discrete_values["Dw_mm"] == (22, 22.5)
    outside_recommendation = _geometry(109, 27, 20, 76)
    checked_geometry(outside_recommendation, problem.omega_hard)
    with pytest.raises(DesignSpaceError, match="outside the active domain"):
        checked_geometry(outside_recommendation, problem.omega_init)
    data = task.model_dump(mode="json")
    data["internal_specs"]["Dw_mm"]["authority"] = "USER_BOUNDED"
    fixed_choices = route_problem(DesignTaskBrief.model_validate(data), "all-steel")
    assert fixed_choices.omega_hard.discrete_values["Dw_mm"] == (22, 22.5)
    assert fixed_choices.omega_hard.bounds["d_mm"] == Interval(lower=50, upper=50)
    with pytest.raises(DesignSpaceError, match="outside the active domain"):
        checked_geometry(outside_recommendation, fixed_choices.omega_hard)


def test_engineering_domains_rebuild_after_outer_diameter_and_width_approval():
    data = gearbox_task().model_dump(mode="json")
    data["internal_specs"] = {}
    data["envelope_specs"]["D_mm"].update(
        lower=98, upper=100, absolute_bounds={"lower": 98, "upper": 112},
    )
    data["envelope_specs"]["B_mm"].update(
        lower=24, upper=27, authority="USER_SOFT_BOUND", absolute_bounds={"lower": 24, "upper": 35},
    )
    data["performance_requirements"]["constraints"][0]["threshold"] = 112
    original = DesignTaskBrief.model_validate(data)
    before = build_engineering_space(original)
    wider = approve_soft_bound(original, "D_mm", Interval(lower=98, upper=112),
                               approval_source="Controlled 112 mm outer diameter study")
    after = build_engineering_space(wider)
    assert after.bounds["Dw_mm"].upper > before.bounds["Dw_mm"].upper
    assert after.bounds["Dpw_mm"].upper > before.bounds["Dpw_mm"].upper
    assert after.bounds["Z"] == Interval(lower=3, upper=40)
    assert after.bounds["free_clearance_um"] == Interval(lower=6, upper=36)
    with pytest.raises(DesignSpaceError, match="not a user soft bound"):
        approve_soft_bound(original, "Dw_mm", Interval(lower=1, upper=31), approval_source="Test")
    original_point = _geometry(100, 27, 18, 74, free=10)
    assert checked_geometry(original_point, before) == checked_geometry(original_point, after)
    for point, projected in [(_geometry(112, 27, 24, 80, free=10), "Dw_mm"),
                             (_geometry(112, 27, 8, 101, free=10), "Dpw_mm")]:
        assert getattr(point, projected) > before.bounds[projected].upper
        checked_geometry(point, after)
    taller = approve_soft_bound(wider, "B_mm", Interval(lower=24, upper=35),
                                approval_source="Controlled width study")
    after_width = build_engineering_space(taller)
    assert after_width.bounds["Dw_mm"].upper > after.bounds["Dw_mm"].upper
    checked_geometry(_geometry(112, 35, 25, 81, free=10), after_width)
    checked_geometry(original_point, after_width)
    with pytest.raises(DesignSpaceError, match="d_mm"):
        checked_geometry(original_point.model_copy(update={"d_mm": 51}), after_width)

    data["internal_specs"] = {
        "Dw_mm": {"lower": 18, "upper": 18, "authority": "USER_FIXED", "source": "Ball lock"},
        "Dpw_mm": {"lower": 73, "upper": 75, "authority": "USER_BOUNDED", "source": "Pitch range"},
    }
    locked = approve_soft_bound(DesignTaskBrief.model_validate(data), "D_mm",
                                Interval(lower=98, upper=112), approval_source="Housing approval")
    locked_space = build_engineering_space(locked)
    assert locked_space.bounds["Dw_mm"] == Interval(lower=18, upper=18)
    assert locked_space.bounds["Dpw_mm"] == Interval(lower=73, upper=75)


@pytest.mark.parametrize(("d", "low", "cn_high", "c3_high"), [
    (10, 2, 13, 23), (10.01, 3, 18, 25), (30, 5, 20, 28), (50, 6, 23, 36),
    (50.01, 8, 28, 43), (80, 10, 30, 51), (199.99, 25, 71, 117),
])
def test_bore_specific_clearance_window(d, low, cn_high, c3_high):
    data = gearbox_task().model_dump()
    data["envelope_specs"]["d_mm"].update(lower=d, upper=d)
    data["envelope_specs"]["D_mm"].update(lower=d + 55, upper=d + 60, absolute_bounds=None)
    data["internal_specs"] = {}
    problem = route_problem(DesignTaskBrief.model_validate(data), "m50")
    assert problem.omega_hard.bounds["free_clearance_um"] == Interval(lower=low, upper=c3_high)
    assert problem.omega_init.bounds["free_clearance_um"] == Interval(lower=low, upper=cn_high)
    obsolete = _rebuild(problem, omega_llm=problem.omega_llm | {"free_clearance_um": Interval(lower=0, upper=1)})
    assert obsolete.recommendation_notes and obsolete.omega_init == problem.omega_init


def test_variable_bore_uses_effective_size_and_preserves_explicit_play():
    data = gearbox_task().model_dump()
    data["envelope_specs"]["d_mm"].update(lower=49, upper=51, authority="USER_BOUNDED")
    data["internal_specs"] = {}
    problem = route_problem(DesignTaskBrief.model_validate(data), "m50")
    point = _geometry(109, 27, 18, 78, bore=50.004, free=6)
    checked_geometry(point, problem.omega_hard)
    with pytest.raises(DesignSpaceError, match="free_clearance_um"):
        checked_geometry(point.model_copy(update={"d_mm": 50.006}), problem.omega_hard)
    c3 = _rebuild(problem, omega_llm={"free_clearance_um": Interval(lower=30, upper=43)})
    checked_geometry(point.model_copy(update={"free_clearance_um": 32}), c3.omega_init)
    with pytest.raises(DesignSpaceError, match="free_clearance_um"):
        checked_geometry(point.model_copy(update={"free_clearance_um": 40}), c3.omega_init)
    data["internal_specs"]["free_clearance_um"] = dict(lower=2, upper=4, authority="USER_BOUNDED", source="test")
    explicit = route_problem(DesignTaskBrief.model_validate(data), "m50")
    assert explicit.omega_init.bounds["free_clearance_um"] == Interval(lower=2, upper=4)
    checked_geometry(point.model_copy(update={"free_clearance_um": 3}), explicit.omega_hard)


def test_wall_limits_follow_rounded_grooves_and_geometry_clearance():
    # Web candidate d6dc35cd: both walls positive, but only 0.545 mm on the outside.
    point = _geometry(105.95, 27.06, 19.858, 84.99, count=7, fi=0.51901, fo=0.527692)
    point = point.model_copy(update={"free_clearance_um": 4.5})
    data = gearbox_task().model_dump()
    data["clearance_study_bounds_um"] = Interval(lower=0, upper=5)
    del data["internal_specs"]["free_clearance_um"]
    hard = build_engineering_space(DesignTaskBrief.model_validate(data))
    for pitch in (84.99, 82.10, 73.83):
        with pytest.raises(DGBGeometryError, match="INSUFFICIENT_GROOVE_WALL"):
            checked_geometry(point.model_copy(update={"Dpw_mm": pitch}), hard)
    for pitch in (73.84, 78, 82.09):
        checked_geometry(point.model_copy(update={"Dpw_mm": pitch}), hard)
    # Equality is legal, with C0 = 0.017 mm independent of free clearance.
    for pitch in (74, 80.98):
        g = checked_geometry(_geometry(105, 27, 20, pitch), hard)
        assert min(g.inner_wall_mm, g.outer_wall_mm) == 2


def test_projections_keep_geometries_accepted_by_source_rules_after_rounding():
    data = gearbox_task().model_dump(mode="json")
    data["internal_specs"] = {}
    data["envelope_specs"]["d_mm"].update(lower=9.99, upper=50, authority="USER_BOUNDED")
    data["envelope_specs"]["D_mm"].update(
        lower=98, upper=112, absolute_bounds={"lower": 98, "upper": 112},
    )
    data["envelope_specs"]["B_mm"].update(lower=24, upper=35)
    hard = build_engineering_space(DesignTaskBrief.model_validate(data))
    legal = 0
    for bore, outside, width, ball, pitch, count, fi in product(
        (9.996, 20, 50), (98.002, 111.998), (24.001, 34.999), (7.9996, 20.0004, 29),
        (38.996, 73.996, 101.004), (3, 6, 10), (0.505, 0.515, 0.520),
    ):
        candidate = _geometry(outside, width, ball, pitch, bore=bore, count=count, fi=fi, free=10)
        values = candidate.model_dump()
        try:
            geometry = derive_dgb_geometry(values, values)
        except DGBGeometryError:
            continue
        if supports_dgb_data_geometry(geometry):
            if min(geometry.inner_wall_mm, geometry.outer_wall_mm) < geometry.ball_diameter_mm / 10:
                with pytest.raises(DGBGeometryError, match="INSUFFICIENT_GROOVE_WALL"):
                    checked_geometry(candidate, hard)
                continue
            assert checked_geometry(candidate, hard) == geometry
            legal += 1
    assert legal >= 30


@pytest.mark.parametrize(("space", "section", "field", "value"), [
    ("omega_hard", "bounds", "d_mm", {"lower": 49, "upper": 51}),
    ("omega_hard", "bounds", "D_mm", {"lower": 105, "upper": 115}),
    ("omega_hard", "discrete_values", "Dw_mm", (22, 22.25, 22.5)),
    ("omega_init", "bounds", "Z", {"lower": 6, "upper": 7}),
])
def test_problem_constructor_and_restore_reject_tampered_spaces(space, section, field, value):
    task = gearbox_task()
    problem = route_problem(task, "all-steel")
    assert RouteOptimizationProblem.restore(problem.model_dump(), task=task) == problem
    snapshot = problem.model_dump()
    snapshot[space][section][field] = value
    with pytest.raises(ValidationError, match="spaces differ"):
        RouteOptimizationProblem(**snapshot)
    with pytest.raises(ValidationError, match="spaces differ"):
        RouteOptimizationProblem.restore(snapshot, task=task)


def test_restore_checks_route_permissions_against_original_task():
    task = gearbox_task()
    data = task.model_dump(mode="json")
    data["route_choices"]["ball_material_id"].update(
        authority="USER_FIXED", allowed_values=["material:100Cr6-IBC"],
    )
    fixed = DesignTaskBrief.model_validate(data)
    snapshot = route_problem(fixed, "all-steel").model_dump()
    snapshot["route"]["discrete_config"]["ball_material_id"] = "material:Si3N4-JTEKT"
    with pytest.raises(ValidationError, match="conflicts with task choice ball_material_id"):
        RouteOptimizationProblem.restore(snapshot, task=fixed)
    changed = route_problem(task, "hybrid").model_dump()
    with pytest.raises(DesignSpaceError, match="differs from the authoritative task"):
        RouteOptimizationProblem.restore(changed, task=fixed)


def _observations(power, life):
    stress = {"value": 1200, "unit": "MPa", "status": "VALID"}
    load = {"value": 10, "unit": "N", "status": "VALID"}
    film = {"value": 92.3, "unit": "degC", "status": "VALID", "line": 13}
    contact = {"stress": stress, "load": load, "film_temperature": film}
    return {
        "rolling_element_count": 1,
        "contacts": [{"rolling_element": 1, "line": 11, "outer": contact, "inner": contact}],
        "summary": {
            "total_power_loss": {"value": power, "unit": "W", "status": "VALID", "line": 41},
            "internal_clearance": {"value": -2e-5, "unit": "m", "status": "VALID"},
            "churning_loss_fraction": {"value": 0.1, "unit": "1", "status": "VALID"},
            "film_ratio_at_heaviest_loaded_element": {"metrics": {}},
        },
        "model_tables": [
            {"id": "basic_life", "rows": [
                {"model": model, "line": line, "metrics": {
                    "bearing": {"value": value, "unit": "h", "status": "VALID"},
                }} for model, line, value in (
                    ("Original LP", 100, life * 3), ("Current LP", 101, life),
                    ("GZ", 102, life * 2), ("IH", 103, 9.999e99),
                )
            ]},
            {"id": "modified_life", "rows": [
                {"model": "Current LP", "line": 110, "metrics": {
                    "tallian_bearing": {"value": life / 2, "unit": "h", "status": "VALID"},
                }},
                {"model": "GZ", "line": 111, "metrics": {
                    "tallian_bearing": {"value": 9.999e99, "unit": "h", "status": "VALID"},
                    "stle_bearing": {"value": life * 1.5, "unit": "h", "status": "VALID"},
                }},
            ]},
        ],
    }


@pytest.fixture
def sample_solver(tmp_path, monkeypatch):
    settings = evaluation.PhysicalRunSettings(
        resources=tmp_path, reference_data=tmp_path / "unused", output_dir=tmp_path,
    )
    calls = []

    def run(*, point, **_):
        calls.append(point)
        folder = tmp_path / str(len(calls))
        folder.mkdir()
        nominal = point.inner_speed_rpm == 6000
        failed = point.profile.free_clearance_um == 25
        report = {"run_directory": str(folder), "convergence_status": "UNKNOWN",
                  "input_sha256": "test", "process_exit_code": 408 if failed else 0,
                  "process_status": "EXITED_NONZERO" if failed else "EXITED_ZERO",
                  "output_validity": "UNVERIFIED" if failed else "VALID_CORE",
                  "status": "PROCESS_NONZERO_EXIT" if failed else "PARSED"}
        if failed:
            report["issue_type"] = "HG1S_ARRAY_BOUNDS"
        else:
            (folder / "parsed_results.json").write_text(
                json.dumps(_observations(15 if not nominal else point.dimensions["B_mm"] * 2,
                                         point.dimensions["B_mm"] * (80 if nominal else 100))),
                encoding="utf-8",
            )
        return report

    monkeypatch.setattr(evaluation, "evaluate_dgb_point", run)
    return settings, calls


def _number_objective(metric, direction, **options):
    return {"metric": metric, "direction": direction, "scope": "RESEARCH",
            "preference_source": "test", **options}


def _research_limit(metric, unit, operator, threshold):
    return {"constraint_id": metric, "metric": metric, "unit": unit, "operator": operator,
            "threshold": threshold, "verifiable_by_robas": True, "scope": "RESEARCH",
            "source": "Declared model threshold"}


def test_fixed_model_life_and_power_form_a_model_verified_pareto_front(sample_solver):
    settings, _ = sample_solver
    life = "life_current_lp_basic_h"
    task = _task(
        constraints=[_research_limit(life, "h", ">=", 2000),
                     _research_limit("working_clearance_m", "m", ">=", -0.00003),
                     _research_limit("peak_local_film_temperature_c", "degC", "<=", 95)],
        objectives=[_number_objective(life, "MAX"),
                    _number_objective("power_loss_w", "MIN"),
                    _number_objective("life_gz_stle_h", "MAX"),
                    _number_objective("working_clearance_m", "MAX"),
                    _number_objective("peak_local_film_temperature_c", "MIN")],
    )
    problem = route_problem(task, "all-steel")
    results = tuple(evaluation.evaluate_candidate(problem, _geometry(109, width, 22, 77), settings)
                    for width in (26, 28))
    for result, width in zip(results, (26, 28), strict=True):
        assert result.qualification == "FULLY_VERIFIED_FEASIBLE" and result.objectives_complete
        assert result.engineering_feasibility == "UNVERIFIED"
        assert all(case.convergence_status == "UNKNOWN" for case in result.cases)
        assert set(result.check_states.values()) == {"PASS"}
        assert [value.value for value in result.objectives] == [
            width * 80, width * 2, width * 120, -0.00002, 92.3,
        ]
    assert set(evaluation.pareto_fronts(results)["FULLY_VERIFIED_FEASIBLE"]) == {
        result.candidate_id for result in results
    }


def test_life_shortfall_and_steady_temperature_have_different_outcomes(sample_solver):
    settings, _ = sample_solver
    life = "life_current_lp_basic_h"
    objective = [_number_objective("power_loss_w", "MIN")]
    conditions = _task(constraints=[_research_limit(life, "h", ">=", 3500)], objectives=objective)
    lower_life = route_problem(conditions, "all-steel")
    result = evaluation.evaluate_candidate(lower_life, _geometry(109, 26, 22, 77), settings)
    assert result.qualification == "INFEASIBLE" and result.check_states[life] == "FAIL"
    assert result.cases[0].checks[0].observed == 2080
    assert result.engineering_feasibility == "UNVERIFIED"

    steady = _research_limit("steady_bearing_temperature_c", "degC", "<=", 100)
    thermal = route_problem(_task(constraints=[steady], objectives=objective), "all-steel")
    result = evaluation.evaluate_candidate(thermal, _geometry(109, 26, 22, 77), settings)
    assert result.qualification == "CONDITIONALLY_FEASIBLE"
    assert result.check_states[steady["metric"]] == "UNVERIFIED"
    assert result.cases[0].metrics[steady["metric"]].value is None
    assert result.cases[0].metrics["peak_local_film_temperature_c"].value == 92.3

    objective_only = route_problem(_task(constraints=[], objectives=objective), "all-steel")
    result = evaluation.evaluate_candidate(objective_only, _geometry(109, 26, 22, 77), settings)
    assert result.qualification == "FULLY_VERIFIED_FEASIBLE" and result.objectives_complete
    assert result.check_states == {} and result.engineering_feasibility == "UNVERIFIED"

    objective_only_data = objective_only.task.model_dump(mode="json")
    objective_only_data["operating_cases"][0]["temperature_kind"] = "AMBIENT"
    partial = route_problem(DesignTaskBrief.model_validate(objective_only_data), "all-steel")
    result = evaluation.evaluate_candidate(partial, _geometry(109, 26, 22, 77), settings)
    assert not result.objectives_complete and result.qualification == "UNVERIFIED"
    assert result.cases[0].state == "UNVERIFIED"


def test_life_extraction_keeps_the_named_model_and_drops_unusable_numbers():
    parsed = _observations(15, 500)
    parsed["model_tables"][1]["rows"][0]["metrics"]["stle_bearing"] = {
        "value": float("inf"), "unit": "h", "status": "VALID",
    }
    metrics = robas_metrics(parsed)
    assert metrics["life_current_lp_basic_h"].value == 500
    assert metrics["life_current_lp_tallian_h"].value == 250
    assert metrics["life_gz_basic_h"].value == 1000
    assert metrics["life_gz_stle_h"].value == 750
    assert metrics["life_gz_stle_h"].use == "MODEL_RESEARCH"
    assert metrics["life_gz_tallian_h"].status == "LIFE_LIMIT_SPECIAL"
    assert metrics["life_gz_tallian_h"].value is None
    assert metrics["life_current_lp_stle_h"].value is None
    assert metrics["life_original_lp_basic_h"].use == "DIAGNOSTIC"


def _sweep_row(outer, inner):
    return {"line": 333, **{
        name: {"value": value, "unit": unit, "status": "VALID"}
        for name, value, unit in (
            ("outer_speed", outer, "rpm"), ("inner_speed", inner, "rpm"),
            ("stiffness_xx", 7.319e6, "N/m"), ("stiffness_yy", 358.2e6, "N/m"),
            ("stiffness_zz", 249.5e6, "N/m"), ("displacement_x", -164.4e-6, "m"),
            ("displacement_y", 0, "m"), ("displacement_z", 10.28e-6, "m"),
        )
    }}


def test_support_metrics_keep_the_axes_and_validate_each_component():
    row = _sweep_row(0, 8000)
    row["inner_speed"]["raw"] = "8.000E+03"
    parsed = _observations(14.33, 1117) | {"stiffness_sweep": [_sweep_row(300, 8000), row]}
    values = robas_metrics(parsed, outer_speed_rpm=0, inner_speed_rpm=8000.4)
    assert [values[k].value for k in SUPPORT_METRICS] == [7.319e6, 358.2e6, 249.5e6, 164.4e-6, 0, 10.28e-6]
    assert all(values[k].line == 333 and values[k].use == "MODEL_RESEARCH" for k in SUPPORT_METRICS)
    row["stiffness_yy"]["unit"] = "N/mm"
    row["stiffness_zz"]["value"] = float("inf")
    del row["displacement_z"]
    values = robas_metrics(parsed, outer_speed_rpm=0, inner_speed_rpm=8000)
    for key, status in {
        "radial_stiffness_y_n_m": "UNEXPECTED_UNIT",
        "radial_stiffness_z_n_m": "INVALID",
        "radial_relative_displacement_z_abs_m": "NOT_REPORTED",
    }.items():
        assert values[key].status == status
        assert values[key].value is None
    assert values["axial_stiffness_n_m"].value == 7.319e6


@pytest.mark.parametrize(("rows", "error", "outer", "inner", "status"), [
    ([], None, 0, 8000, "NOT_REPORTED"),
    ([], "corrupt table", 0, 8000, "INVALID_SWEEP"),
    ([(0, 11000)], None, 0, 8000, "NO_SPEED_MATCH"),
    ([(300, 8000)], None, 0, 8000, "NO_SPEED_MATCH"),
    ([(0, 8000)], None, 0, 8000.5, "NO_SPEED_MATCH"),
    ([(0, 8000), (0, 8000)], None, 0, 8000, "AMBIGUOUS_SPEED"),
])
def test_missing_or_unmatched_support_is_never_replaced_with_zero(rows, error, outer, inner, status):
    sweep = [_sweep_row(*pair) for pair in rows]
    for row in sweep:
        row["inner_speed"]["raw"] = f"{row['inner_speed']['value']:.3E}"
    parsed = _observations(14.33, 1117) | {"stiffness_sweep": sweep, "stiffness_sweep_error": error}
    values = robas_metrics(parsed, outer_speed_rpm=outer, inner_speed_rpm=inner)
    assert all(values[k].value is None and values[k].status == status for k in SUPPORT_METRICS)
    assert values["power_loss_w"].value == 14.33


def test_support_evidence_participates_only_when_requested(sample_solver, monkeypatch):
    settings, _ = sample_solver
    original = evaluation.evaluate_dgb_point
    candidate = _geometry(109, 26, 22, 77)
    power = _number_objective("power_loss_w", "MIN")

    def with_sweep(*, point, **kwargs):
        result = original(point=point, **kwargs)
        path = Path(result["run_directory"]) / "parsed_results.json"
        parsed = json.loads(path.read_bytes())
        parsed["stiffness_sweep"] = [_sweep_row(0, point.inner_speed_rpm)] if point.inner_speed_rpm == 6000 else []
        path.write_text(json.dumps(parsed), encoding="utf-8")
        return result

    old = route_problem(_task(objectives=[power], constraints=[]), "all-steel")
    baseline = evaluation.evaluate_candidate(old, candidate, settings)
    monkeypatch.setattr(evaluation, "evaluate_dgb_point", with_sweep)
    unchanged = evaluation.evaluate_candidate(old, candidate, settings)
    assert unchanged.qualification == baseline.qualification == "FULLY_VERIFIED_FEASIBLE"
    assert unchanged.objectives == baseline.objectives and unchanged.check_states == baseline.check_states

    displacement = "axial_relative_displacement_abs_m"
    limit = _research_limit(displacement, "m", "<=", 0.0002)
    result = evaluation.evaluate_candidate(route_problem(_task(objectives=[power], constraints=[limit]), "all-steel"),
                                           candidate, settings)
    assert result.cases[0].checks[0].state == "PASS" and result.check_states[displacement] == "PASS"
    assert result.qualification == "FULLY_VERIFIED_FEASIBLE"
    limit.update(threshold=0.0001)
    result = evaluation.evaluate_candidate(route_problem(_task(objectives=[power], constraints=[limit]), "all-steel"),
                                           candidate, settings)
    assert result.check_states[displacement] == "FAIL" and result.qualification == "INFEASIBLE"

    stiffness = _number_objective("axial_stiffness_n_m", "MAX")
    result = evaluation.evaluate_candidate(route_problem(_task(objectives=[stiffness], constraints=[]), "all-steel"),
                                           candidate, settings)
    assert result.objectives[0].value == 7.319e6
    assert evaluation.pareto_fronts((result,))["FULLY_VERIFIED_FEASIBLE"] == (result.candidate_id,)
    data = _task(objectives=[stiffness], constraints=[]).model_dump()
    data["operating_cases"][0]["inner_speed_rpm"] = 5200
    result = evaluation.evaluate_candidate(route_problem(DesignTaskBrief.model_validate(data), "all-steel"),
                                           candidate, settings)
    assert result.qualification == "OBJECTIVES_UNAVAILABLE" and result.objectives[0].value is None


def test_objectives_read_the_single_evaluation_directly(sample_solver):
    settings, calls = sample_solver
    objectives = [
        _number_objective("power_loss_w", "MIN"),
        _number_objective("power_loss_w", "MAX"),
    ]
    problem = route_problem(_task(objectives=objectives), "all-steel")
    candidate = coarse_sample(problem).candidates[0]
    result = evaluation.evaluate_candidate(problem, candidate, settings)
    assert len(calls) == 1 and calls[0].dimensions["d_mm"] == 50
    assert calls[0].inner_speed_rpm == 6000
    nominal = candidate.B_mm * 2
    assert [obj.value for obj in result.objectives] == [nominal, nominal]
    assert result.objectives_complete
    assert result.engineering_feasibility == "UNVERIFIED"
    metrics = result.cases[0].metrics
    assert metrics["peak_local_film_temperature_c"].line == 13
    assert metrics["peak_local_film_temperature_c"].use == "MODEL_RESEARCH"
    assert metrics["working_clearance_m"].value < 0
    assert metrics["film_ratio_rolling_element"].value is None


@pytest.mark.parametrize(("route_field", "changed_value"), [
    ("ball_material_id", "material:Si3N4-JTEKT"),
    ("lubricant_id", "lubricant:VG46"),
    ("inner_fit_um", 40),
])
def test_identity_uses_route_configuration_and_task_version(sample_solver, route_field, changed_value):
    settings, _ = sample_solver
    data = gearbox_task().model_dump(mode="json")
    data["route_choices"][route_field].update(authority="AGENT_DECIDED", allowed_values=[])
    task = DesignTaskBrief.model_validate(data)
    original = route_problem(gearbox_task(), "all-steel")
    route = original.route

    def build(task, route):
        return build_route_problem(
            task, route, omega_llm=original.omega_llm,
            recommendation_source=original.recommendation_source, stage_control=original.stage_control,
        )

    problem = build(task, route)
    candidate = coarse_sample(problem).candidates[0]
    result = evaluation.evaluate_candidate(problem, candidate, settings)
    variant = route.model_copy(update={"discrete_config": route.discrete_config.model_copy(
        update={route_field: changed_value},
    )})
    alternate = evaluation.evaluate_candidate(build(task, variant), candidate, settings)
    assert result.route_id == alternate.route_id and result.candidate == alternate.candidate
    assert result.candidate_id != alternate.candidate_id
    assert result.evaluation_id != alternate.evaluation_id
    front = evaluation.pareto_fronts((result, alternate))
    assert set(front["CONDITIONALLY_FEASIBLE"]) == {result.candidate_id, alternate.candidate_id}

    data["operating_cases"][0]["temperature_c"] = 81
    revised = DesignTaskBrief.model_validate(data)
    repeated = evaluation.evaluate_candidate(build(revised, route), candidate, settings)
    assert repeated.candidate_id == result.candidate_id
    assert repeated.evaluation_id != result.evaluation_id
    with pytest.raises(ValueError, match="same task"):
        evaluation.pareto_fronts((result, repeated))


def test_passed_constraints_do_not_make_missing_objectives_deliverable(sample_solver):
    settings, _ = sample_solver
    task = _task(
        constraints=[gearbox_task().performance_requirements.constraints[0]],
        objectives=[_number_objective("life_current_lp_stle_h", "MAX")],
    )
    problem = route_problem(task, "all-steel")
    result = evaluation.evaluate_candidate(problem, coarse_sample(problem).candidates[0], settings)
    assert result.check_states == {"installation-od": "PASS"}
    assert result.engineering_feasibility == "TASK_CONSTRAINTS_VERIFIED"
    assert result.qualification == "OBJECTIVES_UNAVAILABLE"
    assert not result.objectives_complete and result.objectives[0].value is None
    assert not any(evaluation.pareto_fronts((result,)).values())


def test_annular_envelope_uses_effective_geometry(sample_solver):
    settings, _ = sample_solver
    problem = route_problem(gearbox_task(), "all-steel")
    candidate = coarse_sample(problem).candidates[0].model_copy(
        update={"D_mm": 109.876, "B_mm": 27.124},
    )
    result = evaluation.evaluate_candidate(problem, candidate, settings)
    assert result.objectives[0].value == pytest.approx(pi / 4 * (109.88**2 - 50**2) * 27.12)
    assert result.objectives_complete


def test_failed_constraint_keeps_observations_and_outside_domain_skips_solver(sample_solver):
    settings, calls = sample_solver
    data = gearbox_task().model_dump(mode="json")
    data["performance_requirements"]["constraints"][1]["threshold"] = 1000
    problem = route_problem(DesignTaskBrief.model_validate(data), "all-steel")
    candidate = coarse_sample(problem).candidates[0]
    short = evaluation.evaluate_candidate(problem, candidate, settings)
    assert len(calls) == 1 and short.qualification == "INFEASIBLE"
    assert short.engineering_feasibility == "UNVERIFIED"
    assert short.check_states["model-stress-screen"] == "FAIL"
    assert short.objectives[1].value is not None
    outside = evaluation.evaluate_candidate(
        problem, candidate.model_copy(update={"d_mm": 51}), settings,
    )
    assert len(calls) == 1 and outside.geometry_error and outside.qualification == "INFEASIBLE"


def test_408_temperature_mapping_and_invalid_results_never_rank(sample_solver):
    settings, calls = sample_solver
    data = gearbox_task().model_dump(mode="json")
    data["internal_specs"]["free_clearance_um"].update(lower=25, upper=25)
    problem = route_problem(DesignTaskBrief.model_validate(data), "all-steel")
    failed = evaluation.evaluate_candidate(problem, coarse_sample(problem).candidates[0], settings)
    assert failed.qualification == "CALCULATION_INVALID"
    assert not failed.geometry_error and "FAIL" not in failed.check_states.values()
    assert evaluation.summarize_stage((failed,), stage_id="fail").calculation_issues == {"HG1S_ARRAY_BOUNDS": 1}
    assert failed.cases[0].process_exit_code == 408 and failed.cases[0].convergence_status == "UNKNOWN"
    assert not evaluation.pareto_fronts((failed,))["CONDITIONALLY_FEASIBLE"]
    data["operating_cases"][0]["temperature_kind"] = "OIL_INLET"
    unverified = route_problem(DesignTaskBrief.model_validate(data), "all-steel")
    first_case = evaluation.evaluate_candidate(
        unverified, coarse_sample(unverified).candidates[0], settings,
    ).cases[0]
    assert first_case.state == "UNVERIFIED" and first_case.run_directory is None
    assert len(calls) == 1


def test_pareto_uses_only_task_objectives_and_scoped_qualification(sample_solver):
    settings, _ = sample_solver
    only_geometry = _task(constraints=[gearbox_task().performance_requirements.constraints[0]])
    problem = route_problem(only_geometry, "all-steel")
    candidate = coarse_sample(problem).candidates[0]
    smaller = evaluation.evaluate_candidate(problem, candidate.model_copy(update={"B_mm": 26}), settings)
    larger = evaluation.evaluate_candidate(problem, candidate.model_copy(update={"B_mm": 28}), settings)
    front = evaluation.pareto_fronts((larger, smaller))
    assert smaller.qualification == larger.qualification == "FULLY_VERIFIED_FEASIBLE"
    assert front["FULLY_VERIFIED_FEASIBLE"] == (smaller.candidate_id,)
    mismatch = smaller.model_copy(update={"task_signature": "different objective"})
    with pytest.raises(ValueError, match="same task"):
        evaluation.pareto_fronts((larger, mismatch))


def test_viscosity_ratio_limits_and_two_diameter_bases():
    oil = {"oilName": "VG32", "t1(degC)": "40", "t2(degC)": "100",
           "v1(m^2/s)": "3.20E-05", "v2(m^2/s)": "5.61E-06"}
    inputs = {"inner_speed_rpm": 6000, "outer_speed_rpm": 0, "work_temperature_c": 80,
              "pitch_diameter_mm": 74, "bore_mm": 50, "outside_mm": 110, "oil_record": oil}
    pitch = viscosity_ratio(**inputs)
    mean = viscosity_ratio(**inputs, diameter_basis="MEAN")
    assert pitch["working_mm2_s"] == pytest.approx(8.799539647)
    assert pitch["kappa"] == pytest.approx(1.302983522)
    assert mean["kappa"] == pytest.approx(1.354777756)
    for speed, expected in ((999, 16.941712), (1000, 16.542329)):
        assert viscosity_ratio(**(inputs | {"inner_speed_rpm": speed}))[
            "reference_mm2_s"] == pytest.approx(expected)
    assert viscosity_ratio(**(inputs | {"outer_speed_rpm": 100}))["status"] == "NOT_APPLICABLE"
    assert viscosity_ratio(**(inputs | {"inner_speed_rpm": 0}))["kappa"] is None
    assert viscosity_ratio(**(inputs | {"work_temperature_c": 101}))["kappa"] is None
    assert viscosity_ratio(**inputs, viscosity_mm2_s_at_temperature=10)["working_mm2_s"] == 10
    with pytest.raises(ValueError, match="positive"):
        viscosity_ratio(**inputs, viscosity_mm2_s_at_temperature=0)
