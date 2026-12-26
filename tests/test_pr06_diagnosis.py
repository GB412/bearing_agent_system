import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from bearing_agent_system.bearing_design_agent import (
    BearingDesignResult,
    RouteRecommendation,
    RouteScreen,
)
from bearing_agent_system.bearing_design_task import FeedbackDecline
from bearing_agent_system.design_space import DesignSpaceError, SampleBatch, build_route_problem
from bearing_agent_system.design_task import DesignTaskBrief, Interval
from bearing_agent_system.diagnosis_agent import DiagnosisAgent, DiagnosisReport
from bearing_agent_system.engineering_evaluation import (
    CaseEvaluation,
    ConstraintCheck,
    PhysicalRunSettings,
    constraint_summary,
    evaluate_candidate,
)
from bearing_agent_system.optimization_engine import DGBBaselineEngine, StageLimits
from examples.pr02_engineering_acceptance import gearbox_task, route_problem
from examples.pr03_engineering_acceptance import expansion_problem
from examples.pr05_design_acceptance import loaded_brief
from examples.pr06_diagnosis_acceptance import _geometry_control, _revision_outcome


class _Model:
    def __init__(self, *responses):
        self.responses = iter(responses)
        self.requests = []

    def bind(self, **kwargs):
        return self

    def invoke(self, messages):
        payload = json.loads(messages[1]["content"])
        self.requests.append(payload)
        draft = next(self.responses)
        return SimpleNamespace(content=json.dumps(draft(payload)))


def _analysis(ref, *, probes=()):
    return {"findings": [{"kind": "SEARCH", "observation": "Scoped observation", "uncertainty": "Limited sample",
                          "evidence_ids": [ref]}],
            "suggestions": [{"intent": "REVISE_ROUTE", "direction": "Review sampled geometry",
                             "evidence_ids": [ref], "affected_fields": ["D_mm"]}],
            "probes": probes}


@pytest.fixture
def setup(tmp_path, monkeypatch):
    def fake_run(problem, candidate, case, specs, base_metrics, settings):
        return CaseEvaluation(case_id=case.case_id, state="EVALUATED", checks=(), metrics=base_metrics,
                              cache_status="HIT")

    monkeypatch.setattr("bearing_agent_system.engineering_evaluation._run_case", fake_run)
    problem = expansion_problem()
    settings = PhysicalRunSettings(tmp_path, tmp_path / "ref", tmp_path / "runs")
    engine = DGBBaselineEngine(settings)
    state = engine.start(problem, 308)
    stage, _ = engine.run_stage(problem, state, StageLimits(max_proposals=24, max_evaluations=1))
    return problem, settings, stage


def test_empty_search_stage_and_original_recommendation(setup, monkeypatch):
    problem, settings, _ = setup

    def fail(*args):
        raise DesignSpaceError("No representable geometry")

    monkeypatch.setattr("bearing_agent_system.optimization_engine._propose", fail)
    engine = DGBBaselineEngine(settings)
    stage, _ = engine.run_stage(problem, engine.start(problem, 308), StageLimits(max_proposals=2, max_evaluations=1))
    model = _Model(lambda data: _analysis("stage-1"))
    report = DiagnosisAgent(model).diagnose(problem, (stage,), settings=settings)
    assert report.facts["stage-1"]["rejected"] == {"EMPTY_OR_INCOMPATIBLE_PROPOSAL": 2}
    assert report.facts["stage-1"]["search_space_verified"]
    assert report.probe_evaluations == 0 and len(model.requests) == 1
    assert report.to_design_feedback(0).evidence[0] is stage
    with pytest.raises(ValueError, match="in-process"):
        DiagnosisReport.model_validate_json(report.model_dump_json()).to_design_feedback(0)
    revised = build_route_problem(
        problem.task, problem.route, omega_llm={"D_mm": Interval(lower=107.29, upper=107.29)},
        recommendation_source=problem.recommendation_source, stage_control=problem.stage_control,
    )
    with pytest.raises(ValueError, match="original search problem"):
        DiagnosisAgent(model).diagnose(revised, (stage,), settings=settings)
    assert len(model.requests) == 1


