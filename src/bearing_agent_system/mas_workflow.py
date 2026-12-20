"""In-process V2 design loop. All physical work remains in the existing agents and engine."""

import warnings
from collections import Counter
from dataclasses import dataclass, field
from hashlib import sha256
from itertools import islice, zip_longest
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph
from openai import OpenAIError
from pydantic import ValidationError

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
    calculation_issues,
    constraint_summary,
    evaluate_candidate,
    pareto_fronts,
    pareto_representatives,
    summarize_stage,
    verify_candidate_evidence,
)
from .mas_supervisor import SupervisorDecision
from .optimization_engine import OptimizationStage, StageLimits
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
    diagnosis_id: int | None = None
    revision_origin: dict | None = None
    search_imports: set[str] = field(default_factory=set)
    search_evaluated: set[str] = field(default_factory=set)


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
    requirement_blockers: tuple[str, ...] = ()
    latest_clarification: dict | None = None
    latest_revision: dict | None = None
    latest_user_message: str | None = None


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


def _remember(route, rows, *, optimizer=None):
    changed = []
    for row in rows:
        if not _eligible(row, route.problem, route.settings):
            continue
        previous = route.evaluations.get(row.candidate_id)
        if previous is None or row.evidence_coverage > previous.evidence_coverage:
            route.evaluations[row.candidate_id] = row
            changed.append(row)
    if optimizer is not None and route.optimizer_state is not None and changed:
        route.search_imports.update(optimizer.import_results(route.problem, route.optimizer_state, tuple(changed)))


def _changed_fields(old, new):
    fields = {name for name in old.omega_init.bounds
              if (old.omega_init.bounds[name], old.omega_init.discrete_values.get(name))
              != (new.omega_init.bounds[name], new.omega_init.discrete_values.get(name))}
    fields.update(name for name, value in old.route.discrete_config.model_dump().items()
                  if getattr(new.route.discrete_config, name) != value)
    return fields


def _setting(problem, name):
    space = problem.omega_init
    if name in space.bounds:
        return {**space.bounds[name].model_dump(), "options": space.discrete_values.get(name)}
    return getattr(problem.route.discrete_config, name)


def _problem_ref(problem):
    return sha256(problem.model_dump_json().encode()).hexdigest()


def _front_order(route):
    rows = route.evaluations
    front = pareto_fronts(tuple(rows.values()))
    yield from ((0, rows[key]) for ids in front.values() for key in ids)
    yield from ((1, row) for row in rows.values() if row.qualification in front)
    if route.stage:
        yield from ((2, rows[row.candidate_id]) for row in route.stage.failure_examples if row.candidate_id in rows)
    yield from ((2, row) for row in rows.values())


def _case_checks(row, task):
    specs = {spec.constraint_id: spec for spec in task.performance_requirements.constraints}
    result = []
    for case in row.cases:
        for check in case.checks:
            spec = specs[check.constraint_id]
            excess = None
            if check.state == "FAIL" and check.observed is not None:
                excess = (check.observed - spec.threshold if spec.operator == "<="
                          else spec.threshold - check.observed)
            result.append({"case": case.case_id, "constraint": spec.constraint_id, "metric": spec.metric,
                           "observed": check.observed, "limit": spec.threshold, "operator": spec.operator,
                           "unit": spec.unit, "state": check.state, "scope": check.scope,
                           "excess": excess, "reason": check.reason})
    return result


