"""In-process V2 design loop. All physical work remains in the existing agents and engine."""

import warnings
from collections import Counter
from dataclasses import dataclass, field
from hashlib import sha256
from itertools import islice, zip_longest
from typing import Any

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
    effective_candidate,
)
from .design_task import Authority, DesignTaskBrief, Interval, RouteConfig
from .diagnosis_agent import DiagnosisReport, clearance_summary, diagnostic_ids
from .engineering_evaluation import (
    CandidateVerificationResult,
    PhysicalRunSettings,
    calculation_issues,
    case_checks,
    constraint_summary,
    evaluate_candidate,
    merge_evaluations,
    objective_extrema,
    pareto_fronts,
    pareto_representatives,
    summarize_stage,
    task_signature,
    verify_candidate_evidence,
)
from .mas_supervisor import SupervisorDecision
from .optimization_engine import OptimizationStage, StageLimits
from .requirement_models import EditRef, RequirementBrief, RequirementQuestion

MAX_REPLANNING_ITERATIONS = 50
DIAGNOSIS_INTERVAL = 3


@dataclass
class RouteRun:
    problem: RouteOptimizationProblem
    settings: PhysicalRunSettings
    optimizer_state: Any = None
    evaluations: dict[str, CandidateVerificationResult] = field(default_factory=dict)
    stage: OptimizationStage | None = None
    diagnosis: DiagnosisReport | None = None
    diagnosis_id: int | None = None
    last_review: dict[str, tuple] = field(default_factory=dict)
    revision_pending: bool = False
    revision_origin: dict | None = None
    search_evaluated: set[str] = field(default_factory=set)
    prior_probes: list[dict] = field(default_factory=list)
    stagnant_stages: int = 0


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


def _physical_cases(task):
    return tuple(case.model_dump(exclude={"basis", "field_basis"}) for case in task.operating_cases)


def _same_physical_problem(old, new):
    return (old.route.route_id == new.route.route_id and old.route.discrete_config == new.route.discrete_config
            and _physical_cases(old.task) == _physical_cases(new.task))


def _can_regrade(old, new):
    a, b = old.task, new.task
    if a.internal_specs != b.internal_specs or a.route_choices != b.route_choices:
        return False
    return all(a.envelope_specs[name] == spec or (
        a.envelope_specs[name].authority == spec.authority == Authority.USER_SOFT_BOUND
        and a.envelope_specs[name].absolute_bounds == spec.absolute_bounds
        and a.envelope_specs[name].discrete_values == spec.discrete_values
    ) for name, spec in b.envelope_specs.items())


def _eligible(row, problem, settings, *, signature: str | None = None):
    try:
        verify_candidate_evidence(row, problem, settings, signature=signature)
        checked_geometry(row.candidate, problem.omega_hard)
    except ValueError:
        return False
    return True


def _changed_fields(old, new):
    fields = (*old.omega_init.bounds, *RouteConfig.model_fields)
    return {name for name in fields if _setting(old, name) != _setting(new, name)}


def _setting(problem, name):
    space = problem.omega_init
    if name in space.bounds:
        return {**space.bounds[name].model_dump(), "options": space.discrete_values.get(name)}
    return getattr(problem.route.discrete_config, name)


def _problem_ref(problem):
    return sha256(problem.model_dump_json().encode()).hexdigest()


def _front_order(route):
    rows = route.evaluations.copy()
    front = pareto_fronts(tuple(rows.values()))
    for ids in front.values():
        for cid in ids:
            yield 0, rows.pop(cid)
    for cid in tuple(rows):
        if rows[cid].qualification in front:
            yield 1, rows.pop(cid)
    if route.stage:
        for row in route.stage.failure_examples:
            if row.candidate_id in rows:
                yield 2, rows.pop(row.candidate_id)
    yield from ((2, row) for row in rows.values())


def _recent_search_progress(trace, route_id, problem_ref, front):
    fields = ("stage_id", "evaluations", "improved", "rejected",
              "calculation_issues", "objective_progress", "first_fully_verified")
    recent = [
        {name: row.get(name) for name in fields}
        for row in trace if row["event"] == "search_completed" and row["route"] == route_id
        and row["problem_ref"] == problem_ref
    ][-3:]
    group = "FULLY_VERIFIED_FEASIBLE" if front["FULLY_VERIFIED_FEASIBLE"] else "CONDITIONALLY_FEASIBLE"
    changes = [(item.get("objective_progress") or {}).get(group, ()) for item in recent]
    comparable = (len(changes) == 3 and all(item["evaluations"] > 0 for item in recent)
                  and all(setpoint and all(term["relative"] is not None for term in setpoint)
                          for setpoint in changes))
    low_gain = all(0 <= term["relative"] < 0.01 for step in changes for term in step) if comparable else None
    return recent, low_gain


