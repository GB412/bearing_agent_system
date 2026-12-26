"""Exercise PR-05 with real DeepSeek decisions and Windows RoBAS evidence."""

import argparse
import json
import os
import re
from pathlib import Path
from time import perf_counter

from bearing_agent_system.bearing_design_agent import (
    PROMPT_VERSION,
    BearingDesignAgent,
    DesignFeedback,
)
from bearing_agent_system.design_space import StageControl, checked_geometry
from bearing_agent_system.engineering_evaluation import (
    PhysicalRunSettings,
    evaluate_candidate,
    evaluate_samples,
    task_signature,
)
from bearing_agent_system.llm_client import make_deepseek_model
from bearing_agent_system.optimization_engine import DGBBaselineEngine, StageLimits
from bearing_agent_system.requirement_models import (
    NumericFact,
    ObjectivePreference,
    OperatingConditions,
    QuantitativeRequirement,
    RequirementBrief,
    RoutePreference,
    SizeRequirement,
    Statement,
    UserSource,
)


def _write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def _source(turn, text):
    return UserSource(turn=turn, message=text, quote=text)


def _fixed(value, unit, source):
    return NumericFact(value=value, unit=unit, reported_unit=unit, authority="USER_FIXED", source=source)


def _limit(metric, value, unit, source, *, lower=False):
    return QuantitativeRequirement(metric=metric, limit=NumericFact(
        **{"lower" if lower else "upper": value}, unit=unit, reported_unit=unit,
        authority="USER_BOUNDED", source=source,
    ))


def gearbox_brief():
    """Use the saved PR-04 handoff with a synthetic user supplement for this experiment."""
    path = Path(__file__).resolve().parents[1] / "docs" / "pr04" / "requirement_brief.json"
    brief = RequirementBrief.model_validate_json(path.read_bytes())
    source = _source(5, "验收补充：本次按内圈9000 rpm计算。环境50℃、进油60℃。套圈固定用100Cr6；请比较同套圈的钢球和氮化硅球。"
                       "油可以用VG32或VG46。兼顾长寿命。寿命至少5小时，功耗最多5000瓦，整体稳态温度不超过95℃。")
    facts = brief.operating["default"].facts | {
        "inner_speed_rpm": _fixed(9000, "rpm", source),
        "ambient_temperature_c": _fixed(50, "degC", source),
        "oil_inlet_temperature_c": _fixed(60, "degC", source),
    }
    rings = RoutePreference(authority="USER_FIXED", selection="100Cr6", source=source)
    return brief.model_copy(update={
        "revision": brief.revision + 1, "operating": {"default": OperatingConditions(facts=facts)},
        "design_choices": brief.design_choices | {
            "inner_ring_material": rings, "outer_ring_material": rings,
            "ball_material": RoutePreference(authority="USER_BOUNDED", options=("100Cr6", "氮化硅"), source=source),
            "lubricant": RoutePreference(authority="USER_BOUNDED", options=("VG32", "VG46"), source=source),
        },
        "preferences": (
            ObjectivePreference(**brief.preferences[0].model_dump(), objective={"metric": "power_loss_w", "direction": "MIN"}),
            ObjectivePreference(text="兼顾长寿命", source=source, objective={"metric": "life_h", "direction": "MAX"}),
        ),
        "quantitative_requirements": (
            _limit("life_h", 5, "h", source, lower=True), _limit("power_loss_w", 5000, "W", source),
            _limit("bearing_temperature_limit_c", 95, "degC", source),
        ),
    })


def loaded_brief():
    source = _source(1, "新低速压辊支承，孔50毫米、外圈110毫米，宽度交设计。附近既有方案宽27毫米，空间有余量。"
                        "内圈800转外圈固定，单只径向6000牛轴向700牛，环境35℃进油55℃。"
                        "可靠承载优先，希望降低接触应力，接触应力不得超过200 MPa。")
    facts = {field: _fixed(value, unit, source) for field, value, unit in (
        ("inner_speed_rpm", 800, "rpm"), ("outer_speed_rpm", 0, "rpm"),
        ("radial_load_n", 6000, "N"), ("axial_load_n", 700, "N"),
        ("ambient_temperature_c", 35, "degC"), ("oil_inlet_temperature_c", 55, "degC"),
    )}
    return RequirementBrief(
        revision=1, application=Statement(text="新低速压辊支承", source=source),
        envelope={"d_mm": SizeRequirement(requested=_fixed(50, "mm", source)),
                  "D_mm": SizeRequirement(requested=_fixed(110, "mm", source)),
                  "B_mm": SizeRequirement(requested=NumericFact(
                      authority="AGENT_DECIDED", unit="mm", reported_unit=None, source=source,
                  ))},
        operating={"default": OperatingConditions(facts=facts)},
        preferences=(ObjectivePreference(text="降低接触应力", source=source,
                                         objective={"metric": "peak_contact_stress_mpa", "direction": "MIN"}),),
        quantitative_requirements=(_limit("peak_contact_stress_mpa", 200, "MPa", source),),
    )