def emit_progress(callback, event: str, **data):
    """A failed observer must not change numerical execution or trigger a retry."""
    if callback is not None:
        try:
            callback({'event': event, **data})
        except Exception as exc:
            warnings.warn(f'Progress observer unavailable: {type(exc).__name__}',
                          RuntimeWarning, stacklevel=2)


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
            s.latest_user_message = message
            emit_progress(self.on_progress, "requirement_started", iteration=s.replanning_iterations)
            turn = self.requirement.respond(message, clarification_hint=pending.text if pending else None,
                                            external_question=pending)
            s.brief, s.ready = turn.brief, turn.ready_for_design
            s.requirement_blockers = turn.blockers
            s.notices = [turn.reply, *turn.questions]
            self._event(event="requirement", changed=turn.changed, rejected=[item.model_dump() for item in turn.rejected],
                        usage=turn.usage, ready=s.ready, blockers=turn.blockers)
            resolution = turn.external_resolution if pending else None
            if before != s.brief:
                self._change_brief(before, pending if resolution == "ACCEPTED" else None)
            if pending and resolution in ("ACCEPTED", "DECLINED", "ANSWERED"):
                s.pending = None
                start = s.ready
            elif pending:
                self.requirement.record_external_question(pending)
            if pending:
                record = {"question": pending.text, "user_reply": message,
                          "resolution": resolution or "PENDING", "requirement_result": turn.reply,
                          "requirement_ready": turn.ready_for_design, "changed_fields": turn.changed,
                          "requirement_changed": before != s.brief,
                          "brief_revision": s.brief.revision,
                          "engineering_change_applied": before != s.brief and s.ready and s.pending is None
                          and bool(s.routes),
                          "rejected": [item.model_dump() for item in turn.rejected],
                          "blockers": [*turn.blockers, *s.notices[1 + len(turn.questions):]],
                          "error": turn.error_type}
                if s.pending is not None:
                    record["blockers"].append("等待可核验的澄清答复")
                s.latest_clarification = record
                self._event(event="clarification_answer", **record)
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
            if s.replanning_iterations >= MAX_REPLANNING_ITERATIONS:
                s.notices.append("已达到外层重规划上限。用户授权已记录，新条件尚未获得计算证据。")
                return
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
        routes, regraded, waiting = {}, [], {}
        original_count = 0
        for key, problem in problems.items():
            old = s.routes.get(key) or s.previous_task_routes.get(key)
            if old and old.settings == s.settings and _same_problem(old.problem, problem):
                routes[key] = old
                _remember(old, coarse.get(key, ()), optimizer=self.optimizer)
                self._event(event="route_retained", route=key)
                continue
            route = RouteRun(problem, s.settings)
            _remember(route, coarse.get(key, ()))
            if old and old.settings == s.settings:
                if _same_physical_problem(old.problem, problem) and old.problem.task == problem.task:
                    _remember(route, old.evaluations.values())
                elif _can_regrade(old.problem, problem):
                    original_count += len(old.evaluations)
                    geometries = {row.candidate.model_dump_json() for row in route.evaluations.values()}
                    candidates = []
                    for rank, row in _front_order(old):
                        geometry = row.candidate.model_dump_json()
                        if geometry in geometries or not _eligible(row, old.problem, old.settings):
                            continue
                        try:
                            checked_geometry(row.candidate, problem.omega_hard)
                        except ValueError:
                            continue
                        candidates.append((rank, route, row.candidate))
                        geometries.add(geometry)
                    waiting[key] = candidates
            routes[key] = route
        queues = [waiting[key] for key in sorted(waiting, key=lambda key: (key != lead, key))]
        ordered = (item for rank in range(3)
                   for group in zip_longest(*(tuple(entry for entry in queue if entry[0] == rank) for queue in queues))
                   for item in group if item is not None)
        for _, route, candidate in islice(ordered, self.limits.max_evaluations):
            result = evaluate_candidate(route.problem, candidate, s.settings)
            regraded.append(result)
            _remember(route, (result,))
        for key, route in routes.items():
            if route is not s.routes.get(key):
                self._event(event="route_prepared", route=key, reusable=len(route.evaluations),
                            problem_ref=_problem_ref(route.problem))
        if waiting:
            summary = summarize_stage(tuple(regraded), stage_id="regrade")
            self._event(event="regraded", evaluations=len(regraded), solver_launches=summary.solver_launches,
                        cache_hits=summary.cache_hits, original_candidates=original_count,
                        eligible_for_regrade=sum(map(len, queues)), not_regraded=original_count - len(regraded))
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
        context = self._context()
        for attempt in range(1, 4):
            emit_progress(self.on_progress, "supervisor_started", iteration=s.replanning_iterations,
                          attempt=attempt)
            try:
                s.decision = self.supervisor.decide(context)
                break
            except ValueError as exc:
                issues = []
                if isinstance(exc, ValidationError):
                    for item in exc.errors(include_input=False, include_context=False)[:6]:
                        field_name = ".".join(map(str, item["loc"])) or "JSON"
                        issues.append({"field": field_name, "type": item["type"]})
                self._event(event="invalid_decision", reason=type(exc).__name__, issues=issues,
                            attempt=attempt, retrying=attempt < 3)
                context = context | {"correction": issues or "上次输出无效，请按规定返回完整 JSON。"}
            except (OSError, OpenAIError) as exc:
                self._event(event="supervisor_error", reason=type(exc).__name__, attempt=attempt)
                break
        if s.decision is None:
            s.terminal = "SUPERVISOR_ERROR"
            self._event(event="finished", reason="总控未能获得合法决策，已停止调度并保留现有证据。")
            return state
        if s.decision.action != "FINISH":
            s.replanning_iterations += 1
        self._event(event="decision", **s.decision.model_dump(mode="json", exclude_none=True))
        return state

    def _node(self, handler):
        def run(state):
            try:
                handler(state["session"].decision)
            except (ValueError, OSError, OpenAIError) as exc:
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

    def _build(self, feedback=None, origin=None):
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
            if not s.routes and result.screens and result.task:
                s.design = result  # Retain evidence without installing an unverified lead.
            s.latest_revision = {"status": "BLOCKED", "blockers": result.blockers,
                                 "origin": origin, "target_route": feedback.route_id if feedback else None,
                                 "requested_fields": feedback.affected_fields if feedback else (),
                                 "rejected": result.rejected_routes}
            self._event(event="design_blocked", reasons=result.blockers, **s.latest_revision, **counts)
            return
        problems = {screen.problem.route.route_id: screen.problem for screen in result.screens}
        coarse = {screen.problem.route.route_id: screen.evidence.candidates for screen in result.screens}
        for problem in problems.values():
            if problem.task != result.task:
                raise ValueError("The screen task differs from the compiled authoritative task")
        old = s.routes.get(feedback.route_id) if feedback else None
        old_ids = set(s.routes)
        lead = s.active_route if s.active_route in problems else (
            result.recommendation.lead_route_id if result.recommendation else None
        )
        self._install(problems, coarse, lead)
        s.design = result
        if (s.latest_clarification and s.latest_clarification["requirement_changed"]
                and s.latest_clarification["brief_revision"] == s.brief.revision):
            s.latest_clarification = s.latest_clarification | {"engineering_change_applied": True}
        new = s.routes.get(feedback.route_id) if feedback else None
        changed = _changed_fields(old.problem, new.problem) if old and new else set()
        applied = sorted(changed & set(feedback.affected_fields)) if feedback else []
        settings_diff = {name: {"before": _setting(old.problem, name), "after": _setting(new.problem, name)}
                         for name in feedback.affected_fields} if feedback and old and new else {}
        if applied and origin and not result.feedback_decline:
            new.revision_origin = origin
        s.latest_revision = {"routes": tuple(problems), "rejected": result.rejected_routes,
                             "origin": origin, "field_values": settings_diff,
                             "added_routes": sorted(problems.keys() - old_ids),
                             "target_route": feedback.route_id if feedback else None,
                             "requested_fields": feedback.affected_fields if feedback else (),
                             "applied_fields": applied, "changed_fields": sorted(changed),
                             "previous_problem_ref": _problem_ref(old.problem) if old else None,
                             "problem_ref": _problem_ref(new.problem) if new else None,
                             "decline": result.feedback_decline.model_dump(mode="json")
                             if result.feedback_decline else None}
        self._event(event="design_completed", **s.latest_revision, **counts)

    def _design_action(self, decision):
        feedback = origin = None
        if decision.diagnosis_id is not None and decision.suggestion_index is None:
            raise ValueError("Missing suggestion index for a diagnosis reference")
        if decision.suggestion_index is not None:
            route = self._route(decision)
            report = route.diagnosis
            if decision.diagnosis_id != route.diagnosis_id:
                raise ValueError("Outdated diagnosis reference")
            origin = {"diagnosis_id": route.diagnosis_id, "suggestion_index": decision.suggestion_index}
            if report is None:
                raise ValueError("No current diagnostic report to cite")
            feedback = report.to_design_feedback(decision.suggestion_index)
        elif self.session.routes and self.session.design is not None:
            route = self._route(decision)
            evidence = (route.stage,) if route.stage is not None else tuple(route.evaluations.values())[:6]
            feedback = DesignFeedback(route_id=route.problem.route.route_id, note=decision.reason, evidence=evidence)
        self._build(feedback, origin)

    def _search(self, route):
        s = self.session
        key = route.problem.route.route_id
        if not s.ready or route.problem.task.task_id != brief_identity(s.brief):
            raise ValueError("No validated optimization problem for the current requirements")
        if route.settings != s.settings or getattr(self.optimizer, "settings", s.settings) != s.settings:
            raise ValueError("Search requires an engine configured with the current physical settings")
        problem_ref = _problem_ref(route.problem)
        self._event(event="search_started", route=key, problem_ref=problem_ref)
        if route.optimizer_state is None:
            route.optimizer_state = self.optimizer.start(route.problem, self.control.seed + 10007)
            if route.evaluations:
                route.search_imports = self.optimizer.import_results(
                    route.problem, route.optimizer_state, tuple(route.evaluations.values())
                )
        stage, route.optimizer_state = self.optimizer.run_stage(route.problem, route.optimizer_state, self.limits)
        route.stage = stage
        route.search_evaluated.update(row.candidate_id for row in stage.candidates)
        _remember(route, stage.candidates)
        self._event(event="search_completed", route=key, stage_id=stage.stage_id, proposals=stage.proposals,
                    evaluations=stage.evaluations, solver_launches=stage.solver_launches,
                    cache_hits=stage.cache_hits, improved=stage.improved, rejected=stage.rejected,
                    calculation_issues=stage.calculation_issues, problem_ref=problem_ref,
                    evaluated_sources=stage.evaluated_sources, revision_origin=route.revision_origin,
                    objective_progress=stage.objective_progress, first_fully_verified=stage.first_fully_verified)
        route.revision_origin = None

    def _search_action(self, decision):
        if decision.route_id and decision.route_id != self.session.active_route:
            raise ValueError("Activate the other route before continuing its search")
        route = self._route(decision)
        self._search(route)

    def _diagnose_action(self, decision):
        route = self._route(decision)
        history = tuple(route.evaluations.values())
        evidence = route.stage if route.stage is not None else history
        if not evidence:
            raise ValueError("No verified evidence for diagnosis")
        diag_id = len(self.session.trace) + 1
        self._event(event="diagnosis_started", route=route.problem.route.route_id,
                    diagnosis_id=diag_id, focus=decision.reason)
        report = self.diagnosis.diagnose(route.problem, evidence, settings=route.settings,
                                         focus=decision.reason, history=history, max_probes=self.max_probes)
        route.diagnosis = report
        route.diagnosis_id = diag_id
        _remember(route, (item.candidate for item in report.probes if item.candidate is not None),
                  optimizer=self.optimizer)
        probes = []
        for item in report.probes:
            cid = item.candidate.candidate_id if item.candidate else None
            probes.append(dict(item.model_dump(mode="json", exclude={"candidate"}), candidate_id=cid,
                               baseline_candidate_id=report.facts.get(item.baseline_id, {}).get("candidate_id"),
                               qualification=item.candidate.qualification if item.candidate else None,
                               portfolio_only=bool(cid and cid in route.evaluations and
                                                   cid not in route.search_imports | route.search_evaluated)))
        self._event(event="diagnosis_completed", route=route.problem.route.route_id, status=report.status,
                    diagnosis_id=diag_id, focus=decision.reason, trials=probes,
                    suggestions=[item.model_dump(mode="json") for item in report.suggestions],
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
            size = s.brief.envelope.get(name)
            absolute = size.absolute if size else None
            if not absolute or not absolute.has_number:
                raise ValueError("Missing user evidence for the absolute boundary")
            lo, hi = absolute.bounds()
            boundary = (f"{lo:g}–{hi:g}" if lo is not None and hi is not None
                        else f"≤{hi:g}" if hi is not None else f"≥{lo:g}")
            question = RequirementQuestion(
                text=f"{decision.question}\n{name} 当前 {spec.lower:g}–{spec.upper:g} mm，"
                     f"用户绝对边界 {boundary} mm。"
                     f"拟调整为 {interval.lower:g}–{interval.upper:g} mm。请明确回复允许的新端点数值，或保留现值。",
                target=EditRef(field=name), unit="mm", permission_range=spec.absolute_bounds,
            )
        self.requirement.record_external_question(question)
        s.pending = question
        self._event(event="waiting", question=question.text)

    def _finish(self, decision):
        self.session.terminal = "SUPERVISOR_FINISHED"
        self._event(event="finished", reason=decision.reason)

    def _route_context(self):
        s = self.session
        context = {}
        screens = {item.problem.route.route_id: item for item in s.design.screens} if s.design else {}
        for key, route in s.routes.items():
            stage = route.stage
            problem_ref = _problem_ref(route.problem)
            front = pareto_fronts(tuple(route.evaluations.values()))
            representative_ids = pareto_representatives(route.evaluations.values(), front)
            representatives = [route.evaluations[cid] for ids in representative_ids.values() for cid in ids]
            qualifications = dict(Counter(row.qualification for row in route.evaluations.values()))
            screen = screens.get(key)
            coarse_count = None if screen is None else len(screen.evidence.candidates)
            if screen and screen.samples.space_used == "REAPPRAISAL":
                coarse_count = 0
            valid_evaluations = 0
            for row in route.evaluations.values():
                states = {case.state for case in row.cases}
                valid_evaluations += "EVALUATED" in states and "INVALID" not in states
            recent_search = [
                {name: row.get(name) for name in ("stage_id", "evaluations", "improved", "rejected",
                                                 "calculation_issues", "objective_progress", "first_fully_verified")}
                for row in s.trace if row["event"] == "search_completed" and row["route"] == key
                and row["problem_ref"] == problem_ref
            ][-3:]
            group = ("FULLY_VERIFIED_FEASIBLE" if front["FULLY_VERIFIED_FEASIBLE"] else "CONDITIONALLY_FEASIBLE")
            changes = [(item.get("objective_progress") or {}).get(group, ()) for item in recent_search]
            comparable = (len(changes) == 3 and all(item["evaluations"] > 0 for item in recent_search)
                          and all(setpoint and all(term["relative"] is not None for term in setpoint)
                                  for setpoint in changes))
            low_extreme_gain = (all(0 <= term["relative"] < 0.01 for step in changes for term in step)
                                if comparable else None)
            failures = tuple(stage.failure_examples) if stage else ()
            if not failures:
                failures = tuple(row for row in route.evaluations.values()
                                 if row.qualification in ("INFEASIBLE", "CALCULATION_INVALID"))[:2]
            stage_summary = stage.model_dump(mode="json", include={
                "stage_id", "proposals", "evaluations", "solver_launches", "cache_hits", "improved",
                "qualifications", "failed_checks", "calculation_issues", "stop_reason", "geometry_rejection_example",
                "rejected", "cumulative", "best_objectives", "objective_progress", "first_fully_verified",
                "evaluated_sources",
            }) if stage else None
            if stage:
                stage_summary["constraint_summary"] = constraint_summary(route.problem.task, stage.candidates)
            trials = []
            for probe in route.diagnosis.probes if route.diagnosis else ():
                if probe.candidate is not None:
                    cid = probe.candidate.candidate_id
                    membership = ("STAGE_EVALUATED" if cid in route.search_evaluated else
                                  "SEARCH_IMPORTED" if cid in route.search_imports else "PORTFOLIO_ONLY")
                    trials.append({"candidate_id": cid, "search_membership": membership, "changes": probe.changes,
                                   "qualification": probe.candidate.qualification,
                                   "comparisons": list(probe.comparisons),
                                   "included_in_portfolio": cid in route.evaluations})
            context[key] = {
                "configuration": route.problem.route.discrete_config.model_dump(mode="json"),
                "omega_init": route.problem.omega_init.model_dump(mode="json"),
                "omega_hard": route.problem.omega_hard.model_dump(mode="json"),
                "pareto": {group: {"count": len(ids), "examples": representative_ids[group]}
                           for group, ids in front.items()},
                "evaluated": len(route.evaluations),
                "valid_evaluations": valid_evaluations,
                "calculation_issues": calculation_issues(route.evaluations.values()),
                "coarse_evaluations": coarse_count,
                "search_evaluations": len(route.search_evaluated), "qualifications": qualifications,
                "representatives": [row.model_dump(mode="json", exclude={"cases"}) for row in representatives],
                "stage": stage_summary,
                "recent_search": recent_search, "low_extreme_gain": low_extreme_gain,
                "failure_examples": [{"candidate_id": row.candidate_id, "qualification": row.qualification,
                                      "checks": sorted(_case_checks(row, route.problem.task),
                                                       key=lambda item: item["state"] != "FAIL")[:8],
                                      "invalid_cases": [{"case": case.case_id, "exit": case.process_exit_code,
                                                         "reason": case.reason} for case in row.cases
                                                        if case.state == "INVALID"]}
                                     for row in failures[:2]],
                "diagnosis_id": route.diagnosis_id, "diagnostic_trials": trials,
                "revision_indices": route.diagnosis.revision_indices if route.diagnosis else [],
                "constraint_summary": constraint_summary(route.problem.task, route.evaluations.values()),
                "diagnosis": route.diagnosis.model_dump(mode="json", exclude={"facts", "probes"}) if route.diagnosis
                else None,
            }
        return context

    def _context(self):
        s = self.session
        rows = self._current_rows()
        front = pareto_fronts(tuple(rows.values()))
        representatives = pareto_representatives(rows.values(), front)
        global_front = {
            group: {"count": len(ids), "examples": [
                {"route": rows[cid].route_id, "candidate_id": cid,
                 "objectives": [ob.model_dump(mode="json", exclude={"objective": {"preference_source"}})
                                 for ob in rows[cid].objectives]}
                for cid in representatives[group]]} for group, ids in front.items()
        }
        return {"brief": s.brief.model_dump(mode="json"), "active_route": s.active_route, "routes": self._route_context(),
                "task": next(iter(s.routes.values())).problem.task.model_dump(mode="json") if s.routes else None,
                "remaining": MAX_REPLANNING_ITERATIONS - s.replanning_iterations, "recent": s.trace[-5:],
                "stage_limits": self.limits.model_dump(mode="json"), "global_pareto": global_front,
                "latest_user_message": s.latest_user_message,
                "latest_clarification": s.latest_clarification, "latest_revision": s.latest_revision}

    def _current_rows(self):
        s = self.session
        signature = brief_identity(s.brief)
        return {row.candidate_id: row for run in s.routes.values() if run.problem.task.task_id == signature
                for row in run.evaluations.values() if not s.terminal or _eligible(row, run.problem, s.settings)}

    def report(self):
        return self._report(self._current_rows())

    def _report(self, rows):
        s = self.session
        front = pareto_fronts(tuple(rows.values()))
        tasks = {key: run.problem.task.model_dump(mode="json") for key, run in s.routes.items()}
        failed = []
        if not any(front.values()):
            for route in s.routes.values():
                row = next((row for row in route.evaluations.values() if row.qualification == "INFEASIBLE"
                            and any(check.state == "FAIL" for case in row.cases for check in case.checks)), None)
                if row is not None:
                    failed.append(row.model_dump(mode="json") | {
                        "constraint_details": _case_checks(row, route.problem.task),
                    })
        invalid = []
        for row in rows.values():
            cases = [case.model_dump(mode="json", exclude={"metrics", "checks"}) for case in row.cases
                     if case.state == "INVALID"]
            if cases:
                invalid.append({"candidate_id": row.candidate_id, "route": row.route_id, "cases": cases})
        extrema = {}
        for group, ids in front.items():
            if ids:
                terms = rows[ids[0]].objectives
                extrema[group] = [{**term.objective.model_dump(mode="json", exclude={"preference_source"}),
                                   "unit": term.unit, "value": (min if term.objective.direction == "MIN" else max)(
                                       rows[cid].objectives[index].value for cid in ids)}
                                  for index, term in enumerate(terms)]
        return {"brief": s.brief.model_dump(mode="json"), "ready": s.ready, "active_route": s.active_route,
                "requirement_blockers": s.requirement_blockers,
                "pending": s.pending.text if s.pending else None, "terminal": s.terminal,
                "finish_reason": next((item["reason"] for item in reversed(s.trace)
                                       if item["event"] == "finished"), None),
                "replanning_iterations": s.replanning_iterations, "notices": s.notices, "tasks": tasks,
                "routes": self._route_context(), "pareto": front, "objective_extrema": extrema,
                "solutions": [rows[cid].model_dump(mode="json") for ids in front.values() for cid in ids],
                "representative_violations": failed[:3], "calculation_failures": invalid[:3],
                "calculation_failure_count": len(invalid),
                "latest_clarification": s.latest_clarification, "latest_revision": s.latest_revision,
                "diagnoses": {key: run.diagnosis.model_dump(mode="json") for key, run in s.routes.items()
                              if run.diagnosis is not None},
                "qualifications": dict(Counter(row.qualification for row in rows.values())),
                "trace": s.trace,
                "limitations": ["研究模型内数值结果。整体稳态温度、真实服役适用性和未知收敛按实际证据记录。"]}