def _needs_screen_review(routes: dict[str, RouteRun]) -> bool:
    """Auto-diagnose screening only on anomalies (no feasible solution or high solver error rate)."""
    rows = [row for run in routes.values() for row in run.evaluations.values()]
    if not rows:
        return False
    feasible = sum(row.qualification in ("FULLY_VERIFIED_FEASIBLE", "CONDITIONALLY_FEASIBLE") for row in rows)
    invalid = sum(row.qualification == "CALCULATION_INVALID" for row in rows)
    return feasible == 0 or (invalid / len(rows)) >= 0.30


def _needs_stage_review(route: RouteRun, stage: OptimizationStage) -> bool:
    """Trigger periodic diagnosis only on stagnation, empty batch, persistent infeasibility, or high errors."""
    if stage.evaluations == 0:
        return True
    invalid = stage.qualifications.get("CALCULATION_INVALID", 0)
    if invalid / stage.evaluations >= 0.40:
        return True
    rows = tuple(route.evaluations.values())
    has_feasible = any(r.qualification in ("FULLY_VERIFIED_FEASIBLE", "CONDITIONALLY_FEASIBLE") for r in rows)
    if not has_feasible and stage.cumulative.stages % DIAGNOSIS_INTERVAL == 0:
        return True
    return route.stagnant_stages >= DIAGNOSIS_INTERVAL and route.stagnant_stages % DIAGNOSIS_INTERVAL == 0


