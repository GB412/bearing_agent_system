from collections.abc import Callable
from dataclasses import replace
from math import radians, sin
from random import Random

import pytest
from test_pr02_engineering import sample_solver as sample_solver

from bearing_agent_system import optimization_engine
from bearing_agent_system.design_space import (
    DesignSpaceError,
    StageControl,
    build_route_problem,
    checked_geometry,
    coarse_sample,
    effective_candidate,
    max_search_count,
    preferred_ball_ratios,
)
from bearing_agent_system.design_task import CandidateParameters, DesignTaskBrief, Interval
from bearing_agent_system.dgb_geometry import DGBGeometryError
from bearing_agent_system.engineering_evaluation import (
    CandidateVerificationResult,
    evaluate_candidate,
    pareto_fronts,
    pareto_representatives,
    summarize_stage,
)
from bearing_agent_system.optimization_engine import (
    DGBBaselineEngine,
    OptimizationEngine,
    OptimizationStage,
    SearchCounts,
    StageLimits,
    _propose,
    _violation,
    _zero_scales,
    sample_initial_geometry,
)
from examples.pr02_engineering_acceptance import gearbox_task, route_problem
from examples.pr03_engineering_acceptance import expansion_problem


def _run_two(engine: OptimizationEngine, problem, *, seed=308, coarse=()):
    state = engine.start(problem, seed, coarse_results=coarse)
    first, state = engine.run_stage(problem, state, StageLimits(max_proposals=80, max_evaluations=1))
    second, _ = engine.run_stage(problem, state, StageLimits(max_proposals=80, max_evaluations=1))
    return first, second


def test_repeatable_resume_expansion_and_zero_improvement(sample_solver):
    settings, calls = sample_solver
    engine = DGBBaselineEngine(settings)
    problem = expansion_problem()
    stages = _run_two(engine, problem)
    assert [stage.candidates[0].candidate.D_mm for stage in stages] == [110, 107.29]
    assert stages[1].improved and stages[1].cumulative.evaluations == 2
    assert stages[1].cumulative.stages == 2 and stages[1].cumulative.solver_launches == 2
    assert len(calls) == 2

    state = engine.start(problem, 308)
    limits = StageLimits(max_proposals=80, max_evaluations=1)
    for expected in stages:
        observed, state = engine.run_stage(problem, state, limits)
        assert [row.candidate_id for row in observed.candidates] == [
            row.candidate_id for row in expected.candidates
        ]
        assert observed.rejected == expected.rejected and observed.global_pareto == expected.global_pareto
    empty, _ = engine.run_stage(problem, state, StageLimits(max_proposals=8, max_evaluations=1))
    assert empty.proposals == empty.rejected["DUPLICATE"] == 8
    assert empty.evaluations == 0 and not empty.improved and empty.solver_launches == 0
    assert empty.stop_reason == "PROPOSAL_LIMIT" and len(calls) == 4


def test_priority_global_and_neighborhood_continue_after_warmup(sample_solver, monkeypatch):
    settings, _ = sample_solver
    problem = route_problem(gearbox_task(), "m50")
    engine = DGBBaselineEngine(settings)
    state = engine.start(problem, 308)
    limits = StageLimits(max_proposals=48, max_evaluations=6)
    engine.run_stage(problem, state, limits)
    for _ in range(2):
        stage, _ = engine.run_stage(problem, state, limits)
        assert set(stage.evaluated_sources) == {"INITIAL", "GLOBAL", "NEIGHBORHOOD"}
        assert all(0.505 <= row.candidate.fi <= 0.520 and 0.515 <= row.candidate.fo <= 0.530
                   for row in stage.candidates)
        assert stage.evaluations == sum(stage.evaluated_sources.values()) == 6
        assert stage.proposals <= limits.max_proposals

    def blocked(space, rng, anchor):
        if space is problem.omega_init:
            raise DesignSpaceError("Empty priority proposal")
        return _propose(space, rng, anchor)

    monkeypatch.setattr(optimization_engine, "_propose", blocked)
    recovered, _ = engine.run_stage(problem, state, limits)
    assert recovered.rejected["EMPTY_OR_INCOMPATIBLE_PROPOSAL"] >= 1
    assert set(recovered.evaluated_sources) == {"GLOBAL", "NEIGHBORHOOD"}
    assert recovered.evaluations == 6 and recovered.proposals <= limits.max_proposals


