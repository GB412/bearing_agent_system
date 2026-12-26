"""Run the fixed PR-06 diagnosis matrix with DeepSeek and Windows RoBAS."""

import argparse
import json
import os
from pathlib import Path

from bearing_agent_system.bearing_design_agent import (
    BearingDesignAgent,
    BearingDesignResult,
    RouteScreen,
)
from bearing_agent_system.bearing_design_task import DesignProposal, compile_task, route_config
from bearing_agent_system.design_space import (
    SampleBatch,
    StageControl,
    build_route_problem,
    checked_geometry,
)
from bearing_agent_system.design_task import CandidateParameters, Interval, TechnicalRoute
from bearing_agent_system.dgb_geometry import ROBAS_MAX_BALL_COUNT
from bearing_agent_system.diagnosis_agent import DiagnosisAgent
from bearing_agent_system.engineering_evaluation import (
    PhysicalRunSettings,
    evaluate_candidate,
    summarize_stage,
    verify_candidate_evidence,
)
from bearing_agent_system.llm_client import make_deepseek_model
from bearing_agent_system.optimization_engine import DGBBaselineEngine, StageLimits
from bearing_agent_system.robas_dgb_input import _catalog_rows
from examples.pr02_engineering_acceptance import gearbox_task, route_problem
from examples.pr03_engineering_acceptance import expansion_problem
from examples.pr05_design_acceptance import Recorder, _write, gearbox_brief, loaded_brief

CONTROL = StageControl(seed=208, sample_count=1, max_proposals=120)
GEARBOX = CandidateParameters(d_mm=50, D_mm=93.06, B_mm=27.99, Dw_mm=12.803, Z=9, Dpw_mm=66.57,
                              fi=0.515, fo=0.5224470039946834, free_clearance_um=6)
ROLLER = CandidateParameters(d_mm=50, D_mm=110, B_mm=28.14, Dw_mm=18.344, Z=8, Dpw_mm=77.76,
                             fi=0.515, fo=0.5224470039946834, free_clearance_um=6)


def _archived_plan(index):
    # Only borrow the archived routes and shared solid reference. The brief sets speed and load.
    docs = Path(__file__).resolve().parents[1] / "docs" / "pr05"
    responses = json.loads((docs / "closeout_model_decisions.json").read_bytes())["regression_v5"]["."]
    raw = json.loads(responses[index]["response"])
    temperature, = {c["solid_temperature_c"] for c in raw.pop("cases")}
    return DesignProposal.model_validate(raw | {"solid_temperature_c": temperature,
                                                 "temperature_rationale": "Archived PR-05 solid reference"})


def _cases(settings):
    oils = _catalog_rows(settings.resources / "Resource" / "lubricantDB.csv", "oilName", "Invalid directory")
    for index, route_id, brief in ((0, "candidate-steel-vg32", gearbox_brief()), (4, "candidate-a", loaded_brief())):
        plan = _archived_plan(index)
        task = compile_task(brief, plan, oils)
        proposal = next(route for route in plan.routes if route.route_id == route_id)
        if index == 4:
            # Preserve the archived stress-violation control (not a production fit default).
            proposal = proposal.model_copy(update={
                "inner_fit_um": 50, "outer_fit_um": 10,
                "configuration_basis": dict.fromkeys(("inner_fit_um", "outer_fit_um"), "PR-06 stress control"),
            })
        route = TechnicalRoute(route_id=route_id, source=proposal.rationale,
                               discrete_config=route_config(task, proposal, oils))
        yield brief, build_route_problem(task, route, omega_llm=proposal.omega_llm,
                                         recommendation_source=proposal.rationale, stage_control=CONTROL)


def _diagnose(root, name, agent, problem, evidence, settings, focus, max_probes=0):
    _write(root / f"{name}-problem.json", problem.model_dump(mode="json"))
    _write(root / f"{name}-source.json", [item.model_dump(mode="json") for item in evidence])
    report = agent.diagnose(problem, evidence, settings=settings, focus=focus, max_probes=max_probes)
    _write(root / f"{name}-diagnosis.json", report.model_dump(mode="json"))
    print(name, report.analysis_error or [item.kind for item in report.findings], flush=True)
    return report


def _stages(engine, problem, count, *, seed=308, proposals=24):
    state = engine.start(problem, seed)
    stages = []
    for _ in range(count):
        stage, state = engine.run_stage(problem, state, StageLimits(max_proposals=proposals, max_evaluations=1))
        stages.append(stage)
    return stages


