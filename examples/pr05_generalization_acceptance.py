"""Fixed, single-pass joint PR-04/05 Windows and DeepSeek holdout matrix."""

import argparse
import json
import os
from hashlib import sha256
from pathlib import Path

from bearing_agent_system.bearing_design_agent import PROMPT_VERSION, BearingDesignAgent
from bearing_agent_system.design_space import StageControl, checked_geometry
from bearing_agent_system.engineering_evaluation import PhysicalRunSettings
from bearing_agent_system.llm_client import make_deepseek_model
from bearing_agent_system.optimization_engine import DGBBaselineEngine, StageLimits
from bearing_agent_system.requirement_agent import RequirementAgent
from examples.pr05_design_acceptance import Recorder, _write


def _metric(name: str) -> str:
    return "life" if name.startswith("life_") else name


def _run(model, fixture, root, resources, reference):
    root.mkdir()
    calls = []
    checks = {}
    recorder = Recorder(model, calls)
    scope = PhysicalRunSettings(resources, reference, root / "runs", root / "cache", timeout_s=35)
    control = StageControl(seed=fixture["seed"], sample_count=fixture["samples_per_route"],
                           max_proposals=fixture["max_coarse_proposals"])
    bounds = StageLimits(max_proposals=fixture["max_stage_proposals"],
                         max_evaluations=fixture["max_stage_evaluations"])
    try:
        turn = RequirementAgent(recorder, mode="autonomous").respond(fixture["message"])
        _write(root / "requirement_turn.json", turn.model_dump(mode="json"))
        checks["real_PR04_ready"] = turn.ready_for_design
        checks["multiple_preference_sources"] = len(turn.brief.preferences) >= 2
        if not turn.ready_for_design:
            return checks
        brief = turn.brief
        design = BearingDesignAgent(recorder).design(brief, settings=scope, stage_control=control)
        _write(root / "design.json", design.model_dump(mode="json"))
        checks["design_task_compiled"] = design.task is not None
        if design.task is None:
            return checks
        task = design.task
        required = {_metric(c.metric): c.threshold for c in task.performance_requirements.constraints}
        checks["hard_requirements_preserved"] = all(required.get(metric) == value
                                                    for metric, value in fixture["hard_metrics"].items())
        checks["objectives_from_user"] = set(fixture["objectives"]) <= {
            _metric(obj.metric) for obj in task.performance_requirements.objectives
        }
        checks["thermal_assumption_without_user_authorization"] = all(
            case.temperature_kind == "PRESCRIBED_SOLID" and case.basis.authority == "ASSUMED_EXTERNAL"
            for case in task.operating_cases
        ) and not any("requested_reference_temperature_c" in case.facts for case in brief.operating.values())
        choices = task.route_choices
        if fixture["whole_material_authorization"]:
            checks["whole_group_filtered_by_part"] = (
                set(choices["ball_material_id"].allowed_values) == {"material:100Cr6-IBC", "material:Si3N4-JTEKT"}
                and all(choices[part].allowed_values == ("material:100Cr6-IBC",)
                        for part in ("inner_ring_material_id", "outer_ring_material_id"))
            )
        else:
            checks["fixed_material_proxy"] = all(
                choices[part].allowed_values == ("material:100Cr6-IBC",) and
                "NOMINAL_PROXY" in choices[part].source
                for part in ("inner_ring_material_id", "outer_ring_material_id")
            )
        checks["real_robas"] = any(case.solver_launched and case.state == "EVALUATED"
                                   for row in design.screens for item in row.evidence.candidates for case in item.cases)
        checks["valid_fixed_geometry"] = bool(design.screens) and all(
            checked_geometry(candidate, row.problem.omega_hard).bore_d_mm == fixture["fixed_bore_mm"]
            for row in design.screens for candidate in row.samples.candidates
        )
        checks["engine_handoff"] = False
        if design.lead:
            engine = DGBBaselineEngine(scope)
            state = engine.start(design.lead.problem, control.seed, coarse_results=design.lead.evidence.candidates)
            stage, _ = engine.run_stage(design.lead.problem, state, bounds)
            _write(root / "engine_stage.json", stage.model_dump(mode="json"))
            checks["engine_handoff"] = stage.imported > 0 and stage.evaluations > 0 and stage.solver_launches > 0
        return checks
    finally:
        _write(root / "model-decisions.json", calls)
        _write(root / "checks.json", checks)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("resources", "reference-data", "out"):
        parser.add_argument(f"--{name}", required=True, type=Path)
    parser.add_argument("--model")
    args = parser.parse_args()
    if os.environ.get("RUN_DEEPSEEK_LIVE") != "1":
        parser.error("Set RUN_DEEPSEEK_LIVE=1 for real API and Windows RoBAS")
    os.environ["LANGSMITH_TRACING"] = "false"
    os.environ["LANGCHAIN_TRACING_V2"] = "false"
    output = args.out.resolve()
    output.mkdir(parents=True, exist_ok=False)
    fixture_path = Path(__file__).resolve().parents[1] / "docs" / "pr05" / "holdout_cases.json"
    payload = fixture_path.read_text(encoding="utf-8").encode("utf-8")
    model = make_deepseek_model(args.model)
    result = {"fixture_sha256": sha256(payload).hexdigest(), "prompt_version": PROMPT_VERSION,
              "model": model.model_name, "checks": {}}
    for fixture in json.loads(payload):
        checks = _run(model, fixture, output / fixture["id"], args.resources.resolve(), args.reference_data.resolve())
        result["checks"][fixture["id"]] = checks
        print(fixture["id"], json.dumps(checks), flush=True)
    _write(output / "acceptance.json", result)
    return 0 if all(all(case.values()) for case in result["checks"].values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