def test_external_result_anchors_next_stage_without_resampling_or_recounting(sample_solver, monkeypatch):
    settings, calls = sample_solver
    problem = expansion_problem()
    engine = DGBBaselineEngine(settings)
    state = engine.start(problem, 308)
    limits = StageLimits(max_proposals=6, max_evaluations=1)
    first, _ = engine.run_stage(problem, state, limits)
    trial = evaluate_candidate(problem, first.candidates[0].candidate.model_copy(update={"D_mm": 107.29}), settings)
    before = state._rng.getstate()
    merged = engine.import_results(problem, state, (trial,))
    assert merged[trial.candidate_id] is trial
    assert engine.import_results(problem, state, (trial,)) == merged
    assert state._rng.getstate() == before
    anchors = []

    def propose(space, rng, anchor):
        anchors.append(anchor)
        return trial.candidate

    monkeypatch.setattr(optimization_engine, "_propose", propose)
    second, _ = engine.run_stage(problem, state, limits)
    assert anchors[1] == trial.candidate
    assert second.global_pareto[trial.qualification] == (trial.candidate_id,)
    assert second.imported == 1 and second.rejected == {"DUPLICATE": 6}
    assert second.evaluations == second.solver_launches == second.cache_hits == 0
    assert second.cumulative.evaluations == 1 and second.cumulative.solver_launches == 1
    assert not second.improved and len(calls) == 2


def test_external_import_is_atomic_and_keeps_most_complete_evidence(sample_solver):
    settings, calls = sample_solver
    problem = expansion_problem(minimum_life_h=10_000)
    engine = DGBBaselineEngine(settings)
    state = engine.start(problem, 308)
    complete = evaluate_candidate(problem, coarse_sample(problem).candidates[0], settings)
    partial = complete.model_copy(update={"objectives_complete": False})
    with pytest.raises(ValueError, match="different task or route"):
        engine.import_results(problem, state, (partial, complete.model_copy(update={"task_signature": "wrong"})))
    with pytest.raises(ValueError, match="physical run settings"):
        restored = CandidateVerificationResult.model_validate_json(partial.model_dump_json())
        engine.import_results(problem, state, (restored,))
    assert not state._history
    engine.import_results(problem, state, (partial,))
    engine.import_results(problem, state, (complete, partial))
    assert list(state._history.values()) == [complete] and len(calls) == 1


def test_first_stage_recovers_after_initial_candidate_and_subsequent_duplicates(sample_solver):
    settings, calls = sample_solver
    problem = expansion_problem()
    engine = DGBBaselineEngine(settings)
    stage, _ = engine.run_stage(
        problem, engine.start(problem, 308), StageLimits(max_proposals=24, max_evaluations=2),
    )
    assert [r.candidate.D_mm for r in stage.candidates] == [110, 107.29]
    assert stage.evaluated_sources == {"INITIAL": 1, "GLOBAL": 1}
    assert stage.rejected["DUPLICATE"] >= 12
    assert stage.proposals <= 24 and len(calls) == 2