@pytest.mark.parametrize("bad", ["settings", "serialized", "identity"])
def test_reject_evidence_before_model(setup, bad):
    problem, settings, stage = setup
    row = stage.candidates[0]
    if bad == "settings":
        settings = replace(settings, timeout_s=99)
    if bad == "serialized":
        row = type(row).model_validate_json(row.model_dump_json())
    if bad == "identity":
        row = row.model_copy(update={"evaluation_id": "other-task"})
    model = _Model()
    with pytest.raises(ValueError, match="candidate evidence|Candidate evidence"):
        DiagnosisAgent(model).diagnose(problem, (row,), settings=settings)
    assert not model.requests


def test_route_and_stage_rank_only_measured_violations(setup):
    problem, settings, stage = setup
    first = stage.candidates[0]
    alternate = evaluate_candidate(problem, first.candidate.model_copy(update={"D_mm": 107.29}), settings)
    key = "model-stress-screen"

    def failed(row, readings):
        cases = tuple(c.model_copy(update={"checks": (ConstraintCheck(
            constraint_id=key, state="FAIL", scope="RESEARCH", observed=value, reason="test",
        ),)}) for c, value in zip(row.cases, readings, strict=False))
        return row.model_copy(update={"cases": cases, "check_states": {key: "FAIL"}, "qualification": "INFEASIBLE"})

    current = failed(first, (3300,))
    historical = failed(alternate, (3100,))
    incomplete = first.model_copy(update={"check_states": {key: "FAIL"}})
    counted = constraint_summary(problem.task, (incomplete, historical, historical))[key]
    assert counted["decided"] == counted["failed"] == 2
    assert counted["nearest_failure"] == {"candidate_id": historical.candidate_id,
                                          "case_id": "nominal", "observed": 3100, "excess": 100}
    assert constraint_summary(problem.task, (first,))[key]["unknown"] == 1
    model = _Model(lambda data: _analysis("stage-1"))
    DiagnosisAgent(model).diagnose(problem, stage.model_copy(update={"candidates": (current,)}),
                                   settings=settings, history=(historical, current), focus="应力超限多少？")
    payload = model.requests[0]
    assert payload["focus"] == "应力超限多少？"
    assert payload["route_constraints"][key]["nearest_failure"]["observed"] == 3100
    assert payload["facts"]["stage-1"]["constraint_summary"][key]["nearest_failure"]["observed"] == 3300
    assert {f["candidate_id"] for f in payload["facts"].values() if "candidate_id" in f} == {
        current.candidate_id, historical.candidate_id,
    }


def test_probe_keeps_original_route_and_records_actual_changes(setup):
    problem, settings, stage = setup
    original = stage.candidates[0]
    original_box = problem.model_dump_json()

    def request(data):
        assert data["task"]["envelope_specs"]["D_mm"]["discrete_values"] == [107.29, 110.0]
        return _analysis("case-2", probes=[
            {"baseline_id": "case-2", "changes": {"D_mm": 107.29}, "purpose": "Compare diameter"},
            {"baseline_id": "case-2", "changes": {"D_mm": 150}, "purpose": "Unauthorized"},
        ])

    model = _Model(request, lambda data: _analysis("probe-1"))
    report = DiagnosisAgent(model).diagnose(problem, (stage,), settings=settings, max_probes=2)
    assert [item.status for item in report.probes] == ["EVALUATED", "REJECTED"]
    assert report.probes[0].changes == {"D_mm": (110, 107.29)}
    changes = [x for x in report.probes[0].comparisons if x["metric"] == "envelope_volume_mm3"]
    assert [x["case_id"] for x in changes] == ["nominal"]
    assert all(x["delta"] == x["after"] - x["before"] < 0 for x in changes)
    assert (report.probe_evaluations, report.solver_launches, report.cache_hits) == (1, 0, 1)
    feedback = report.to_design_feedback(0)
    assert feedback.evidence[0] is original and feedback.evidence[1] is stage
    assert feedback.evidence[-1] is report.probes[0].candidate
    assert report.probes[0].candidate.run_settings == settings
    assert problem.model_dump_json() == original_box
    assert model.requests[1]["probe_budget"] == 0


