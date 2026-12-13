import json
from math import pi

import pytest
from pydantic import ValidationError

from bearing_agent_system import engineering_evaluation as evaluation
from bearing_agent_system.design_space import (
    DesignSpaceError,
    RouteOptimizationProblem,
    approve_soft_bound,
    build_route_problem,
    checked_geometry,
    coarse_sample,
)
from bearing_agent_system.design_task import DesignTaskBrief, Interval
from bearing_agent_system.dgb_geometry import DGBGeometryError
from bearing_agent_system.lubrication import viscosity_ratio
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


def test_permissions_and_operating_ranges_are_independent():
    task = gearbox_task()
    data = task.model_dump(mode="json")
    data["operating_cases"][1]["inner_speed_rpm"] = 5100
    with pytest.raises(ValidationError, match="outside the declared inner_speed_rpm"):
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
    data["internal_specs"]["Z"].update(lower=6.1, upper=6.9)
    with pytest.raises(DesignSpaceError, match="solver precision"):
        route_problem(DesignTaskBrief.model_validate(data), "all-steel")
    data = problem.task.model_dump(mode="json")
    data["envelope_specs"]["d_mm"].update(lower=50.001, upper=50.001)
    with pytest.raises(DesignSpaceError, match="solver precision"):
        route_problem(DesignTaskBrief.model_validate(data), "all-steel")
    data = problem.task.model_dump(mode="json")
    data["internal_specs"]["Dpw_mm"].update(lower=60, upper=75)
    wide = route_problem(DesignTaskBrief.model_validate(data), "all-steel")
    obstructed = _rebuild(wide, omega_llm={"Dpw_mm": Interval(lower=60, upper=60)})
    batch = coarse_sample(obstructed)
    assert batch.space_used == "OMEGA_HARD" and batch.candidates
    assert batch == coarse_sample(obstructed)
    with pytest.raises(DGBGeometryError):
        checked_geometry(batch.candidates[0].model_copy(update={"Dpw_mm": 60}), wide.omega_hard)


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


def _observations(power):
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
        "model_tables": [],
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
        if not failed:
            (folder / "parsed_results.json").write_text(
                json.dumps(_observations(15 if not nominal else point.dimensions["B_mm"] * 2)),
                encoding="utf-8",
            )
        return report

    monkeypatch.setattr(evaluation, "evaluate_dgb_point", run)
    return settings, calls


def _number_objective(metric, direction, aggregation, **options):
    return {"metric": metric, "direction": direction, "scope": "RESEARCH",
            "case_aggregation": aggregation, "preference_source": "test", **options}


def test_aggregation_and_objective_coverage(sample_solver):
    settings, calls = sample_solver
    objectives = [
        _number_objective("power_loss_w", "MIN", "WORST_CASE"),
        _number_objective("power_loss_w", "MAX", "WORST_CASE"),
        _number_objective("power_loss_w", "MIN", "TARGET_CASE", target_case_id="part-load"),
        _number_objective("power_loss_w", "MIN", "TIME_WEIGHTED"),
        _number_objective("life_current_lp_basic_h", "MAX", "TIME_WEIGHTED"),
    ]
    problem = route_problem(_task(objectives=objectives), "all-steel")
    candidate = coarse_sample(problem).candidates[0]
    result = evaluation.evaluate_candidate(problem, candidate, settings)
    assert len(calls) == 2 and calls[0].dimensions["d_mm"] == 50
    assert calls[1].inner_speed_rpm == 5200
    nominal = candidate.B_mm * 2
    assert [obj.value for obj in result.objectives] == [
        nominal, 15, 15, pytest.approx(.6 * nominal + .4 * 15), None,
    ]
    assert result.qualification == "OBJECTIVES_UNAVAILABLE"
    assert not result.objectives_complete
    assert result.engineering_feasibility == "UNVERIFIED"
    metrics = result.cases[0].metrics
    assert metrics["peak_local_film_temperature_c"].line == 13
    assert metrics["peak_local_film_temperature_c"].use == "DIAGNOSTIC"
    assert metrics["working_clearance_m"].value < 0
    assert metrics["film_ratio_rolling_element"].value is None
    changed = problem.task.model_dump(mode="json")
    changed["operating_cases"][1]["duty_weight"] = None
    incomplete = route_problem(DesignTaskBrief.model_validate(changed), "all-steel")
    assert evaluation.evaluate_candidate(incomplete, candidate, settings).objectives[3].value is None