def test_new_pareto_trade_off_improves_even_with_same_extremes(sample_solver, monkeypatch):
    settings, _ = sample_solver
    problem = route_problem(gearbox_task(), "m50")
    anchor = coarse_sample(problem).candidates[0]
    proposals = iter([anchor.model_copy(update={"D_mm": 108 + i / 10}) for i in range(5)])
    outcomes = iter([(1, 4), (4, 1), (2, 2), (2, 2), (3, 3)])

    def evaluate(problem, candidate, settings):
        result = evaluate_candidate(problem, candidate, settings)
        values = next(outcomes)
        return result.model_copy(update={"objectives": tuple(
            obj.model_copy(update={"value": val}) for obj, val in zip(result.objectives, values, strict=True)
        )})

    monkeypatch.setattr(optimization_engine, "_propose", lambda *_: next(proposals))
    monkeypatch.setattr(optimization_engine, "evaluate_candidate", evaluate)
    engine = DGBBaselineEngine(settings)
    state = engine.start(problem, 308)
    stages = []
    for _ in range(5):
        stage, state = engine.run_stage(problem, state, StageLimits(max_proposals=1, max_evaluations=1))
        stages.append(stage)
    assert stages[1].best_objectives == stages[2].best_objectives
    assert [stage.improved for stage in stages] == [True, True, True, False, False]
    assert [len(stage.global_pareto["CONDITIONALLY_FEASIBLE"]) for stage in stages] == [1, 2, 3, 4, 4]
    assert all(row["delta"] == 0 for row in stages[2].objective_progress["CONDITIONALLY_FEASIBLE"])
    assert stages[0].objective_progress["CONDITIONALLY_FEASIBLE"][0]["relative"] is None


def test_endpoints_are_selected_after_first_four_and_include_an_actual_compromise(sample_solver):
    settings, _ = sample_solver
    problem = route_problem(gearbox_task(), "m50")
    seed = evaluate_candidate(problem, coarse_sample(problem).candidates[0], settings)
    assert all(term.objective.direction == "MIN" for term in seed.objectives)
    rows = tuple(seed.model_copy(update={"candidate_id": f"point-{index}", "objectives": tuple(
        term.model_copy(update={"value": value}) for term, value in zip(seed.objectives, vector, strict=True)
    )}) for index, vector in enumerate(((6, 2), (5, 3), (4, 4), (3, 5), (7, 1), (1, 7))))
    representatives = pareto_representatives(rows, pareto_fronts(rows))[seed.qualification]
    assert representatives == ("point-5", "point-4", "point-2")


def test_objective_progress_accounts_for_max_negative_values_and_zero_baselines():
    from types import SimpleNamespace

    terms = (SimpleNamespace(metric="loss", direction="MIN"),
             SimpleNamespace(metric="clearance", direction="MAX"))
    changes = optimization_engine._objective_progress(terms, {"same": (0.0, -5.0)}, {"same": (-2.0, -4.0)})["same"]
    assert changes[0]["delta"] == 2 and changes[0]["relative"] is None
    assert changes[1]["delta"] == 1 and changes[1]["relative"] == pytest.approx(.20)


@pytest.mark.parametrize(("fi", "fo"), [(0.5049, 0.525), (0.5201, 0.525), (0.515, 0.5149), (0.515, 0.641194)])
def test_out_of_study_curvatures_never_launch_or_enter_search_history(sample_solver, fi, fo):
    settings, calls = sample_solver
    problem = route_problem(gearbox_task(), "m50")
    candidate = CandidateParameters(d_mm=50, D_mm=110, B_mm=27, Dw_mm=15, Z=9, Dpw_mm=80,
                                    fi=fi, fo=fo, free_clearance_um=0)
    row = evaluate_candidate(problem, candidate, settings)
    assert row.geometry_error and all(case.state == "SKIPPED" for case in row.cases)
    archived = row.model_copy(update={"qualification": "FULLY_VERIFIED_FEASIBLE", "geometry_error": None})
    with pytest.raises(DesignSpaceError, match="outside the active domain"):
        DGBBaselineEngine(settings).start(problem, 308, coarse_results=(archived,))
    assert not calls


