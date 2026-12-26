import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from bearing_agent_system.bearing_design_agent import BearingDesignResult, RouteScreen
from bearing_agent_system.bearing_design_task import FeedbackDecline, brief_identity
from bearing_agent_system.design_space import SampleBatch, StageControl, build_route_problem
from bearing_agent_system.design_task import CandidateParameters, DesignTaskBrief, Interval
from bearing_agent_system.diagnosis_agent import (
    DiagnosisAgent,
    DiagnosisReport,
    DiagnosisSuggestion,
    ProbeResult,
)
from bearing_agent_system.engineering_evaluation import (
    CaseEvaluation,
    ConstraintCheck,
    PhysicalRunSettings,
    evaluate_candidate,
    summarize_stage,
)
from bearing_agent_system.mas_supervisor import SupervisorAgent, SupervisorDecision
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
        return {"reply": text, "external_resolution": "DECLINED" if text == "不要放宽" else "PENDING"}
    return {"edits": [{"field": "D_mm", "upper": number, "authority": "USER_SOFT_BOUND", "confirmed": authorized}],
            "external_resolution": "ACCEPTED" if authorized else "PENDING"}


@pytest.mark.parametrize(("text", "number", "authorized", "expected"), [
    ("我同意外径上限111毫米", 111, True, 111),
    ("111", 111, True, 111),
    ("不要放宽", None, False, 110),
    ("可以考虑", 111, False, 110),
    ("行吧", None, False, 110),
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
    assert "用户绝对边界 ≤112 mm" in paused["pending"] and paused["replanning_iterations"] == 1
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
                               route_configuration={}, facts={}, probe_evaluations=1, cache_hits=1, probes=(
                                   ProbeResult(baseline_id="a", purpose="contrast", status="EVALUATED",
                                               candidate=candidate),
                               ))

    states = []
    model = _Decider({"action": "DIAGNOSE"}, {"action": "RUN_OR_CONTINUE_SEARCH"}, {"action": "FINISH"})
    workflow = make(model, diagnosis=SimpleNamespace(diagnose=diagnose))
    report = workflow.submit(start=True)
    route = workflow.session.routes["a"]
    assert route.optimizer_state is states[0]
    assert report["solutions"][0]["candidate"]["D_mm"] == 107.30
    assert report["replanning_iterations"] == 2
    assert route.stage.imported == 1 and route.stage.cumulative.evaluations == 2
    assert route.stage.global_pareto["FULLY_VERIFIED_FEASIBLE"] == (report["solutions"][0]["candidate_id"],)
    assert model.contexts[1]["routes"]["a"]["diagnostic_trials"][0]["search_membership"] == "SEARCH_IMPORTED"
    event = next(row for row in report["trace"] if row["event"] == "diagnosis_completed")
    assert not event["trials"][0]["portfolio_only"]
    assert sum(row.get("evaluations", 0) for row in report["trace"]) == 3
    assert sum(row.get("cache_hits", 0) for row in report["trace"]) == 3


def test_route_keeps_only_the_best_record_for_each_effective_input(case):
    make, _, settings = case
    workflow = make(_Decider())
    route = workflow.session.routes["a"]
    workflow._search(route)
    base = route.stage.candidates[0].candidate
    first = evaluate_candidate(route.problem, base.model_copy(update={"D_mm": 108.0}), settings)
    alias = evaluate_candidate(route.problem, base.model_copy(update={"D_mm": 108.001}), settings)
    workflow._remember(route, (first.model_copy(update={"objectives_complete": False}),))
    workflow._remember(route, (alias,))
    assert first.candidate_id not in route.evaluations
    assert route.evaluations[alias.candidate_id] is alias
    assert len(route.evaluations) == len(route.optimizer_state._history) == 2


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
    model = _Decider({"action": "DIAGNOSE"}, {"action": "RUN_OR_CONTINUE_SEARCH"},
                     {"action": "FINISH"}, {"action": "FINISH"})

    def diagnose(problem, evidence, **kwargs):
        return DiagnosisReport(task_signature=evidence.candidates[0].task_signature,
                               route_id=problem.route.route_id, route_configuration={}, facts={})

    workflow = make(model, diagnosis=SimpleNamespace(diagnose=diagnose))
    result = workflow.submit(start=True)
    assert result["terminal"] == "SUPERVISOR_FINISHED" and result["replanning_iterations"] == 2
    assert model.contexts[1]["routes"]["a"]["diagnosis"]["suggestions"] == []
    assert [e["trigger"] for e in result["trace"] if e["event"] == "diagnosis_completed"] == ["REQUESTED", "FINAL"]
    assert model.contexts[-1]["recent"][-1]["trigger"] == "FINAL"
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


@pytest.mark.parametrize("recover", [True, False])
def test_bad_decision_fields_are_redacted_and_bounded(case, recover):
    make, _, _ = case
    bad = {"action": "private-invalid-action", "reason": 7}
    model = _Responses(bad, bad, {"action": "FINISH", "reason": "ready"} if recover else bad)
    workflow = make(SupervisorAgent(model))
    result = workflow.submit(start=True)
    assert result["terminal"] == ("SUPERVISOR_FINISHED" if recover else "SUPERVISOR_ERROR")
    assert len(model.requests) == 3 and result["replanning_iterations"] == 0
    errors = [r for r in result["trace"] if r["event"] == "invalid_decision"]
    assert [e["retrying"] for e in errors] == ([True, True] if recover else [True, True, False])
    assert errors[0]["issues"] == [{"field": "action", "type": "literal_error"},
                                   {"field": "reason", "type": "string_type"}]
    assert json.loads(model.requests[1][-1]["content"])["correction"] == errors[0]["issues"]
    assert "private-invalid-action" not in json.dumps(result["trace"])
    assert sum(r["event"] == "search_completed" for r in result["trace"]) == 1
    assert workflow.session.routes["a"].evaluations


def test_supervisor_cannot_cite_stale_or_non_revision_advice():
    context = {"active_route": "a", "routes": {"a": {"diagnosis_id": 10, "revision_indices": [1]}}}
    valid = dict(action="BUILD_OR_REVISE_ROUTE", reason="revise", diagnosis_id=10, suggestion_index=1)
    for change in ({"diagnosis_id": 9}, {"suggestion_index": 0}, {"suggestion_index": None},
                   {"route_id": "b"}, {"action": "RUN_OR_CONTINUE_SEARCH"}):
        with pytest.raises(ValueError, match="suggestion_index"):
            SupervisorAgent(_Responses(valid | change)).decide(context)
    assert SupervisorAgent(_Responses(valid)).decide(context).suggestion_index == 1


def test_invalid_model_decision_retries_without_spending_engineering_round(case):
    make, _, _ = case
    calls = []

    def decide(payload):
        calls.append(payload)
        if len(calls) == 1:
            raise ValueError("invalid model JSON")
        return SupervisorDecision(action="FINISH", reason="existing evidence")

    workflow = make(SimpleNamespace(decide=decide))
    result = workflow.submit(start=True)
    assert result["replanning_iterations"] == 0 and result["terminal"] == "SUPERVISOR_FINISHED"
    assert len(calls) == 2 and calls[-1]["correction"]
    assert sum(row["event"] == "search_completed" for row in result["trace"]) == 1
    assert any(row["event"] == "invalid_decision" for row in result["trace"])


@pytest.mark.parametrize("response", ["decline", "blocked", "unrelated", "targeted"])
def test_feedback_distinguishes_decline_unrelated_route_and_actual_change(case, response):
    make, problem, settings = case
    decisions = [{"action": "DIAGNOSE"}, {"action": "BUILD_OR_REVISE_ROUTE", "route_id": "a", "suggestion_index": 0}]
    if response == "targeted":
        decisions.append({"action": "RUN_OR_CONTINUE_SEARCH"})
    model = _Decider(*decisions, {"action": "FINISH"}, {"action": "FINISH"})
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
    def diagnose(problem, evidence, **kwargs):
        if kwargs["focus"] != "test evidence":
            assert response == "targeted" and problem is not old.problem
            return DiagnosisReport(task_signature=report.task_signature, route_id="a", route_configuration={}, facts={})
        assert kwargs["history"] == stage.candidates
        decisions[1]["diagnosis_id"] = s.trace[-1]["diagnosis_id"]
        return report

    workflow.diagnosis = SimpleNamespace(diagnose=diagnose)

    def screen(p):
        return RouteScreen(problem=p, samples=SampleBatch(candidates=(), proposals=0, rejected={}, space_used="TEST",
                                                          notes=()), evidence=summarize_stage((), stage_id="test"),
                           kappa=())

    before = screen(old.problem)
    before._settings = settings
    s.design = BearingDesignResult(brief=s.brief, task=old.problem.task, screens=(before,), rejected_routes={})

    def revise(brief, *, feedback, **kwargs):
        assert feedback.evidence[0] is stage and feedback.affected_fields == ("D_mm",)
        if response == "blocked":
            return s.design.model_copy(update={"blockers": ("invalid proposal",)})
        if response == "decline":
            decline = FeedbackDecline(affected_fields=("D_mm",), reason="Keep the tested range")
            return s.design.model_copy(update={"feedback_decline": decline})
        screens = (screen(problem(diameter=107.29)),) if response == "targeted" else (before, screen(problem("c")))
        return s.design.model_copy(update={"screens": screens})

    workflow.designer = SimpleNamespace(design=revise)
    result = workflow.submit(start=True)
    if response == "blocked":
        assert s.routes["a"] is old and s.latest_revision["status"] == "BLOCKED"
        assert s.latest_revision["origin"]["diagnosis_id"] == old.diagnosis_id
        assert s.latest_revision["requested_fields"] == ("D_mm",)
        return
    entry = next(row for row in result["trace"] if row["event"] == "design_completed")
    assert entry["applied_fields"] == (["D_mm"] if response == "targeted" else [])
    if response == "targeted":
        assert s.routes["a"] is not old and s.routes["a"].optimizer_state is not old.optimizer_state
        search = [row for row in result["trace"] if row["event"] == "search_completed"][-1]
        assert search["route"] == entry["target_route"] and search["problem_ref"] == entry["problem_ref"]
        assert search["problem_ref"] != entry["previous_problem_ref"]
        assert entry["field_values"]["D_mm"]["before"]["lower"] == 110
        assert entry["field_values"]["D_mm"]["after"]["upper"] == 107.29
        assert search["revision_origin"] == entry["origin"]
        assert search["evaluated_sources"] == {"INITIAL": 1}
        assert not any(row.get("trigger") == "REVISED" for row in result["trace"])
        assert s.routes["a"].revision_pending is False
        workflow._search(s.routes["a"])
        assert s.trace[-1]["revision_origin"] is None
    else:
        assert s.routes["a"] is old and old.optimizer_state is not None
    if response == "decline":
        assert entry["decline"]["affected_fields"] == ["D_mm"]


def _ask_soft():
    return {"action": "CLARIFY_REQUIREMENT", "question": "新外径上限是多少毫米？",
            "soft_field": "D_mm", "proposed_limit_mm": 111}


def test_round_fifty_soft_bound_approval_records_requirement_without_regrading(case, monkeypatch):
    make, _, _ = case
    reply = "我同意外径上限111毫米"
    model = _Decider(_ask_soft())
    workflow = make(model, _Responses(_reply(reply, 111)))
    workflow.session.replanning_iterations = 49
    paused = workflow.submit(start=True)
    old = workflow.session.routes["a"]
    assert paused["replanning_iterations"] == 50 and paused["pending"]
    assert old.evaluations and paused["solutions"]

    def unexpected_evaluation(*args, **kwargs):
        pytest.fail("No candidate may be evaluated after the final clarification")

    monkeypatch.setattr("bearing_agent_system.mas_workflow.evaluate_candidate", unexpected_evaluation)
    monkeypatch.setattr("bearing_agent_system.engineering_evaluation._run_case", unexpected_evaluation)
    report = workflow.submit(reply)

    fact = workflow.session.brief.envelope["D_mm"]
    assert fact.requested.upper == 111 and fact.requested.source.message == reply
    assert fact.absolute.upper == 112
    assert report["terminal"] == "REPLANNING_LIMIT" and report["replanning_iterations"] == 50
    assert report["pending"] is None and len(model.contexts) == 1
    receipt = report["latest_clarification"]
    assert receipt["resolution"] == "ACCEPTED" and receipt["user_reply"] == reply
    assert receipt["requirement_changed"] and not receipt["engineering_change_applied"]
    assert any("新条件尚未获得计算证据" in notice for notice in report["notices"])
    assert report["tasks"] == {} and report["solutions"] == []
    assert workflow.session.previous_task_routes["a"] is old


@pytest.mark.parametrize("response", [
    {"reply": "还要想一想。"},
    {"external_resolution": "ANSWERED", "reply": "可以看看。"},
    "invalid JSON object",
])
def test_pending_soft_reply_never_runs_model_or_search_again(case, response):
    make, _, _ = case
    supervisor = _Decider(_ask_soft())
    requirement = _Responses(response)
    workflow = make(supervisor, requirement)
    workflow.submit(start=True)
    prior = workflow.session.routes["a"].stage
    report = workflow.submit("可以看看。", start=True)
    assert report["pending"] and report["replanning_iterations"] == 1
    assert len(supervisor.contexts) == len(requirement.requests) == 1
    assert workflow.session.routes["a"].stage is prior
    assert report["latest_clarification"]["resolution"] == "PENDING"
    assert report["latest_clarification"]["user_reply"] == "可以看看。"


@pytest.mark.parametrize("other_blocker", [False, True])
def test_withdrawal_releases_the_requested_bound_only(case, other_blocker):
    make, _, _ = case
    supervisor = _Decider(_ask_soft(), {"action": "FINISH"})
    decline = _reply("不要放宽") | ({"block_reason": "缺少径向载荷"} if other_blocker else {})
    workflow = make(supervisor, _Responses(_reply("113", 113), decline))
    workflow.submit(start=True)
    original = workflow.session.routes["a"].problem
    rejected = workflow.submit("113", start=True)
    assert not rejected["ready"] and rejected["pending"]
    result = workflow.submit("不要放宽")
    assert not result["pending"] and result["latest_clarification"]["resolution"] == "DECLINED"
    assert workflow.session.routes["a"].problem is original
    assert len(supervisor.contexts) == (1 if other_blocker else 2)
    if other_blocker:
        assert not result["ready"] and "缺少径向载荷" in workflow.requirement.status()
    else:
        assert result["terminal"] == "SUPERVISOR_FINISHED"


def test_general_reply_is_preserved_after_additional_stage_events(case):
    make, _, _ = case
    answer = "保留原约束，切到备选再搜索。"
    supervisor = _Decider({"action": "CLARIFY_REQUIREMENT", "question": "保留当前限制吗？"},
                          {"action": "ACTIVATE_ALTERNATIVE", "route_id": "b"},
                          *({"action": "RUN_OR_CONTINUE_SEARCH"} for _ in range(3)), {"action": "FINISH"})
    workflow = make(supervisor, _Responses({"external_resolution": "ANSWERED", "reply": "已按原约束继续。"}))
    before = workflow.submit(start=True)
    after = workflow.submit(answer)
    assert before["brief"] == after["brief"]
    assert supervisor.contexts[-1]["latest_clarification"]["user_reply"] == answer
    assert not any(item["event"] == "clarification_answer" for item in supervisor.contexts[-1]["recent"])
    assert after["active_route"] == "b" and after["terminal"] == "SUPERVISOR_FINISHED"


def test_solver_issues_reach_diagnosis_and_supervisor_without_performance_failures(case, monkeypatch):
    make, _, settings = case
    workflow = make(_Decider())
    route = workflow.session.routes["a"]

    def invalid(problem, candidate, case, specs, metrics, settings):
        return CaseEvaluation(case_id=case.case_id, state="INVALID", reason="HG1S_ARRAY_BOUNDS",
                              process_status="EXITED_NONZERO", process_exit_code=408, checks=(), metrics=metrics)

    monkeypatch.setattr("bearing_agent_system.engineering_evaluation._run_case", invalid)
    workflow._search(route)
    expected = {"HG1S_ARRAY_BOUNDS": len(route.problem.task.operating_cases)}
    context = workflow._context()["routes"]["a"]
    assert context["calculation_issues"] == context["stage"]["calculation_issues"] == expected
    assert context["stage"]["failed_checks"] == {}
    assert context["qualifications"] == {"CALCULATION_INVALID": 1}
    model = _Responses({
        "findings": [{"kind": "CALCULATION", "observation": "test",
                      "uncertainty": "unknown", "evidence_ids": ["case-2"]}],
        "suggestions": [{"intent": "NO_ACTION", "direction": "Keep current bounds",
                         "affected_fields": [], "evidence_ids": ["case-2"]}],
    })
    diagnosis = DiagnosisAgent(model).diagnose(route.problem, route.stage, settings=settings)
    assert diagnosis.status == "COMPLETE", diagnosis.analysis_error
    assert "HG1S_ARRAY_BOUNDS" in diagnosis.findings[0].observation
    payload = json.loads(model.requests[0][1]["content"])
    assert payload["route_calculation_issues"] == expected
    facts = payload["facts"]
    assert facts["stage-1"]["calculation_issues"] == expected
    assert facts["case-2"]["case"]["reason"] == "HG1S_ARRAY_BOUNDS"
    assert facts["case-2"]["case"]["process_exit_code"] == 408


def test_unfeasible_delivery_reports_measured_failure_separately_from_execution_error(case):
    make, _, settings = case
    workflow = make(_Decider())
    route = workflow.session.routes["a"]
    workflow._search(route)
    good = next(iter(route.evaluations.values()))
    spec = route.problem.task.performance_requirements.constraints[0]
    measured = good.cases[0].model_copy(update={"checks": (ConstraintCheck(
        constraint_id=spec.constraint_id, state="FAIL", scope=spec.scope, observed=spec.threshold + 15,
        reason="Recorded threshold failure",
    ),)})
    failed = good.model_copy(update={"cases": (measured, *good.cases[1:]), "qualification": "INFEASIBLE"})
    another = evaluate_candidate(route.problem, good.candidate.model_copy(update={"D_mm": 108}), settings)
    abnormal = another.cases[0].model_copy(update={"state": "INVALID", "process_exit_code": 408})
    error = another.model_copy(update={"cases": (abnormal,), "qualification": "CALCULATION_INVALID"})
    route.evaluations = {row.candidate_id: row for row in (failed, error)}
    output = workflow.report()
    assert output["solutions"] == []
    item = output["representative_violations"][0]["constraint_details"][0]
    assert (item["observed"], item["limit"], item["unit"], item["excess"]) == (
        spec.threshold + 15, spec.threshold, spec.unit, 15,
    )
    assert output["calculation_failures"][0]["cases"][0]["process_exit_code"] == 408


def test_shared_regrade_budget_takes_old_pareto_representatives_across_routes(case):
    make, _, settings = case
    workflow = make(_Decider())
    workflow.limits = StageLimits(max_proposals=8, max_evaluations=2)
    s = workflow.session
    template = None
    for route in s.routes.values():
        workflow._search(route)
        if template is None:
            template = next(iter(route.evaluations.values())).candidate
        route.evaluations.clear()
        for diameter in (110, 108):
            result = evaluate_candidate(route.problem, template.model_copy(update={"D_mm": diameter}), settings)
            assert result.objectives_complete
            route.evaluations[result.candidate_id] = result
    old = s.routes
    old_brief = s.brief
    s.brief = old_brief.model_copy(update={"revision": old_brief.revision + 1})
    workflow._change_brief(old_brief, None)
    raw = old["a"].problem.task.model_dump()
    raw["task_id"] = brief_identity(s.brief)
    task = DesignTaskBrief.model_validate(raw)
    problems = {
        key: build_route_problem(task, route.problem.route, omega_llm=route.problem.omega_llm,
                                 recommendation_source="test regrade", stage_control=CONTROL)
        for key, route in old.items()
    }
    workflow._install(problems, {}, "a")
    assert {key: [row.candidate.D_mm for row in run.evaluations.values()] for key, run in s.routes.items()} == {
        "a": [108], "b": [108],
    }
    regrade = next(item for item in s.trace if item["event"] == "regraded")
    assert (regrade["original_candidates"], regrade["evaluations"], regrade["not_regraded"]) == (4, 2, 2)
    assert regrade["cache_hits"] > 0 and regrade["solver_launches"] == 0


def test_search_reason_cannot_switch_route_or_change_problem(case):
    make, _, _ = case
    model = _Decider({"action": "RUN_OR_CONTINUE_SEARCH", "route_id": "b"},
                     {"action": "RUN_OR_CONTINUE_SEARCH"}, {"action": "FINISH"})
    workflow = make(model)
    old = workflow.session.routes["a"].problem
    report = workflow.submit(start=True)
    assert workflow.session.routes["a"].problem is old and workflow.session.routes["b"].optimizer_state is None
    assert report["active_route"] == "a"
    assert any(row["event"] == "blocked" and "Activate" in row["reason"] for row in report["trace"])


def _no_action(ref="case-1"):
    return {"findings": [], "suggestions": [{"intent": "NO_ACTION", "direction": "Keep the route",
                                             "affected_fields": [], "evidence_ids": [ref]}]}


def test_initial_proposal_block_keeps_requirements_and_waits_for_explicit_retry(case):
    make, _, _ = case
    supervisor = _Decider()
    workflow = make(supervisor)
    s = workflow.session
    s.routes, s.active_route = {}, None
    blocked = BearingDesignResult(brief=s.brief, rejected_routes={}, blockers=("invalid proposal",))
    workflow.designer = SimpleNamespace(design=lambda *args, **kwargs: blocked)
    for attempt in (1, 2):
        report = workflow.submit(start=True)
        assert report["ready"] and not report["terminal"] and not report["pending"]
        assert s.brief == blocked.brief and "invalid proposal" in report["notices"]
        assert sum(e["event"] == "design_blocked" for e in report["trace"]) == attempt
        assert supervisor.contexts == [] and report["replanning_iterations"] == 0


def test_initial_review_triggers_on_anomalous_screens_and_skips_healthy_screens(case):
    make, _, _ = case
    # Healthy feasible screens skip forced INITIAL review and go straight to supervisor.
    healthy_sup = _Decider({"action": "FINISH"}, {"action": "FINISH"})
    healthy_model = _Responses(_no_action())
    workflow = make(healthy_sup, diagnosis=DiagnosisAgent(healthy_model))
    s = workflow.session
    screens = []
    for run in s.routes.values():
        workflow._search(run)
        screens.append(RouteScreen(problem=run.problem, samples=SampleBatch(
            candidates=tuple(row.candidate for row in run.stage.candidates), proposals=1, rejected={}, space_used="TEST",
            notes=()), evidence=summarize_stage(run.stage.candidates, stage_id="coarse"), kappa=()))
    s.routes, s.active_route, s.trace = {}, None, []
    design = BearingDesignResult(brief=s.brief, task=screens[0].problem.task, screens=tuple(screens), rejected_routes={})
    workflow.designer = SimpleNamespace(design=lambda *args, **kwargs: design)
    result = workflow.submit(start=True)
    assert result["terminal"] == "SUPERVISOR_FINISHED"
    assert not any(item["event"] == "search_started" for item in result["trace"])
    assert [e["trigger"] for e in result["trace"] if e["event"] == "diagnosis_started"] == ["FINAL"]
    assert "route_comparison" in healthy_sup.contexts[0]

    # Anomalous screens (zero feasible) trigger INITIAL cross-route comparison before supervisor.
    bad_sup = _Decider({"action": "FINISH"}, {"action": "FINISH"})
    bad_model = _Responses(_no_action(), _no_action())
    bad_wf = make(bad_sup, diagnosis=DiagnosisAgent(bad_model))
    bad_screens = []
    for screen in screens:
        bad_rows = tuple(r.model_copy(update={"qualification": "INFEASIBLE"}) for r in screen.evidence.candidates)
        bad_screens.append(screen.model_copy(update={"evidence": summarize_stage(bad_rows, stage_id="coarse")}))
    bad_wf.session.routes, bad_wf.session.active_route, bad_wf.session.trace = {}, None, []
    bad_design = BearingDesignResult(brief=bad_wf.session.brief, task=bad_screens[0].problem.task,
                                     screens=tuple(bad_screens), rejected_routes={})
    bad_wf.designer = SimpleNamespace(design=lambda *args, **kwargs: bad_design)
    bad_result = bad_wf.submit(start=True)
    assert bad_result["terminal"] == "SUPERVISOR_FINISHED"
    first = json.loads(bad_model.requests[0][-1]["content"])
    assert set(first["screening_comparison"]) == {"a", "b"}
    assert [e["trigger"] for e in bad_result["trace"] if e["event"] == "diagnosis_started"] == ["INITIAL"]


def test_supervisor_validates_activate_route_strips_derived_keys_and_clears_unchanged_pending(case):
    make, _, settings = case
    ctx = {"active_route": "a", "routes": {"a": {}, "b": {}}}
    for bad in ({"action": "ACTIVATE_ALTERNATIVE", "reason": "switch"},
                {"action": "ACTIVATE_ALTERNATIVE", "route_id": "a", "reason": "same"}):
        with pytest.raises(ValueError, match="ACTIVATE_ALTERNATIVE requires route_id"):
            SupervisorAgent(_Responses(bad)).decide(ctx)
    ok = SupervisorAgent(_Responses({"action": "ACTIVATE_ALTERNATIVE", "route_id": "b", "reason": "switch"})).decide(ctx)
    assert ok.route_id == "b"

    workflow = make(_Decider({"action": "FINISH"}))
    s = workflow.session
    route = s.routes["a"]
    workflow._search(route)
    route.revision_pending = True
    route.diagnosis_id = 1
    s.trace.append({"event": "decision", "iteration": 1, "action": "RUN_OR_CONTINUE_SEARCH",
                    "reason": "keep", "retained_diagnoses": {"a": 1}})
    context = workflow._context()
    assert "retained_diagnoses" not in context["recent"][-1]
    assert set(context["route_comparison"]) == {"a", "b"}

    # An UNCHANGED revision originating from a diagnosis must clear revision_pending.
    screen = RouteScreen(problem=route.problem, samples=SampleBatch(
        candidates=(), proposals=0, rejected={}, space_used="TEST", notes=(),
    ), evidence=summarize_stage((), stage_id="test"), kappa=())
    screen._settings = settings
    s.design = BearingDesignResult(brief=s.brief, task=route.problem.task, screens=(screen,), rejected_routes={})
    workflow.designer = SimpleNamespace(design=lambda *args, **kwargs: s.design)
    from bearing_agent_system.bearing_design_agent import DesignFeedback
    fb = DesignFeedback(route_id="a", note="try", evidence=(route.stage,), affected_fields=("D_mm",))
    workflow._build(feedback=fb, origin={"diagnosis_id": 1, "suggestion_index": 0})
    assert s.latest_revision["status"] == "UNCHANGED"
    assert s.routes["a"].revision_pending is False


def test_periodic_diagnosis_prefers_updated_best_and_skips_unchanged_delivery(case, monkeypatch):
    make, _, _ = case
    model = _Responses(_no_action("case-2"))
    workflow = make(_Decider(), diagnosis=DiagnosisAgent(model))
    route = workflow.session.routes["a"]
    run_stage = workflow.optimizer.run_stage

    def stage_with_fixed_history(problem, state, limits):
        stage, state = run_stage(problem, state, limits)
        # No new candidates after stage two, including both review boundaries.
        if stage.cumulative.stages > 2:
            stage = stage.model_copy(update={"candidates": (), "evaluations": 0})
        return stage, state

    monkeypatch.setattr(workflow.optimizer, "run_stage", stage_with_fixed_history)
    for index in range(6):
        workflow._search(route)
        assert len(model.requests) == int(index >= 2)
    assert not workflow._review_delivery()
    assert len(model.requests) == 1
    entry = next(e for e in workflow.session.trace if e["event"] == "diagnosis_completed")
    assert entry["trigger"] == "PERIODIC" and entry["status"] == "COMPLETE"
    payload = json.loads(model.requests[0][-1]["content"])
    assert payload["target_ids"] == [workflow.report()["solutions"][0]["candidate_id"]]
    assert payload["facts"]["case-2"]["candidate_id"] == payload["target_ids"][0]


def test_final_review_can_reopen_search_without_repeating_the_same_review(case):
    make, _, _ = case
    supervisor = _Decider({"action": "FINISH"}, {"action": "RUN_OR_CONTINUE_SEARCH"},
                          {"action": "FINISH"}, {"action": "FINISH"})
    model = _Responses(_no_action("case-2"), _no_action("case-2"))
    workflow = make(supervisor, diagnosis=DiagnosisAgent(model))
    result = workflow.submit(start=True)
    assert [item["action"] for item in result["trace"] if item["event"] == "decision"] == [
        "RUN_OR_CONTINUE_SEARCH", "FINISH",
    ]
    assert result["replanning_iterations"] == 1
    assert supervisor.contexts[1]["recent"][-1]["trigger"] == "FINAL"
    first, second = [json.loads(request[-1]["content"]) for request in model.requests]
    assert first["target_ids"] == second["previous_ids"]
    assert second["target_ids"] != first["target_ids"]
    assert {first["target_ids"][0], second["target_ids"][0]} <= {
        item.get("candidate_id") for item in second["facts"].values()
    }


def test_failed_review_does_not_pass_delivery_or_loop(case):
    make, _, _ = case
    supervisor = _Decider({"action": "DIAGNOSE"}, {"action": "FINISH"}, {"action": "FINISH"})
    model = _Responses({}, {})
    workflow = make(supervisor, diagnosis=DiagnosisAgent(model))
    output = workflow.submit(start=True)
    assert output["terminal"] == "SUPERVISOR_FINISHED" and "诊断未完成" in output["finish_reason"]
    assert [r["trigger"] for r in output["trace"] if r["event"] == "diagnosis_started"] == ["REQUESTED", "FINAL"]
    assert len(model.requests) == 2
    assert json.loads(model.requests[-1][-1]["content"])["probe_budget"] == 0
    assert supervisor.contexts[-1]["routes"]["a"]["diagnosis"]["status"] == "ANALYSIS_FAILED"


def test_clearance_summary_keeps_cases_and_unavailable_readings_separate():
    from bearing_agent_system.diagnosis_agent import clearance_summary

    def measured(name, value, status="VALID"):
        metric = SimpleNamespace(status=status, value=value)
        return SimpleNamespace(case_id=name, metrics={"working_clearance_m": metric}, state="EVALUATED")

    rows = [SimpleNamespace(cases=[measured("hot", -0.00005), measured("cold", 0.00001)]),
            SimpleNamespace(cases=[measured("hot", None), measured("cold", -0.00001, "UNVERIFIED")])]
    assert clearance_summary(rows) == {
        "hot": {"min_um": -50, "max_um": -50, "valid_count": 1, "negative_count": 1},
        "cold": {"min_um": 10, "max_um": 10, "valid_count": 1, "negative_count": 0},
    }


def test_observer_failure_cannot_abort_numerical_work():
    from bearing_agent_system.mas_workflow import emit_progress

    def failed(event):
        raise RuntimeError('display only')
    with pytest.warns(RuntimeWarning, match='observer unavailable'):
        emit_progress(failed, 'stage', stage='design')
