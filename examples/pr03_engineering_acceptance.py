"""Exercise the in-process optimization contract with the original Windows RoBAS."""

import argparse
from pathlib import Path

from bearing_agent_system.design_space import build_route_problem, coarse_sample
from bearing_agent_system.design_task import DesignTaskBrief, Interval
from bearing_agent_system.engineering_evaluation import PhysicalRunSettings, evaluate_samples
from bearing_agent_system.optimization_engine import DGBBaselineEngine, StageLimits
from examples.pr02_engineering_acceptance import (
    _hash_file,
    _read,
    _write,
    gearbox_task,
    route_problem,
)


def expansion_problem(*, minimum_life_h=None, free_clearance_um=0):
    """Two-diameter control with the PR-02 envelope and conventional groove curvatures."""
    data = gearbox_task().model_dump(mode="json")
    data["envelope_specs"]["D_mm"].update(
        lower=107.29, upper=110, authority="USER_BOUNDED", discrete_values=[107.29, 110],
    )
    data["envelope_specs"]["B_mm"].update(lower=26.97, upper=26.97, authority="USER_FIXED")
    for key, value in {"Dw_mm": 22, "Z": 6, "Dpw_mm": 77.22, "fi": 0.515,
                       "fo": 0.525, "free_clearance_um": free_clearance_um}.items():
        data["internal_specs"][key].update(
            lower=value, upper=value, authority="USER_FIXED", discrete_values=None,
        )
    performance = data["performance_requirements"]
    performance["objectives"] = performance["objectives"][:1]
    if minimum_life_h is not None:
        performance["constraints"] = [{
            "constraint_id": "research-life", "metric": "life_current_lp_basic_h", "unit": "h",
            "operator": ">=", "threshold": minimum_life_h, "verifiable_by_robas": True,
            "scope": "RESEARCH", "source": "Controlled search and short-circuit verification",
        }]
    task = DesignTaskBrief.model_validate(data)
    base = route_problem(task, "m50")
    return build_route_problem(
        task, base.route, omega_llm={"D_mm": Interval(lower=110, upper=110)},
        recommendation_source="Two-diameter controlled expansion", stage_control=base.stage_control,
    )


def _stages(engine, problem, seed, limits, *, coarse=(), count=2):
    state = engine.start(problem, seed, coarse_results=coarse)
    stages = []
    for _ in range(count):
        progress, state = engine.run_stage(problem, state, limits)
        stages.append(progress)
    return stages, state


