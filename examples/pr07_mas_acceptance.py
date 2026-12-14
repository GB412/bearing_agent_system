"""Real V2 runs. The fixture supplies inputs and budgets only, never a Supervisor action."""

import argparse
import json
import os
from pathlib import Path
from types import SimpleNamespace

from bearing_agent_system.bearing_design_agent import BearingDesignResult, RouteScreen
from bearing_agent_system.bearing_design_task import (
    DesignProposal,
    brief_identity,
    compile_task,
    route_config,
)
from bearing_agent_system.design_space import SampleBatch, StageControl, build_route_problem
from bearing_agent_system.design_task import DesignTaskBrief, TechnicalRoute
from bearing_agent_system.engineering_evaluation import (
    PhysicalRunSettings,
    evaluate_candidate,
    summarize_stage,
)
from bearing_agent_system.llm_client import make_deepseek_model
from bearing_agent_system.mas_cli import build_workflow
from bearing_agent_system.mas_workflow import MASWorkflow
from bearing_agent_system.optimization_engine import DGBBaselineEngine, StageLimits
from bearing_agent_system.robas_dgb_input import _catalog_rows
from examples.pr05_design_acceptance import Recorder, _limit, _source, _write, gearbox_brief
from examples.pr06_diagnosis_acceptance import GEARBOX

A = (
    "帮我自主设计一只深沟球轴承，用于齿轮箱中间轴。开算。孔径50毫米固定，宽度26到29毫米，"
    "外径希望不超过108毫米，绝对不能超过112毫米。内圈转速6000到12000转每分钟，外圈固定不转，"
    "每只承受径向5000牛和轴向1000牛。环境50摄氏度，进油60摄氏度。"
    "套圈必须100Cr6，钢球可在100Cr6和轴承级氮化硅之间选择，油润滑可用VG32或VG46。"
    "内部结构由你定，希望功耗低、结构紧凑。基本寿命至少5小时，整体稳态温度不超过95摄氏度。"
)
C = (
    "请直接开始给低速重载压辊设计一只深沟球轴承。安装孔径50毫米，外径固定110毫米，"
    "宽度在27到32毫米，内圈每分钟800转，外圈固定不动。每只轴承径向6000牛、轴向700牛。"
    "环境35摄氏度，进油55摄氏度，油可用VG32或者VG46。两套圈100Cr6，滚动体和内部参数由你决定。"
    "优先降低峰值接触应力，再尽量节能，研究筛查的接触应力不得超过200 MPa。"
)


def _seed_b(workflow):
    """Re-evaluate a documented baseline sample with a declared clearance research threshold."""
    s = workflow.session
    basis = _source(6, "本对照的工作游隙研究门槛为至少 -0.047 mm，仍按给定固体参考温度评估。")
    brief = gearbox_brief()
    brief = brief.model_copy(update={
        "revision": brief.revision + 1, "quantitative_requirements": (
            *brief.quantitative_requirements, _limit("working_clearance_mm", -0.047, "mm", basis, lower=True),
        ),
    })
    records = Path(__file__).resolve().parents[1] / "docs" / "pr05" / "closeout_model_decisions.json"
    archived = json.loads(records.read_bytes())["regression_v5"]["."][0]["response"]
    draft = DesignProposal.model_validate_json(archived)
    oils = _catalog_rows(s.settings.resources / "Resource" / "lubricantDB.csv", "oilName", "Invalid catalog")
    task = compile_task(brief, draft, oils)
    screens = []
    for item in draft.routes[:2]:
        route = TechnicalRoute(route_id=item.route_id, discrete_config=route_config(task, item, oils),
                               source=item.rationale)
        problem = build_route_problem(task, route, omega_llm=item.omega_llm, recommendation_source=item.rationale,
                                      stage_control=workflow.control)
        candidate = evaluate_candidate(problem, GEARBOX, s.settings)
        screen = RouteScreen(
            problem=problem, samples=SampleBatch(candidates=(GEARBOX,), proposals=1, rejected={},
                                                 space_used="DECLARED_BASELINE", notes=()),
            evidence=summarize_stage((candidate,), stage_id="controlled-baseline"), kappa=(),
        )
        screen._settings = s.settings
        screens.append(screen)
    s.brief = workflow.requirement.brief = brief
    s.ready = True
    s.design = BearingDesignResult(brief=brief, task=task, screens=tuple(screens), rejected_routes={})
    workflow._install({row.problem.route.route_id: row.problem for row in screens},
                      {row.problem.route.route_id: row.evidence.candidates for row in screens},
                      screens[0].problem.route.route_id)


def _assess(case, report):
    trace = report["trace"]
    events = [item["event"] for item in trace]
    checks = {"bounded": report["replanning_iterations"] <= 50, "stage_ran": "search_completed" in events,
              "decision_observed": "decision" in events, "finished": report["terminal"] is not None}
    if case == "A":
        checks["natural_language"] = report["brief"]["application"] is not None
        checks["credible_delivery"] = bool(report["solutions"])
    if case == "B":
        taken = next((i for i, item in enumerate(trace) if item["event"] == "design_completed"
                      and item.get("applied_fields")), None)
        checks["autonomous_diagnosis"] = "diagnosis_completed" in events
        checks["targeted_and_searched"] = (
            taken is not None and "diagnosis_completed" in events[:taken] and "search_completed" in events[taken + 1:]
        )
    return checks