@pytest.mark.parametrize("outside, pitch, code", [
    (74.01, 64, "NONPOSITIVE_GROOVE_WALL"),
    (74.02, 63.1, "INSUFFICIENT_GROOVE_WALL"),
    (74.02, 59.99, "INSUFFICIENT_GROOVE_WALL"),
])
def test_thin_wall_cannot_be_imported_or_reach_the_solver(sample_solver, outside, pitch, code):
    settings, calls = sample_solver
    base = expansion_problem()
    candidate = CandidateParameters(d_mm=48, D_mm=outside, B_mm=20, Dw_mm=10, Z=8, Dpw_mm=pitch,
                                    fi=.52, fo=.515, free_clearance_um=12)
    task_data = base.task.model_dump()
    for name in ("d_mm", "D_mm", "B_mm"):
        value = getattr(candidate, name)
        task_data["envelope_specs"][name].update(lower=value, upper=value, authority="USER_FIXED",
                                                  absolute_bounds=None, discrete_values=None)
    task_data["internal_specs"] = {}
    problem = build_route_problem(DesignTaskBrief.model_validate(task_data), base.route, omega_llm={},
                                  recommendation_source="wall regression", stage_control=base.stage_control)
    current = evaluate_candidate(problem, candidate, settings)
    assert current.qualification == "INFEASIBLE" and code in current.geometry_error
    assert not calls and all(case.state == "SKIPPED" for case in current.cases)
    former = current.model_copy(update={"qualification": "FULLY_VERIFIED_FEASIBLE", "geometry_error": None})
    with pytest.raises(DGBGeometryError, match=code):
        DGBBaselineEngine(settings).start(problem, 208, coarse_results=(former,))
    assert not calls


def test_physical_settings_stay_bound_to_state_and_in_process_coarse_results(sample_solver):
    settings, calls = sample_solver
    problem = expansion_problem()
    candidate = coarse_sample(problem).candidates[0]
    original = evaluate_candidate(problem, candidate, settings)
    other = DGBBaselineEngine(replace(settings, timeout_s=settings.timeout_s + 1))
    with pytest.raises(ValueError, match="matching in-process physical run settings"):
        other.start(problem, 308, coarse_results=(original,))
    with pytest.raises(ValueError, match="evaluation ID"):
        DGBBaselineEngine(settings).start(problem, 308, coarse_results=(
            original.model_copy(update={"evaluation_id": "wrong"}),
        ))
    restored_report = CandidateVerificationResult.model_validate_json(original.model_dump_json())
    engine = DGBBaselineEngine(settings)
    with pytest.raises(ValueError, match="matching in-process physical run settings"):
        engine.start(problem, 308, coarse_results=(restored_report,))

    state = engine.start(problem, 308, coarse_results=(original,))
    limits = StageLimits(max_proposals=24, max_evaluations=1)
    with pytest.raises(ValueError, match="Physical run settings changed"):
        other.run_stage(problem, state, limits)
    assert len(calls) == 1
    observed, _ = DGBBaselineEngine(replace(settings)).run_stage(problem, state, limits)
    assert observed.candidates[0].run_settings == settings and observed.imported == 1
    assert len(calls) == 2


def test_import_deduplicates_source_rounded_geometry_and_checks_identity(sample_solver):
    settings, calls = sample_solver
    engine = DGBBaselineEngine(settings)
    problem = route_problem(gearbox_task(), "all-steel")
    first = coarse_sample(problem).candidates[0]
    rounded_duplicate = first.model_copy(update={"Dpw_mm": first.Dpw_mm + 0.001})
    imports = tuple(evaluate_candidate(problem, c, settings) for c in (first, rounded_duplicate))
    assert imports[0].candidate_id != imports[1].candidate_id
    stages = _run_two(engine, problem, coarse=imports)
    assert stages[0].imported == 1 and stages[1].cumulative.evaluations == 2
    assert len(calls) == 4
    proposals = iter((first, rounded_duplicate))
    batch = coarse_sample(problem, proposal=lambda *_: next(proposals, rounded_duplicate))
    assert batch.candidates == (first,) and batch.rejected["DUPLICATE"] == batch.proposals - 1
    ids = {r.candidate_id for s in stages for r in s.candidates}
    assert ids.isdisjoint(r.candidate_id for r in imports)
    changed = route_problem(gearbox_task(), "hybrid")
    same_name = build_route_problem(
        problem.task, changed.route.model_copy(update={"route_id": problem.route.route_id}),
        omega_llm=problem.omega_llm, recommendation_source=problem.recommendation_source,
        stage_control=problem.stage_control,
    )
    with pytest.raises(ValueError, match="different task or route"):
        engine.start(same_name, 308, coarse_results=imports)
    state = engine.start(problem, 308)
    with pytest.raises(ValueError, match="problem changed"):
        engine.run_stage(changed, state, StageLimits(max_proposals=3, max_evaluations=1))