def _sequence(stages):
    return [[(row.candidate_id, row.qualification, tuple(obj.value for obj in row.objectives))
             for row in stage.candidates] for stage in stages]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("resources", "reference-data", "out"):
        parser.add_argument(f"--{name}", required=True, type=Path)
    args = parser.parse_args()
    root = args.out.resolve()
    root.mkdir(parents=True, exist_ok=False)
    settings = PhysicalRunSettings(args.resources.resolve(), args.reference_data.resolve(),
                                   root / "runs", root / "cache", timeout_s=40)
    engine = DGBBaselineEngine(settings)
    problem = route_problem(gearbox_task(), "m50")
    coarse = evaluate_samples(problem, coarse_sample(problem), settings, stage_id="import")
    limits = StageLimits(max_proposals=80, max_evaluations=5)
    seed = 308
    stages, _ = _stages(engine, problem, seed, limits, coarse=coarse.candidates)
    replay, _ = _stages(engine, problem, seed, limits, coarse=coarse.candidates)
    assert _sequence(stages) == _sequence(replay)
    for cold, warm in zip(stages, replay, strict=True):
        assert (cold.proposals, cold.rejected, cold.global_pareto) == (
            warm.proposals, warm.rejected, warm.global_pareto,
        )
        # Only successful runs are cached. A failed EXE must run again on replay.
        for original, repeated in zip(cold.candidates, warm.candidates, strict=True):
            for before, after in zip(original.cases, repeated.cases, strict=True):
                assert after.solver_launched == (before.solver_launched and before.state == "INVALID")
                if before.state == "EVALUATED":
                    assert after.cache_status == "HIT"
    assert sum(stage.cache_hits for stage in replay) > 0
    assert all(stage.evaluations > 0 for stage in stages)
    assert all(any(stage.global_pareto.values()) for stage in stages)
    assert stages[-1].cumulative.stages == 2
    ids = [row.candidate_id for stage in stages for row in stage.candidates]
    assert len(ids) == len(set(ids)) and set(ids).isdisjoint(r.candidate_id for r in coarse.candidates)

    control = expansion_problem()
    small_limits = StageLimits(max_proposals=24, max_evaluations=1)
    expansion, old_state = _stages(engine, control, seed, small_limits, count=3)
    assert [s.candidates[0].candidate.D_mm for s in expansion[:2]] == [110, 107.29]
    assert expansion[1].improved and not expansion[2].improved and expansion[2].evaluations == 0
    assert all(any(s.global_pareto.values()) for s in expansion)
    assert expansion[1].candidates[0].objectives[0].value < expansion[0].candidates[0].objectives[0].value

    fallback, _ = engine.run_stage(
        control, engine.start(control, seed), StageLimits(max_proposals=24, max_evaluations=2),
    )
    assert [row.candidate.D_mm for row in fallback.candidates] == [110, 107.29]
    assert fallback.evaluated_sources == {"INITIAL": 1, "GLOBAL": 1}
    assert fallback.solver_launches == 0 and fallback.cache_hits == len(fallback.candidates)

    changed = expansion_problem(minimum_life_h=10_000)
    try:
        engine.run_stage(changed, old_state, small_limits)
    except ValueError as exc:
        assert "problem changed" in str(exc)
    else:
        raise AssertionError("Reused old state for changed requirements")
    failures, _ = _stages(engine, changed, seed, small_limits)
    for stage in failures:
        assert stage.evaluations == 1 and stage.solver_launches == 0 and stage.cache_hits == 1
        assert stage.candidates[0].check_states == {"research-life": "FAIL"}
        assert stage.failure_examples and not any(stage.global_pareto.values())
    assert failures[0].candidates[0].candidate_id == expansion[0].candidates[0].candidate_id
    assert failures[0].candidates[0].evaluation_id != expansion[0].candidates[0].evaluation_id

    abnormal = expansion_problem(free_clearance_um=80)
    exits, _ = _stages(engine, abnormal, seed, small_limits)
    first_failure = exits[0].candidates[0]
    assert first_failure.qualification == "CALCULATION_INVALID"
    assert all(case.process_exit_code == 408 and case.cache_status == "MISS" for case in first_failure.cases)
    assert not any(exits[0].global_pareto.values())
    assert exits[1].evaluations == 1 and exits[1].solver_launches > 0

    _write(root / "problem.json", problem.model_dump(mode="json"))
    _write(root / "control-problem.json", control.model_dump(mode="json"))
    _write(root / "changed-problem.json", changed.model_dump(mode="json"))
    _write(root / "abnormal-problem.json", abnormal.model_dump(mode="json"))
    _write(root / "coarse.json", coarse.model_dump(mode="json"))
    _write(root / "initial-fallback.json", fallback.model_dump(mode="json"))
    for label, group in (("baseline", stages), ("warm-replay", replay),
                         ("expansion", expansion), ("life-threshold", failures), ("solver-exit", exits)):
        for stage in group:
            _write(root / f"{label}-{stage.stage_id}.json", stage.model_dump(mode="json"))
    first_run = Path(stages[0].candidates[0].cases[0].run_directory)
    _write(root / "acceptance.json", {
        "passed": True, "seed": seed, "limits": limits.model_dump(),
        "solver_exe_sha256": _read(first_run / "solver_probe_report.json")["exe"]["sha256"],
        "reference_sha256": _hash_file(settings.reference_data),
        "coarse": {"evaluations": len(coarse.candidates), "solver_launches": coarse.solver_launches,
                   "cache_hits": coarse.cache_hits},
        "initial_fallback": fallback.model_dump(exclude={"candidates", "failure_examples"}),
        "solver_exit_codes": [[case.process_exit_code for c in stage.candidates for case in c.cases]
                              for stage in exits],
        **{label: [stage.model_dump(exclude={"candidates", "failure_examples"}) for stage in group]
           for label, group in (("baseline", stages), ("warm_replay", replay),
                                ("expansion", expansion), ("life_threshold", failures), ("solver_exit", exits))},
    })
    print(root / "acceptance.json")


if __name__ == "__main__":
    main()
