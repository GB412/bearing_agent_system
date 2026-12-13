import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from bearing_agent_system.design_space import DesignSpaceError, build_route_problem
from bearing_agent_system.design_task import Interval
from bearing_agent_system.diagnosis_agent import DiagnosisAgent, DiagnosisReport
from bearing_agent_system.engineering_evaluation import (
    CaseEvaluation,
    PhysicalRunSettings,
    evaluate_candidate,
)
from bearing_agent_system.optimization_engine import DGBBaselineEngine, StageLimits
from examples.pr03_engineering_acceptance import expansion_problem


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
                             "evidence_ids": [ref], "authorization": "Ask before changing the installation limit"}],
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
    assert (report.probe_evaluations, report.solver_launches, report.cache_hits) == (1, 0, 2)
    feedback = report.to_design_feedback(0)
    assert feedback.evidence[0] is original and feedback.evidence[1] is stage
    assert feedback.evidence[-1] is report.probes[0].candidate
    assert report.probes[0].candidate.run_settings == settings
    assert problem.model_dump_json() == original_box
    assert model.requests[1]["probe_budget"] == 0


def test_full_evidence_counts_one_call_and_already_complete_point_is_reused(setup):
    problem, settings, stage = setup
    candidate = stage.candidates[0].candidate
    complete = evaluate_candidate(problem, candidate, settings)
    incomplete = complete.model_copy(update={"cases": (complete.cases[0], complete.cases[1].model_copy(
        update={"state": "SKIPPED"}))})
    probes = [{"baseline_id": "case-1", "changes": {}, "purpose": "Compare both cases", "full_evidence": True}] * 2
    model = _Model(lambda data: _analysis("case-1", probes=probes), lambda data: _analysis("probe-2"))
    report = DiagnosisAgent(model).diagnose(problem, (incomplete,), settings=settings, max_probes=2)
    assert [item.status for item in report.probes] == ["EVALUATED", "REUSED"]
    assert report.probe_evaluations == 1 and report.cache_hits == 2


def test_only_rejected_probe_needs_no_second_model_call(setup):
    problem, settings, stage = setup
    plan = [{"baseline_id": "case-2", "changes": {"D_mm": 150}, "purpose": "Outside authorization"}]
    model = _Model(lambda data: _analysis("case-2", probes=plan))
    report = DiagnosisAgent(model).diagnose(problem, stage, settings=settings, max_probes=1)
    assert report.probes[0].status == "REJECTED"
    assert report.probe_evaluations == 0 and len(model.requests) == 1


def test_zero_budget_and_invented_evidence_never_run_probes(setup):
    problem, settings, stage = setup
    plan = [{"baseline_id": "case-2", "changes": {"D_mm": 107.29}, "purpose": "Compare diameter"}]
    too_many = _Model(lambda data: _analysis("case-2", probes=plan))
    invents = _Model(lambda data: _analysis("nonexistent"))
    for model in (too_many, invents):
        report = DiagnosisAgent(model).diagnose(problem, (stage,), settings=settings)
        assert report.analysis_error and not report.probes
        assert len(model.requests) == 1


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
    assert result.facts["case-1"]["case"]["metrics"] == case.model_dump(mode="json")["metrics"]