def _geometry_control(root, agent, settings):
    base = route_problem(gearbox_task(), "m50")
    count = Interval(lower=ROBAS_MAX_BALL_COUNT, upper=ROBAS_MAX_BALL_COUNT)
    geometry = build_route_problem(base.task, base.route, omega_llm=base.omega_llm | {"Z": count},
                                   recommendation_source="Fixed geometry-rejection control", stage_control=CONTROL)
    stage = _stages(DGBBaselineEngine(settings), geometry, 1, seed=4, proposals=1)[0]
    report = _diagnose(root, "geometry", agent, geometry, (stage,), settings,
                       "几何提案未形成合法候选，说明证据能支持的搜索建议。")
    return (
        stage.evaluations == stage.solver_launches == 0
        and stage.rejected == {"FILLING_ANGLE_BOX_CONFLICT": 1}
        and any(f.kind == "SEARCH" for f in report.findings)
        and report.facts["stage-1"]["initial_ball_spacing"]["overlap_throughout_box"]
        and any(s.intent == "REVISE_ROUTE" and set(s.affected_fields) & {"Z", "Dw_mm", "Dpw_mm"}
                and "stage-1" in s.evidence_ids for s in report.suggestions)
    )


def _revision_outcome(original, revised, affected_fields, settings):
    if revised.lead is None or revised.blockers or revised.task != original.task:
        return None
    expected = set(affected_fields)
    applied = None
    for row in revised.screens:
        problem = row.problem
        if problem.task != original.task:
            return None
        for candidate in row.samples.candidates:
            checked_geometry(candidate, problem.omega_hard)
        for candidate in row.evidence.candidates:
            verify_candidate_evidence(candidate, problem, settings)
            checked_geometry(candidate.candidate, problem.omega_hard)
        old, new = original.route.discrete_config, problem.route.discrete_config
        changed = {field for field in type(old).model_fields if getattr(old, field) != getattr(new, field)}
        if problem.route.route_id == original.route.route_id:
            changed.update(field for field in original.omega_init.bounds
                           if (original.omega_init.bounds[field], original.omega_init.discrete_values.get(field))
                           != (problem.omega_init.bounds[field], problem.omega_init.discrete_values.get(field)))
        if expected and expected <= changed and applied is None:
            applied = {"status": "APPLIED", "route_id": problem.route.route_id, "matched_fields": sorted(expected)}
    decline = revised.feedback_decline
    if decline and expected == set(decline.affected_fields):
        return {"status": "DECLINED", "reason": decline.reason, "matched_fields": sorted(expected)}
    return applied


def _design_revision(root, report, model, brief, gear, point, settings):
    chosen = next((i for i, item in enumerate(report.suggestions)
                   if item.intent == "REVISE_ROUTE" and item.affected_fields == ("free_clearance_um",)
                   and any(ref.startswith("probe-") for ref in item.evidence_ids)), None)
    if chosen is None:
        return False
    feedback = report.to_design_feedback(chosen)
    contrast = next((probe.candidate for probe in report.probes
                     if probe.changes == {"free_clearance_um": (GEARBOX.free_clearance_um, 10)}), None)
    if contrast is None or not all(any(row is item for row in feedback.evidence) for item in (point, contrast)):
        return False
    _write(root / "design-feedback.json", feedback.model_dump(mode="json"))
    _write(root / "design-selected-suggestion.json", report.suggestions[chosen].model_dump(mode="json"))
    screen = RouteScreen(
        problem=gear, samples=SampleBatch(candidates=(GEARBOX,), proposals=1, rejected={},
                                         space_used="ACCEPTANCE_CONTROL", notes=()),
        evidence=summarize_stage((point,), stage_id="initial-reference"), kappa=(),
    )
    screen._settings = settings
    prior = BearingDesignResult(brief=brief, task=gear.task, screens=(screen,), rejected_routes={})
    revision = BearingDesignAgent(model).design(brief, previous=prior, feedback=feedback,
                                               settings=settings, stage_control=CONTROL)
    _write(root / "design-revision.json", revision.model_dump(mode="json"))
    outcome = _revision_outcome(gear, revision, feedback.affected_fields, settings)
    _write(root / "design-revision-check.json", outcome)
    return outcome is not None


def _power_report(root, agent, gear, point, settings):
    return _diagnose(root, "power-clearance", agent, gear, (point,), settings,
                     "分析当前工况的功耗和工作游隙，整体热平衡限值需单列。"
                     "需要查明当前工作游隙对初始游隙的局部响应，若有诊断价值，请对当前同一几何仅将初始游隙设为"
                     "10 μm作一个对照点，其他条件保持。如果对照支持调整优先推荐域，给出一个明确的 "
                     "REVISE_ROUTE 建议，仅涉及 free_clearance_um，并引用对照证据。", max_probes=1)


def run_closeout(root, settings, model):
    agent = DiagnosisAgent(model)
    geometry = _geometry_control(root, agent, settings)
    (brief, gear), _ = _cases(settings)
    point = evaluate_candidate(gear, GEARBOX, settings)
    report = _power_report(root, agent, gear, point, settings)
    revision = _design_revision(root, report, model, brief, gear, point, settings)
    return {"P6-06-coupled-geometry": geometry, "P6-07-targeted-revision": revision}


