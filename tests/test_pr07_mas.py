import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from bearing_agent_system.bearing_design_agent import BearingDesignResult, RouteScreen
from bearing_agent_system.bearing_design_task import FeedbackDecline, brief_identity
from bearing_agent_system.design_space import SampleBatch, StageControl, build_route_problem
from bearing_agent_system.design_task import CandidateParameters, DesignTaskBrief, Interval
from bearing_agent_system.diagnosis_agent import DiagnosisReport, DiagnosisSuggestion, ProbeResult
from bearing_agent_system.engineering_evaluation import (
    CaseEvaluation,
    PhysicalRunSettings,
    evaluate_candidate,
    summarize_stage,
)
from bearing_agent_system.mas_supervisor import SupervisorDecision
from bearing_agent_system.mas_workflow import MASWorkflow
from bearing_agent_system.optimization_engine import DGBBaselineEngine, StageLimits
from bearing_agent_system.requirement_agent import RequirementAgent
from bearing_agent_system.requirement_models import EditRef, RequirementQuestion
from examples.pr03_engineering_acceptance import expansion_problem
from examples.pr05_design_acceptance import _source, gearbox_brief

CONTROL = StageControl(seed=308, sample_count=1, max_proposals=20)
LIMITS = StageLimits(max_proposals=8, max_evaluations=1)


class _Responses:
    def __init__(self, *responses):
        self.responses = iter(responses)
        self.requests = []

    def bind(self, **kwargs):
        return self

    def invoke(self, messages):
        self.requests.append(messages)
        response = next(self.responses)
        return SimpleNamespace(content=json.dumps(response), usage_metadata={})


class _Decider:
    def __init__(self, *decisions):
        self.decisions = iter(decisions)
        self.contexts = []

    def decide(self, context):
        self.contexts.append(context)
        return SupervisorDecision(reason="test evidence", **next(self.decisions))


def _brief():
    raw = gearbox_brief().model_dump(mode="json")
    origin = _source(7, "外径软范围107.29至110毫米，绝对不超过112毫米。").model_dump(mode="json")
    raw["envelope"]["D_mm"] = {
        "requested": {"lower": 107.29, "upper": 110, "authority": "USER_SOFT_BOUND",
                      "unit": "mm", "reported_unit": "mm", "source": origin},
        "absolute": {"upper": 112, "authority": "USER_BOUNDED", "unit": "mm",
                     "reported_unit": "mm", "source": origin},
    }
    return type(gearbox_brief()).model_validate(raw)


def _reply(text, number=None, *, authorized=True):
    if number is None:
        return {"reply": text}
    return {"edits": [{"field": "D_mm", "quote": text, "context_quote": "新外径上限是多少毫米？",
                       "operation": "replace", "upper": number, "authority": "USER_SOFT_BOUND",
                       "authorization": "explicit" if authorized else "ambiguous"}]}


@pytest.mark.parametrize(("text", "number", "authorized", "expected"), [
    ("我同意外径上限111毫米", 111, True, 111),
    ("111", 111, True, 111),
    ("不要放宽", None, False, 110),
    ("可以考虑", 111, False, 110),
    ("行吧", 111, True, 110),
    ("113", 113, True, 110),
])
def test_external_permission_question_preserves_source_and_absolute_bound(text, number, authorized, expected):
    model = _Responses(_reply(text, number, authorized=authorized))
    agent = RequirementAgent(model)
    agent.brief = _brief()
    original = agent.brief
    question = RequirementQuestion(text="新外径上限是多少毫米？", target=EditRef(field="D_mm"), unit="mm",
                                   permission_range=Interval(lower=100, upper=112))
    agent.record_external_question(question)
    assert agent.brief is original
    turn = agent.respond(text)
    assert model.requests[0][-2] == {"role": "assistant", "content": question.text}
    fact = turn.brief.envelope["D_mm"]
    assert fact.requested.upper == expected and fact.requested.lower == 107.29
    assert fact.absolute == original.envelope["D_mm"].absolute
    if expected == 111:
        assert fact.requested.source.message == text
        assert turn.changed == ("D_mm",)