def test_no_feasible_anchor_searches_on_and_keeps_normalized_failure(sample_solver):
    settings, _ = sample_solver
    engine = DGBBaselineEngine(settings)
    problem = expansion_problem(minimum_life_h=10_000)
    stages = _run_two(engine, problem)
    for stage in stages:
        assert stage.evaluations == 1 and stage.solver_launches == 1
        assert not any(stage.global_pareto.values())
        failure = stage.failure_examples[0]
        spec = problem.task.performance_requirements.constraints[0]
        assert len(failure.cases) == 1 and failure.cases[0].state == "EVALUATED"
        assert _violation(failure, {spec.constraint_id: spec}) == pytest.approx(
            (spec.threshold - failure.cases[0].checks[0].observed) / spec.threshold
        )
        assert _violation(failure, {spec.constraint_id: spec.model_copy(
            update={"threshold": 0},
        )}) is None
    assert stages[0].candidates[0].candidate_id != stages[1].candidates[0].candidate_id


def test_zero_limit_anchors_use_observed_misses_in_the_same_units(sample_solver):
    settings, _ = sample_solver
    problem = expansion_problem(minimum_life_h=10_000)
    base = _run_two(DGBBaselineEngine(settings), problem)[0].failure_examples[0]
    spec = problem.task.performance_requirements.constraints[0]
    constraints = {spec.constraint_id: spec.model_copy(update={"threshold": 0, "operator": ">="})}

    def failed_at(value):
        case = base.cases[0]
        check = case.checks[0].model_copy(update={"observed": value, "state": "FAIL"})
        return base.model_copy(update={"cases": (case.model_copy(update={"checks": (check,)}),)})

    history = [failed_at(-5e-6), failed_at(-10e-6)]
    scales = _zero_scales(history, constraints)
    assert [_violation(r, constraints, scales) for r in history] == [0.5, 1.0]
    assert _violation(failed_at(0), constraints, scales) is None


def test_invalid_result_is_diagnostic_and_stage_continues(sample_solver):
    settings, _ = sample_solver
    problem = expansion_problem()
    data = problem.task.model_dump(mode="json")
    data["internal_specs"]["free_clearance_um"].update(lower=25, upper=25)
    problem = build_route_problem(
        DesignTaskBrief.model_validate(data), problem.route, omega_llm=problem.omega_llm,
        recommendation_source="Synthetic failure coverage", stage_control=problem.stage_control,
    )
    stages = _run_two(DGBBaselineEngine(settings), problem)
    engine = DGBBaselineEngine(settings)
    state = engine.start(problem, 308)
    for stage in stages:
        failed = stage.failure_examples[0]
        engine.import_results(problem, state, (failed,))
        assert failed.qualification == "CALCULATION_INVALID" and not any(stage.global_pareto.values())
        assert failed.cases[0].process_exit_code == 408
        assert failed.cases[0].run_directory and _violation(failed, {}) is None
        assert stage.solver_launches == 1 and stage.cache_hits == 0
    for search in (state, engine.start(problem, 308, coarse_results=tuple(s.candidates[0] for s in stages))):
        repeat, _ = engine.run_stage(problem, search, StageLimits(max_proposals=12, max_evaluations=1))
        assert repeat.imported == 2 and repeat.rejected == {"DUPLICATE": 12}
        assert repeat.evaluations == repeat.solver_launches == repeat.cache_hits == 0
        assert not any(repeat.global_pareto.values())


