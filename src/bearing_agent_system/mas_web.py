"""Local, single-task web view of the existing MAS workflow."""

import argparse
import json
import logging
import os
from dataclasses import asdict, dataclass
from getpass import getpass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from math import isfinite
from pathlib import Path
from threading import Condition, Thread
from time import perf_counter, time
from uuid import uuid4

from .bearing_design_agent import PROMPT_VERSION, screening_objectives
from .bearing_design_task import brief_identity
from .design_space import MAX_SEARCH_ANGLE_DEG, MIN_SEARCH_KW
from .diagnosis_agent import diagnostic_ids
from .engineering_evaluation import PhysicalRunSettings, case_checks
from .llm_client import make_deepseek_model
from .mas_cli import add_run_arguments, build_workflow, run_controls
from .physical_metrics import SUPPORT_METRICS

_ASSETS = {"/": ("index.html", "text/html"), "/style.css": ("style.css", "text/css"),
           "/app.js": ("app.js", "text/javascript")}
_COUNTS = ("evaluations", "solver_launches", "cache_hits")
_RESULT_EVENTS = {"design_completed", "design_blocked", "search_completed", "diagnosis_completed",
                  "route_activated", "waiting", "finished", "task_superseded"}
_METRICS = {"power_loss_w", "working_clearance_m", "peak_contact_stress_mpa",
            "ball_diameter_ratio", "filling_angle_deg", "cage_inner_bridge_mm", "cage_radial_thickness_mm",
            "peak_local_film_temperature_c", "steady_bearing_temperature_c", "inner_groove_wall_mm",
            "outer_groove_wall_mm", "inner_groove_wall_ratio", "outer_groove_wall_ratio", *SUPPORT_METRICS}


@dataclass(frozen=True)
class RunOptions:
    seed: int
    samples_per_route: int
    stage_proposals: int
    stage_evaluations: int
    max_probes: int
    timeout: int

    def controls(self):
        if any(type(value) is not int for value in asdict(self).values()):
            raise ValueError("运行设置必须为整数。")
        if not 0 <= self.max_probes <= 2 or self.timeout <= 0:
            raise ValueError("诊断试算上限为 0–2，求解超时须大于零。")
        return run_controls(self.seed, self.samples_per_route, self.stage_proposals, self.stage_evaluations)


def _presentation(workflow, report=None):
    """Project only the active task's evidence, on the workflow's owning thread."""
    current = workflow._current_rows()
    report = dict(report if report is not None else workflow._report(current))
    session = workflow.session
    report["pending_question"] = session.pending.model_dump(mode="json") if session.pending else None
    active_id = brief_identity(session.brief)
    routes = {key: run for key, run in session.routes.items() if run.problem.task.task_id == active_id}
    for field in ("routes", "tasks", "diagnoses"):
        report[field] = {key: value for key, value in report[field].items() if key in routes}
    if report["active_route"] not in routes:
        report["active_route"] = None
    report["representative_violations"] = [row for row in report["representative_violations"]
                                           if row["route_id"] in routes]
    recommendation = None
    if session.design and session.design.task and session.design.task.task_id == active_id:
        if session.design.recommendation is not None:
            recommendation = session.design.recommendation.model_dump(mode="json")
        for screen in session.design.screens:
            key = screen.problem.route.route_id
            if key in routes:
                report["routes"][key]["route_basis"] = screen.problem.route.source
                rows = screen.evidence.candidates
                report["routes"][key]["screening"] = screen.evidence.model_dump(
                    mode="json", include={"qualifications", "failed_checks", "solver_launches", "cache_hits"},
                ) | {"evaluations": len(rows), "sample_target": screen.problem.stage_control.sample_count,
                     "feasible_objectives": screening_objectives(rows, "FULLY_VERIFIED_FEASIBLE"),
                     "conditional_objectives": screening_objectives(rows, "CONDITIONALLY_FEASIBLE"),
                     "min_kw": MIN_SEARCH_KW,
                     "max_filling_angle_deg": MAX_SEARCH_ANGLE_DEG,
                     **screen.samples.model_dump(mode="json", include={"space_used", "rejected", "notes", "proposals"})}
    report["route_recommendation"] = recommendation
    points = []
    for run in routes.values():
        task = run.problem.task
        for row in run.evaluations.values():
            if row.candidate_id not in current:
                continue
            metrics = _METRICS | {item.objective.metric for item in row.objectives}
            fields = {
                "case_id", "state", "reason", "process_status", "process_exit_code", "output_validity",
                "convergence_status", "run_directory", "cache_status",
            }
            cases = [case.model_dump(mode="json", include=fields) | {
                "metrics": {name: value.model_dump(mode="json", include={"value", "unit", "status", "source", "line"})
                            for name, value in case.metrics.items()
                            if name in metrics},
            } for case in row.cases]
            objectives = [item.model_dump(mode="json", exclude={"objective": {"preference_source"}})
                          for item in row.objectives]
            points.append(row.model_dump(mode="json", include={
                "candidate_id", "evaluation_id", "route_id", "task_signature", "candidate", "qualification",
                "engineering_feasibility", "check_states", "objectives_complete",
            }) | {
                "cases": cases, "constraint_details": case_checks(row, task), "objectives": objectives,
            })
    report["candidate_points"] = points
    return report