@pytest.fixture
def case(tmp_path, monkeypatch):
    def fake(problem, candidate, case, specs, metrics, settings):
        return CaseEvaluation(case_id=case.case_id, state="EVALUATED", checks=(), metrics=metrics, cache_status="HIT")

    monkeypatch.setattr("bearing_agent_system.engineering_evaluation._run_case", fake)
    before = expansion_problem()
    brief = _brief()
    data = before.task.model_dump()
    data["task_id"] = brief_identity(brief)
    data["envelope_specs"]["D_mm"].update(discrete_values=None, authority="USER_SOFT_BOUND",
                                         absolute_bounds={"lower": 105, "upper": 112})
    task = DesignTaskBrief.model_validate(data)
    settings = PhysicalRunSettings(tmp_path, tmp_path / "ref", tmp_path / "runs")

    def problem(id="a", diameter=110):
        return build_route_problem(
            task, before.route.model_copy(update={"route_id": id}),
            omega_llm={"D_mm": Interval(lower=diameter, upper=diameter)}, recommendation_source="test",
            stage_control=CONTROL,
        )

    def make(supervisor, model=None, diagnosis=None):
        requirement = RequirementAgent(model or _Responses())
        requirement.brief = brief
        workflow = MASWorkflow(requirement, None, DGBBaselineEngine(settings), diagnosis, supervisor, settings=settings,
                               stage_control=CONTROL, limits=LIMITS, max_probes=1)
        workflow.session.ready = True
        workflow._install({"a": problem(), "b": problem("b", 107.29)}, {}, "a")
        return workflow

    return make, problem, settings


def test_route_switch_restores_original_problem_and_history(case):
    make, _, _ = case
    model = _Decider({"action": "ACTIVATE_ALTERNATIVE", "route_id": "b"}, {"action": "RUN_OR_CONTINUE_SEARCH"},
                     {"action": "ACTIVATE_ALTERNATIVE", "route_id": "a"}, {"action": "RUN_OR_CONTINUE_SEARCH"},
                     {"action": "FINISH"})
    workflow = make(model)
    old = workflow.session.routes["a"]
    report = workflow.submit(start=True)
    assert workflow.session.routes["a"] is old and workflow.session.routes["a"].problem is old.problem
    assert report["terminal"] == "SUPERVISOR_FINISHED" and report["replanning_iterations"] == 4
    searches = [(r["route"], r["stage_id"]) for r in report["trace"] if r["event"] == "search_completed"]
    assert searches == [("a", "stage-1"), ("b", "stage-1"), ("a", "stage-2")]
    assert len(report["solutions"]) == 1


def test_limit_blocks_model_after_exactly_fifty_feedback_actions(case):
    make, _, _ = case
    model = _Decider(*({"action": "RUN_OR_CONTINUE_SEARCH", "route_id": "unknown"} for _ in range(50)))
    workflow = make(model)
    report = workflow.submit(start=True)
    assert report["terminal"] == "REPLANNING_LIMIT"
    assert report["replanning_iterations"] == len(model.contexts) == 50
    assert sum(r["event"] == "search_completed" for r in report["trace"]) == 1


def test_equivalent_revision_imports_only_for_effective_recommendation_change(case):
    make, problem, _ = case
    workflow = make(_Decider())
    old = workflow.session.routes["a"]
    workflow._search(old)
    equivalent = old.problem.model_copy(update={"recommendation_source": "Different wording"})
    workflow._install({"a": equivalent}, {}, "a")
    assert workflow.session.routes["a"] is old and old.optimizer_state
    workflow._install({"a": problem(diameter=107.29)}, {}, "a")
    new = workflow.session.routes["a"]
    assert new is not old and new.optimizer_state is None and new.stage is None
    assert tuple(new.evaluations.values()) == tuple(old.evaluations.values())
    assert next(iter(new.evaluations.values())).candidate.D_mm == 110