def test_problem_checked_before_sampling_or_solving(sample_solver):
    settings, calls = sample_solver
    problem = route_problem(gearbox_task(), "all-steel")
    candidate = coarse_sample(problem).candidates[0]
    problem.omega_hard.bounds["D_mm"] = Interval(lower=105, upper=115)
    with pytest.raises(DesignSpaceError, match="spaces differ"):
        coarse_sample(problem)
    with pytest.raises(DesignSpaceError, match="spaces differ"):
        evaluation.evaluate_candidate(problem, candidate, settings)

    problem = route_problem(gearbox_task(), "all-steel")
    route = problem.route
    config = route.discrete_config.model_copy(update={"lubricant_id": "lubricant:VG46"})
    altered = problem.model_copy(update={"route": route.model_copy(update={"discrete_config": config})})
    with pytest.raises(DesignSpaceError, match="conflicts with task choice lubricant_id"):
        evaluation.evaluate_candidate(altered, candidate, settings)
    problem.task.route_choices["lubricant_id"] = problem.task.route_choices[
        "lubricant_id"
    ].model_copy(update={"allowed_values": ("lubricant:VG46",)})
    with pytest.raises(DesignSpaceError, match="Task changed"):
        evaluation.evaluate_candidate(altered, candidate, settings)

    clean = route_problem(gearbox_task(), "all-steel")
    bypassed = RouteOptimizationProblem.model_construct(
        **{name: getattr(clean, name) for name in RouteOptimizationProblem.model_fields},
    )
    with pytest.raises(DesignSpaceError, match="validated before use"):
        evaluation.evaluate_candidate(bypassed, candidate, settings)
    assert not calls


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
        objectives=[_number_objective("life_current_lp_basic_h", "MAX", "WORST_CASE")],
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


def test_short_circuit_full_evidence_and_outside_domain(sample_solver):
    settings, calls = sample_solver
    data = gearbox_task().model_dump(mode="json")
    data["performance_requirements"]["constraints"][1]["threshold"] = 1000
    problem = route_problem(DesignTaskBrief.model_validate(data), "all-steel")
    candidate = coarse_sample(problem).candidates[0]
    short = evaluation.evaluate_candidate(problem, candidate, settings)
    assert len(calls) == 1 and short.qualification == "INFEASIBLE"
    assert short.engineering_feasibility == "UNVERIFIED"
    assert short.check_states["model-stress-screen"] == "FAIL"
    assert {check.state for check in short.cases[1].checks} == {"UNVERIFIED"}
    assert short.objectives[1].value is None
    complete = evaluation.evaluate_candidate(problem, candidate, settings, full_evidence=True)
    assert len(calls) == 3 and complete.cases[1].state == "EVALUATED"
    outside = evaluation.evaluate_candidate(
        problem, candidate.model_copy(update={"d_mm": 51}), settings,
    )
    assert len(calls) == 3 and outside.geometry_error and outside.qualification == "INFEASIBLE"


def test_408_temperature_mapping_and_invalid_results_never_rank(sample_solver):
    settings, calls = sample_solver
    data = gearbox_task().model_dump(mode="json")
    data["internal_specs"]["free_clearance_um"].update(lower=25, upper=25)
    problem = route_problem(DesignTaskBrief.model_validate(data), "all-steel")
    failed = evaluation.evaluate_candidate(problem, coarse_sample(problem).candidates[0], settings)
    assert failed.qualification == "CALCULATION_INVALID"
    assert failed.cases[0].process_exit_code == 408 and failed.cases[0].convergence_status == "UNKNOWN"
    assert not evaluation.pareto_fronts((failed,))["CONDITIONALLY_FEASIBLE"]
    data["operating_cases"][0]["temperature_kind"] = "OIL_INLET"
    unverified = route_problem(DesignTaskBrief.model_validate(data), "all-steel")
    first_case = evaluation.evaluate_candidate(
        unverified, coarse_sample(unverified).candidates[0], settings,
    ).cases[0]
    assert first_case.state == "UNVERIFIED" and first_case.run_directory is None
    assert len(calls) == 3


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
