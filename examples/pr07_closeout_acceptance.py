"""Small real closeout runs for autonomous revision and clarification."""

import argparse
import os
from pathlib import Path

from bearing_agent_system.bearing_design_agent import BearingDesignResult
from bearing_agent_system.design_space import StageControl, build_route_problem
from bearing_agent_system.design_task import Interval
from bearing_agent_system.dgb_geometry import ROBAS_MAX_BALL_COUNT
from bearing_agent_system.engineering_evaluation import PhysicalRunSettings
from bearing_agent_system.llm_client import make_deepseek_model
from bearing_agent_system.mas_cli import build_workflow
from bearing_agent_system.optimization_engine import StageLimits
from examples.pr05_design_acceptance import Recorder, _write
from examples.pr07_mas_acceptance import C, _seed_b

REQUEST = C + " 外壳的绝对安装上限是112毫米，当前外径仍固定110毫米。"
REPLY = "不放宽200 MPa的研究筛查上限，也不改现有安装尺寸或112毫米的绝对上限。请继续按原要求判断。如果目前没有达标方案，就按现有证据结束并交付。"
INTERACTIVE_REQUEST = REQUEST + " 我授权初次设计和首次试算。首阶段之后，请先问我是否坚持当前研究筛查要求，再决定继续计算或交付。"


class _ExperimentalLimit(RuntimeError):
    pass


def _limit_real_decisions(workflow, maximum):
    decide = workflow.supervisor.decide
    count = 0

    def limited(context):
        nonlocal count
        if count >= maximum:
            raise _ExperimentalLimit("Fixed live experiment stopped before another model call")
        count += 1
        return decide(context)

    workflow.supervisor.decide = limited


def _autonomous(workflow):
    _seed_b(workflow)
    current = workflow.session
    first = current.design.screens[0]
    original = first.problem
    count = Interval(lower=ROBAS_MAX_BALL_COUNT, upper=ROBAS_MAX_BALL_COUNT)
    problem = build_route_problem(
        original.task, original.route,
        omega_llm=original.omega_llm | {"Z": count,
                                        "Dw_mm": Interval(lower=22, upper=22.5),
                                        "Dpw_mm": Interval(lower=73.5, upper=75)},
        recommendation_source="Controlled initial recommendation", stage_control=workflow.control,
    )
    screen = first.model_copy(update={"problem": problem})
    current.design = BearingDesignResult(brief=current.brief, task=problem.task, screens=(screen,), rejected_routes={})
    workflow._install({problem.route.route_id: problem}, {problem.route.route_id: first.evidence.candidates},
                      problem.route.route_id)
    try:
        report = workflow.submit(start=True)
    except _ExperimentalLimit:
        report = workflow.report() | {"experiment_stopped": True}
    trace = report["trace"]
    route_id = problem.route.route_id
    initial = next(item for item in trace if item["event"] == "search_completed")
    diagnosis = next((i for i, item in enumerate(trace)
                      if item["event"] == "diagnosis_completed" and item["route"] == route_id), None)
    revisions = [(i, item) for i, item in enumerate(trace) if item["event"] == "design_completed"
                 and item["target_route"] == route_id and item["requested_fields"] and item["applied_fields"]
                 and item["previous_problem_ref"] != item["problem_ref"] and diagnosis is not None and i > diagnosis]
    searched = any(
        search["event"] == "search_completed" and search["route"] == route_id
        and search["problem_ref"] == revision["problem_ref"]
        and (search["solver_launches"] > 0 or search["cache_hits"] > 0)
        for index, revision in revisions for search in trace[index + 1:]
    )
    return report, {"initial_geometric_failure": initial["evaluations"] == 0 and bool(initial["rejected"]),
                    "autonomous_diagnosis": diagnosis is not None,
                    "autonomous_targeted_revision": bool(revisions), "searched_revised_problem": searched}


def _clarification(workflow, calls, request):
    try:
        before = workflow.submit(request, start=True)
    except _ExperimentalLimit:
        return workflow.report() | {"experiment_stopped": True}, {"asked": False}
    if not before["pending"]:
        return before, {"asked": False}
    old = {key: (route.problem, route.optimizer_state) for key, route in workflow.session.routes.items()}
    paused_trace_length = len(before["trace"])
    start = len(calls)
    old_runs = len(list(workflow.session.settings.output_dir.rglob("process.log")))
    old_requests = len(list(workflow.session.settings.output_dir.rglob("DATA.txt")))
    idle = workflow.submit(start=True)
    waiting_safe = idle["pending"] == before["pending"] and len(calls) == start and old_runs == len(
        list(workflow.session.settings.output_dir.rglob("process.log"))
    ) and old_requests == len(list(workflow.session.settings.output_dir.rglob("DATA.txt")))
    try:
        after = workflow.submit(REPLY)
    except _ExperimentalLimit:
        after = workflow.report() | {"experiment_stopped": True}
    receipt = after["latest_clarification"]
    resumed = any(item["event"] == "decision" for item in after["trace"][paused_trace_length:])
    same_problem = any(route.problem is old[key][0] and route.optimizer_state is old[key][1]
                       for key, route in workflow.session.routes.items() if key in old)
    return {"before": {k: v for k, v in before.items() if k != "trace"}, "after": after}, {
        "asked": True, "waiting_did_not_compute": waiting_safe, "exact_reply_retained": receipt["user_reply"] == REPLY,
        "conserved_brief_and_bound": before["brief"] == after["brief"]
        and after["brief"].get("envelope", {}).get("D_mm", {}).get("absolute") is not None,
        "resumed_and_retained_state": resumed and same_problem,
        "finished": bool(after["terminal"]),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("resources", "reference-data", "out"):
        parser.add_argument(f"--{name}", required=True, type=Path)
    parser.add_argument("--case", choices=("D", "H", "H2"), required=True)
    args = parser.parse_args()
    if os.environ.get("RUN_DEEPSEEK_LIVE") != "1":
        parser.error("Set RUN_DEEPSEEK_LIVE=1 for a real run")
    os.environ["LANGSMITH_TRACING"] = "false"
    os.environ["LANGCHAIN_TRACING_V2"] = "false"
    root = args.out.resolve()
    root.mkdir(parents=True, exist_ok=False)
    settings = PhysicalRunSettings(args.resources.resolve(), args.reference_data.resolve(), root / "runs", root / "cache",
                                   timeout_s=40)
    calls = []
    model = make_deepseek_model()
    workflow = build_workflow(Recorder(model, calls), settings,
                              control=StageControl(seed=4 if args.case == "D" else 308, sample_count=1, max_proposals=60),
                              limits=StageLimits(max_proposals=1 if args.case == "D" else 40, max_evaluations=1),
                              max_probes=int(args.case == "D"))
    _limit_real_decisions(workflow, {"D": 8, "H": 10, "H2": 4}[args.case])
    try:
        report, checks = _autonomous(workflow) if args.case == "D" else _clarification(
            workflow, calls, INTERACTIVE_REQUEST if args.case == "H2" else REQUEST,
        )
    finally:
        _write(root / "model-decisions.json", calls)
    _write(root / "result.json", report)
    usage = {key: sum((row.get("usage") or {}).get(key, 0) for row in calls)
             for key in ("input_tokens", "output_tokens", "total_tokens")}
    result = {"case": args.case, "checks": checks, "calls": len(calls), "usage": usage,
              "exe_launches": len(list(settings.output_dir.rglob("process.log"))),
              "requests": len(list(settings.output_dir.rglob("DATA.txt")))}
    _write(root / "acceptance.json", result)
    print(result, flush=True)
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
