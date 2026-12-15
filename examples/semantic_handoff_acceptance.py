"""Run the real requirement and design planning calls through route compilation, without solving."""

import argparse
import os
from getpass import getpass
from pathlib import Path

from openai import OpenAIError

from bearing_agent_system.bearing_design_agent import _LIMITATIONS, _PLAN, BearingDesignAgent
from bearing_agent_system.bearing_design_task import (
    LIFE_METRICS,
    REFERENCE_PROFILE,
    RESEARCH_OBJECTIVES,
    DesignProposal,
    _route_choices,
    compile_task,
    engineering_context,
    material_catalog,
    route_config,
)
from bearing_agent_system.design_space import StageControl, build_route_problem
from bearing_agent_system.design_task import TechnicalRoute
from bearing_agent_system.llm_client import make_deepseek_model
from bearing_agent_system.requirement_agent import PROMPT_VERSION, RequirementAgent
from bearing_agent_system.robas_dgb_input import _catalog_rows
from examples.pr05_design_acceptance import Recorder, _write

_MOTOR = ("有台工业电机需要深沟球轴承。孔配50毫米轴，外径可从95到110毫米选，宽22到28毫米。"
          "内圈8000转每分钟，外圈不动，每只径向3.5千牛、轴向800牛。套圈参考温度70℃。"
          "寿命至少500小时，最看重压低摩擦功耗。")
_CASES = {
    "motor-oil": (_MOTOR + "采用油润滑方式。",),
    "hot-m50": ("窑炉旁边的辊道想做深沟球轴承。轴径60毫米，外径110到130毫米，轴向宽度24到30毫米。"
                "外圈固定，内圈每分钟2200转，每只轴承径向4.8千牛、轴向500牛。环境约110℃，"
                "两个套圈都采用M50钢，球和供油牌号交给你。油润滑，基本额定寿命得有500小时；想尽量减少运行时的摩擦损失。",),
    "conversion-delegation": (_MOTOR + "内圈配合明确是过盈0.02毫米，球材和油品牌号你们挑。"
                              "希望轴承更加节能。",),
    "question-exclusion-withdrawal": (_MOTOR + "油润滑怎么样？我只是想听你的意见。",
                                      "不要使用陶瓷球；润滑方式目前还没定。",
                                      "撤回刚才不许用陶瓷球的要求，球材由你们定；现在确认采用油润滑。"),
}


def _compile(agent, brief, oils):
    proposal = agent._decide(_PLAN, {
        "brief": brief.model_dump(mode="json"),
        "directory_materials": material_catalog(),
        "directory_oils": {f"lubricant:{name}": row for name, row in oils.items()},
        "route_permissions": {field: choice.model_dump(mode="json") for field, choice in _route_choices(brief, oils).items()},
        "engineering_context": engineering_context(brief),
        "research_profile": REFERENCE_PROFILE,
        "limitations": _LIMITATIONS,
        "supported_life_metrics": LIFE_METRICS,
        "research_objectives": RESEARCH_OBJECTIVES,
    }, DesignProposal)
    task = compile_task(brief, proposal, oils)
    routes = []
    for route in proposal.routes:
        try:
            configuration = route_config(task, route, oils)
            problem = build_route_problem(
                task, TechnicalRoute(route_id=route.route_id, discrete_config=configuration, source=route.rationale),
                omega_llm=route.omega_llm, recommendation_source=route.rationale,
                stage_control=StageControl(seed=1707, sample_count=20, max_proposals=200),
            )
            routes.append({"id": route.route_id, "configuration": configuration.model_dump(mode="json"),
                           "omega_init": problem.omega_init.model_dump(mode="json")})
        except ValueError as exc:
            routes.append({"id": route.route_id, "rejected": str(exc)})
    return task.model_dump(mode="json"), routes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--oil-catalog", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--model")
    parser.add_argument("--case", choices=_CASES, action="append")
    args = parser.parse_args()
    os.environ["LANGSMITH_TRACING"] = os.environ["LANGCHAIN_TRACING_V2"] = "false"
    model = make_deepseek_model(args.model, api_key=os.environ.get("DEEPSEEK_API_KEY") or getpass("DeepSeek API key: "))
    args.out.mkdir(parents=True, exist_ok=False)
    rows = _catalog_rows(args.oil_catalog, "oilName", "Invalid RoBAS lubricant directory")
    oils = {name: row for name, row in rows.items() if name.startswith(("VG", "SAE ", "Turbine "))}
    for name in args.case or _CASES:
        inputs = _CASES[name]
        calls = []
        recorder = Recorder(model, calls)
        requirement = RequirementAgent(recorder)
        turns = [requirement.respond(message) for message in inputs]
        result = {"model": model.model_name, "prompt_version": PROMPT_VERSION, "inputs": inputs,
                  "turns": [turn.model_dump(mode="json") for turn in turns], "calls": calls}
        if turns[-1].ready_for_design:
            try:
                result["task"], result["routes"] = _compile(BearingDesignAgent(recorder), turns[-1].brief, oils)
            except OpenAIError as exc:
                result["compile_error"] = type(exc).__name__
            except ValueError as exc:
                result["compile_error"] = str(exc)
        _write(args.out / f"{name}.json", result)
        print(name, "compiled" if "task" in result else "blocked", flush=True)


if __name__ == "__main__":
    main()