def _diagnostic_trials(route):
    trials = []
    for probe in route.diagnosis.probes if route.diagnosis else ():
        if probe.candidate is None:
            continue
        cid = probe.candidate.candidate_id
        membership = ("STAGE_EVALUATED" if cid in route.search_evaluated else
                      "SEARCH_IMPORTED" if route.optimizer_state is not None and cid in route.evaluations
                      else "PORTFOLIO_ONLY")
        trials.append({"candidate_id": cid, "search_membership": membership, "changes": probe.changes,
                       "qualification": probe.candidate.qualification, "comparisons": list(probe.comparisons),
                       "included_in_portfolio": cid in route.evaluations})
    return trials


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
        self._actions = {
            "BUILD_OR_REVISE_ROUTE": self._design_action,
            "RUN_OR_CONTINUE_SEARCH": self._search_action,
            "DIAGNOSE": self._diagnose_action,
            "ACTIVATE_ALTERNATIVE": self._activate,
            "CLARIFY_REQUIREMENT": self._clarify,
            "FINISH": self._finish,
        }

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
            turn = self.requirement.respond(message, external_question=pending)
            s.brief, s.ready = turn.brief, turn.ready_for_design
            s.requirement_blockers = turn.blockers
            s.notices = [turn.reply]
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
                          "blockers": [*turn.blockers, *s.notices[1:]],
                          "error": turn.error_type}
                if s.pending is not None:
                    record["blockers"].append("等待可核验的澄清答复")
                s.latest_clarification = record
                self._event(event="clarification_answer", **record)
        if start and s.ready and not s.pending:
            if message is None and not s.routes:
                s.notices = []
            self._run_loop()
        return self.report()

    def _change_brief(self, before, pending):
        s = self.session
        original_routes, active = s.routes, s.active_route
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
                s.design = BearingDesignResult(brief=s.brief, task=approved, screens=tuple(screens), rejected_routes={})
                if _needs_screen_review(s.routes):
                    self._review_screens(s.active_route, "REVISED")
        except (ValueError, OSError) as exc:
            s.ready = False
            s.notices.append(f"新条件未通过校验，暂停求解。{exc}")

    def _remember(self, route, rows):
        if not rows:
            return
        if route.optimizer_state is not None:
            route.evaluations = self.optimizer.import_results(route.problem, route.optimizer_state, rows)
        else:
            unique = {}
            merge_evaluations(route.problem, route.settings, unique, (*route.evaluations.values(), *rows))
            route.evaluations = {row.candidate_id: row for row in unique.values()}

    def _install(self, problems, coarse, lead):
        s = self.session
        task_id = brief_identity(s.brief)
        for problem in problems.values():
            if problem.task.task_id != task_id:
                raise ValueError("The route problem does not belong to the active requirement")
        routes, regraded, waiting = {}, [], {}
        original_count = 0
        for key, problem in problems.items():
            old = s.routes.get(key) or s.previous_task_routes.get(key)
            if old and old.settings == s.settings and old.problem.same_search(problem):
                routes[key] = old
                self._remember(old, coarse.get(key, ()))
                self._event(event="route_retained", route=key)
                continue
            route = RouteRun(problem, s.settings)
            self._remember(route, coarse.get(key, ()))
            if old and old.settings == s.settings and _same_physical_problem(old.problem, problem):
                if old.problem.task == problem.task:
                    self._remember(route, old.evaluations.values())
                elif _can_regrade(old.problem, problem):
                    original_count += len(old.evaluations)
                    geometries = {effective_candidate(row.candidate, problem.omega_hard)
                                  for row in route.evaluations.values()}
                    candidates = []
                    for rank, row in _front_order(old):
                        if not _eligible(row, old.problem, old.settings):
                            continue
                        try:
                            geometry = effective_candidate(row.candidate, problem.omega_hard)
                        except ValueError:
                            continue
                        if geometry in geometries:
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
            route.evaluations[result.candidate_id] = result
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

    def _run_loop(self):
        s = self.session
        if not s.initialized:
            self._initialize()
        while s.initialized and not (s.pending or s.terminal):
            self._decide()
            if s.pending or s.terminal or s.decision is None:
                continue
            handler = self._actions[s.decision.action]
            try:
                handler(s.decision)
            except (ValueError, OSError, OpenAIError) as exc:
                self._event(event="blocked", action=s.decision.action,
                            reason=str(exc) if not isinstance(exc, OpenAIError) else type(exc).__name__)

    def _initialize(self):
        s = self.session
        s.initialized = True
        try:
            if not s.routes:
                self._build()
            elif s.active_route:
                if s.routes[s.active_route].evaluations:
                    if _needs_screen_review(s.routes):
                        self._review_screens(s.active_route, "INITIAL")
                else:
                    self._search(s.routes[s.active_route])
        except (ValueError, OSError, OpenAIError) as exc:
            reason = type(exc).__name__ if isinstance(exc, OpenAIError) else str(exc)
            if not s.routes:
                s.initialized = False
                s.notices = ["初始路线未建立，已保留需求。可重新开始设计。", reason]
            self._event(event="blocked", action="initialize", reason=reason)

    def _decide(self):
        s = self.session
        s.decision = None
        if not s.ready or s.replanning_iterations >= MAX_REPLANNING_ITERATIONS:
            s.terminal = "REPLANNING_LIMIT" if s.ready else "REQUIREMENT_BLOCKED"
            self._event(event="finished", reason=s.terminal)
            return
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
            return
        if s.decision.action == "FINISH":
            if self._review_delivery():
                # The supervisor must see the review before committing to delivery.
                s.decision = None
                return
        else:
            s.replanning_iterations += 1
        decision = s.decision.model_dump(mode="json", exclude_none=True)
        if s.decision.retain_reason and s.decision.action in ("RUN_OR_CONTINUE_SEARCH", "FINISH"):
            retained = {key: ref for key, ref in context["pending_revisions"].items()
                        if s.decision.action == "FINISH" or key == s.active_route}
            for key in retained:
                s.routes[key].revision_pending = False
            decision["retained_diagnoses"] = retained
        self._event(event="decision", **decision)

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
            if not s.routes:
                # No runnable route. Hand control back without spending supervisor turns on the same proposal.
                s.initialized = False
                s.notices = ["初始路线未建立，已保留需求。可重新开始设计或补充需求。", *result.blockers]
            self._event(event="design_blocked", reasons=result.blockers, **s.latest_revision, **counts)
            return
        problems = {screen.problem.route.route_id: screen.problem for screen in result.screens}
        coarse = {screen.problem.route.route_id: screen.evidence.candidates for screen in result.screens}
        for problem in problems.values():
            if problem.task != result.task:
                raise ValueError("The screen task differs from the compiled authoritative task")
        old = s.routes.get(feedback.route_id) if feedback else None
        previous_routes = s.routes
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
        if new and (result.feedback_decline or origin is not None):
            new.revision_pending = False
        if old and old is not new and origin is not None:
            old.revision_pending = False
        status = "PREPARED"
        if feedback:
            effective = applied if feedback.affected_fields else changed
            status = "APPLIED" if effective else "UNCHANGED"
            if result.feedback_decline:
                status = "DECLINED"
        s.latest_revision = {"status": status, "routes": tuple(problems), "rejected": result.rejected_routes,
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
        changed_routes = [key for key in problems if s.routes[key] is not previous_routes.get(key)]
        if changed_routes and _needs_screen_review({key: s.routes[key] for key in changed_routes}):
            target = feedback.route_id if feedback else s.active_route
            anchor = target if target in changed_routes else changed_routes[0]
            self._review_screens(anchor, "REVISED" if old_ids else "INITIAL")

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
            route.optimizer_state = self.optimizer.start(
                route.problem, self.control.seed + 10007, coarse_results=tuple(route.evaluations.values())
            )
        stage, route.optimizer_state = self.optimizer.run_stage(route.problem, route.optimizer_state, self.limits)
        route.stage = stage
        route.stagnant_stages = 0 if stage.improved else route.stagnant_stages + 1
        route.search_evaluated.update(row.candidate_id for row in stage.candidates)
        route.evaluations.update((row.candidate_id, row) for row in stage.candidates)
        self._event(event="search_completed", route=key, stage_id=stage.stage_id, proposals=stage.proposals,
                    evaluations=stage.evaluations, solver_launches=stage.solver_launches,
                    cache_hits=stage.cache_hits, improved=stage.improved, rejected=stage.rejected,
                    calculation_issues=stage.calculation_issues, problem_ref=problem_ref,
                    evaluated_sources=stage.evaluated_sources, revision_origin=route.revision_origin,
                    objective_progress=stage.objective_progress, first_fully_verified=stage.first_fully_verified)
        route.revision_origin = None
        if self.diagnosis and _needs_stage_review(route, stage):
            self._diagnose(route, "PERIODIC", "异常或停滞诊断：分析当前瓶颈、计算异常或停滞原因并判断下一步方向。")

    def _search_action(self, decision):
        if decision.route_id and decision.route_id != self.session.active_route:
            raise ValueError("Activate the other route before continuing its search")
        route = self._route(decision)
        self._search(route)

    def _review_screens(self, anchor, trigger):
        if not self.diagnosis or not anchor:
            return
        comparison = {}
        for key, run in self.session.routes.items():
            rows = tuple(run.evaluations.values())
            if not rows:
                continue
            ids = diagnostic_ids(run.problem.task, rows)
            comparison[key] = {
                "configuration": run.problem.route.discrete_config.model_dump(mode="json"),
                "qualifications": dict(Counter(row.qualification for row in rows)),
                "working_clearance": clearance_summary(rows),
                "representatives": [run.evaluations[cid].model_dump(mode="json", include={
                    "candidate_id", "candidate", "qualification", "objectives",
                }) for cid in ids],
            }
        if comparison:
            key = anchor if anchor in comparison else next(iter(comparison))
            route = self.session.routes[key]
            focus = "初始粗筛诊断，对比各路线的代表方案，审查当前路线配置与搜索范围。"
            targets = [row["candidate_id"] for row in comparison[key]["representatives"]]
            if trigger == "REVISED":
                # A retained historical optimum can dominate the entire revised sample.
                screen = next(item for item in self.session.design.screens if item.problem.route.route_id == key)
                fresh = diagnostic_ids(route.problem.task, screen.evidence.candidates)
                fresh = [cid for cid in fresh if cid in route.evaluations]
                comparison[key]["revised_screen_ids"] = fresh
                targets = list(dict.fromkeys([*fresh, *targets]))
                focus = "修订后诊断，比较本次复筛与累计代表方案，区分改动效果和历史表现。"
            self._diagnose(route, trigger, focus, targets=tuple(targets), comparison=comparison)

    def _review_delivery(self):
        if not self.diagnosis:
            return False
        rows = self._current_rows()
        if not rows:
            return False
        ids = diagnostic_ids(next(iter(self.session.routes.values())).problem.task, tuple(rows.values()))
        performed = False
        for route in self.session.routes.values():
            targets = tuple(cid for cid in ids if cid in route.evaluations)
            if targets:
                performed |= self._diagnose(route, "FINAL", "交付前诊断，审查最终代表方案的工程风险和未验证项。",
                                            targets=targets)
        return performed

    def _diagnose_action(self, decision):
        self._diagnose(self._route(decision), "REQUESTED", decision.reason)

    def _diagnose(self, route, trigger, focus, *, targets=(), comparison=None):
        history = tuple(route.evaluations.values())
        targets = targets or diagnostic_ids(route.problem.task, history)
        coverage = {cid: route.evaluations[cid].evidence_coverage for cid in targets}
        if trigger != "REQUESTED" and coverage.items() <= route.last_review.items():
            return False
        evidence = route.stage if route.stage is not None else history
        if not evidence:
            raise ValueError("No verified evidence for diagnosis")
        diag_id = len(self.session.trace) + 1
        info = dict(route=route.problem.route.route_id, diagnosis_id=diag_id, focus=focus,
                    trigger=trigger, target_ids=targets)
        self._event(event="diagnosis_started", **info)
        # A final review must not create new optima and recursively reopen delivery.
        extra = {"prior_probes": tuple(route.prior_probes[-6:])} if route.prior_probes else {}
        report = self.diagnosis.diagnose(
            route.problem, evidence, settings=route.settings, focus=focus, history=history,
            max_probes=0 if trigger == "FINAL" else self.max_probes, target_ids=targets,
            previous_ids=tuple(route.last_review), screening_comparison=comparison, **extra,
        )
        route.diagnosis = report
        route.diagnosis_id = diag_id
        route.revision_pending = bool(report.revision_indices)
        self._remember(route, tuple(p.candidate for p in report.probes if p.status == "EVALUATED" and p.candidate))
        # Failed earlier analyses cannot satisfy delivery. A failed final attempt is visible
        # to the supervisor, who can request another diagnosis explicitly.
        route.last_review = coverage if report.status == "COMPLETE" or trigger == "FINAL" else {}
        probes = []
        for item in report.probes:
            cid = item.candidate.candidate_id if item.candidate else None
            if report.status == "COMPLETE" and cid in route.evaluations:
                route.last_review[cid] = item.candidate.evidence_coverage
            if item.status in ("EVALUATED", "REUSED") and item.changes:
                route.prior_probes.append({
                    "diagnosis_id": diag_id, "changes": item.changes,
                    "qualification": item.candidate.qualification if item.candidate else None,
                    "comparisons": [c for c in item.comparisons if c.get("requested")
                                    or c.get("metric") in ("power_loss_w", "working_clearance_m")],
                })
            probes.append(dict(item.model_dump(mode="json", exclude={"candidate"}), candidate_id=cid,
                               baseline_candidate_id=report.facts.get(item.baseline_id, {}).get("candidate_id"),
                               qualification=item.candidate.qualification if item.candidate else None,
                               portfolio_only=cid in route.evaluations and route.optimizer_state is None))
        self._event(event="diagnosis_completed", **info, status=report.status, trials=probes,
                    suggestions=[item.model_dump(mode="json") for item in report.suggestions],
                    evaluations=report.probe_evaluations, solver_launches=report.solver_launches,
                    cache_hits=report.cache_hits)
        return True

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
        reason = decision.reason
        for key, run in self.session.routes.items():
            if run.diagnosis and run.diagnosis.status != "COMPLETE":
                reason += f" 路线 {key} 最近一次工程诊断未完成，相关风险仍待复核。"
        self._event(event="finished", reason=reason)

    def _route_context(self):
        s = self.session
        context = {}
        screens = {item.problem.route.route_id: item for item in s.design.screens} if s.design else {}
        for key, route in s.routes.items():
            stage = route.stage
            rows = tuple(route.evaluations.values())
            front = pareto_fronts(rows)
            representative_ids = pareto_representatives(rows, front)
            representatives = [route.evaluations[cid] for ids in representative_ids.values() for cid in ids]
            screen = screens.get(key)
            coarse_count = None if screen is None else (
                0 if screen.samples.space_used == "REAPPRAISAL" else len(screen.evidence.candidates)
            )
            valid_evaluations = sum(
                "EVALUATED" in (states := {case.state for case in row.cases}) and "INVALID" not in states
                for row in rows
            )
            recent_search, low_extreme_gain = _recent_search_progress(
                s.trace, key, _problem_ref(route.problem), front,
            )
            failures = tuple(stage.failure_examples) if stage else ()
            if not failures:
                failures = tuple(row for row in rows
                                 if row.qualification in ("INFEASIBLE", "CALCULATION_INVALID"))[:2]
            stage_summary = stage.model_dump(mode="json", include={
                "stage_id", "proposals", "evaluations", "solver_launches", "cache_hits", "improved",
                "qualifications", "failed_checks", "calculation_issues", "stop_reason", "geometry_rejection_example",
                "rejected", "cumulative", "best_objectives", "objective_progress", "first_fully_verified",
                "evaluated_sources",
            }) if stage else None
            if stage:
                stage_summary["constraint_summary"] = constraint_summary(route.problem.task, stage.candidates)
            context[key] = {
                "configuration": route.problem.route.discrete_config.model_dump(mode="json"),
                "omega_init": route.problem.omega_init.model_dump(mode="json"),
                "omega_hard": route.problem.omega_hard.model_dump(mode="json"),
                "pareto": {group: {"count": len(ids), "examples": representative_ids[group]}
                           for group, ids in front.items()},
                "evaluated": len(rows), "valid_evaluations": valid_evaluations,
                "stagnant_stages": route.stagnant_stages,
                "calculation_issues": calculation_issues(rows), "coarse_evaluations": coarse_count,
                "search_evaluations": len(route.search_evaluated),
                "qualifications": dict(Counter(row.qualification for row in rows)),
                "representatives": [row.model_dump(mode="json", exclude={"cases"}) for row in representatives],
                "stage": stage_summary, "recent_search": recent_search, "low_extreme_gain": low_extreme_gain,
                "failure_examples": [{"candidate_id": row.candidate_id, "qualification": row.qualification,
                                      "checks": sorted(case_checks(row, route.problem.task),
                                                       key=lambda item: item["state"] != "FAIL")[:8],
                                      "invalid_cases": [{"case": case.case_id, "exit": case.process_exit_code,
                                                         "reason": case.reason} for case in row.cases
                                                        if case.state == "INVALID"]}
                                     for row in failures[:2]],
                "diagnosis_id": route.diagnosis_id, "diagnostic_trials": _diagnostic_trials(route),
                "revision_indices": route.diagnosis.revision_indices if route.diagnosis else [],
                "constraint_summary": constraint_summary(route.problem.task, rows),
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
        routes_ctx = self._route_context()
        comparison = {
            key: {
                "active": key == s.active_route,
                "evaluated": info["evaluated"],
                "feasible": info["qualifications"].get("FULLY_VERIFIED_FEASIBLE", 0)
                + info["qualifications"].get("CONDITIONALLY_FEASIBLE", 0),
                "infeasible": info["qualifications"].get("INFEASIBLE", 0),
                "invalid": info["qualifications"].get("CALCULATION_INVALID", 0),
                "stagnant_stages": info["stagnant_stages"],
                "best_objectives": (info["stage"] or {}).get("best_objectives"),
                "low_extreme_gain": info["low_extreme_gain"],
            }
            for key, info in routes_ctx.items()
        }
        recent = [{k: v for k, v in item.items() if k != "retained_diagnoses"} for item in s.trace[-5:]]
        return {"brief": s.brief.model_dump(mode="json"), "active_route": s.active_route,
                "route_comparison": comparison, "routes": routes_ctx,
                "task": next(iter(s.routes.values())).problem.task.model_dump(mode="json") if s.routes else None,
                "pending_revisions": {key: run.diagnosis_id for key, run in s.routes.items() if run.revision_pending},
                "remaining": MAX_REPLANNING_ITERATIONS - s.replanning_iterations, "recent": recent,
                "stage_limits": self.limits.model_dump(mode="json"), "global_pareto": global_front,
                "latest_user_message": s.latest_user_message,
                "latest_clarification": s.latest_clarification, "latest_revision": s.latest_revision}

    def _current_rows(self):
        s = self.session
        signature = brief_identity(s.brief)
        result = {}
        for run in s.routes.values():
            if run.problem.task.task_id != signature:
                continue
            task_sig = task_signature(run.problem.task) if s.terminal else None
            for row in run.evaluations.values():
                if not s.terminal or _eligible(row, run.problem, s.settings, signature=task_sig):
                    result[row.candidate_id] = row
        return result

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
                        "constraint_details": case_checks(row, route.problem.task),
                    })
        invalid = []
        for row in rows.values():
            cases = [case.model_dump(mode="json", exclude={"metrics", "checks"}) for case in row.cases
                     if case.state == "INVALID"]
            if cases:
                invalid.append({"candidate_id": row.candidate_id, "route": row.route_id, "cases": cases})
        extrema = {}
        for group, values in objective_extrema(rows, front).items():
            terms = rows[front[group][0]].objectives
            extrema[group] = [{**term.objective.model_dump(mode="json", exclude={"preference_source"}),
                               "unit": term.unit, "value": value}
                              for term, value in zip(terms, values, strict=True)]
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