def _ball_contacts(case):
    """Read once on a live stage event. Imported reports never supply file paths to the server."""
    if case.output_validity != "VALID_CORE" or not case.run_directory or not case.input_sha256:
        return []
    try:
        parsed = json.loads((Path(case.run_directory) / "parsed_results.json").read_bytes())
        if (parsed["source_binding"]["status"] != "HASH_VERIFIED"
                or parsed["files"]["DATA.txt"]["sha256"] != case.input_sha256):
            return []
        contacts = []
        for row in parsed["contacts"]:
            ball = {"ball": row["rolling_element"]}
            for side in ("inner", "outer"):
                for field, unit in (("stress", "MPa"), ("load", "N")):
                    item = row[side].get(field) or {}
                    value = item.get("value")
                    if (item.get("status") == "VALID" and item.get("unit") == unit
                            and type(value) in (int, float) and isfinite(value)):
                        ball[f"{side}_{field}"] = value
            contacts.append(ball)
        return contacts
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError):
        return []


def _stage_view(run):
    """Snapshot a real representative of this batch, independent of later route revisions."""
    rows = tuple(row for row in run.stage.candidates if any(c.state == "EVALUATED" for c in row.cases))
    if not rows:
        return None
    task = run.problem.task
    cid = diagnostic_ids(task, rows)[0]
    point = next(row for row in rows if row.candidate_id == cid)
    perf = task.performance_requirements
    life = next((term.metric for term in (*perf.constraints, *perf.objectives)
                 if term.metric.startswith("life_")), None)
    names = ("peak_contact_stress_mpa", "power_loss_w", life, "working_clearance_m")
    cases = []
    for case in point.cases:
        valid = case.state == "EVALUATED"
        metrics = {name: case.metrics[name].model_dump(mode="json", include={"value", "unit", "status"})
                   for name in names if valid and name in case.metrics}
        cases.append({"case_id": case.case_id, "state": case.state, "metrics": metrics,
                      "contacts": _ball_contacts(case) if valid else []})
    return {"candidate_id": cid, "qualification": point.qualification, "life_metric": life, "cases": cases}