def test_normal_probe_reuses_a_known_short_circuited_failure(setup):
    problem, settings, stage = setup
    base = stage.candidates[0]
    other = evaluate_candidate(problem, base.candidate.model_copy(update={"D_mm": 107.29}), settings)
    known = other.model_copy(update={"qualification": "INFEASIBLE"})
    probes = [{"baseline_id": "case-1", "changes": {"D_mm": 107.29}, "purpose": "Check smaller diameter"}]
    model = _Model(lambda data: _analysis("case-1", probes=probes))
    report = DiagnosisAgent(model).diagnose(problem, (base, known), settings=settings, max_probes=1)
    assert report.probes[0].status == "REUSED" and report.probes[0].candidate is known
    assert report.probe_evaluations == report.solver_launches == report.cache_hits == 0


def test_only_rejected_probe_needs_no_second_model_call(setup):
    problem, settings, stage = setup
    plan = [{"baseline_id": "case-2", "changes": {"D_mm": 150}, "purpose": "Outside authorization"}]
    model = _Model(lambda data: _analysis("case-2", probes=plan))
    report = DiagnosisAgent(model).diagnose(problem, stage, settings=settings, max_probes=1)
    assert report.probes[0].status == "REJECTED"
    assert report.probe_evaluations == 0 and len(model.requests) == 1


def test_probe_closeout_failure_blocks_provisional_design_feedback(setup):
    problem, settings, stage = setup
    plan = [{"baseline_id": "case-2", "changes": {"D_mm": 107.29}, "purpose": "Compare known diameter choice"}]

    def unreachable(payload):
        raise ValueError("model unavailable at closeout")

    model = _Model(lambda data: _analysis("case-2", probes=plan), unreachable)
    report = DiagnosisAgent(model).diagnose(problem, stage, settings=settings, max_probes=1)
    assert report.status == "PROBE_ANALYSIS_FAILED" and "model unavailable" in report.analysis_error
    assert not report.suggestions
    assert report.probe_evaluations == 1 and report.cache_hits == 1
    assert report.probes[0].candidate is not None and "probe-1" in report.facts
    with pytest.raises(ValueError, match="completed diagnosis"):
        report.to_design_feedback(0)


def test_reused_unseen_candidate_triggers_one_closeout(setup):
    baseline, settings, stage = setup
    data = baseline.task.model_dump(mode="json")
    data["envelope_specs"]["D_mm"]["discrete_values"] = None
    problem = build_route_problem(
        DesignTaskBrief.model_validate(data), baseline.route, omega_llm=baseline.omega_llm,
        recommendation_source=baseline.recommendation_source, stage_control=baseline.stage_control,
    )
    template = stage.candidates[0].candidate
    evidence = tuple(evaluate_candidate(problem, template.model_copy(update={"D_mm": d}), settings)
                     for d in (110, 109.99, 109.98, 109.97, 109.96, 109.95, 109.94))
    plan = [{"baseline_id": "case-1", "changes": {"D_mm": 109.94}, "purpose": "Check excluded comparison"}]
    model = _Model(lambda data: _analysis("case-1", probes=plan), lambda data: _analysis("probe-1"))
    report = DiagnosisAgent(model).diagnose(problem, evidence, settings=settings, max_probes=1)
    assert report.status == "COMPLETE" and len(model.requests) == 2
    assert report.probes[0].status == "REUSED" and report.probes[0].candidate is evidence[-1]
    assert report.probe_evaluations == report.cache_hits == 0
    assert report.to_design_feedback(0).evidence[-1] is evidence[-1]
    same_plan = _Model(lambda data: _analysis("case-1", probes=plan))
    seen = DiagnosisAgent(same_plan).diagnose(problem, (evidence[0], evidence[-1]), settings=settings, max_probes=1)
    assert seen.probes[0].status == "REUSED" and len(same_plan.requests) == 1