def _layout_problem(*, recommendations=None, specs=None):
    data = gearbox_task().model_dump()
    data["envelope_specs"]["D_mm"].update(lower=95, absolute_bounds=None)
    data["envelope_specs"]["B_mm"].update(lower=22)
    data["internal_specs"] = specs or {}
    task = DesignTaskBrief.model_validate(data)
    return build_route_problem(task, route_problem(task, "m50").route, omega_llm=recommendations or {},
                               recommendation_source="layout study", stage_control=StageControl(seed=208, sample_count=30))


@pytest.mark.parametrize("outside,width,ball,count,pitch,error", [
    (96.91, 24.82, 0.194, 11, 85.12, "BALL_SIZE_OUTSIDE_STUDY"),
    (108.81, 26.53, 21.155, 12, 82.98, "FILLING_ANGLE_OUTSIDE_STUDY"),
    (109.44, 25.67, 20.974, 12, 82.60, "FILLING_ANGLE_OUTSIDE_STUDY"),
    (105.39, 26.84, 20.406, 11, 74.62, "FILLING_ANGLE_OUTSIDE_STUDY"),
])
def test_archive_layouts_stay_out_of_automatic_search(sample_solver, monkeypatch, outside, width, ball,
                                                     count, pitch, error):
    settings, calls = sample_solver
    problem = _layout_problem()
    candidate = CandidateParameters(d_mm=50, D_mm=outside, B_mm=width, Dw_mm=ball, Z=count, Dpw_mm=pitch,
                                    fi=0.515, fo=0.525, free_clearance_um=12)
    checked_geometry(candidate, problem.omega_hard)  # Source geometry alone cannot detect these.
    monkeypatch.setattr(optimization_engine, "_propose", lambda *_: candidate)
    engine = DGBBaselineEngine(settings)
    stage, _ = engine.run_stage(problem, engine.start(problem, 208), StageLimits(max_proposals=2, max_evaluations=1))
    assert stage.rejected == {error: 2} and not calls and stage.evaluations == 0
    archive = evaluate_candidate(problem, candidate, settings)
    assert not calls and archive.engineering_feasibility == archive.qualification == "UNVERIFIED"
    assert all(case.state == "SKIPPED" and error in case.reason for case in archive.cases)
    with pytest.raises(DGBGeometryError, match=error):
        engine.start(problem, 208, coarse_results=(archive,))


def test_layout_limits_follow_effective_dimensions_and_bore():
    assert [preferred_ball_ratios(d) for d in (35, 35.01, 120, 120.01)] == [
        (0.24, 0.32), (0.30, 0.33), (0.30, 0.33), (0.28, 0.33)]
    for count in (3, 8, 40):
        ball = 80 * sin(radians(195 / (2 * (count - 1))))
        assert max_search_count(ball, 80) == count
        assert max_search_count(ball + 0.001, 80) == count - 1
    space = _layout_problem().omega_hard
    point = CandidateParameters(d_mm=50, D_mm=110, B_mm=25, Dw_mm=14.3996, Z=9, Dpw_mm=80,
                                fi=0.515, fo=0.525, free_clearance_um=12)
    assert effective_candidate(point, space).Dw_mm == 14.4
    smaller = point.model_copy(update={"Dw_mm": 14.399})
    with pytest.raises(DGBGeometryError, match="BALL_SIZE_OUTSIDE_STUDY"):
        effective_candidate(smaller, space)
    assert effective_candidate(smaller.model_copy(update={"D_mm": 109}), space).Dw_mm == 14.399