def _encode(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")


class WebTask:
    """One writer owns the workflow. Readers only see published JSON bytes."""

    def __init__(self, factory, root: Path, options: RunOptions):
        self.factory, self.root = factory, root
        self._changed = Condition()
        self._busy = False
        self._reset(options)
        self._publish()

    def _reset(self, options):
        options.controls()
        self.options = options
        self.task_id = f"mas-{uuid4().hex[:12]}"
        self._workflow = None
        self._report = None
        self._report_sequence = 0
        self._report_json = b"null"
        self._events, self._messages = [], []
        self._totals = dict.fromkeys(_COUNTS, 0)
        self._elapsed, self._active_since, self._error = 0.0, None, None
        self._sequence = 0

    def _update_report(self, report=None):
        snapshot = _presentation(self._workflow, report)
        self._report_json = _encode(snapshot)
        self._report = snapshot
        self._report_sequence = self._sequence + 1

    def _publish(self, release=False):
        sequence = self._sequence + 1
        task_id = self.task_id
        metadata = _encode({
            "report_sequence": self._report_sequence, "task_id": task_id, "sequence": sequence,
            "busy": self._active_since is not None,
            "options": asdict(self.options), "events": self._events, "messages": self._messages,
            "totals": self._totals, "elapsed_seconds": self._elapsed, "active_since": self._active_since,
            "error": self._error, "live": self.factory is not None,
        })
        # Both values are encoded JSON. Progress-only updates reuse the frozen report.
        snapshot = b'{"report":' + self._report_json + b',' + metadata[1:]
        with self._changed:
            self._sequence = sequence
            self._publication = (f"{task_id}:{sequence}", snapshot)
            if release:
                self._busy = False
            self._changed.notify_all()

    def published(self, after=None, timeout=0):
        with self._changed:
            self._changed.wait_for(lambda: self._publication[0] != after, timeout)
            return self._publication

    def act(self, request):
        with self._changed:
            if self._busy or request.get("task_id") != self.task_id or request.get("sequence") != self._sequence:
                return 409, "任务正在执行或页面状态已更新。请等待同步。"
            action = request.get("action")
            if action == "new":
                try:
                    raw_options = request.get("options", asdict(self.options))
                    if not isinstance(raw_options, dict):
                        raise ValueError("Invalid run options")
                    self._reset(RunOptions(**raw_options))
                except (TypeError, ValueError):
                    return 400, "运行设置无效。粗筛样本最多 200，单阶段评价上限不能超过提议上限。"
                self._publish()
                return 200, "已创建新任务。"
            if self.factory is None:
                return 409, "当前工作台以历史查看模式启动。"
            if self._report and self._report["terminal"]:
                return 409, "当前任务已经结束，请新建任务。"
            message = request.get("message")
            if action == "start":
                if not self._report or not self._report["ready"] or self._report["pending"]:
                    return 409, "请先补齐需求或回答当前澄清。"
                message = None
            elif action != "message" or not isinstance(message, str) or not message.strip():
                return 400, "请输入需求或澄清答复。"
            self._busy = True
        Thread(target=self._run, args=(message, action == "start"), daemon=True, name="mas-workflow").start()
        return 202, "已接收。"

    def _progress(self, event):
        event = {**event, "seq": len(self._events) + 1, "at": time()}
        self._events.append(event)
        if event["event"] == "requirement":
            event["brief"] = self._workflow.session.brief.model_dump(mode="json")
        if event["event"] in {"design_completed", "design_blocked", "search_completed",
                              "diagnosis_completed", "regraded"}:
            for key in _COUNTS:
                self._totals[key] += event.get(key, 0)
        if event["event"] in _RESULT_EVENTS:
            self._update_report()
            route = event.get("route")
            if event["event"] == "diagnosis_completed" and route in self._report["diagnoses"]:
                diagnosis = self._report["diagnoses"][route]
                event["diagnosis"] = {key: diagnosis[key] for key in ("findings", "suggestions", "limitations")}
                event["diagnosis"]["probes"] = [{key: probe[key] for key in ("purpose", "status", "changes", "reason")}
                                                for probe in diagnosis["probes"]]
            if event["event"] == "design_completed":
                event["recommendation"] = self._report["route_recommendation"]
            if event["event"] == "search_completed" and route in self._report["routes"]:
                event["stage"] = self._report["routes"][route]["stage"]
                event["stage_view"] = _stage_view(self._workflow.session.routes[route])
        self._publish()

    def _run(self, message, start):
        started = perf_counter()
        self._active_since, self._error = time(), None
        if message is not None:
            self._messages.append({"role": "user", "text": message})
        self._publish()
        folder = self.root / self.task_id
        try:
            if self._workflow is None:
                folder.mkdir(parents=True, exist_ok=True)
                self._workflow = self.factory(folder, self.options, self._progress)
            report = self._workflow.submit(message, start=start)
            self._update_report(report)
            if not report["terminal"] and not report["pending"]:
                reply = "\n".join(filter(None, report["notices"]))
                if reply:
                    self._messages.append({"role": "assistant", "text": reply})
            elif report["pending"]:
                if message is not None and report.get("latest_clarification"):
                    self._messages.extend({"role": "assistant", "text": text}
                                          for text in report["notices"] if text and text != report["pending"])
                self._messages.append({"role": "assistant", "text": report["pending"]})
            saved = self._report | {"web": {"task_id": self.task_id, "events": self._events,
                                            "messages": self._messages, "totals": self._totals,
                                            "options": asdict(self.options), "design_prompt": PROMPT_VERSION,
                                            "elapsed_seconds": self._elapsed + perf_counter() - started}}
            temp = folder / "result.tmp"
            temp.write_bytes(_encode(saved))
            temp.replace(folder / "result.json")
        except Exception as exc:
            logging.exception("Web task %s failed", self.task_id)
            self._error = f"本次操作未完成（{type(exc).__name__}）。已发布的证据仍可查阅。"
        finally:
            self._elapsed += perf_counter() - started
            self._active_since = None
            self._publish(release=True)


class MASWebServer(ThreadingHTTPServer):
    def __init__(self, port, task):
        self.task = task
        super().__init__(("127.0.0.1", port), _Handler)
        self.host = f"127.0.0.1:{self.server_port}"
        self.origin = f"http://{self.host}"


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def _headers(self, status, content_type, length=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type + "; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'self'; style-src 'self'; "
                         "connect-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'")
        if length is not None:
            self.send_header("Content-Length", str(length))
        self.end_headers()

    def _send(self, status, data, content_type="application/json"):
        self._headers(status, content_type, len(data))
        self.wfile.write(data)

    def _local(self, post=False):
        origin = self.headers.get("Origin")
        if self.headers.get("Host") == self.server.host and (origin == self.server.origin or
                                                             (origin is None and not post)):
            return True
        self._send(403, _encode({"message": "只接受本机工作台的同源请求。"}))
        return False

    def do_GET(self):
        if not self._local():
            return
        if self.path in _ASSETS:
            name, content_type = _ASSETS[self.path]
            self._send(200, (Path(__file__).with_name("web") / name).read_bytes(), content_type)
        elif self.path == "/api/state":
            self._send(200, self.server.task.published()[1])
        elif self.path == "/api/events":
            self._stream()
        else:
            self._send(404, b"{}")

    def _stream(self):
        self._headers(200, "text/event-stream")
        last = self.headers.get("Last-Event-ID")
        self.connection.settimeout(15)
        try:
            while True:
                current, data = self.server.task.published(after=last, timeout=8)
                self.wfile.write(b": keep-alive\n\n" if current == last else
                                 f"id: {current}\ndata: ".encode("ascii") + data + b"\n\n")
                self.wfile.flush()
                last = current
        except OSError:
            return

    def do_POST(self):
        try:
            size = int(self.headers.get("Content-Length", 0))
            if not 0 < size <= 65536 or self.headers.get_content_type() != "application/json":
                raise ValueError("Unsupported request")
            self.connection.settimeout(5)
            body = self.rfile.read(size)
        except (OSError, ValueError):
            self._send(400, _encode({"message": "请求格式不正确或输入过长。"}))
            return
        if not self._local(post=True):
            return
        if self.path != "/api/action":
            self._send(404, b"{}")
            return
        try:
            request = json.loads(body)
            if not isinstance(request, dict):
                raise ValueError("Expected JSON object")
        except ValueError:
            self._send(400, _encode({"message": "请求格式不正确或输入过长。"}))
            return
        status, message = self.server.task.act(request)
        self._send(status, _encode({"message": message}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    add_run_arguments(parser, require_physics=False)
    parser.set_defaults(out=Path(".bearing_agent/mas_web_runs"))
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--history-only", action="store_true", help="View local result files without API access")
    args = parser.parse_args()
    if not args.history_only and (args.resources is None or args.reference_data is None):
        parser.error("--resources and --reference-data are required for live tasks.")
    options = RunOptions(*(getattr(args, key) for key in RunOptions.__dataclass_fields__))
    options.controls()
    root = args.out.resolve()
    api_key = None if args.history_only else (os.environ.get("DEEPSEEK_API_KEY") or getpass("DeepSeek API key: "))
    if not args.history_only and not api_key:
        parser.error("A DeepSeek API key is required for live tasks.")

    def factory(folder, options, progress):
        control, limits = options.controls()
        model = make_deepseek_model(args.model, api_key=api_key)
        settings = PhysicalRunSettings(args.resources.resolve(), args.reference_data.resolve(), folder / "runs",
                                       root / "cache", timeout_s=options.timeout)
        return build_workflow(model, settings, control=control, limits=limits,
                              max_probes=options.max_probes, progress=progress)

    with MASWebServer(args.port, WebTask(None if args.history_only else factory, root, options)) as server:
        print(f"轴承设计工作台 {server.origin}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