def _controlled_regrade(root, settings):
    requirement = SimpleNamespace(brief=gearbox_brief())
    workflow = MASWorkflow(requirement, None, DGBBaselineEngine(settings), None, None, settings=settings,
                           stage_control=StageControl(seed=208, sample_count=2),
                           limits=StageLimits(max_proposals=60, max_evaluations=2))
    _seed_b(workflow)
    s = workflow.session
    old_brief, old_routes = s.brief, s.routes
    source = _source(8, "受控回归把工作游隙研究门槛改为至少 -0.060 mm，其余输入相同。")
    updated = _limit("working_clearance_mm", -0.060, "mm", source, lower=True)
    s.brief = old_brief.model_copy(update={"revision": old_brief.revision + 1,
                                          "quantitative_requirements": (
                                              *old_brief.quantitative_requirements[:-1], updated,
                                          )})
    workflow._change_brief(old_brief, None)
    problems = {}
    for key, run in old_routes.items():
        old = run.problem
        data = old.task.model_dump()
        data["task_id"] = brief_identity(s.brief)
        data["performance_requirements"]["constraints"][-1]["threshold"] = -0.060 / 1000
        task = DesignTaskBrief.model_validate(data)
        problems[key] = build_route_problem(task, old.route, omega_llm=old.omega_llm,
                                            recommendation_source=old.recommendation_source, stage_control=old.stage_control)
    workflow._install(problems, {}, next(iter(problems)))
    pairs = [(next(iter(old_routes[key].evaluations.values())), next(iter(run.evaluations.values())))
             for key, run in s.routes.items()]
    regraded = next(row for row in s.trace if row["event"] == "regraded")
    checks = {"new_evaluation_and_task_ids": all(a.evaluation_id != b.evaluation_id
                                                and a.task_signature != b.task_signature and a.candidate == b.candidate
                                                for a, b in pairs),
              "physical_cache_reused": regraded["cache_hits"] > 0,
              "bounded": regraded["evaluations"] == len(pairs) == 2}
    _write(root / "regraded.json", [
        {"original": a.model_dump(mode="json"), "current": b.model_dump(mode="json")} for a, b in pairs
    ])
    _write(root / "acceptance.json", {"checks": checks, "regraded": regraded, "calls": 0})
    print(json.dumps(checks), flush=True)
    return 0 if all(checks.values()) else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("resources", "reference-data", "out"):
        parser.add_argument(f"--{name}", required=True, type=Path)
    parser.add_argument("--case", choices=("A", "B", "C", "all", "mechanism"), default="all")
    parser.add_argument("--model")
    args = parser.parse_args()
    if os.environ.get("RUN_DEEPSEEK_LIVE") != "1":
        parser.error("Set RUN_DEEPSEEK_LIVE=1 for the joint run")
    os.environ["LANGSMITH_TRACING"] = "false"
    os.environ["LANGCHAIN_TRACING_V2"] = "false"
    root = args.out.resolve()
    root.mkdir(parents=True, exist_ok=False)
    if args.case == "mechanism":
        return _controlled_regrade(root, PhysicalRunSettings(args.resources.resolve(), args.reference_data.resolve(),
                                                            root / "runs", root / "cache", timeout_s=40))
    model = make_deepseek_model(args.model)
    outcome = {}
    choices = ("A", "B", "C") if args.case == "all" else (args.case,)
    for case in choices:
        folder = root / case
        folder.mkdir()
        settings = PhysicalRunSettings(args.resources.resolve(), args.reference_data.resolve(), folder / "runs",
                                       folder / "cache", timeout_s=40)
        calls = []
        workflow = build_workflow(Recorder(model, calls), settings,
                                  control=StageControl(seed=308 if case == "C" else 208, sample_count=2,
                                                       max_proposals=100),
                                  limits=StageLimits(max_proposals=60, max_evaluations=2), max_probes=int(case == "B"))
        try:
            if case == "B":
                _seed_b(workflow)
            report = workflow.submit({"A": A, "C": C}.get(case), start=True)
            result = _assess(case, report)
        except Exception as exc:
            report = workflow.report()
            result = {"runner_error": f"{type(exc).__name__}: {exc}"}
        _write(folder / "result.json", report)
        _write(folder / "model-decisions.json", calls)
        usage = {key: sum((row.get("usage") or {}).get(key, 0) for row in calls)
                 for key in ("input_tokens", "output_tokens", "total_tokens")}
        outcome[case] = {"checks": result, "calls": len(calls), "usage": usage,
                         "actions": [row["action"] for row in report["trace"] if row["event"] == "decision"],
                         "evaluations": sum(row.get("evaluations", 0) for row in report["trace"]),
                         "exe_launches_including_seed": len(list(settings.output_dir.rglob("process.log"))),
                         "cache_hits": sum(row.get("cache_hits", 0) for row in report["trace"])}
        print(case, json.dumps(outcome[case], ensure_ascii=False), flush=True)
        _write(root / "acceptance.json", {"model": model.model_name, "cases": outcome})
    return 0 if all(all(value is True for value in row["checks"].values()) for row in outcome.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