def test_saved_route_switch_advice_cannot_be_dispatched_as_continue_search(setup):
    problem, settings, stage = setup
    path = Path(__file__).resolve().parents[1] / "docs" / "pr06" / "model_decisions.json"
    turns = json.loads(path.read_bytes())["live2"]["responses"]
    # Replay the saved advice against the single available case, not the archived two-case findings.
    raw = _analysis("case-1")
    raw["suggestions"] = [dict(s, evidence_ids=["case-1"]) for s in json.loads(turns[7]["response"])["suggestions"]
                          if s["intent"] == "CONTINUE_SEARCH"]
    model = _Model(lambda data: raw)
    historical = DiagnosisAgent(model).diagnose(problem, stage.candidates[0], settings=settings)
    assert historical.findings and not historical.suggestions
    assert any("Discarded CONTINUE_SEARCH" in warning for warning in historical.analysis_warnings)
    switches = [s for s in raw["suggestions"] if s["intent"] == "CONTINUE_SEARCH"][:2]
    assert len(switches) == 2
    for suggestion, field in zip(switches, ("ball_material_id", "lubricant_id"), strict=True):
        suggestion["affected_fields"] = [field]
    model = _Model(lambda data: {**raw, "suggestions": switches})
    structured = DiagnosisAgent(model).diagnose(problem, stage.candidates[0], settings=settings)
    assert not structured.suggestions
    for suggestion in switches:
        suggestion["intent"] = "CONSIDER_ALTERNATIVE"
    matched = DiagnosisAgent(_Model(lambda data: {**raw, "suggestions": switches})).diagnose(
        problem, stage.candidates[0], settings=settings,
    )
    assert {s.affected_fields for s in matched.suggestions} == {("ball_material_id",), ("lubricant_id",)}


def test_geometry_search_explains_certain_recommendation_conflict(tmp_path, setup):
    _, settings, _ = setup

    def fix(data):
        fact = data["facts"]["stage-1"]
        bound = fact["initial_ball_spacing"]
        assert bound["overlap_throughout_box"]
        assert bound["minimum_Z"] == 40
        assert bound["maximum_adjacent_spacing_mm"] == pytest.approx(6.120, abs=0.001)
        assert bound["minimum_Dw_mm"] == 22 and "Z" in fact["geometry_rejection_example"]
        result = _analysis("stage-1")
        result["suggestions"][0]["affected_fields"] = ["Z"]
        result["suggestions"].append({"intent": "CONTINUE_SEARCH", "direction": "Sample the same box",
                                      "affected_fields": ["Z"], "evidence_ids": ["stage-1"]})
        return result

    assert _geometry_control(tmp_path, DiagnosisAgent(_Model(fix)), settings)
    saved = json.loads((tmp_path / "geometry-diagnosis.json").read_bytes())
    assert [item["intent"] for item in saved["suggestions"]] == ["REVISE_ROUTE"]
    assert "contradictory recommendation box" in saved["analysis_warnings"][0]


def test_filling_conflict_without_overlap_is_not_ball_interference(setup):
    _, settings, _ = setup
    base = route_problem(gearbox_task(), "m50")
    problem = build_route_problem(base.task, base.route, omega_llm={"Z": Interval(lower=8, upper=8)},
                                  recommendation_source="angle only", stage_control=base.stage_control)
    engine = DGBBaselineEngine(settings)
    stage, _ = engine.run_stage(problem, engine.start(problem, 4), StageLimits(max_proposals=1, max_evaluations=1))
    model = _Model(lambda data: _analysis("stage-1"))
    report = DiagnosisAgent(model).diagnose(problem, stage, settings=settings)
    facts = report.facts["stage-1"]["initial_ball_spacing"]
    assert not facts["overlap_throughout_box"] and facts["outside_filling_study_throughout_box"]
    assert stage.rejected == {"FILLING_ANGLE_BOX_CONFLICT": 1} and not stage.evaluations


