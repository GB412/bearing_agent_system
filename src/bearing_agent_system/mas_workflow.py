"""In-process V2 design loop. All physical work remains in the existing agents and engine."""

from dataclasses import dataclass, field
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph
from openai import OpenAIError

from .bearing_design_agent import BearingDesignResult, DesignFeedback, RouteScreen
from .bearing_design_task import brief_identity
from .design_space import (
    RouteOptimizationProblem,
    SampleBatch,
    StageControl,
    approve_soft_bound,
    build_route_problem,
    checked_geometry,
)
from .design_task import Authority, DesignTaskBrief, Interval
from .diagnosis_agent import DiagnosisReport
from .engineering_evaluation import (
    CandidateVerificationResult,
    PhysicalRunSettings,
    evaluate_candidate,
    pareto_fronts,
    summarize_stage,
    verify_candidate_evidence,
)
from .mas_supervisor import SupervisorDecision
from .optimization_engine import OptimizationStage, StageLimits
from .progress import emit_progress
from .requirement_models import EditRef, RequirementBrief, RequirementQuestion

MAX_REPLANNING_ITERATIONS = 50


@dataclass
class RouteRun:
    problem: RouteOptimizationProblem
    settings: PhysicalRunSettings
    optimizer_state: Any = None
    evaluations: dict[str, CandidateVerificationResult] = field(default_factory=dict)
    stage: OptimizationStage | None = None
    diagnosis: DiagnosisReport | None = None


@dataclass
class _Session:
    brief: RequirementBrief
    settings: PhysicalRunSettings
    design: BearingDesignResult | None = None
    routes: dict[str, RouteRun] = field(default_factory=dict)
    previous_task_routes: dict[str, RouteRun] = field(default_factory=dict)
    active_route: str | None = None
    pending: RequirementQuestion | None = None
    ready: bool = False
    initialized: bool = False
    decision: SupervisorDecision | None = None
    replanning_iterations: int = 0
    terminal: str | None = None
    trace: list[dict] = field(default_factory=list)
    notices: list[str] = field(default_factory=list)


class _GraphState(TypedDict):
    session: _Session


def _same_problem(old, new):
    return (old.task == new.task and old.route.route_id == new.route.route_id
            and old.route.discrete_config == new.route.discrete_config and old.route.route_status == new.route.route_status
            and old.omega_hard == new.omega_hard and old.omega_init == new.omega_init)


def _physical_cases(task):
    return tuple(case.model_dump(exclude={"basis", "field_basis", "duty_weight"}) for case in task.operating_cases)


def _same_physical_problem(old, new):
    return (old.route.route_id == new.route.route_id and old.route.discrete_config == new.route.discrete_config
            and _physical_cases(old.task) == _physical_cases(new.task))


def _can_regrade(old, new):
    if not _same_physical_problem(old, new):
        return False
    a, b = old.task, new.task
    if a.internal_specs != b.internal_specs or a.route_choices != b.route_choices:
        return False
    return all(a.envelope_specs[name] == spec or (
        a.envelope_specs[name].authority == spec.authority == Authority.USER_SOFT_BOUND
        and a.envelope_specs[name].absolute_bounds == spec.absolute_bounds
        and a.envelope_specs[name].discrete_values == spec.discrete_values
    ) for name, spec in b.envelope_specs.items())


def _eligible(row, problem, settings):
    try:
        verify_candidate_evidence(row, problem, settings)
        checked_geometry(row.candidate, problem.omega_hard)
    except ValueError:
        return False
    return True


def _remember(route, rows):
    def coverage(result):
        return (sum(case.state == "EVALUATED" for case in result.cases),
                result.objectives_complete,
                sum(check.state != "UNVERIFIED" for case in result.cases for check in case.checks),
                sum(case.state != "SKIPPED" for case in result.cases))

    for row in rows:
        if not _eligible(row, route.problem, route.settings):
            continue
        previous = route.evaluations.get(row.candidate_id)

        if previous is None or coverage(row) > coverage(previous):
            route.evaluations[row.candidate_id] = row


def _changed_fields(old, new):
    fields = {name for name in old.omega_init.bounds
              if (old.omega_init.bounds[name], old.omega_init.discrete_values.get(name))
              != (new.omega_init.bounds[name], new.omega_init.discrete_values.get(name))}
    fields.update(name for name, value in old.route.discrete_config.model_dump().items()
                  if getattr(new.route.discrete_config, name) != value)
    return fields