class Recorder:
    def __init__(self, model, calls):
        self.model = model
        self.calls = calls

    def bind(self, **kwargs):
        return Recorder(self.model.bind(**kwargs), self.calls)

    def invoke(self, messages):
        start = perf_counter()
        record = {"messages": messages}
        self.calls.append(record)
        try:
            response = self.model.invoke(messages)
        except Exception as exc:
            record.update(error_type=type(exc).__name__, elapsed_seconds=perf_counter() - start)
            raise
        record.update(response=re.sub(r"(?i)\b(?:sk|k)-[a-z0-9]{20,}", "[REDACTED]", response.content),
                      usage=response.usage_metadata, elapsed_seconds=perf_counter() - start)
        return response


def _gearbox(root, agent, settings, control, assess):
    brief = gearbox_brief()
    result = agent.design(brief, settings=settings, stage_control=control)
    _write(root / "gearbox.json", result.model_dump(mode="json"))
    assess("P5-03_permissions", bool(result.screens) and all(
        row.problem.omega_hard.bounds["d_mm"].lower == row.problem.omega_hard.bounds["d_mm"].upper == 50
        and row.problem.omega_hard.bounds["D_mm"].upper == 108
        and row.problem.task.envelope_specs["D_mm"].absolute_bounds.upper == 112
        and row.problem.route.discrete_config.inner_ring_material_id == "material:100Cr6-IBC"
        and row.problem.route.discrete_config.outer_ring_material_id == "material:100Cr6-IBC"
        for row in result.screens
    ))
    assess("P5-04_real_routes", len({row.problem.route.discrete_config.ball_material_id for row in result.screens
                                   if any(case.state == "EVALUATED" and case.solver_launched
                                          for item in row.evidence.candidates for case in item.cases)}) >= 2
           and bool(result.lead))
    assess("P5-05_single_point_objectives", result.task and
           result.task.operating_cases[0].inner_speed_rpm == 9000 and
           all(c.temperature_kind == "PRESCRIBED_SOLID" and c.basis.authority == "ASSUMED_EXTERNAL"
               for c in result.task.operating_cases) and
           {"power_loss_w", "life"} <= {term.metric if not term.metric.startswith("life_") else "life"
                                        for term in result.task.performance_requirements.objectives} and
           len(result.task.performance_requirements.constraints) == 3 and
           any(c.check_states.get("user-3-upper") == "UNVERIFIED" and c.objectives_complete
               for row in result.screens for c in row.evidence.candidates))
    lead = result.lead
    if lead is None:
        assess("P5-04_cache_replay", False)
        assess("P5-06_engine_handoff", False)
        assess("P5-07_revision", False)
        return
    engine = DGBBaselineEngine(settings)
    state = engine.start(lead.problem, control.seed, coarse_results=lead.evidence.candidates)
    stage, _ = engine.run_stage(lead.problem, state, StageLimits(max_proposals=100, max_evaluations=2))
    _write(root / "engine-stage.json", stage.model_dump(mode="json"))
    assess("P5-06_engine_handoff", stage.imported > 0 and stage.evaluations > 0 and stage.solver_launches > 0
           and all(checked_geometry(c.candidate, lead.problem.omega_hard) for c in stage.candidates))
    warm = evaluate_samples(lead.problem, lead.samples, settings, stage_id="warm-replay")
    _write(root / "warm-replay.json", warm.model_dump(mode="json"))
    assess("P5-04_cache_replay", warm.solver_launches == 0 and warm.cache_hits > 0)
    compared = [row for row in result.screens if row is not lead]
    if compared and lead.evidence.candidates:
        shared = lead.evidence.candidates[0].candidate
        paired = [evaluate_candidate(row.problem, shared, settings)
                  for row in (lead, *compared[:1])]
        _write(root / "paired-geometry.json", [item.model_dump(mode="json") for item in paired])
        assess("P5-04_paired_geometry", all(any(case.state == "EVALUATED" for case in item.cases)
                                            for item in paired))
    alternative = compared[0].problem.route.discrete_config.ball_material_id if compared else None
    feedback = DesignFeedback(
        route_id=lead.problem.route.route_id,
        evidence_ids=tuple(c.candidate_id for c in stage.candidates[:1]), evidence=(stage,),
        note=f"保留任务及安装限制。请进一步研究已许可的备选球材 {alternative}，"
             "结合优化阶段样品修订主攻路线的几何推荐或增设一条不同的路线；其余仍合法路线请沿用。",
    )
    revision = agent.design(brief, settings=settings, stage_control=control, previous=result, feedback=feedback)
    _write(root / "revision.json", revision.model_dump(mode="json"))
    assess("P5-07_revision", revision.lead and task_signature(revision.task) == task_signature(result.task)
           and any(row.problem.omega_hard == lead.problem.omega_hard
                   and (row.problem.omega_llm != lead.problem.omega_llm
                        or row.problem.route.discrete_config != lead.problem.route.discrete_config)
                   for row in revision.screens if row.problem.route.route_id not in result.backup_route_ids)
           and {row.problem.route.route_id for row in revision.screens} >= set(result.backup_route_ids))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("resources", "reference-data", "out"):
        parser.add_argument(f"--{name}", required=True, type=Path)
    parser.add_argument("--group", choices=("all", "gearbox", "loaded"), default="all")
    parser.add_argument("--model")
    args = parser.parse_args()
    if os.environ.get("RUN_DEEPSEEK_LIVE") != "1":
        parser.error("Set RUN_DEEPSEEK_LIVE=1 before using real DeepSeek and RoBAS")
    os.environ["LANGSMITH_TRACING"] = "false"
    os.environ["LANGCHAIN_TRACING_V2"] = "false"
    root = args.out.resolve()
    root.mkdir(parents=True, exist_ok=False)
    model = make_deepseek_model(args.model)
    calls = []
    checks = {}

    def assess(name, condition):
        checks[name] = bool(condition)
        print(name, "PASS" if condition else "FAIL", flush=True)

    agent = BearingDesignAgent(Recorder(model, calls))
    settings = PhysicalRunSettings(args.resources.resolve(), args.reference_data.resolve(),
                                   root / "runs", root / "cache", timeout_s=35)
    control = StageControl(seed=208, sample_count=3, max_proposals=180)
    try:
        if args.group in ("all", "gearbox"):
            _gearbox(root, agent, settings, control, assess)
        if args.group in ("all", "loaded"):
            loaded = agent.design(loaded_brief(), settings=settings, stage_control=control)
            _write(root / "loaded.json", loaded.model_dump(mode="json"))
            assess("P5-01_application_specific", loaded.task
                   and any(t.metric == "peak_contact_stress_mpa" for t in loaded.task.performance_requirements.objectives)
                   and loaded.task.operating_cases[0].inner_speed_rpm == 800)
            assess("P5-02_research_envelope", loaded.task and loaded.task.envelope_specs["B_mm"].absolute_bounds
                   and loaded.task.envelope_specs["B_mm"].authority == "AGENT_DECIDED"
                   and any("Dw_mm" in row.problem.omega_llm for row in loaded.screens))
            assess("P5-05_real_threshold_elimination", any(
                c.check_states.get("user-1-upper") == "FAIL" and c.qualification == "INFEASIBLE"
                for row in loaded.screens for c in row.evidence.candidates))
    finally:
        _write(root / "model-decisions.json", calls)
    usage = {key: sum((call.get("usage") or {}).get(key, 0) for call in calls)
             for key in ("input_tokens", "output_tokens", "total_tokens")}
    result = {"checks": checks, "calls": len(calls), "usage": usage, "model": model.model_name,
              "prompt_version": PROMPT_VERSION, "group": args.group}
    _write(root / "acceptance.json", result)
    print(json.dumps(result), flush=True)
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
