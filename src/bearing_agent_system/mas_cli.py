"""Interactive CLI for the V2 multi-agent bearing design loop."""

import argparse
import json
import os
from getpass import getpass
from pathlib import Path
from uuid import uuid4

from .bearing_design_agent import BearingDesignAgent
from .design_space import StageControl
from .diagnosis_agent import DiagnosisAgent
from .engineering_evaluation import PhysicalRunSettings
from .llm_client import make_deepseek_model
from .mas_supervisor import SupervisorAgent
from .mas_workflow import MASWorkflow
from .optimization_engine import DGBBaselineEngine, StageLimits
from .requirement_agent import RequirementAgent


def _progress(event):
    name = event["event"]
    names = {"design_started": "方案设计与几何粗筛", "search_started": "数值搜索",
             "diagnosis_started": "诊断", "regraded": "匹配历史几何重评",
             "design_completed": "方案设计完成", "search_completed": "搜索阶段完成",
             "diagnosis_completed": "诊断完成", "blocked": "行动受阻", "design_blocked": "方案设计受阻"}
    if name in ("invalid_decision", "supervisor_error"):
        print("总控请求失败" if name == "supervisor_error" else "总控输出校验失败",
              event["reason"], event.get("issues", []), "正在纠错" if event.get("retrying") else "已停止")
        return
    if name not in names:
        return
    route = f" [{event['route']}]" if "route" in event else ""
    counts = "，".join(f"{label} {event[key]}" for label, key in (
        ("提议", "proposals"), ("评价", "evaluations"), ("EXE 启动", "solver_launches"), ("缓存命中", "cache_hits"),
    ) if key in event)
    print(f"{names[name]}{route} · 外层第 {event['iteration']} 轮 {counts}", flush=True)


def build_workflow(model, settings, *, control, limits, mode="autonomous", max_probes=0, progress=None):
    return MASWorkflow(RequirementAgent(model, mode=mode), BearingDesignAgent(model), DGBBaselineEngine(settings),
                       DiagnosisAgent(model), SupervisorAgent(model), settings=settings, stage_control=control,
                       limits=limits, max_probes=max_probes, on_progress=progress)


def add_run_arguments(parser, *, require_physics=True):
    parser.add_argument("--resources", type=Path, required=require_physics)
    parser.add_argument("--reference-data", type=Path, required=require_physics)
    parser.add_argument("--out", type=Path, default=Path(".bearing_agent/mas_runs"))
    parser.add_argument("--model")
    parser.add_argument("--seed", type=int, default=208)
    parser.add_argument("--samples-per-route", type=int, default=20)
    parser.add_argument("--stage-proposals", type=int, default=200)
    parser.add_argument("--stage-evaluations", type=int, default=20)
    parser.add_argument("--max-probes", type=int, choices=(0, 1, 2), default=1)
    parser.add_argument("--timeout", type=int, default=40)


def run_controls(seed, samples_per_route, stage_proposals, stage_evaluations):
    return (StageControl(seed=seed, sample_count=samples_per_route, max_proposals=200),
            StageLimits(max_proposals=stage_proposals, max_evaluations=stage_evaluations))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    add_run_arguments(parser)
    parser.add_argument("--auto-start", action="store_true", help="Authorize calculation when requirements are ready")
    args = parser.parse_args()
    try:
        control, limits = run_controls(args.seed, args.samples_per_route, args.stage_proposals, args.stage_evaluations)
    except ValueError as exc:
        parser.error(str(exc))
    model = make_deepseek_model(args.model, api_key=os.environ.get("DEEPSEEK_API_KEY") or getpass("DeepSeek API key: "))
    root = args.out.resolve()

    def start():
        folder = root / f"mas-{uuid4().hex[:12]}"
        folder.mkdir(parents=True)
        settings = PhysicalRunSettings(args.resources.resolve(), args.reference_data.resolve(), folder / "runs",
                                       root / "cache", timeout_s=args.timeout)
        return folder, build_workflow(model, settings, control=control, limits=limits, max_probes=args.max_probes,
                                      progress=_progress)

    folder, workflow = start()
    print("DGB 多 Agent 设计 · /run 启动 · /brief 需求 · /result 结果 · /new 新任务 · /exit 退出")
    while True:
        try:
            message = input("用户> ").strip()
            if message == "/exit":
                break
            if message == "/new":
                folder, workflow = start()
                continue
            if message == "/brief":
                print(workflow.session.brief.model_dump_json(indent=2))
                continue
            if message == "/result":
                print(folder / "result.json")
                continue
            if not message:
                continue
            if workflow.session.terminal:
                print("当前设计已结束。输入 /new 开始新任务。")
                continue
            report = workflow.submit(None if message == "/run" else message,
                                     start=message == "/run" or args.auto_start)
        except (EOFError, KeyboardInterrupt):
            break
        (folder / "result.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        if report["terminal"]:
            print(f"设计结束 · {report['terminal']} · Pareto 方案 {len(report['solutions'])}")
            print(folder / "result.json")
        elif report["pending"]:
            print(report["pending"])
        else:
            print("\n".join(report["notices"]))


if __name__ == "__main__":
    main()
