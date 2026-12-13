from collections.abc import Callable
from random import Random

import pytest
from test_pr02_engineering import sample_solver as sample_solver

from bearing_agent_system.design_space import (
    DesignSpaceError,
    build_route_problem,
    checked_geometry,
    coarse_sample,
)
from bearing_agent_system.design_task import CandidateParameters, DesignTaskBrief
from bearing_agent_system.dgb_geometry import DGBGeometryError
from bearing_agent_system.engineering_evaluation import (
    evaluate_candidate,
    pareto_fronts,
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
    assert stages[1].cumulative.stages == 2 and stages[1].cumulative.solver_launches == 4
    assert len(calls) == 4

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
    assert empty.stop_reason == "PROPOSAL_LIMIT" and len(calls) == 8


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
    assert len(calls) == 8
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
        assert failure.cases[1].state == "SKIPPED"
        assert _violation(failure, {spec.constraint_id: spec}) == pytest.approx(
            (spec.threshold - failure.cases[0].checks[0].observed) / spec.threshold
        )
        assert _violation(failure, {spec.constraint_id: spec.model_copy(
            update={"threshold": 0},
        )}) is None
    assert stages[0].candidates[0].candidate_id != stages[1].candidates[0].candidate_id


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
    for stage in stages:
        failed = stage.failure_examples[0]
        assert failed.qualification == "CALCULATION_INVALID" and not any(stage.global_pareto.values())
        assert failed.cases[0].process_exit_code == 408
        assert failed.cases[0].run_directory and _violation(failed, {}) is None
        assert stage.solver_launches == 2 and stage.cache_hits == 0


def test_conditioned_proposals_when_internal_ranges_omitted():
    data = gearbox_task().model_dump(mode="json")
    data["internal_specs"] = {}
    problem = route_problem(DesignTaskBrief.model_validate(data), "m50")
    space = problem.omega_hard
    assert space.bounds["fi"].upper > 1_000
    rng = Random(2)
    accepted = []
    for _ in range(100):
        try:
            candidate = _propose(space, rng, None)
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
        return coarse_results

    def run_stage(self, problem, state, limits):
        result = self.evaluate(problem, self.candidates[len(state)])
        history = (*state, result)
        batch = summarize_stage((result,), stage_id=f"stage-{len(history)}")
        summary = OptimizationStage(
            **batch.model_dump(), proposals=1, evaluations=1, rejected={}, evaluated_sources={"TEST": 1},
            imported=0, cumulative=SearchCounts(stages=len(history), proposals=len(history),
                                               evaluations=len(history), solver_launches=2 * len(history)),
            global_pareto=pareto_fronts(history), best_objectives={}, improved=False,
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