def test_malformed_information_request_does_not_block_a_valid_probe(setup):
    problem, settings, stage = setup
    plan = [{"baseline_id": "case-2", "changes": {"D_mm": 107.29}, "purpose": "Compare legal endpoint"}]

    def initial(_):
        response = _analysis("case-2", probes=plan)
        response["suggestions"].append({"intent": "REQUEST_INFORMATION", "direction": "Ask for service data",
                                        "affected_fields": [], "evidence_ids": ["case-2"],
                                        "authorization": {"type": "EVIDENCE_REQUEST"}})
        return response

    model = _Model(initial, lambda data: _analysis("probe-1"))
    report = DiagnosisAgent(model).diagnose(problem, stage, settings=settings, max_probes=1)
    assert report.status == "COMPLETE" and report.probe_evaluations == 1
    assert "Discarded malformed suggestion 2" in report.analysis_warnings


def test_revision_acceptance_requires_targeted_effective_change_or_explicit_decline(setup):
    problem, settings, stage = setup
    changed = build_route_problem(
        problem.task, problem.route, omega_llm={"D_mm": Interval(lower=107.29, upper=107.29)},
        recommendation_source=problem.recommendation_source, stage_control=problem.stage_control,
    )
    screen = RouteScreen(problem=changed, kappa=(), evidence=stage,
                         samples=SampleBatch(candidates=(), proposals=0, rejected={}, space_used="TEST", notes=()))
    recommendation = RouteRecommendation(lead_route_id=problem.route.route_id, evidence_ids=(), rationale="Screening")
    result = BearingDesignResult(brief=loaded_brief(), task=problem.task, screens=(screen,),
                                 recommendation=recommendation, rejected_routes={})
    assert _revision_outcome(problem, result, ("free_clearance_um",), settings) is None
    assert _revision_outcome(problem, result, ("D_mm",), settings)["status"] == "APPLIED"
    reason = FeedbackDecline(affected_fields=("free_clearance_um",), reason="The authorization fixes initial play")
    declined = result.model_copy(update={"feedback_decline": reason})
    assert _revision_outcome(problem, declined, ("free_clearance_um",), settings)["status"] == "DECLINED"
    assert _revision_outcome(problem, declined, ("Z",), settings) is None
    config = changed.route.discrete_config.model_copy(update={"ball_material_id": "material:Si3N4-JTEKT"})
    different_route = changed.route.model_copy(update={"discrete_config": config})
    problem_with_old_evidence = build_route_problem(
        changed.task, different_route, omega_llm=changed.omega_llm,
        recommendation_source=changed.recommendation_source, stage_control=changed.stage_control,
    )
    mixed = result.model_copy(update={"screens": (screen.model_copy(update={"problem": problem_with_old_evidence}),)})
    with pytest.raises(ValueError, match="effective configuration"):
        _revision_outcome(problem, mixed, ("ball_material_id",), settings)


def test_zero_budget_and_invented_evidence_never_run_probes(setup):
    problem, settings, stage = setup
    plan = [{"baseline_id": "case-2", "changes": {"D_mm": 107.29}, "purpose": "Compare diameter"}]
    too_many = _Model(lambda data: _analysis("case-2", probes=plan))
    invents = _Model(lambda data: _analysis("nonexistent"))
    for model in (too_many, invents):
        report = DiagnosisAgent(model).diagnose(problem, (stage,), settings=settings)
        assert report.analysis_error and not report.probes
        assert len(model.requests) == 1