class MASWorkflow:
    def __init__(self, requirement, designer, optimizer, diagnosis, supervisor, *,
                 settings: PhysicalRunSettings, stage_control: StageControl, limits: StageLimits,
                 max_probes: int = 0, on_progress=None):
        if not 0 <= max_probes <= 2:
            raise ValueError("max_probes must be between zero and two")
        self.requirement, self.designer, self.optimizer = requirement, designer, optimizer
        self.diagnosis, self.supervisor = diagnosis, supervisor
        self.control, self.limits, self.max_probes, self.on_progress = stage_control, limits, max_probes, on_progress
        self.session = _Session(requirement.brief, settings)
        graph = StateGraph(_GraphState)
        graph.add_node("initialize", self._initialize)
        graph.add_node("decide", self._decide)
        graph.add_conditional_edges(START, lambda _: "decide" if self.session.initialized else "initialize",
                                    {"decide": "decide", "initialize": "initialize"})
        graph.add_edge("initialize", "decide")
        nodes = {
            "BUILD_OR_REVISE_ROUTE": self._design_action, "RUN_OR_CONTINUE_SEARCH": self._search_action,
            "DIAGNOSE": self._diagnose_action, "ACTIVATE_ALTERNATIVE": self._activate,
            "CLARIFY_REQUIREMENT": self._clarify, "FINISH": self._finish,
        }
        for name, handler in nodes.items():
            graph.add_node(name, self._node(handler))
            graph.add_conditional_edges(name, lambda _: "end" if (self.session.pending or self.session.terminal)
                                        else "decide", {"end": END, "decide": "decide"})
        graph.add_conditional_edges("decide", self._next, {**{name: name for name in nodes}, "decide": "decide",
                                                        "end": END})
        self.graph = graph.compile()

    def _event(self, event, **item):
        entry = {"iteration": self.session.replanning_iterations, **item}
        self.session.trace.append({"event": event, **entry})
        emit_progress(self.on_progress, event, **entry)

    def submit(self, message: str | None = None, *, start: bool = False):
        s = self.session
        if s.terminal:
            raise ValueError("This design task is finished")
        if message is not None:
            before, pending = s.brief, s.pending
            turn = self.requirement.respond(message, clarification_hint=pending.text if pending else None)
            s.brief, s.ready, s.pending = turn.brief, turn.ready_for_design, None
            s.notices = [turn.reply, *turn.questions]
            self._event(event="requirement", changed=turn.changed, rejected=[item.model_dump() for item in turn.rejected],
                        usage=turn.usage, ready=s.ready)
            if before != s.brief:
                self._change_brief(before, pending)
            if pending and not s.ready:
                s.pending = pending
                self.requirement.record_external_question(pending)
            if pending and s.ready:
                start = True
        if start and s.ready and not s.pending:
            self.graph.invoke({"session": s}, config={"recursion_limit": 120})
        return self.report()

    def _change_brief(self, before, pending):
        s = self.session
        original_routes, old_design, active = s.routes, s.design, s.active_route
        if original_routes:
            s.previous_task_routes = original_routes
            self._event(event="task_superseded", routes={key: {"task_id": route.problem.task.task_id,
                                                              "evaluated": len(route.evaluations)}
                                                        for key, route in original_routes.items()})
        s.routes, s.active_route, s.design = {}, None, None
        if not pending or pending.permission_range is None or not s.ready or not original_routes:
            return
        name = pending.target.field
        old, new = before.envelope.get(name), s.brief.envelope.get(name)
        unchanged = before.model_dump(exclude={"revision", "envelope"}) == s.brief.model_dump(
            exclude={"revision", "envelope"},
        )
        other = {key: value for key, value in s.brief.envelope.items() if key != name}
        if not new or not old or not new.requested or new.absolute != old.absolute:
            s.ready = False
            s.notices.append("原绝对边界或授权字段无法核验，暂停求解。")
            return
        try:
            task = next(iter(original_routes.values())).problem.task
            lower, upper = new.requested.bounds()
            previous = task.envelope_specs[name]
            interval = Interval(lower=previous.lower if lower is None else lower,
                                upper=previous.upper if upper is None else upper)
            approved = approve_soft_bound(task, name, interval, approval_source=new.requested.source.message)
            if unchanged and other == {key: value for key, value in before.envelope.items() if key != name}:
                approved = DesignTaskBrief.model_validate(approved.model_dump() | {"task_id": brief_identity(s.brief)})
                problems = {
                    key: build_route_problem(approved, run.problem.route, omega_llm=run.problem.omega_llm,
                                             recommendation_source=run.problem.recommendation_source,
                                             stage_control=self.control)
                    for key, run in original_routes.items()
                }
                self._install(problems, {}, active)
                screens = []
                for run in s.routes.values():
                    candidates = tuple(row.candidate for row in run.evaluations.values())
                    screen = RouteScreen(problem=run.problem,
                                         samples=SampleBatch(candidates=candidates, proposals=0, rejected={},
                                                             space_used="REAPPRAISAL", notes=()),
                                         evidence=summarize_stage(tuple(run.evaluations.values()), stage_id="regrade"),
                                         kappa=())
                    screen._settings = s.settings
                    screens.append(screen)
                s.design = BearingDesignResult(brief=s.brief, task=approved, screens=tuple(screens), rejected_routes={},
                                               preference_treatments=old_design.preference_treatments
                                               if old_design else ())
        except (ValueError, OSError) as exc:
            s.ready = False
            s.notices.append(f"新条件未通过校验，暂停求解。{exc}")

    def _install(self, problems, coarse, lead):
        s = self.session
        for problem in problems.values():
            problem.check_consistency()
            if problem.task.task_id != brief_identity(s.brief):
                raise ValueError("The route problem does not belong to the active requirement")
        routes, regraded = {}, []
        remaining = self.limits.max_evaluations
        for key, problem in problems.items():
            old = s.routes.get(key) or s.previous_task_routes.get(key)
            if old and old.settings == s.settings and _same_problem(old.problem, problem):
                routes[key] = old
                _remember(old, coarse.get(key, ()))
                self._event(event="route_retained", route=key)
                continue
            route = RouteRun(problem, s.settings)
            _remember(route, coarse.get(key, ()))
            if old and old.settings == s.settings:
                if _same_physical_problem(old.problem, problem) and old.problem.task == problem.task:
                    _remember(route, old.evaluations.values())
                elif _can_regrade(old.problem, problem):
                    geometries = {row.candidate.model_dump_json() for row in route.evaluations.values()}
                    for row in old.evaluations.values():
                        if remaining == 0:
                            break
                        if row.candidate.model_dump_json() in geometries:
                            continue
                        try:
                            checked_geometry(row.candidate, problem.omega_hard)
                        except ValueError:
                            continue
                        result = evaluate_candidate(problem, row.candidate, s.settings)
                        remaining -= 1
                        regraded.append(result)
                        _remember(route, (result,))
            routes[key] = route
            self._event(event="route_prepared", route=key, reusable=len(route.evaluations))
        if regraded:
            summary = summarize_stage(tuple(regraded), stage_id="regrade")
            self._event(event="regraded", evaluations=len(regraded), solver_launches=summary.solver_launches,
                        cache_hits=summary.cache_hits)
        s.routes, s.previous_task_routes = routes, {}
        s.active_route = lead if lead in routes else next(iter(routes), None)

    def _initialize(self, state):
        s = state["session"]
        s.initialized = True
        try:
            if not s.routes:
                self._build()
            if s.active_route:
                self._search(s.routes[s.active_route])
        except (ValueError, OSError, OpenAIError) as exc:
            self._event(event="blocked", action="initialize", reason=str(exc) if not isinstance(exc, OpenAIError)
                        else type(exc).__name__)
        return state

    def _next(self, _):
        s = self.session
        return "end" if s.terminal or s.pending else s.decision.action if s.decision else "decide"

    def _decide(self, state):
        s = state["session"]
        s.decision = None
        if not s.ready or s.replanning_iterations >= MAX_REPLANNING_ITERATIONS:
            s.terminal = "REPLANNING_LIMIT" if s.ready else "REQUIREMENT_BLOCKED"
            self._event(event="finished", reason=s.terminal)
            return state
        try:
            s.decision = self.supervisor.decide(self._context())
        except (ValueError, OSError, OpenAIError) as exc:
            s.replanning_iterations += 1
            self._event(event="invalid_decision", reason=type(exc).__name__)
            return state
        if s.decision.action != "FINISH":
            s.replanning_iterations += 1
        self._event(event="decision", **s.decision.model_dump(mode="json", exclude_none=True))
        return state

    def _node(self, handler):
        def run(state):
            try:
                handler(state["session"].decision)
            except (ValueError, OSError, OpenAIError, IndexError) as exc:
                self._event(event="blocked", action=state["session"].decision.action,
                            reason=str(exc) if not isinstance(exc, OpenAIError) else type(exc).__name__)
            return state
        return run

    def _route(self, decision):
        s = self.session
        route = s.routes.get(decision.route_id or s.active_route)
        if not route or route.problem.route.route_status != "ACTIVE":
            raise ValueError("The requested route is unavailable")
        if not s.ready or route.problem.task.task_id != brief_identity(s.brief):
            raise ValueError("Active requirements have no validated matching problem")
        return route

    def _build(self, feedback=None):
        s = self.session
        self._event(event="design_started")
        result = self.designer.design(s.brief, settings=s.settings, stage_control=self.control,
                                      previous=s.design, feedback=feedback)
        prior = {id(row.evidence) for row in s.design.screens} if s.design else set()
        calc = tuple(screen.evidence for screen in result.screens if id(screen.evidence) not in prior)
        counts = {"evaluations": sum(len(row.candidates) for row in calc),
                  "solver_launches": sum(row.solver_launches for row in calc),
                  "cache_hits": sum(row.cache_hits for row in calc)}
        if not result.screens or not result.task or result.blockers:
            self._event(event="design_blocked", reasons=result.blockers, rejected=result.rejected_routes, **counts)
            return
        problems = {screen.problem.route.route_id: screen.problem for screen in result.screens}
        coarse = {screen.problem.route.route_id: screen.evidence.candidates for screen in result.screens}
        for problem in problems.values():
            if problem.task != result.task:
                raise ValueError("The screen task differs from the compiled authoritative task")
        old = s.routes.get(feedback.route_id) if feedback else None
        lead = s.active_route if s.active_route in problems else (
            result.recommendation.lead_route_id if result.recommendation else None
        )
        self._install(problems, coarse, lead)
        s.design = result
        new = s.routes.get(feedback.route_id) if feedback else None
        applied = sorted(_changed_fields(old.problem, new.problem) & set(feedback.affected_fields)) if old and new else []
        self._event(event="design_completed", routes=tuple(problems), rejected=result.rejected_routes,
                    requested_fields=feedback.affected_fields if feedback else (), applied_fields=applied,
                    decline=result.feedback_decline.model_dump(mode="json") if result.feedback_decline else None,
                    **counts)

    def _design_action(self, decision):
        feedback = None
        if decision.suggestion_index is not None:
            report = self._route(decision).diagnosis
            if report is None:
                raise ValueError("No current diagnostic report to cite")
            feedback = report.to_design_feedback(decision.suggestion_index)
        elif self.session.routes and self.session.design is not None:
            route = self._route(decision)
            evidence = (route.stage,) if route.stage is not None else tuple(route.evaluations.values())[:6]
            feedback = DesignFeedback(route_id=route.problem.route.route_id, note=decision.reason, evidence=evidence)
        self._build(feedback)

    def _search(self, route):
        s = self.session
        key = route.problem.route.route_id
        if not s.ready or route.problem.task.task_id != brief_identity(s.brief):
            raise ValueError("No validated optimization problem for the current requirements")
        if route.settings != s.settings or getattr(self.optimizer, "settings", s.settings) != s.settings:
            raise ValueError("Search requires an engine configured with the current physical settings")
        self._event(event="search_started", route=key)
        if route.optimizer_state is None:
            route.optimizer_state = self.optimizer.start(route.problem, self.control.seed,
                                                          coarse_results=tuple(route.evaluations.values()))
        stage, route.optimizer_state = self.optimizer.run_stage(route.problem, route.optimizer_state, self.limits)
        route.stage = stage
        _remember(route, stage.candidates)
        self._event(event="search_completed", route=key, stage_id=stage.stage_id, proposals=stage.proposals,
                    evaluations=stage.evaluations, solver_launches=stage.solver_launches,
                    cache_hits=stage.cache_hits, improved=stage.improved, rejected=stage.rejected)

    def _search_action(self, decision):
        route = self._route(decision)
        self.session.active_route = route.problem.route.route_id
        self._search(route)

    def _diagnose_action(self, decision):
        route = self._route(decision)
        evidence = route.stage if route.stage is not None else tuple(route.evaluations.values())
        self._event(event="diagnosis_started", route=route.problem.route.route_id)
        report = self.diagnosis.diagnose(route.problem, evidence, settings=route.settings, max_probes=self.max_probes)
        route.diagnosis = report
        _remember(route, (item.candidate for item in report.probes if item.candidate is not None))
        self._event(event="diagnosis_completed", route=route.problem.route.route_id, status=report.status,
                    evaluations=report.probe_evaluations, solver_launches=report.solver_launches,
                    cache_hits=report.cache_hits)

    def _activate(self, decision):
        if not decision.route_id or decision.route_id == self.session.active_route:
            raise ValueError("Select a different legal route")
        route = self._route(decision)
        self.session.active_route = decision.route_id
        self._event(event="route_activated", route=decision.route_id, resumed=route.optimizer_state is not None)

    def _clarify(self, decision):
        s = self.session
        if not decision.question:
            raise ValueError("A clarification question is required")
        question = RequirementQuestion(text=decision.question)
        if decision.soft_field is not None or decision.proposed_limit_mm is not None:
            name, proposed = decision.soft_field, decision.proposed_limit_mm
            if not name or proposed is None:
                raise ValueError("A soft-bound proposal needs a field and endpoint")
            problem = self._route(decision).problem
            spec = problem.task.envelope_specs[name]
            if spec.authority != Authority.USER_SOFT_BOUND or spec.absolute_bounds is None:
                raise ValueError("This field has no documented soft and absolute boundary")
            interval = Interval(lower=min(spec.lower, proposed), upper=max(spec.upper, proposed))
            if interval == Interval(lower=spec.lower, upper=spec.upper):
                raise ValueError("The requested endpoint does not expand the active soft boundary")
            approve_soft_bound(problem.task, name, interval, approval_source="Proposed clarification only")
            question = RequirementQuestion(
                text=f"{decision.question}\n{name} 当前 {spec.lower:g}–{spec.upper:g} mm，"
                     f"绝对边界 {spec.absolute_bounds.lower:g}–{spec.absolute_bounds.upper:g} mm。"
                     f"拟调整为 {interval.lower:g}–{interval.upper:g} mm。请明确回复允许的新端点数值，或保留现值。",
                target=EditRef(field=name), unit="mm", permission_range=spec.absolute_bounds,
            )
        self.requirement.record_external_question(question)
        s.pending = question
        self._event(event="waiting", question=question.text)

    def _finish(self, decision):
        self.session.terminal = "SUPERVISOR_FINISHED"
        self._event(event="finished", reason=decision.reason)

    def _context(self):
        s = self.session
        context = {}
        for key, route in s.routes.items():
            stage = route.stage
            front = pareto_fronts(tuple(route.evaluations.values()))
            representatives = [route.evaluations[cid] for ids in front.values() for cid in ids][:4]
            context[key] = {
                "configuration": route.problem.route.discrete_config.model_dump(mode="json"),
                "pareto": front, "evaluated": len(route.evaluations),
                "representatives": [row.model_dump(mode="json", exclude={"cases"}) for row in representatives],
                "stage": stage.model_dump(mode="json", exclude={"candidates", "failure_examples"}) if stage else None,
                "failure_examples": [{"qualification": row.qualification, "checks": row.check_states}
                                     for row in stage.failure_examples] if stage else [],
                "diagnosis": route.diagnosis.model_dump(mode="json", exclude={"facts", "probes"}) if route.diagnosis
                else None,
            }
        return {"brief": s.brief.model_dump(mode="json"), "active_route": s.active_route, "routes": context,
                "task": next(iter(s.routes.values())).problem.task.model_dump(mode="json") if s.routes else None,
                "remaining": MAX_REPLANNING_ITERATIONS - s.replanning_iterations, "recent": s.trace[-5:]}

    def report(self):
        s = self.session
        rows = {row.candidate_id: row for run in s.routes.values() for row in run.evaluations.values()
                if run.problem.task.task_id == brief_identity(s.brief)}
        front = pareto_fronts(tuple(rows.values()))
        tasks = {key: run.problem.task.model_dump(mode="json") for key, run in s.routes.items()}
        return {"brief": s.brief.model_dump(mode="json"), "ready": s.ready, "active_route": s.active_route,
                "pending": s.pending.text if s.pending else None, "terminal": s.terminal,
                "replanning_iterations": s.replanning_iterations, "notices": s.notices, "tasks": tasks,
                "routes": self._context()["routes"], "pareto": front,
                "solutions": [rows[cid].model_dump(mode="json") for ids in front.values() for cid in ids],
                "diagnoses": {key: run.diagnosis.model_dump(mode="json") for key, run in s.routes.items()
                              if run.diagnosis is not None},
                "qualifications": summarize_stage(tuple(rows.values()), stage_id="delivery").qualifications,
                "trace": s.trace,
                "limitations": ["研究模型内数值结果。整体稳态温度、真实服役适用性和未知收敛按实际证据记录。"]}