@pytest.mark.parametrize("reply", ["111", "不要放宽", "113"])
def test_pause_resume_and_soft_bound_regrade(case, reply):
    make, _, _ = case
    change = {"action": "CLARIFY_REQUIREMENT", "question": "新外径上限是多少毫米？",
              "soft_field": "D_mm", "proposed_limit_mm": 111}
    model = _Decider(change, {"action": "FINISH"})
    requirement = _Responses(_reply(reply, int(reply) if reply.isdigit() else None))
    workflow = make(model, requirement)
    paused = workflow.submit(start=True)
    old = workflow.session.routes["a"]
    assert paused["pending"] and paused["replanning_iterations"] == 1
    assert workflow.submit()["replanning_iterations"] == 1 and len(model.contexts) == 1
    final = workflow.submit(reply)
    if reply == "113":
        assert final["pending"] and not final["ready"] and len(model.contexts) == 1
        assert workflow.session.routes["a"] is old
    elif reply == "111":
        assert final["terminal"] == "SUPERVISOR_FINISHED"
        new = workflow.session.routes["a"]
        assert new.problem.task.envelope_specs["D_mm"].upper == 111
        assert new.problem.task.envelope_specs["D_mm"].absolute_bounds == old.problem.task.envelope_specs[
            "D_mm"].absolute_bounds
        assert new.problem.task.task_id != old.problem.task.task_id
        before, after = next(iter(old.evaluations.values())), next(iter(new.evaluations.values()))
        assert before.candidate == after.candidate and before.evaluation_id != after.evaluation_id
        assert any(row["event"] == "regraded" and row["cache_hits"] for row in final["trace"])
    else:
        assert final["terminal"] == "SUPERVISOR_FINISHED" and workflow.session.routes["a"] is old


def test_trial_joins_final_pareto_without_restarting_engine(case):
    make, _, settings = case

    def diagnose(problem, evidence, **kwargs):
        draft = evidence.candidates[0].candidate.model_dump() | {"D_mm": 107.30}
        candidate = evaluate_candidate(problem, CandidateParameters.model_validate(draft), settings)
        states.append(workflow.session.routes["a"].optimizer_state)
        return DiagnosisReport(task_signature=candidate.task_signature, route_id=candidate.route_id,
                               route_configuration={}, facts={}, probes=(
                                   ProbeResult(baseline_id="a", purpose="contrast", status="EVALUATED",
                                               candidate=candidate),
                               ))

    states = []
    model = _Decider({"action": "DIAGNOSE"}, {"action": "FINISH"})
    workflow = make(model, diagnosis=SimpleNamespace(diagnose=diagnose))
    report = workflow.submit(start=True)
    assert workflow.session.routes["a"].optimizer_state is states[0]
    assert report["solutions"][0]["candidate"]["D_mm"] == 107.30
    assert report["replanning_iterations"] == 1


def test_numerical_setting_change_starts_without_old_evaluation(case):
    make, _, settings = case
    workflow = make(_Decider())
    old = workflow.session.routes["a"]
    workflow._search(old)
    workflow.session.settings = replace(settings, timeout_s=settings.timeout_s + 1)
    workflow._install({"a": old.problem}, {}, "a")
    assert not workflow.session.routes["a"].evaluations
    assert workflow.session.routes["a"].optimizer_state is None


@pytest.mark.parametrize("change", ["threshold", "load"])
def test_task_change_regrades_only_when_inputs_still_match_and_within_budget(case, change):
    make, _, _ = case
    workflow = make(_Decider())
    s = workflow.session
    old_brief, old = s.brief, s.routes["a"]
    workflow._search(old)
    template = next(iter(old.evaluations.values())).candidate
    extra = evaluate_candidate(old.problem, template.model_copy(update={"D_mm": 108}), s.settings)
    old.evaluations[extra.candidate_id] = extra
    s.brief = old_brief.model_copy(update={"revision": old_brief.revision + 1})
    workflow._change_brief(old_brief, None)
    assert not s.routes and workflow.report()["solutions"] == []
    data = old.problem.task.model_dump()
    data["task_id"] = brief_identity(s.brief)
    if change == "threshold":
        data["performance_requirements"]["constraints"][0]["threshold"] -= 1
    else:
        data["operating_cases"][0]["radial_load_n"] += 1
    task = DesignTaskBrief.model_validate(data)
    next_problem = build_route_problem(task, old.problem.route, omega_llm=old.problem.omega_llm,
                                       recommendation_source="new task", stage_control=CONTROL)
    workflow._install({"a": next_problem}, {}, "a")
    new = s.routes["a"]
    assert new.optimizer_state is None
    assert len(new.evaluations) == (1 if change == "threshold" else 0)
    assert all(row.evaluation_id not in {item.evaluation_id for item in old.evaluations.values()}
               for row in new.evaluations.values())