def run(root, settings, model):
    agent = DiagnosisAgent(model)
    checks = {}
    (brief, gear), (_, roller) = _cases(settings)
    point = evaluate_candidate(gear, GEARBOX, settings)
    loaded = evaluate_candidate(roller, ROLLER, settings)
    stress = _diagnose(root, "stress", agent, roller, (loaded,), settings,
                       "定位低速重载压辊的实测研究性应力违约。请核对工况、门槛及控制接触位置。")
    engine = DGBBaselineEngine(settings)
    shortage = expansion_problem(minimum_life_h=10_000)
    life = _stages(engine, shortage, 1)[0]
    lifetime = _diagnose(root, "life", agent, shortage, (life,), settings,
                         "定位已观测寿命不足，明确计算所用寿命模型和适用工况。")
    checks["P6-01-stress-and-life"] = (
        loaded.check_states["user-1-upper"] == "FAIL" and life.failed_checks == {"research-life": 1}
        and all(any(row.kind == "VIOLATION" for row in report.findings) for report in (stress, lifetime))
    )
    report = _power_report(root, agent, gear, point, settings)
    checks["P6-02-power-clearance"] = (
        all(case.state == "EVALUATED" for case in point.cases)
        and any(row.kind == "PERFORMANCE" for row in report.findings)
    )
    checks["P6-04-overall-thermal"] = point.check_states["user-3-upper"] == "UNVERIFIED" and any(
        row.kind == "UNVERIFIED" for row in report.findings
    )
    checks["P6-05-real-controlled-probe"] = (
        report.probe_evaluations == 1 and report.solver_launches > 0 and len(report.probes) == 1
        and set(report.probes[0].changes) == {"free_clearance_um"}
        and report.probes[0].changes["free_clearance_um"][1] == 10
    )
    abnormal = expansion_problem(free_clearance_um=80)
    failed = _stages(engine, abnormal, 1)[0]
    exit_report = _diagnose(root, "exit408", agent, abnormal, (failed,), settings,
                            "区分进程异常、输出有效性和物理可行性，说明当前可作何判断。")
    checks["P6-03-exit408"] = (
        all(case.process_exit_code == 408 for case in failed.candidates[0].cases)
        and any(row.kind == "CALCULATION" for row in exit_report.findings)
    )
    control = expansion_problem()
    stalled = _stages(engine, control, 3)[-1]
    stopped = _diagnose(root, "duplicates", agent, control, (stalled,), settings,
                        "本阶段没有新增评价，解释搜索停止与物理可行性之间的界线。")
    geometry = _geometry_control(root, agent, settings)
    checks["P6-06-empty-stages"] = (
        stalled.rejected == {"DUPLICATE": 24} and stalled.evaluations == 0 and geometry
        and not stopped.probes and any(f.kind == "SEARCH" for f in stopped.findings)
    )
    normal = _diagnose(root, "normal-scope", agent, gear, (point,), settings,
                       "仅检查声明的几何安装界限。不要把研究性数值异常或未验证项解释为安装违约。")
    checks["P6-06-normal-scope"] = not normal.analysis_error and not normal.probes and not any(
        row.kind == "VIOLATION" for row in normal.findings
    )
    checks["P6-07-real-design-revision"] = _design_revision(root, report, model, brief, gear, point, settings)
    return checks


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("resources", "reference-data", "out"):
        parser.add_argument(f"--{name}", required=True, type=Path)
    parser.add_argument("--model")
    parser.add_argument("--closeout", action="store_true", help="Run only the coupled geometry and targeted revision checks")
    args = parser.parse_args()
    if os.environ.get("RUN_DEEPSEEK_LIVE") != "1":
        parser.error("Set RUN_DEEPSEEK_LIVE=1 to run this joint acceptance")
    os.environ["LANGSMITH_TRACING"] = "false"
    os.environ["LANGCHAIN_TRACING_V2"] = "false"
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    settings = PhysicalRunSettings(args.resources.resolve(), args.reference_data.resolve(), out / "runs", out / "cache",
                                   timeout_s=40)
    model = make_deepseek_model(args.model)
    calls = []
    try:
        checks = (run_closeout if args.closeout else run)(out, settings, Recorder(model, calls))
    finally:
        _write(out / "model-decisions.json", calls)
    result = {"checks": checks, "model": model.model_name, "calls": len(calls),
              "usage": {key: sum((call.get("usage") or {}).get(key, 0) for call in calls)
                        for key in ("input_tokens", "output_tokens", "total_tokens")}}
    _write(out / "acceptance.json", result)
    print(json.dumps(result), flush=True)
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