def test_incompatible_recommendation_falls_back_without_relaxing_user_choices():
    specs = {"Dw_mm": dict(lower=17, upper=18, discrete_values=(17, 18), authority="USER_BOUNDED", source="test"),
             "Z": dict(lower=8, upper=8, authority="USER_FIXED", source="test")}
    problem = _layout_problem(specs=specs, recommendations={"Dpw_mm": Interval(lower=71, upper=72),
                                                          "Dw_mm": Interval(lower=18, upper=18)})
    batch = sample_initial_geometry(problem)
    assert batch.space_used == "OMEGA_HARD" and len(batch.candidates) == 30
    assert batch.rejected["FILLING_ANGLE_BOX_CONFLICT"] == 1 and batch.notes
    assert all(c.Z == 8 and c.Dw_mm in (17, 18) for c in batch.candidates)
    specs["Dw_mm"].update(lower=18, authority="USER_FIXED", discrete_values=None)
    specs["Z"].update(lower=12, upper=12)
    blocked = sample_initial_geometry(_layout_problem(specs=specs))
    assert not blocked.candidates and blocked.rejected["FILLING_ANGLE_BOX_CONFLICT"] == blocked.proposals == 2


def test_conditioned_proposals_when_internal_ranges_omitted():
    data = gearbox_task().model_dump(mode="json")
    data["internal_specs"] = {}
    problem = route_problem(DesignTaskBrief.model_validate(data), "m50")
    space = problem.omega_hard
    assert (space.bounds["fi"].lower, space.bounds["fi"].upper) == (0.505, 0.520)
    assert (space.bounds["fo"].lower, space.bounds["fo"].upper) == (0.515, 0.530)
    rng = Random(2)
    accepted = []
    for _ in range(100):
        try:
            candidate = _propose(space, rng, None)
            # Conditioned proposals leave both walls room before final DATA rounding.
            assert candidate.Dpw_mm >= candidate.d_mm + 1.2 * candidate.Dw_mm - 0.005 - 1e-10
            assert candidate.Dpw_mm <= candidate.D_mm - 1.2 * candidate.Dw_mm - 0.017 + 0.005 + 1e-10
            checked_geometry(candidate, space)
        except (DesignSpaceError, DGBGeometryError):
            continue
        accepted.append(candidate)
    assert len(accepted) >= 20
    assert len({c.Z for c in accepted}) > 1 and len({c.fi for c in accepted}) > 1
    assert all(c.d_mm == 50 and c.fi < (c.Dpw_mm - c.d_mm) / (2 * c.Dw_mm) for c in accepted)


class _SequenceEngine:
    """The test driver can swap this in without inspecting the engine's state."""

    def __init__(self, candidates: tuple[CandidateParameters, ...], evaluate: Callable):
        self.candidates = candidates
        self.evaluate = evaluate

    def start(self, problem, seed, *, coarse_results=()):
        return list(coarse_results)

    def import_results(self, problem, state, results):
        state.extend(results)
        return {row.candidate_id: row for row in state}

    def run_stage(self, problem, state, limits):
        result = self.evaluate(problem, self.candidates[len(state)])
        history = [*state, result]
        batch = summarize_stage((result,), stage_id=f"stage-{len(history)}")
        summary = OptimizationStage(
            **batch.model_dump(), proposals=1, evaluations=1, rejected={}, evaluated_sources={"TEST": 1},
            imported=0, cumulative=SearchCounts(stages=len(history), proposals=len(history),
                                               evaluations=len(history), solver_launches=len(history)),
            global_pareto=pareto_fronts(tuple(history)), best_objectives={}, improved=False,
            failure_examples=(), stop_reason="EVALUATION_LIMIT",
        )
        return summary, history


def test_test_engine_is_replaceable_for_the_same_driver(sample_solver):
    settings, _ = sample_solver
    problem = expansion_problem()
    first, second = _run_two(DGBBaselineEngine(settings), problem)
    candidates = (first.candidates[0].candidate, second.candidates[0].candidate)
    engine = _SequenceEngine(candidates, lambda p, c: evaluate_candidate(p, c, settings))
    replacement = _run_two(engine, problem)
    assert replacement[1].global_pareto == second.global_pareto
    assert replacement[1].cumulative.evaluations == 2