def test_probe_accepts_real_candidate_id_and_includes_ranges_and_prior_probes(setup):
    problem, settings, stage = setup
    base = stage.candidates[0]
    invalid_case = base.cases[0].model_copy(update={"state": "INVALID", "reason": "HG1S_ARRAY_BOUNDS"})
    invalid = evaluate_candidate(problem, base.candidate.model_copy(update={"D_mm": 107.29}), settings).model_copy(
        update={"cases": (invalid_case,), "qualification": "CALCULATION_INVALID"},
    )
    probe_req = [{"baseline_id": base.candidate_id, "changes": {"D_mm": 107.29}, "purpose": "Compare real ID"}]
    prior = ({"diagnosis_id": 1, "changes": {"free_clearance_um": [15, 20]}, "qualification": "FULLY_VERIFIED_FEASIBLE"},)
    model = _Model(lambda data: _analysis("case-1", probes=probe_req), lambda data: _analysis("probe-1"))
    report = DiagnosisAgent(model).diagnose(
        problem, (base, invalid), settings=settings, max_probes=1, prior_probes=prior,
    )
    assert report.status == "COMPLETE" and report.probes[0].status == "REUSED"
    assert report.probes[0].changes == {"D_mm": (110, 107.29)}
    assert report.probes[0].candidate is invalid
    payload = model.requests[0]
    assert payload["prior_probes"] == list(prior)
    assert payload["parameter_ranges"]["FEASIBLE"]["count"] == 1
    assert payload["parameter_ranges"]["CALCULATION_INVALID"]["D_mm"] == [107.29, 107.29]


def test_model_cannot_promote_a_reading_to_a_constraint_violation(setup):
    problem, settings, stage = setup

    def mislabels(payload):
        response = _analysis("case-2")
        response["findings"][0]["kind"] = "VIOLATION"
        return response

    report = DiagnosisAgent(_Model(mislabels)).diagnose(problem, (stage,), settings=settings)
    assert not report.findings and "without a failed check" in report.analysis_warnings[0]
    assert report.facts["case-2"]["case"]["checks"] == []


def test_unavailable_citation_does_not_discard_the_grounded_stage_finding(setup):
    problem, settings, stage = setup

    def mixes_references(payload):
        response = _analysis("stage-1")
        response["findings"] += _analysis("nominal")["findings"]
        response["suggestions"] += _analysis("nominal")["suggestions"]
        return response

    report = DiagnosisAgent(_Model(mixes_references)).diagnose(problem, stage, settings=settings)
    assert not report.analysis_error and "nominal" in report.analysis_warnings[0]
    assert len(report.findings) == len(report.suggestions) == 1
    assert report.to_design_feedback(0).evidence[0] is stage


def test_execution_observation_preserves_unknown_convergence(setup):
    problem, settings, stage = setup
    row = stage.candidates[0]
    failed = row.cases[0].model_copy(update={"state": "INVALID", "process_status": "EXITED_NONZERO",
                                            "process_exit_code": 408, "convergence_status": "UNKNOWN",
                                            "output_validity": "UNVERIFIED"})
    row = row.model_copy(update={"cases": (failed, *row.cases[1:])})

    def misstates(payload):
        response = _analysis("case-1")
        response["findings"][0].update(kind="CALCULATION", observation="Convergence is unverified.")
        return response

    report = DiagnosisAgent(_Model(misstates)).diagnose(problem, row, settings=settings)
    observation = report.findings[0].observation
    assert "EXITED_NONZERO" in observation and "408" in observation
    assert "输出有效性 UNVERIFIED" in observation and "收敛 UNKNOWN" in observation


def test_corrupt_optional_detail_falls_back_to_verified_metrics(setup, tmp_path):
    problem, settings, stage = setup
    row = stage.candidates[0]
    (tmp_path / "parsed_results.json").write_text("{bad", encoding="utf-8")
    case = row.cases[0].model_copy(update={"run_directory": str(tmp_path), "output_validity": "VALID_CORE"})
    row = row.model_copy(update={"cases": (case, *row.cases[1:])})
    result = DiagnosisAgent(_Model(lambda data: _analysis("case-1"))).diagnose(problem, row, settings=settings)
    assert result.facts["case-1"]["detail"]["limitation"]
    expected_metrics = case.model_dump(
        mode="json", exclude={"metrics": {"__all__": {"role", "aggregation", "limitation"}}},
    )["metrics"]
    assert result.facts["case-1"]["case"]["metrics"] == expected_metrics