def test_empty_analysis_does_not_choose_action_for_supervisor(case):
    make, _, _ = case
    model = _Decider({"action": "DIAGNOSE"}, {"action": "RUN_OR_CONTINUE_SEARCH"}, {"action": "FINISH"})

    def diagnose(problem, evidence, **kwargs):
        return DiagnosisReport(task_signature=evidence.candidates[0].task_signature,
                               route_id=problem.route.route_id, route_configuration={}, facts={})

    workflow = make(model, diagnosis=SimpleNamespace(diagnose=diagnose))
    result = workflow.submit(start=True)
    assert result["terminal"] == "SUPERVISOR_FINISHED" and result["replanning_iterations"] == 2
    assert model.contexts[1]["routes"]["a"]["diagnosis"]["suggestions"] == []
    assert workflow.session.routes["a"].stage.stage_id == "stage-2"


def test_compile_failure_after_change_never_continues_on_stale_routes(case, monkeypatch):
    make, _, _ = case
    model = _Decider({"action": "CLARIFY_REQUIREMENT", "question": "新外径上限是多少毫米？",
                      "soft_field": "D_mm", "proposed_limit_mm": 111})
    workflow = make(model, _Responses(_reply("111", 111)))
    workflow.submit(start=True)

    def fail(*args, **kwargs):
        raise ValueError("No validated new problem")

    monkeypatch.setattr("bearing_agent_system.mas_workflow.build_route_problem", fail)
    result = workflow.submit("111")
    assert result["brief"]["envelope"]["D_mm"]["requested"]["upper"] == 111
    assert not result["ready"] and not result["routes"] and not result["solutions"]
    assert workflow.session.previous_task_routes["a"].evaluations
    assert len(model.contexts) == 1


def test_invalid_model_decision_spends_round_without_execution(case):
    make, _, _ = case
    calls = []

    def decide(payload):
        calls.append(payload)
        if len(calls) == 1:
            raise ValueError("invalid model JSON")
        return SupervisorDecision(action="FINISH", reason="existing evidence")

    workflow = make(SimpleNamespace(decide=decide))
    result = workflow.submit(start=True)
    assert result["replanning_iterations"] == 1 and result["terminal"] == "SUPERVISOR_FINISHED"
    assert sum(row["event"] == "search_completed" for row in result["trace"]) == 1
    assert any(row["event"] == "invalid_decision" for row in result["trace"])


@pytest.mark.parametrize("response", ["decline", "unrelated", "targeted"])
def test_feedback_distinguishes_decline_unrelated_route_and_actual_change(case, response):
    make, problem, settings = case
    model = _Decider({"action": "BUILD_OR_REVISE_ROUTE", "route_id": "a", "suggestion_index": 0},
                     {"action": "FINISH"})
    workflow = make(model)
    s = workflow.session
    old = s.routes["a"]
    workflow._search(old)
    s.initialized = True
    stage = old.stage
    report = DiagnosisReport(
        task_signature=stage.candidates[0].task_signature, route_id="a", route_configuration={}, facts={},
        suggestions=(DiagnosisSuggestion(intent="REVISE_ROUTE", direction="Explore the lower diameter",
                                        affected_fields=("D_mm",), evidence_ids=("stage-1",)),),
    )
    report._originals = {"stage-1": (stage,)}
    old.diagnosis = report

    def screen(p):
        return RouteScreen(problem=p, samples=SampleBatch(candidates=(), proposals=0, rejected={}, space_used="TEST",
                                                          notes=()), evidence=summarize_stage((), stage_id="test"),
                           kappa=())

    before = screen(old.problem)
    before._settings = settings
    s.design = BearingDesignResult(brief=s.brief, task=old.problem.task, screens=(before,), rejected_routes={})

    def revise(brief, *, feedback, **kwargs):
        assert feedback.evidence[0] is stage and feedback.affected_fields == ("D_mm",)
        if response == "decline":
            decline = FeedbackDecline(affected_fields=("D_mm",), reason="Keep the tested range")
            return s.design.model_copy(update={"feedback_decline": decline})
        screens = (screen(problem(diameter=107.29)),) if response == "targeted" else (before, screen(problem("c")))
        return s.design.model_copy(update={"screens": screens})

    workflow.designer = SimpleNamespace(design=revise)
    result = workflow.submit(start=True)
    entry = next(row for row in result["trace"] if row["event"] == "design_completed")
    assert entry["applied_fields"] == (["D_mm"] if response == "targeted" else [])
    if response == "targeted":
        assert s.routes["a"] is not old and s.routes["a"].optimizer_state is None
    else:
        assert s.routes["a"] is old and old.optimizer_state is not None
    if response == "decline":
        assert entry["decline"]["affected_fields"] == ["D_mm"]
